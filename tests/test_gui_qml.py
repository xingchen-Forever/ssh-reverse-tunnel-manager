"""GUI tests for the Qt Quick Controls FluentWinUI3 desktop UI (offscreen).

The real AppService/Engine and the real QML pages are used. The QML engine is driven
through the same public functions and properties as the buttons, with the OS keyring
replaced by an in-memory fake. No test touches the real Windows credential manager.
"""

from __future__ import annotations

import logging
import os
import tomllib
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

# This is a GUI test module: pin Qt to the offscreen platform and the software
# scenegraph so tests stay headless and do not take focus from a running sshtm window.
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "FluentWinUI3")

from PySide6.QtCore import Q_ARG, QCoreApplication, QEvent, QEventLoop, QMetaObject, QObject, QTimer, QUrl, Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtQml import QQmlApplicationEngine  # noqa: E402
from PySide6.QtQuickControls2 import QQuickStyle  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from sshtm import credentials  # noqa: E402
from sshtm.app import AppService  # noqa: E402
from sshtm.engine import Engine  # noqa: E402
from sshtm.gui import autostart  # noqa: E402
from sshtm.gui.__main__ import configure_gui_logging  # noqa: E402
from sshtm.gui.bridge import QmlBridge  # noqa: E402
from sshtm.store import GuiSettings, SettingsStore, TunnelStore, parse_tunnel  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
QML_DIR = REPO_ROOT / "src" / "sshtm" / "gui" / "qml"
MAIN_QML = QML_DIR / "Main.qml"


def pump(ms: int = 50) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def wait_until(predicate, timeout_ms: int = 3000, step_ms: int = 40) -> bool:
    waited = 0
    while waited <= timeout_ms:
        pump(step_ms)
        waited += step_ms
        if predicate():
            return True
    return bool(predicate())


def qvar(value):
    """Unwrap a QJSValue coming back from a QML property."""
    return value.toVariant() if hasattr(value, "toVariant") else value


def invoke(obj, name: str, *args) -> bool:
    """Invoke a QML function (all QML function parameters are QVariant)."""
    if args:
        return QMetaObject.invokeMethod(
            obj, name, Qt.ConnectionType.DirectConnection, *[Q_ARG("QVariant", arg) for arg in args]
        )
    return QMetaObject.invokeMethod(obj, name, Qt.ConnectionType.DirectConnection)


def find(gui, name: str) -> QObject:
    obj = gui["win"].findChild(QObject, name)
    assert obj is not None, f"QML object {name!r} was not found"
    return obj


@pytest.fixture(scope="session")
def qapp():
    QQuickStyle.setStyle("FluentWinUI3")
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("sshtm-tests")
    yield app


class FakeVault:
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], str] = {}

    def install(self, monkeypatch) -> None:
        vault = self.data

        class _Backend:
            pass

        _Backend.__module__ = "keyring.backends.Windows"
        monkeypatch.setattr(credentials.keyring, "get_keyring", lambda: _Backend())
        monkeypatch.setattr(credentials.keyring, "set_password", lambda service, user, value: vault.__setitem__((service, user), value))
        monkeypatch.setattr(credentials.keyring, "get_password", lambda service, user: vault.get((service, user)))
        monkeypatch.setattr(credentials.keyring, "delete_password", lambda service, user: vault.pop((service, user), None))


