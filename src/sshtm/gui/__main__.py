"""Desktop entry point: `sshtm gui`, `sshtm-gui` or `python -m sshtm.gui`.

Boots logging (in-memory ring for the activity pages + rotating file), opens the
SQLite store and settings in the per-user data directory, starts the background tunnel
engine and shows the Qt Quick Controls **FluentWinUI3** main window. Closing the window
stops the engine and releases all forwards (unless "close to tray" is enabled).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .. import __version__
from ..app import AppService
from ..engine import Engine
from ..logutil import RingBufferHandler
from ..store import SettingsStore, TunnelStore, default_data_dir


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sshtm-gui", description="sshtm 桌面版：SSH 常驻隧道管理器")
    p.add_argument("--data-dir", default=None, help="数据目录（默认 %%LOCALAPPDATA%%/sshtm 或 ~/.local/share/sshtm）")
    p.add_argument("--db", default=None, help="SQLite 数据库路径（默认 <data-dir>/tunnels.sqlite3）")
    p.add_argument("--log-level", default="info", choices=["debug", "info", "warning", "error"])
    p.add_argument("--version", action="version", version=f"sshtm {__version__}")
    return p


def configure_gui_logging(data_dir: Path, level: str = "info") -> RingBufferHandler:
    logger = logging.getLogger("sshtm")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    ring = RingBufferHandler(500)
    ring.setLevel(logging.INFO)
    logger.addHandler(ring)
    try:
        log_dir = data_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(log_dir / "sshtm-gui.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"))
        logger.addHandler(fh)
    except OSError:
        pass
    for noisy in ("asyncssh",):
        lg = logging.getLogger(noisy)
        lg.setLevel(logging.WARNING)
        lg.propagate = False
    return ring


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    data_dir = Path(args.data_dir).expanduser() if args.data_dir else default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = Path(args.db).expanduser() if args.db else data_dir / "tunnels.sqlite3"
    ring = configure_gui_logging(data_dir, args.log_level)

    # Qt imports happen after argument parsing so --help/--version work without a display.
    # The style is Qt's bundled official WinUI3 implementation (QtQuick.Controls FluentWinUI3).
    os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "FluentWinUI3")
    from PySide6.QtCore import QCoreApplication, QEvent, QUrl, Qt
    from PySide6.QtQml import QQmlApplicationEngine
    from PySide6.QtQuickControls2 import QQuickStyle
    from PySide6.QtWidgets import QApplication

    from .bridge import QmlBridge
    from .icon import app_icon
    from .theme import apply_appearance

    QQuickStyle.setStyle("FluentWinUI3")
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("sshtm")
    app.setApplicationDisplayName("sshtm · SSH 隧道管理")
    app.setOrganizationName("sshtm")
    # Closing to tray hides the only window but keeps the app (and its tunnels) alive;
    # quitting is explicit through bridge.quitApp().
    app.setQuitOnLastWindowClosed(False)

    settings_store = SettingsStore(data_dir / "settings.json")
    settings = settings_store.load()
    apply_appearance(app, settings.theme, settings.accent)

    store = TunnelStore(db_path)
    engine = Engine(store, data_dir, ring, settings=None, log_level=args.log_level)
    service = AppService(store, engine, settings_store)
    engine.start()
    bridge: QmlBridge | None = None
    qml_engine: QQmlApplicationEngine | None = None
    window = None
    roots: list = []
    code = 1
    try:
        bridge = QmlBridge(service, ring)
        qml_engine = QQmlApplicationEngine()
        qml_engine.rootContext().setContextProperty("backend", bridge)
        qml_engine.rootContext().setContextProperty("ui", bridge.theme)
        qml_engine.warnings.connect(lambda warnings: [logging.getLogger("sshtm.gui").warning("QML: %s", w.toString()) for w in warnings])
        qml_engine.load(QUrl.fromLocalFile(str(Path(__file__).with_name("qml") / "Main.qml")))
        roots = qml_engine.rootObjects()
        if not roots:
            logging.getLogger("sshtm.gui").error("无法加载 QML 主窗口（%s）", Path(__file__).with_name("qml") / "Main.qml")
            code = 1
        else:
            window = roots[0]
            window.setIcon(app_icon(service.settings.accent))
            bridge.attachWindow(window)
            code = app.exec()
    finally:
        # Destroy the QML tree while "backend" and "ui" are still alive. Otherwise the
        # context properties can be torn down before the bindings that read them, which
        # produces "Cannot read property ... of null" warnings during interpreter exit.
        window = None
        roots = []
        if bridge is not None:
            bridge.detachWindow()
        if qml_engine is not None:
            qml_engine.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            qml_engine = None
        if bridge is not None:
            bridge.shutdown()
        engine.stop()
    return int(code)


if __name__ == "__main__":
    sys.exit(main())
