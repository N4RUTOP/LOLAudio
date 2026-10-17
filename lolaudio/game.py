"""国服客户端检测：安装目录、版本号、语音文件列表与进程状态。"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import string
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import psutil

from .cdn import short_version
from .constants import (BASE_LOCALE, CHAMPIONS_DIR, CLIENT_PROCESSES, GAME_PROCESS, LCU_PLUGIN_REL,
                        MAPS_DIR)

log = logging.getLogger(__name__)

_VOICE_RE = re.compile(rf"\.{BASE_LOCALE}\.wad\.client$", re.IGNORECASE)


@dataclass
class GameInstall:
    root: Path
    content_version_full: str
    content_version: str      # 如 16.20.8248524，用于与 Riot 官方版本比对
    exe_version: str

    @property
    def game_dir(self) -> Path:
        return self.root / "Game"

    @property
    def data_dir(self) -> Path:
        return self.game_dir / "DATA" / "FINAL"

    @property
    def lcu_plugin_dir(self) -> Path:
        return self.root / LCU_PLUGIN_REL

    @property
    def lcu_wad_rel(self) -> str | None:
        rel = f"{LCU_PLUGIN_REL}/{BASE_LOCALE}-assets.wad"
        return rel if (self.root / rel).is_file() else None

    @property
    def display_version(self) -> str:
        return self.content_version or self.exe_version or "未知"

    def voice_files(self, champions: bool = True, maps: bool = True) -> list[str]:
        """国服中文语音 WAD，返回相对安装目录的路径（如 Game/DATA/FINAL/Champions/Ahri.zh_CN.wad.client）。"""
        out: list[str] = []
        dirs = ([CHAMPIONS_DIR] if champions else []) + ([MAPS_DIR] if maps else [])
        for d in dirs:
            full = self.game_dir / d
            try:
                names = sorted(os.listdir(full), key=str.lower)
            except OSError:
                continue
            for name in names:
                if _VOICE_RE.search(name) and (full / name).is_file():
                    out.append(f"Game/{d}/{name}")
        return out


def swap_locale(path: str, src: str, dst: str) -> str:
    """把文件名中的语言代码替换掉：Ahri.zh_CN.wad.client -> Ahri.ko_KR.wad.client。"""
    return re.sub(rf"\.{re.escape(src)}\.wad\.client$", f".{dst}.wad.client", path, flags=re.IGNORECASE)


# ---------------------------------------------------------------- 版本
def file_version(path: str | os.PathLike) -> str:
    """读取 Windows 可执行文件的版本号。"""
    if sys.platform != "win32":
        return ""
    try:
        ver = ctypes.windll.version
        p = os.fspath(path)
        size = ver.GetFileVersionInfoSizeW(p, None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(p, 0, size, buf):
            return ""
        ptr = ctypes.c_void_p()
        length = ctypes.c_uint()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return ""
        info = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint32 * 13)).contents
        ms, ls = info[2], info[3]
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except (OSError, AttributeError, ValueError):
        return ""


def load_install(root: str | os.PathLike) -> GameInstall:
    root = Path(root)
    full = ""
    try:
        with open(root / "Game" / "content-metadata.json", encoding="utf-8") as f:
            full = str(json.load(f).get("version", ""))
    except (OSError, ValueError):
        pass
    exe = file_version(root / "Game" / "League of Legends.exe")
    content = short_version(full) if full else ""
    return GameInstall(root, full, content, exe)


# ---------------------------------------------------------------- 安装目录
def normalize_root(path: str | os.PathLike | None) -> Path | None:
    """接受安装目录、Game 目录或其下任意子目录，返回安装根目录。"""
    if not path:
        return None
    try:
        p = Path(path).resolve()
    except OSError:
        return None
    for cand in [p, *list(p.parents)[:5]]:
        if (cand / "Game" / "DATA" / "FINAL" / "Champions").is_dir():
            return cand
    return None


def _registry_values() -> Iterator[str]:
    if sys.platform != "win32":
        return
    import winreg
    keys = [
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\LOL", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Tencent\LOL", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Tencent\LOL", "InstallPath"),
    ]
    for hive, sub, name in keys:
        try:
            with winreg.OpenKey(hive, sub) as k:
                value, _ = winreg.QueryValueEx(k, name)
                if value:
                    yield str(value)
        except OSError:
            pass
    uninstall = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, sub in uninstall:
        try:
            with winreg.OpenKey(hive, sub) as k:
                i = 0
                while True:
                    try:
                        child = winreg.EnumKey(k, i)
                    except OSError:
                        break
                    i += 1
                    try:
                        with winreg.OpenKey(k, child) as ck:
                            try:
                                display = str(winreg.QueryValueEx(ck, "DisplayName")[0])
                            except OSError:
                                continue
                            if "英雄联盟" not in display and "League of Legends" not in display:
                                continue
                            for name in ("InstallLocation", "InstallSource", "UninstallString", "DisplayIcon"):
                                try:
                                    v = str(winreg.QueryValueEx(ck, name)[0]).strip().strip('"')
                                except OSError:
                                    continue
                                if v:
                                    yield v if name in ("InstallLocation", "InstallSource") else os.path.dirname(v)
                    except OSError:
                        continue
        except OSError:
            pass


def _process_paths() -> Iterator[str]:
    names = {GAME_PROCESS, *CLIENT_PROCESSES}
    for proc in psutil.process_iter(["name"]):
        try:
            if (proc.info["name"] or "").lower() in names:
                exe = proc.exe()
                if exe:
                    yield os.path.dirname(exe)
        except (psutil.Error, OSError):
            continue


def _common_paths() -> Iterator[str]:
    suffixes = [r"英雄联盟", r"WeGameApps\英雄联盟", r"Game\WeGameApps\英雄联盟", r"Games\WeGameApps\英雄联盟",
                r"Program Files (x86)\英雄联盟", r"Program Files\英雄联盟", r"腾讯游戏\英雄联盟",
                r"Games\英雄联盟", r"Game\英雄联盟", r"Tencent\英雄联盟"]
    for letter in string.ascii_uppercase[2:]:
        drive = f"{letter}:\\"
        if not os.path.exists(drive):
            continue
        for s in suffixes:
            yield drive + s


def find_game_root(hint: str = "") -> Path | None:
    seen: set[str] = set()
    sources = [[hint] if hint else [], _registry_values(), _process_paths(), _common_paths()]
    for source in sources:
        for cand in source:
            key = os.path.normcase(cand)
            if key in seen:
                continue
            seen.add(key)
            root = normalize_root(cand)
            if root:
                return root
    return None


# ---------------------------------------------------------------- 进程
def _process_names() -> set[str]:
    names = set()
    for proc in psutil.process_iter(["name"]):
        try:
            n = proc.info["name"]
            if n:
                names.add(n.lower())
        except psutil.Error:
            continue
    return names


def is_game_running() -> bool:
    return GAME_PROCESS in _process_names()


def is_client_running() -> bool:
    return bool(_process_names() & set(CLIENT_PROCESSES))


def is_launcher_busy(root: Path) -> bool:
    """客户端启动器（可能正在更新）在运行，而游戏客户端尚未启动。"""
    names = _process_names()
    if names & set(CLIENT_PROCESSES):
        return False
    launcher_dirs = [os.path.normcase(str(root / d)) for d in ("TCLS", "Launcher", "WeGameLauncher")]
    for proc in psutil.process_iter(["name"]):
        try:
            exe = proc.exe()
        except (psutil.Error, OSError):
            continue
        if exe and any(os.path.normcase(exe).startswith(d + os.sep) for d in launcher_dirs):
            return True
    return False
