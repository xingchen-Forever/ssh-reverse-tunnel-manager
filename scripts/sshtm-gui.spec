# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the sshtm desktop app (windowed, one-folder build).

Build (from the repository root, inside the project virtualenv):

    .\.venv\Scripts\python.exe -m pip install "pyinstaller>=6.13,<7"
    .\.venv\Scripts\python.exe -m PyInstaller scripts\sshtm-gui.spec --noconfirm

Output: dist\sshtm\sshtm.exe (no console window). The GUI stores its data in
%LOCALAPPDATA%\sshtm and needs no files next to the executable.

The UI is QML on Qt Quick Controls' built-in FluentWinUI3 style. PyInstaller must bundle
our QML pages (as data next to the sshtm.gui package) plus Qt's QML runtime modules
(QtQuick + QtQml) and the standard PySide6 Qt plugins that the PySide6 hooks collect.
This spec has not been build-verified on the development machine.
"""

from pathlib import Path

import PySide6
from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - SPECPATH is provided by PyInstaller
SRC = ROOT / "src"

datas = []
binaries = []
hiddenimports = []

# Our QML pages/components. Main.__main__ loads Path(__file__).with_name("qml") / "Main.qml",
# so the destination mirrors the Python package path.
datas.append((str(SRC / "sshtm" / "gui" / "qml"), "sshtm/gui/qml"))

# Qt Quick / QML modules: the FluentWinUI3 style plugin and its QML files, Controls,
# Layouts, Dialogs, Templates, Effects and the QtQml modules all live under these trees.
QT_QML = Path(PySide6.__file__).resolve().parent / "qml"
if QT_QML.exists():
    for module in ("QtQuick", "QtQml"):
        module_dir = QT_QML / module
        if not module_dir.exists():
            continue
        for file in module_dir.rglob("*"):
            if file.is_file():
                destination = Path("PySide6") / "qml" / file.relative_to(QT_QML).parent
                datas.append((str(file), str(destination)))

hiddenimports += [
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickControls2",
]

# keyring picks its backend dynamically; make sure the Windows backend is bundled.
for package in ("keyring", "jaraco.classes", "jaraco.context", "jaraco.functools", "win32ctypes"):
    try:
        hiddenimports += collect_submodules(package)
    except Exception:
        pass
hiddenimports += ["keyring.backends.Windows", "win32ctypes.pywin32.win32cred", "win32ctypes.pywin32.win32api", "win32ctypes.pywin32.win32crypt"]
hiddenimports += [
    "sshtm.gui",
    "sshtm.gui.__main__",
    "sshtm.gui.bridge",
    "sshtm.gui.theme",
    "sshtm.gui.icon",
    "sshtm.gui.autostart",
]

a = Analysis(
    [str(SRC / "sshtm" / "gui" / "__main__.py")],
    pathex=[str(SRC)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "_pytest", "unittest", "pydoc", "doctest"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="sshtm",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="sshtm",
)