@pytest.fixture()
def gui(tmp_path: Path, monkeypatch, qapp):
    vault = FakeVault()
    vault.install(monkeypatch)
    autostart_calls: list[bool] = []

    def fake_apply_autostart(enabled: bool):
        autostart_calls.append(bool(enabled))
        return True, "已更新开机自启动设置。"

    monkeypatch.setattr(autostart, "apply_autostart", fake_apply_autostart)

    data_dir = tmp_path / "data"
    ring = configure_gui_logging(data_dir, "info")
    settings_store = SettingsStore(data_dir / "settings.json")
    store = TunnelStore(data_dir / "tunnels.sqlite3")
    engine = Engine(store, data_dir, ring, log_level="info")
    service = AppService(store, engine, settings_store)
    engine.start()
    bridge = QmlBridge(service, ring, poll_interval_ms=80)

    qml = QQmlApplicationEngine()
    warnings: list[str] = []
    qml.warnings.connect(lambda items: warnings.extend(w.toString() for w in items))
    qml.rootContext().setContextProperty("backend", bridge)
    qml.rootContext().setContextProperty("ui", bridge.theme)
    qml.load(QUrl.fromLocalFile(str(MAIN_QML)))
    roots = qml.rootObjects()
    assert roots, "Main.qml failed to load:\n" + "\n".join(warnings)
    win = roots[0]
    bridge.attachWindow(win)
    pump(160)

    data = {
        "win": win,
        "qml": qml,
        "bridge": bridge,
        "service": service,
        "engine": engine,
        "store": store,
        "ring": ring,
        "vault": vault,
        "data_dir": data_dir,
        "settings_store": settings_store,
        "warnings": warnings,
        "autostart_calls": autostart_calls,
        "qapp": qapp,
        "monkeypatch": monkeypatch,
    }
    try:
        yield data
    finally:
        # Destroy the QML tree while Python context objects (backend/ui) are alive;
        # this avoids "Cannot read property ... of null" during interpreter shutdown.
        data["win"] = None
        win = None
        roots = []
        bridge.detachWindow()
        qml.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qml = None
        bridge.shutdown()
        engine.stop()


def create_tunnel(service: AppService, name: str = "家庭 NAS", **over):
    payload = {
        "name": name,
        "type": "remote",
        "ssh_host": "127.0.0.1",
        "ssh_port": "65022",
        "username": "tester",
        "remote_host": "127.0.0.1",
        "remote_port": "18080",
        "local_host": "127.0.0.1",
        "local_port": "8000",
        "auth_method": "password",
        "password": "secret",
        "host_key_policy": "accept-new",
        "keepalive_interval": "15",
        "enabled": False,
    }
    payload.update(over)
    return service.save_tunnel(payload)


def new_form(bridge: QmlBridge, **over):
    form = bridge.newTunnel()
    form.update(
        {
            "name": "测试隧道",
            "ssh_host": "127.0.0.1",
            "remote_host": "127.0.0.1",
            "remote_port": "18080",
            "local_host": "127.0.0.1",
            "local_port": "8000",
            "auth_method": "auto",
            "enabled": False,
        }
    )
    form.update(over)
    return form


def open_add(gui) -> QObject:
    assert invoke(gui["win"], "openAddTunnel")
    dialog = find(gui, "tunnelDialog")
    assert wait_until(lambda: dialog.property("opened") is True, 3000), "add dialog did not open"
    pump(80)
    return dialog


