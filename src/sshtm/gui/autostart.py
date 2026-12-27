"""Optional Windows autostart via the per-user registry Run key (HKCU\\...\\Run\\sshtm).

No admin rights are required; the entry is removed when the user turns the option off.
On non-Windows platforms this is a no-op reporting unsupported.
"""

from __future__ import annotations

import os
import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "sshtm"


def _command() -> str:
    """Command line that starts the desktop GUI without a console window when possible."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    exe = sys.executable
    pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.exists(pythonw):
        exe = pythonw
    return f'"{exe}" -m sshtm.gui'


def apply_autostart(enabled: bool) -> tuple[bool, str]:
    if os.name != "nt":
        return False, "开机自启动目前仅支持 Windows。"
    try:
        import winreg
    except ImportError:  # pragma: no cover
        return False, "当前环境缺少 winreg 模块。"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, _command())
                return True, "已设置为登录后自动启动。"
            try:
                winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
            return True, "已取消开机自动启动。"
    except OSError as exc:
        return False, f"无法修改当前用户的启动项（{type(exc).__name__}）。"


def is_autostart_enabled() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
            value, _ = winreg.QueryValueEx(key, VALUE_NAME)
            return bool(value)
    except OSError:
        return False
