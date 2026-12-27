"""Python <-> QML bridge for the FluentWinUI3 desktop UI.

The QML layer is a thin view: this object exposes presentation-ready tunnel/log/settings
data and routes user actions to the existing AppService. All SSH and persistence work
stays in the backend.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from PySide6.QtCore import Property, QObject, QTimer, QUrl, Qt, Signal, Slot
from PySide6.QtGui import QAction, QGuiApplication
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from .. import __version__, viewmodel as vm
from ..app import AppService
from ..credentials import KeyringUnavailableError
from ..logutil import RingBufferHandler
from ..store import DuplicateNameError, GuiSettings, Tunnel, check_tunnel_input
from . import autostart
from .icon import app_icon
from .theme import UiTheme

LOGGER = logging.getLogger("sshtm.gui")

# Field messages coming from AppService.save_tunnel() are routed to the same inline
# labels as the store's validation errors, so QML can place them under the right field.
_ERROR_FIELDS: list[tuple[str, str]] = [
    ("隧道名称", "name"),
    ("SSH 服务器", "ssh_host"),
    ("SSH 端口", "ssh_port"),
    ("SSH 用户名", "username"),
    ("私钥文件", "key_file"),
    ("SSH 密码", "password"),
    ("口令", "passphrase"),
    ("保活", "keepalive_interval"),
    ("跳板", "proxy_jump"),
    ("SSH 配置", "ssh_config_file"),
    ("known_hosts", "known_hosts_file"),
    ("远程监听端口", "remote_port"),
    ("本地监听端口", "remote_port"),
    ("远程目标端口", "local_port"),
    ("本地目标端口", "local_port"),
    ("监听端口", "remote_port"),
    ("目标端口", "local_port"),
    ("目标地址", "local_host"),
    ("监听地址", "remote_host"),
    ("认证方式", "password"),
]

_TONES = {
    "connected": "success",
    "connecting": "info",
    "reconnecting": "warning",
    "stopped": "neutral",
}

_LEVEL_LABELS = {
    "debug": "调试",
    "info": "信息",
    "warning": "警告",
    "error": "错误",
    "critical": "严重",
}


def _clean_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    out = dict(payload)
    for key in ("name", "ssh_host", "ssh_port", "username", "remote_host", "remote_port", "local_host", "local_port", "key_file", "ssh_config_file", "proxy_jump", "known_hosts_file"):
        if key in out and out[key] is not None:
            out[key] = str(out[key]).strip()
    for key in ("password", "passphrase"):
        if key in out and out[key] is not None:
            out[key] = str(out[key])
    out["enabled"] = bool(out.get("enabled", True))
    if "id" in out and not out["id"]:
        out.pop("id", None)
    return out


class QmlBridge(QObject):
    """Exposes tunnel/log/settings state and actions to the QML UI."""

    tunnelsChanged = Signal()
    logsChanged = Signal()
    engineChanged = Signal()
    settingsChanged = Signal()
    trustedHostsChanged = Signal()
    dataLocationChanged = Signal()
    themeChanged = Signal()
    trayAvailableChanged = Signal()
    toast = Signal(str, str, str)

    def __init__(self, service: AppService, ring: RingBufferHandler, parent=None, *, poll_interval_ms: int = 350):
        super().__init__(parent)
        self.service = service
        self.ring = ring
        self.theme = UiTheme(QGuiApplication.instance(), self)
        self._tunnels: list[dict[str, Any]] = []
        self._logs: list[dict[str, Any]] = []
        self._engine: dict[str, Any] = {}
        self._settings: dict[str, Any] = {}
        self._trusted_hosts: list[dict[str, Any]] = []
        self._tunnel_sig: tuple[Any, ...] | None = None
        self._status_sig: tuple[Any, ...] | None = None
        self._log_sig: tuple[Any, ...] | None = None
        self._trust_sig: tuple[Any, ...] | None = None
        self._data_location: dict[str, str] = {}
        self._window = None
        self._tray: QSystemTrayIcon | None = None
        self._tray_menu: QMenu | None = None
        self._tray_available = False
        self._tray_hint_shown = False
        self._poll_errors_logged = False

        self.theme.apply(service.settings.theme, service.settings.accent)
        self._settings = self._settings_dict(service.settings)
        self._data_location = service.data_location()
        self._setup_tray()
        self._refresh_now()

        self._timer = QTimer(self)
        self._timer.setInterval(max(80, int(poll_interval_ms)))
        self._timer.timeout.connect(self._poll)
        self._timer.start()

    # ------------------------------------------------------------------ properties

    def _get_tunnels(self) -> list[dict[str, Any]]:
        return self._tunnels

    tunnels = Property(list, _get_tunnels, notify=tunnelsChanged)

    @Property(list, notify=logsChanged)
    def logs(self) -> list[dict[str, Any]]:
        return self._logs

    @Property(dict, notify=engineChanged)
    def engine(self) -> dict[str, Any]:
        return self._engine

    @Property(dict, notify=settingsChanged)
    def settings(self) -> dict[str, Any]:
        return self._settings

    @Property(list, notify=trustedHostsChanged)
    def trustedHosts(self) -> list[dict[str, Any]]:
        return self._trusted_hosts

    @Property(dict, notify=dataLocationChanged)
    def dataLocation(self) -> dict[str, str]:
        return self._data_location

    @Property(bool, notify=settingsChanged)
    def closeToTray(self) -> bool:
        return bool(self.service.settings.close_to_tray)

    @Property(bool, notify=trayAvailableChanged)
    def trayAvailable(self) -> bool:
        return self._tray_available

    @Property(str, constant=True)
    def version(self) -> str:
        return __version__

    @Property(str, constant=True)
    def appTitle(self) -> str:
        return "sshtm · SSH 隧道管理"

    @Property(str, constant=True)
    def iconFont(self) -> str:
        return self.theme.iconFont

    @Property(bool, notify=themeChanged)
    def dark(self) -> bool:
        return self.theme.theme == "dark"

    # ------------------------------------------------------------------ tray

    def _setup_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self._tray_available = False
            return
        tray = QSystemTrayIcon(app_icon(), self)
        menu = QMenu()
        open_action = QAction("打开 sshtm", menu)
        open_action.triggered.connect(self.showWindow)
        menu.addAction(open_action)
        menu.addSeparator()
        self._tray_toggle = QAction("停用全部隧道", menu)
        self._tray_toggle.triggered.connect(self._tray_toggle_all)
        menu.addAction(self._tray_toggle)
        self._tray_reconnect = QAction("立即重连全部", menu)
        self._tray_reconnect.triggered.connect(self._tray_reconnect_all)
        menu.addAction(self._tray_reconnect)
        menu.addSeparator()
        quit_action = QAction("退出", menu)
        quit_action.triggered.connect(self.quitApp)
        menu.addAction(quit_action)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.setToolTip("sshtm · 尚未添加隧道")
        self._tray = tray
        self._tray_menu = menu
        self._tray_available = True
        self._sync_tray_visibility()
        self.trayAvailableChanged.emit()

    def _sync_tray_visibility(self) -> None:
        if self._tray is None:
            return
        if self.service.settings.close_to_tray:
            self._tray.show()
        else:
            self._tray.hide()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.showWindow()

    @Slot()
    def showWindow(self) -> None:
        window = self._window
        if window is None:
            return
        try:
            window.show()
            # ``raise`` is a Python keyword, so the QWindow.raise() slot is fetched by name.
            getattr(window, "raise")()
            window.requestActivate()
        except RuntimeError:
            self._window = None

    @Slot(QObject)
    def attachWindow(self, window: QObject) -> None:
        self._window = window
        if self._tray is None and QSystemTrayIcon.isSystemTrayAvailable():
            self._setup_tray()

    def detachWindow(self) -> None:
        """Drop the reference before the QML tree is deliberately destroyed."""
        self._window = None

    def _notify_tray(self, title: str, content: str) -> None:
        tray = self._tray
        if tray is None or not tray.isVisible():
            return
        try:
            tray.showMessage("sshtm", f"{title}\n{content}", QSystemTrayIcon.MessageIcon.Information, 2500)
        except Exception:  # pragma: no cover - platform shell integration
            LOGGER.debug("无法显示托盘通知", exc_info=True)

    @Slot()
    def showTrayHint(self) -> None:
        """First hide-to-tray: tell the user the tunnels keep running."""
        if self._tray is None or self._tray_hint_shown:
            return
        self._tray_hint_shown = True
        self._sync_tray_visibility()
        try:
            self._tray.showMessage(
                "sshtm 仍在后台运行",
                "隧道保持在线。双击托盘图标可重新打开窗口，右键可退出。",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )
        except Exception:  # pragma: no cover
            LOGGER.debug("无法显示托盘通知", exc_info=True)

    @Slot()
    def _tray_toggle_all(self) -> None:
        tunnels = self.service.list_tunnels()
        if not tunnels:
            return
        enabled = not any(t.enabled for t in tunnels)
        count = self.service.set_enabled([t.id for t in tunnels], enabled)
        self._refresh_now()
        title = "已启用全部隧道" if enabled else "已停用全部隧道"
        content = f"已{'启用' if enabled else '停用'} {count} 条隧道。"
        self.toast.emit("success", title, content)
        self._notify_tray(title, content)

    @Slot()
    def _tray_reconnect_all(self) -> None:
        tunnels = [t for t in self.service.list_tunnels() if t.enabled]
        if not tunnels:
            self.toast.emit("info", "无需重连", "当前没有启用的隧道。")
            return
        self.service.reconnect([t.id for t in tunnels])
        self._refresh_now()
        title, content = "正在重新连接", f"已请求立即重连 {len(tunnels)} 条隧道。"
        self.toast.emit("info", title, content)
        self._notify_tray(title, content)

    def _update_tray(self, tunnels: list[Tunnel] | None = None, statuses: dict[str, Any] | None = None) -> None:
        if self._tray is None:
            return
        tunnels = tunnels if tunnels is not None else self.service.list_tunnels()
        statuses = statuses if statuses is not None else self.service.statuses()
        enabled = [t for t in tunnels if t.enabled]
        connected = sum(1 for t in enabled if vm.status_view(t, statuses.get(t.id))["key"] == "connected")
        self._tray.setToolTip(f"sshtm · {connected}/{len(enabled)} 条隧道在线" if tunnels else "sshtm · 尚未添加隧道")
        self._tray_toggle.setText("停用全部隧道" if any(t.enabled for t in tunnels) else "启用全部隧道")

    @Slot()
    def quitApp(self) -> None:
        if self._tray is not None:
            self._tray.hide()
        app = QGuiApplication.instance()
        if app is not None:
            app.quit()

    def shutdown(self) -> None:
        timer = getattr(self, "_timer", None)
        if timer is not None:
            timer.stop()
        self.detachWindow()
        if self._tray is not None:
            self._tray.hide()
            self._tray = None
            self._tray_available = False

    # ------------------------------------------------------------------ refreshing

    @staticmethod
    def _settings_dict(settings: GuiSettings) -> dict[str, Any]:
        return {
            "reconnect_min_delay": float(settings.reconnect_min_delay),
            "reconnect_max_delay": float(settings.reconnect_max_delay),
            "reconnect_factor": float(settings.reconnect_factor),
            "reconnect_jitter": float(settings.reconnect_jitter),
            "stable_after": float(settings.stable_after),
            "theme": settings.theme,
            "accent": settings.accent,
            "close_to_tray": bool(settings.close_to_tray),
            "autostart": bool(settings.autostart),
        }

    def _poll(self) -> None:
        try:
            self._tick()
            self._poll_errors_logged = False
        except Exception:
            if not self._poll_errors_logged:
                self._poll_errors_logged = True
                LOGGER.exception("刷新界面数据失败")

    def _tick(self) -> None:
        tunnels = self.service.list_tunnels()
        statuses = self.service.statuses()
        self._refresh_tunnels(tunnels, statuses)
        self._refresh_logs()
        self._update_tray(tunnels, statuses)
        self._refresh_trusted(force=False)

    def _refresh_now(self) -> None:
        try:
            self._tick()
        except Exception:
            if not self._poll_errors_logged:
                self._poll_errors_logged = True
                LOGGER.exception("刷新界面数据失败")

    def _refresh_tunnels(self, tunnels: list[Tunnel], statuses: dict[str, Any]) -> None:
        tunnel_sig = tuple((t.id, t.updated_at, t.enabled) for t in tunnels)
        status_sig = tuple(
            sorted(
                (tid, s.get("state"), s.get("attempts"), s.get("error"), s.get("error_category"), s.get("bound_port"), s.get("next_retry"))
                for tid, s in statuses.items()
            )
        )
        if tunnel_sig == self._tunnel_sig and status_sig == self._status_sig:
            return
        self._tunnel_sig = tunnel_sig
        self._status_sig = status_sig
        items: list[dict[str, Any]] = []
        connected = 0
        reconnecting = 0
        enabled_count = 0
        for t in tunnels:
            status = statuses.get(t.id)
            view = vm.status_view(t, status)
            state = view["key"]
            if t.enabled:
                enabled_count += 1
                if state == "connected":
                    connected += 1
                elif state in ("reconnecting", "connecting"):
                    reconnecting += 1
            port = "" if t.ssh_port in (None, 22) else f":{t.ssh_port}"
            ssh = f"{t.username}@{t.ssh_host}{port}" if t.username else f"{t.ssh_host}{port}"
            search = " ".join(
                str(x or "")
                for x in (
                    t.name, t.ssh_host, t.username, t.ssh_port, t.remote_host, t.remote_port, t.local_host, t.local_port,
                    t.type, vm.TYPE_LABELS.get(t.type, t.type), vm.TYPE_SHORT.get(t.type, ""),
                    t.auth_method, vm.AUTH_LABELS.get(t.auth_method, t.auth_method),
                    state, vm.STATE_LABELS.get(state, state), view["text"], view["tooltip"],
                )
            ).casefold()
            items.append(
                {
                    "id": t.id,
                    "name": t.name,
                    "type": t.type,
                    "typeLabel": vm.TYPE_LABELS.get(t.type, t.type),
                    "typeShort": vm.TYPE_SHORT.get(t.type, ""),
                    "route": vm.route_text(t),
                    "ssh": ssh,
                    "authMethod": t.auth_method,
                    "authLabel": vm.auth_text(t),
                    "enabled": bool(t.enabled),
                    "state": state,
                    "statusLabel": view["text"],
                    "statusDetail": view["detail"],
                    "statusTooltip": view["tooltip"],
                    "statusTone": _TONES.get(state, "neutral"),
                    "attempts": int((status or {}).get("attempts") or 0),
                    "createdAt": float(t.created_at),
                    "search": search,
                    # Raw fields let tests and future views inspect without another round-trip.
                    "sshHost": t.ssh_host,
                    "sshPort": t.ssh_port,
                    "remoteHost": t.remote_host,
                    "remotePort": t.remote_port,
                    "localHost": t.local_host,
                    "localPort": t.local_port,
                }
            )
        self._tunnels = items

        total = len(tunnels)
        if total == 0:
            engine = {"title": "等待添加隧道", "detail": "隧道引擎已就绪", "tone": "neutral", "total": 0, "enabled": 0, "connected": 0, "reconnecting": 0}
        elif enabled_count == 0:
            engine = {"title": "全部隧道已停用", "detail": f"{total} 条隧道未启用", "tone": "neutral", "total": total, "enabled": 0, "connected": 0, "reconnecting": 0}
        elif connected == enabled_count:
            engine = {"title": "全部隧道在线", "detail": f"{connected} / {enabled_count} 条隧道在线", "tone": "success", "total": total, "enabled": enabled_count, "connected": connected, "reconnecting": 0}
        elif reconnecting:
            engine = {"title": "正在连接隧道", "detail": f"{connected} / {enabled_count} 条隧道在线", "tone": "warning", "total": total, "enabled": enabled_count, "connected": connected, "reconnecting": reconnecting}
        else:
            engine = {"title": "等待隧道重连", "detail": f"{connected} / {enabled_count} 条隧道在线", "tone": "warning", "total": total, "enabled": enabled_count, "connected": connected, "reconnecting": 0}
        self._engine = engine
        self.tunnelsChanged.emit()
        self.engineChanged.emit()

    def _refresh_logs(self) -> None:
        records = list(self.ring.records)
        if records:
            last = records[-1]
            sig: tuple[Any, ...] = (len(records), last.get("ts"), last.get("level"), last.get("message"))
        else:
            sig = (0,)
        if sig == self._log_sig:
            return
        self._log_sig = sig
        items: list[dict[str, Any]] = []
        for rec in reversed(records[-400:]):
            level = str(rec.get("level") or "info").lower()
            if level in ("warn",):
                level = "warning"
            items.append(
                {
                    "time": rec.get("time", ""),
                    "shortTime": str(rec.get("time", ""))[-8:] or time.strftime("%H:%M:%S"),
                    "level": level,
                    "levelLabel": _LEVEL_LABELS.get(level, level),
                    "message": rec.get("message", ""),
                    "logger": rec.get("logger", ""),
                }
            )
        self._logs = items
        self.logsChanged.emit()

    def _refresh_trusted(self, *, force: bool = True) -> None:
        try:
            hosts = self.service.trusted_hosts()
        except Exception:
            LOGGER.exception("读取已信任主机列表失败")
            return
        sig = tuple((h.get("host"), h.get("fingerprint")) for h in hosts)
        if not force and sig == self._trust_sig:
            return
        self._trust_sig = sig
        self._trusted_hosts = hosts
        self.trustedHostsChanged.emit()

    # ------------------------------------------------------------------ tunnel actions

    def _existing_for(self, payload: dict[str, Any]) -> Tunnel | None:
        tid = str(payload.get("id") or "")
        return self.service.get_tunnel(tid) if tid else None

    def _validate(self, payload: dict[str, Any]) -> tuple[dict[str, str], Tunnel | None, str]:
        clean = _clean_payload(payload)
        existing = self._existing_for(clean)
        if payload.get("id") and existing is None:
            return {}, None, "隧道已不存在，可能已被删除。"
        errors, _ = check_tunnel_input(clean)
        if clean.get("auth_method") == "password" and not clean.get("password"):
            has_stored = bool(existing and self.service.has_stored_secret(existing.id, "password"))
            if not has_stored:
                errors["password"] = "请填写 SSH 密码。"
        return errors, existing, ""

    @Slot(dict, result=dict)
    def validateTunnel(self, payload: dict) -> dict[str, Any]:
        errors, _existing, general = self._validate(payload or {})
        return {"ok": not errors and not general, "errors": errors, "error": general}

    @Slot(dict, result=dict)
    def saveTunnel(self, payload: dict) -> dict[str, Any]:
        clean = _clean_payload(payload or {})
        errors, existing, general = self._validate(clean)
        if general:
            return {"ok": False, "error": general, "errors": {}}
        if errors:
            return {"ok": False, "error": "", "errors": errors}
        tid = clean.pop("id", "") or ""
        try:
            tunnel = self.service.save_tunnel(clean, existing)
        except DuplicateNameError as exc:
            return {"ok": False, "error": "", "errors": {"name": str(exc)}}
        except KeyringUnavailableError as exc:
            field = "password" if clean.get("auth_method") == "password" else "passphrase"
            return {"ok": False, "error": "", "errors": {field: str(exc)}}
        except ValueError as exc:
            message = str(exc)
            for needle, key in _ERROR_FIELDS:
                if needle in message:
                    return {"ok": False, "error": "", "errors": {key: message}}
            return {"ok": False, "error": message, "errors": {}}
        except Exception as exc:  # keep the UI alive and show a useful message
            LOGGER.exception("保存隧道失败")
            return {"ok": False, "error": f"保存隧道失败：{exc}", "errors": {}}
        self._refresh_now()
        return {"ok": True, "id": tunnel.id, "name": tunnel.name, "created": existing is None}

    def _form_from_tunnel(self, t: Tunnel) -> dict[str, Any]:
        try:
            has_password = self.service.has_stored_secret(t.id, "password")
            has_passphrase = self.service.has_stored_secret(t.id, "key")
        except Exception:
            has_password = has_passphrase = False
        remote_host = t.remote_host
        if t.type == "remote" and not remote_host:
            remote_host = "*"
        advanced = bool(t.ssh_config_file or t.proxy_jump or t.known_hosts_file or t.host_key_policy != "strict")
        return {
            "id": t.id,
            "name": t.name,
            "type": t.type,
            "ssh_host": t.ssh_host,
            "ssh_port": "" if t.ssh_port is None else str(t.ssh_port),
            "username": t.username or "",
            "remote_host": remote_host or "127.0.0.1",
            "remote_port": str(t.remote_port),
            "local_host": t.local_host or "127.0.0.1",
            "local_port": "" if t.local_port is None else str(t.local_port),
            "auth_method": t.auth_method,
            "key_file": t.key_file or "",
            "password": "",
            "passphrase": "",
            "ssh_config_file": t.ssh_config_file or "",
            "proxy_jump": t.proxy_jump or "",
            "host_key_policy": t.host_key_policy,
            "known_hosts_file": t.known_hosts_file or "",
            "keepalive_interval": f"{t.keepalive_interval:g}",
            "enabled": bool(t.enabled),
            "has_password": has_password,
            "has_passphrase": has_passphrase,
            "advanced_expanded": advanced,
        }

    @Slot(result=dict)
    def newTunnel(self) -> dict[str, Any]:
        return {
            "id": "",
            "name": "",
            "type": "remote",
            "ssh_host": "",
            "ssh_port": "",
            "username": "",
            "remote_host": "127.0.0.1",
            "remote_port": "8080",
            "local_host": "127.0.0.1",
            "local_port": "8000",
            "auth_method": "auto",
            "key_file": "",
            "password": "",
            "passphrase": "",
            "ssh_config_file": "",
            "proxy_jump": "",
            "host_key_policy": "strict",
            "known_hosts_file": "",
            "keepalive_interval": "15",
            "enabled": True,
            "has_password": False,
            "has_passphrase": False,
            "advanced_expanded": False,
        }

    @Slot(str, result=dict)
    def tunnelForEdit(self, tunnel_id: str) -> dict[str, Any]:
        tunnel = self.service.get_tunnel(str(tunnel_id))
        if tunnel is None:
            return {}
        return self._form_from_tunnel(tunnel)

    @Slot(list, bool, result=int)
    def setEnabled(self, tunnel_ids: list, enabled: bool) -> int:
        ids = [str(i) for i in (tunnel_ids or [])]
        count = self.service.set_enabled(ids, bool(enabled))
        self._refresh_now()
        return int(count)

    @Slot(list, result=int)
    def deleteTunnels(self, tunnel_ids: list) -> int:
        ids = [str(i) for i in (tunnel_ids or [])]
        count = self.service.delete_tunnels(ids)
        self._refresh_now()
        return int(count)

    @Slot(list, result=int)
    def reconnect(self, tunnel_ids: list) -> int:
        ids = [str(i) for i in (tunnel_ids or [])]
        targets = [tid for tid in ids if (t := self.service.get_tunnel(tid)) is not None and t.enabled]
        if targets:
            self.service.reconnect(targets)
            self._refresh_now()
        return len(targets)

    @Slot(list, str, result=int)
    def bulkReconnect(self, tunnel_ids: list, _unused: str = "") -> int:
        return self.reconnect(tunnel_ids)

    # Convenience slots used by the tray buttons and by tests.
    @Slot(result=int)
    def reconnectAll(self) -> int:
        tunnels = [t.id for t in self.service.list_tunnels() if t.enabled]
        return self.reconnect(tunnels)

    # ------------------------------------------------------------------ logs, settings, hosts

    @Slot(str)
    def copyText(self, text: str) -> None:
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(str(text or ""))

    @Slot()
    def clearLogs(self) -> None:
        self.ring.records.clear()
        self._refresh_now()

    @Slot(result=dict)
    def defaultSettings(self) -> dict[str, Any]:
        return self._settings_dict(GuiSettings())

    @Slot(str, str, result=bool)
    def previewTheme(self, theme: str, accent: str) -> bool:
        theme = str(theme)
        accent = str(accent)
        if theme not in ("light", "dark"):
            return False
        try:
            GuiSettings(theme=theme, accent=accent).validate()
        except ValueError:
            return False
        self.theme.apply(theme, accent)
        self.themeChanged.emit()
        return True

    @Slot()
    def restoreSavedTheme(self) -> None:
        saved = self.service.settings
        self.theme.apply(saved.theme, saved.accent)
        self.themeChanged.emit()

    @Slot(dict, result=dict)
    def saveSettings(self, payload: dict) -> dict[str, Any]:
        data = payload or {}
        try:
            settings = GuiSettings(
                reconnect_min_delay=float(data.get("reconnect_min_delay", 1.0)),
                reconnect_max_delay=float(data.get("reconnect_max_delay", 30.0)),
                reconnect_factor=float(data.get("reconnect_factor", 2.0)),
                reconnect_jitter=float(data.get("reconnect_jitter", 0.2)),
                stable_after=float(data.get("stable_after", 8.0)),
                theme=str(data.get("theme", "light")),
                accent=str(data.get("accent", "#5E6AD2")),
                close_to_tray=bool(data.get("close_to_tray", False)),
                autostart=bool(data.get("autostart", False)),
            )
            settings.validate()
            self.service.save_settings(settings)
        except (ValueError, TypeError) as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            LOGGER.exception("保存设置失败")
            return {"ok": False, "error": f"无法保存设置：{exc}"}

        self.theme.apply(settings.theme, settings.accent)
        self.themeChanged.emit()
        autostart_error = ""
        try:
            ok, message = autostart.apply_autostart(settings.autostart)
            if not ok:
                autostart_error = message
                LOGGER.warning("开机自启动设置未生效：%s", message)
        except Exception as exc:
            autostart_error = f"无法修改开机自启动设置：{exc}"
            LOGGER.exception("开机自启动设置失败")
        self._settings = self._settings_dict(settings)
        self.settingsChanged.emit()
        self._sync_tray_visibility()
        self._refresh_now()
        return {"ok": True, "settings": self._settings, "autostartError": autostart_error}

    @Slot(str, result=bool)
    def forgetHost(self, host_key: str) -> bool:
        ok = self.service.forget_host(str(host_key))
        self._refresh_trusted(force=True)
        return bool(ok)

    @Slot(str, result=str)
    def localPath(self, url: str) -> str:
        text = str(url or "")
        if text.startswith("file:"):
            path = QUrl(text).toLocalFile()
            if path:
                return path
        return text