def test_main_window_is_qt_quick_fluentwinui3(gui) -> None:
    win = gui["win"]
    assert QQuickStyle.name() == "FluentWinUI3"
    assert win.property("title") == "sshtm · SSH 隧道管理"
    assert (win.width(), win.height()) == (1280, 860)
    assert win.property("minimumWidth") == 1080
    assert win.property("minimumHeight") == 700
    assert not gui["warnings"], gui["warnings"][:5]
    # The GUI is QML on Qt Quick Controls' FluentWinUI3 style and ships only these
    # Python entry points, pages, and reusable layout components.
    gui_dir = REPO_ROOT / "src" / "sshtm" / "gui"
    for module in ("__init__.py", "__main__.py", "autostart.py", "bridge.py", "icon.py", "theme.py"):
        assert (gui_dir / module).is_file(), module
    for page in ("Main.qml", "TunnelPage.qml", "TunnelDialog.qml", "LogPage.qml", "SettingsPage.qml"):
        assert (QML_DIR / page).is_file(), page
    for component in ("AppIcon.qml", "Badge.qml", "Card.qml", "StatCard.qml", "ToastHost.qml"):
        assert (QML_DIR / "components" / component).is_file(), component
    qml_text = "\n".join(p.read_text(encoding="utf-8") for p in QML_DIR.rglob("*.qml"))
    assert "import QtQuick.Controls" in qml_text
    for control in ("Button", "TextField", "ComboBox", "Switch", "CheckBox", "Dialog", "TabBar", "DoubleSpinBox", "ItemDelegate", "ToolButton"):
        assert control in qml_text, control
    assert "FluentWinUI3" in (gui_dir / "__main__.py").read_text(encoding="utf-8")
    # UI typography must stay on the platform default font. The only explicit family
    # allowed is the Windows symbol font used to draw glyph icons.
    for path in QML_DIR.rglob("*.qml"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if "font.family" in line:
                assert "ui.iconFont" in line, (path, line.strip())
    gui_python = "\n".join(path.read_text(encoding="utf-8") for path in gui_dir.glob("*.py"))
    assert "setFont(" not in gui_python
    assert "preferred_font" not in gui_python


def test_pages_switch_with_sidebar_navigation(gui) -> None:
    win = gui["win"]
    for index, key, page_name, nav_name in (
        (1, "logs", "logPage", "navLogs"),
        (2, "settings", "settingsPage", "navSettings"),
        (0, "tunnels", "tunnelPage", "navTunnels"),
    ):
        assert invoke(win, "navigate", index)
        pump(120)
        assert win.property("currentPage") == index
        assert find(gui, page_name).isVisible()
        assert find(gui, nav_name).property("highlighted") is True
        for other in ("tunnelPage", "logPage", "settingsPage"):
            if other != page_name:
                assert not find(gui, other).isVisible(), other
        for other in ("navTunnels", "navLogs", "navSettings"):
            if other != nav_name:
                assert find(gui, other).property("highlighted") is False, other


def test_dialog_type_and_auth_tabs_drive_the_form(gui) -> None:
    dialog = open_add(gui)
    type_tabs = find(gui, "typeTabs")
    auth_tabs = find(gui, "authTabs")

    type_tabs.setProperty("currentIndex", 1)
    pump(80)
    assert qvar(dialog.property("form"))["type"] == "local"
    type_tabs.setProperty("currentIndex", 2)
    pump(80)
    assert qvar(dialog.property("form"))["type"] == "dynamic"

    auth_tabs.setProperty("currentIndex", 1)
    pump(80)
    assert qvar(dialog.property("form"))["auth_method"] == "agent"
    auth_tabs.setProperty("currentIndex", 3)
    pump(80)
    assert qvar(dialog.property("form"))["auth_method"] == "password"
    assert find(gui, "passwordField").isVisible()
    key_field = find(gui, "keyFileField")
    assert not key_field.isVisible()
    assert not key_field.isVisible()

    auth_tabs.setProperty("currentIndex", 2)
    pump(80)
    assert qvar(dialog.property("form"))["auth_method"] == "key"
    assert find(gui, "keyFileField").isVisible()
    assert find(gui, "passphraseField").isVisible()
    assert not find(gui, "passwordField").isVisible()
    assert not gui["warnings"], gui["warnings"][:5]


def test_text_input_signals_update_the_dialog_form(gui) -> None:
    dialog = open_add(gui)
    name_field = find(gui, "nameField")
    name_field.setProperty("text", "输入的名称")
    assert QMetaObject.invokeMethod(name_field, "textEdited", Qt.ConnectionType.DirectConnection)
    pump(80)
    assert qvar(dialog.property("form"))["name"] == "输入的名称"

    ssh_field = find(gui, "sshHostField")
    ssh_field.setProperty("text", "nas.example.com")
    assert QMetaObject.invokeMethod(ssh_field, "textEdited", Qt.ConnectionType.DirectConnection)
    pump(80)
    assert qvar(dialog.property("form"))["ssh_host"] == "nas.example.com"
    assert find(gui, "nameField").property("text") == "输入的名称"


def test_add_tunnel_dialog_saves_and_refreshes_the_list(gui) -> None:
    dialog = open_add(gui)
    form = new_form(gui["bridge"], name="家庭 NAS", auth_method="auto")
    dialog.setProperty("form", form)
    pump(80)
    assert find(gui, "nameField").property("text") == "家庭 NAS"
    assert invoke(dialog, "submit")
    assert wait_until(lambda: dialog.property("opened") is False, 2000)
    tunnels = gui["service"].list_tunnels()
    assert [(t.name, t.enabled, t.type) for t in tunnels] == [("家庭 NAS", False, "remote")]
    assert wait_until(lambda: find(gui, "tunnelPage").property("allCount") == 1)
    assert find(gui, "toastHost").property("count") >= 1
    assert not gui["warnings"], gui["warnings"][:5]


def test_edit_dialog_prefills_and_keeps_stored_password_when_blank(gui) -> None:
    service = gui["service"]
    tunnel = create_tunnel(service, name="原名称", auth_method="password")
    page = find(gui, "tunnelPage")
    assert invoke(page, "openEdit", tunnel.id)
    dialog = find(gui, "tunnelDialog")
    assert wait_until(lambda: dialog.property("opened") is True, 3000)
    assert dialog.property("editing")
    form = qvar(dialog.property("form"))
    assert form["name"] == "原名称"
    assert form["has_password"] is True
    assert form["password"] == ""
    assert find(gui, "nameField").property("text") == "原名称"
    password = find(gui, "passwordField")
    assert password.property("text") == ""
    assert password.property("placeholderText") == "已保存在系统凭据库，留空则保持不变"

    edited = dict(form)
    edited.update({"name": "新名称", "password": ""})
    dialog.setProperty("form", edited)
    pump(80)
    assert invoke(dialog, "submit")
    assert wait_until(lambda: dialog.property("opened") is False, 2000)
    stored = service.get_tunnel(tunnel.id)
    assert stored is not None and stored.name == "新名称"
    assert service.has_stored_secret(tunnel.id, "password") is True
    assert wait_until(lambda: page.property("allCount") == 1)


def test_dialog_shows_duplicate_name_and_missing_password_inline(gui) -> None:
    service = gui["service"]
    create_tunnel(service, name="已存在的隧道", ssh_host="existing.example.com")
    dialog = open_add(gui)
    form = new_form(gui["bridge"], name="已存在的隧道", ssh_host="example.com", auth_method="password", password="secret")
    dialog.setProperty("form", form)
    pump(80)
    assert invoke(dialog, "submit")
    pump(80)
    errors = qvar(dialog.property("errors"))
    assert "name" in errors and "已存在" in errors["name"]
    assert dialog.property("opened") is True
    assert len(service.list_tunnels()) == 1

    form["name"] = "全新的隧道"
    form["password"] = ""
    dialog.setProperty("form", form)
    pump(80)
    assert invoke(dialog, "submit")
    pump(80)
    errors = qvar(dialog.property("errors"))
    assert "password" in errors
    assert len(service.list_tunnels()) == 1
    assert dialog.property("opened") is True
    flick = find(gui, "tunnelFormScroll").property("contentItem")
    assert wait_until(lambda: flick.property("contentY") > 80)


def test_dynamic_proxy_form_saves_without_target_fields(gui) -> None:
    dialog = open_add(gui)
    form = new_form(
        gui["bridge"],
        name="测试代理",
        type="dynamic",
        remote_host="127.0.0.1",
        remote_port="1080",
        local_host="",
        local_port="",
        auth_method="auto",
    )
    dialog.setProperty("form", form)
    pump(80)
    assert find(gui, "typeTabs").property("currentIndex") == 2
    assert invoke(dialog, "submit")
    assert wait_until(lambda: dialog.property("opened") is False, 2000)
    tunnel = gui["service"].list_tunnels()[0]
    assert tunnel.type == "dynamic" and tunnel.local_port is None
    assert wait_until(lambda: find(gui, "tunnelPage").property("allCount") == 1)
    assert gui["bridge"].tunnels[0]["route"].startswith("SOCKS5 ·")


def test_edit_advanced_section_is_expanded_for_nondefault_options(gui) -> None:
    service = gui["service"]
    tunnel = create_tunnel(service, name="测试跳板", host_key_policy="insecure", proxy_jump="ops@bastion:2222")
    page = find(gui, "tunnelPage")
    dialog = open_add(gui)
    assert dialog.property("advancedOpen") is False
    assert invoke(dialog, "close")
    assert wait_until(lambda: dialog.property("opened") is False, 2000)
    assert invoke(page, "openEdit", tunnel.id)
    assert wait_until(lambda: dialog.property("opened") is True, 3000)
    assert dialog.property("advancedOpen") is True
    assert find(gui, "policyCombo").property("currentIndex") == 2


def test_dialog_suggests_existing_ssh_hosts(gui) -> None:
    create_tunnel(gui["service"], name="已有服务器", ssh_host="nas.example.com")
    assert wait_until(lambda: len(gui["bridge"].tunnels) == 1)
    dialog = open_add(gui)
    combo = find(gui, "hostSuggestions")
    assert combo.isVisible()
    model = qvar(combo.property("model"))
    assert list(model) == ["从已有主机中选择…", "nas.example.com"]
    assert QMetaObject.invokeMethod(combo, "activated", Qt.ConnectionType.DirectConnection, Q_ARG("int", 1))
    pump(80)
    assert qvar(dialog.property("form"))["ssh_host"] == "nas.example.com"
    assert find(gui, "sshHostField").property("text") == "nas.example.com"


def test_multi_selection_bar_and_batch_enable_disable(gui) -> None:
    service = gui["service"]
    a = create_tunnel(service, name="隧道 A", ssh_port="1")
    b = create_tunnel(service, name="隧道 B", ssh_port="1")
    wait_until(lambda: find(gui, "tunnelPage").property("allCount") == 2)
    lv = find(gui, "tunnelListView")
    assert wait_until(lambda: lv.property("count") == 2, 2500)
    page = find(gui, "tunnelPage")
    page.setProperty("selectedIds", [a.id, b.id])
    pump(90)
    assert qvar(page.property("selectedIds")) == [a.id, b.id]
    assert find(gui, "batchBar").isVisible()

    assert invoke(page, "enableSelected", True)
    pump(140)
    assert service.get_tunnel(a.id).enabled is True
    assert service.get_tunnel(b.id).enabled is True
    assert qvar(page.property("selectedIds")) == []
    assert not find(gui, "batchBar").isVisible()

    page.setProperty("selectedIds", [a.id, b.id])
    pump(80)
    assert invoke(page, "enableSelected", False)
    pump(140)
    assert service.get_tunnel(a.id).enabled is False
    assert service.get_tunnel(b.id).enabled is False

    assert invoke(page, "clearSelection")
    pump(60)
    assert not find(gui, "batchBar").isVisible()


def test_delete_confirmation_removes_tunnel_and_clears_selection(gui) -> None:
    service = gui["service"]
    tunnel = create_tunnel(service, name="待删除")
    wait_until(lambda: find(gui, "tunnelPage").property("allCount") == 1)
    page = find(gui, "tunnelPage")
    page.setProperty("selectedIds", [tunnel.id])
    pump(80)
    assert invoke(page, "deleteSelected")
    dialog = find(gui, "deleteDialog")
    assert wait_until(lambda: dialog.property("opened") is True, 3000)
    assert invoke(page, "confirmDelete")
    pump(140)
    assert service.get_tunnel(tunnel.id) is None
    assert qvar(page.property("selectedIds")) == []
    assert wait_until(lambda: page.property("allCount") == 0)
    assert find(gui, "toastHost").property("count") >= 1


def test_activity_strip_expands_and_shows_recent_logs(gui) -> None:
    create_tunnel(gui["service"], name="日志测试")
    wait_until(lambda: len(gui["bridge"].logs) >= 2)
    page = find(gui, "tunnelPage")
    card = find(gui, "activityCard")
    assert card.height() < 60
    page.setProperty("activityOpen", True)
    pump(100)
    assert card.height() > 60
    page.setProperty("activityOpen", False)
    pump(80)
    assert card.height() < 60


def test_filters_search_and_sorting_update_visible_rows(gui) -> None:
    service = gui["service"]
    create_tunnel(service, name="Zeta")
    create_tunnel(service, name="Alpha")
    create_tunnel(service, name="家庭 NAS")
    page = find(gui, "tunnelPage")
    assert wait_until(lambda: page.property("allCount") == 3)
    page.setProperty("sortIndex", 0)
    pump(80)
    assert [t["name"] for t in qvar(page.property("visibleTunnels"))] == ["Alpha", "Zeta", "家庭 NAS"]

    page.setProperty("searchText", "家庭")
    pump(80)
    assert [t["name"] for t in qvar(page.property("visibleTunnels"))] == ["家庭 NAS"]
    assert find(gui, "tunnelSearchField").property("text") == "家庭"
    page.setProperty("filterIndex", 3)
    pump(80)
    assert len(qvar(page.property("visibleTunnels"))) == 1
    assert find(gui, "tunnelFilterTabs").property("currentIndex") == 3

    # Choosing another tab (the same signal path as a mouse click) updates the filter.
    find(gui, "tunnelFilterTabs").setProperty("currentIndex", 0)
    pump(80)
    assert page.property("filterIndex") == 0
    assert len(qvar(page.property("visibleTunnels"))) == 1  # search is still active

    page.setProperty("searchText", "")
    page.setProperty("filterIndex", 1)
    pump(80)
    assert len(qvar(page.property("visibleTunnels"))) == 0
    assert find(gui, "emptyState").property("visible") is True
    assert find(gui, "emptyState").property("objectName") == "emptyState"


def test_logs_page_filters_search_copy_and_clear(gui) -> None:
    logger = logging.getLogger("sshtm.tests")
    logger.warning("MAGICAL warning marker for the log view")
    bridge = gui["bridge"]
    assert wait_until(lambda: any("MAGICAL" in row["message"] for row in bridge.logs))
    assert invoke(gui["win"], "navigate", 1)
    pump(160)
    logs = find(gui, "logPage")
    logs.setProperty("filterIndex", 2)
    pump(90)
    rows = qvar(logs.property("filteredLogs"))
    assert rows and all(r["level"] == "warning" for r in rows)
    assert any("MAGICAL" in r["message"] for r in rows)

    logs.setProperty("filterIndex", 0)
    logs.setProperty("searchText", "MAGICAL warning marker")
    pump(90)
    rows = qvar(logs.property("filteredLogs"))
    assert len(rows) == 1 and "MAGICAL" in rows[0]["message"]
    assert find(gui, "logSearchField").property("text") == "MAGICAL warning marker"

    assert invoke(logs, "copyAll")
    pump(60)
    clipboard = QGuiApplication.clipboard()
    assert clipboard is not None
    assert "MAGICAL warning marker" in clipboard.text()

    assert invoke(logs, "clearVisibleLogs")
    pump(160)
    assert len(gui["ring"].records) == 0
    assert wait_until(lambda: len(bridge.logs) == 0)
    assert wait_until(lambda: find(gui, "logEmptyState").property("visible") is True, 1500)


def test_settings_validation_save_autostart_and_persistence(gui, tmp_path: Path) -> None:
    service = gui["service"]
    bridge = gui["bridge"]
    assert invoke(gui["win"], "navigate", 2)
    pump(100)
    page = find(gui, "settingsPage")
    draft = qvar(page.property("draft"))
    assert draft["theme"] == "light"

    bad = dict(draft)
    bad.update({"reconnect_min_delay": 10.0, "reconnect_max_delay": 5.0})
    page.setProperty("draft", bad)
    pump(100)
    assert "最大重连间隔" in str(page.property("rangeError"))
    assert abs(find(gui, "minDelaySpin").property("value") - 10.0) < 0.001
    assert invoke(page, "saveSettings")
    pump(80)
    assert service.settings.reconnect_min_delay == 1.0
    assert gui["autostart_calls"] == []

    good = qvar(page.property("draft"))
    good.update(
        {
            "reconnect_min_delay": 0.5,
            "reconnect_max_delay": 60.0,
            "reconnect_factor": 1.5,
            "reconnect_jitter": 0.25,
            "stable_after": 20.0,
            "theme": "dark",
            "accent": "#0078D4",
            "autostart": True,
            "close_to_tray": False,
        }
    )
    page.setProperty("draft", good)
    pump(100)
    assert abs(find(gui, "maxDelaySpin").property("value") - 60.0) < 0.001
    assert invoke(page, "saveSettings")
    pump(220)

    saved = service.settings
    assert (saved.reconnect_min_delay, saved.reconnect_max_delay, saved.reconnect_factor, saved.reconnect_jitter, saved.stable_after) == (0.5, 60.0, 1.5, 0.25, 20.0)
    assert saved.theme == "dark" and saved.accent == "#0078D4"
    assert saved.autostart is True and saved.close_to_tray is False
    assert gui["autostart_calls"] == [True]
    assert SettingsStore(gui["data_dir"] / "settings.json").load() == saved
    assert bridge.settings["theme"] == "dark" and bridge.settings["accent"] == "#0078D4"
    assert bridge.theme.theme == "dark"
    assert find(gui, "toastHost").property("count") >= 1


def test_theme_preview_defaults_and_cancel_on_leaving_settings(gui) -> None:
    service = gui["service"]
    bridge = gui["bridge"]
    assert invoke(gui["win"], "navigate", 2)
    pump(100)
    page = find(gui, "settingsPage")

    assert invoke(page, "selectTheme", "dark")
    pump(100)
    assert bridge.theme.theme == "dark"
    assert service.settings.theme == "light"
    assert page.property("previewDirty") is True

    assert invoke(page, "restoreDefaults")
    pump(120)
    draft = qvar(page.property("draft"))
    assert draft["theme"] == "light" and draft["accent"] == "#5E6AD2"
    assert draft["reconnect_min_delay"] == 1.0 and draft["reconnect_max_delay"] == 30.0
    assert bridge.theme.theme == "light"
    assert service.settings.theme == "light"
    assert page.property("previewDirty") is True

    assert invoke(page, "selectTheme", "dark")
    pump(100)
    assert bridge.theme.theme == "dark"
    assert invoke(gui["win"], "navigate", 0)
    pump(160)
    assert bridge.theme.theme == "light"
    assert page.property("previewDirty") is False
    assert qvar(page.property("draft"))["theme"] == "light"


def test_invalid_accent_is_rejected_without_changing_saved_settings(gui) -> None:
    bridge = gui["bridge"]
    assert bridge.previewTheme("dark", "#12345") is False
    assert bridge.previewTheme("dark", "#GGGGGG") is False
    assert bridge.theme.theme == "light"
    assert bridge.settings["accent"] == "#5E6AD2"

    assert invoke(gui["win"], "navigate", 2)
    pump(100)
    page = find(gui, "settingsPage")
    assert invoke(page, "selectAccent", "#GGGGGG")
    pump(80)
    assert "强调色" in str(page.property("accentError"))
    assert gui["service"].settings.accent == "#5E6AD2"


def test_trusted_hosts_are_listed_and_can_be_forgotten_from_qml(gui) -> None:
    bridge = gui["bridge"]
    engine = gui["engine"]
    engine.trust_store.record("nas.example.com", 22, "ssh-ed25519", "SHA256:abcdefghijklmnopqrstuvwxyz0123456789")
    assert wait_until(lambda: len(bridge.trustedHosts) == 1)
    assert bridge.trustedHosts[0]["host"] == "nas.example.com:22"
    assert invoke(gui["win"], "navigate", 2)
    pump(100)
    page = find(gui, "settingsPage")
    assert invoke(page, "forgetHost", "nas.example.com:22")
    pump(140)
    assert bridge.trustedHosts == []
    assert engine.trust_store.get("nas.example.com", 22) is None


def test_save_settings_reports_autostart_failure(gui) -> None:
    service = gui["service"]
    bridge = gui["bridge"]
    gui["monkeypatch"].setattr(autostart, "apply_autostart", lambda enabled: (False, "无法写入启动项。"))
    draft = dict(bridge.settings)
    draft["autostart"] = True
    result = bridge.saveSettings(draft)
    assert result["ok"] is True
    assert "无法写入启动项" in result["autostartError"]
    assert service.settings.autostart is True


def test_reconnect_methods_only_target_enabled_tunnels(gui) -> None:
    service = gui["service"]
    bridge = gui["bridge"]
    called: list[list[str]] = []
    tunnel = create_tunnel(service, name="启用目标", enabled=False)
    gui["monkeypatch"].setattr(service, "reconnect", lambda ids: called.append(list(ids)))
    assert bridge.reconnect([tunnel.id, "missing"]) == 0
    assert called == []
    gui["store"].set_enabled(tunnel.id, True)
    assert bridge.reconnect([tunnel.id, "missing"]) == 1
    assert called == [[tunnel.id]]
    assert bridge.reconnectAll() == 1
    assert called == [[tunnel.id], [tunnel.id]]


def test_project_dependencies_and_entry_points() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = pyproject["project"]["dependencies"]
    assert any(dep.lower().startswith("pyside6-essentials") for dep in deps), deps
    for name in ("asyncssh", "bcrypt", "tomlkit", "keyring"):
        assert any(dep.lower().startswith(name) for dep in deps), (name, deps)
    scripts = pyproject["project"]["scripts"]
    assert scripts["sshtm"] == "sshtm.cli:main"
    assert scripts["sshtm-gui"] == "sshtm.gui.__main__:main"
    assert pyproject["tool"]["setuptools"]["package-data"]["sshtm.gui"] == ["qml/*.qml", "qml/components/*.qml"]
    from sshtm import __version__
    assert pyproject["project"]["version"] == __version__ == "0.1.0"
    lock = (REPO_ROOT / "requirements.lock.txt").read_text(encoding="utf-8")
    for package in ("asyncssh==", "bcrypt==", "tomlkit==", "PySide6-Essentials==", "keyring=="):
        assert package in lock, package


def test_cli_gui_entry_registered() -> None:
    from sshtm.cli import build_parser

    args = build_parser().parse_args(["gui", "--data-dir", "D:/tmp/sshtm"])
    assert args.command == "gui" and args.data_dir == "D:/tmp/sshtm" and args.log_level == "info"
