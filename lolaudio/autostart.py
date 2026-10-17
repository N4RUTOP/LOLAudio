"""开机自启（当前用户注册表 Run 项）与管理员权限相关工具。"""
from __future__ import annotations

import ctypes
import subprocess
import sys
from pathlib import Path

from . import APP_NAME

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _launch_parts(extra: list[str]) -> tuple[str, list[str]]:
    """返回 (可执行文件, 参数列表)。源码运行时使用 pythonw 启动 main.py。"""
    if getattr(sys, "frozen", False):
        return sys.executable, extra
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    main = Path(__file__).resolve().parent.parent / "main.py"
    return str(pyw if pyw.exists() else exe), [str(main), *extra]


def launch_command(extra: list[str]) -> str:
    exe, args = _launch_parts(extra)
    return subprocess.list2cmdline([exe, *args])


def is_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_enabled(enabled: bool) -> None:
    if sys.platform != "win32":
        return
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, launch_command(["--minimized"]))
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except FileNotFoundError:
                pass


def refresh_command() -> None:
    """程序位置变化后更新自启命令。"""
    if is_enabled():
        set_enabled(True)


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def relaunch_as_admin(extra: list[str] | None = None) -> bool:
    exe, args = _launch_parts(extra or [])
    try:
        rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, subprocess.list2cmdline(args), None, 1)
    except (AttributeError, OSError):
        return False
    return rc > 32
