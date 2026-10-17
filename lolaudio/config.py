"""程序目录与用户配置。"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path

from .constants import LANGUAGES
from .utils import read_json, write_json_atomic


def app_dir() -> Path:
    """程序所在目录（打包后为 exe 所在目录）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _writable(d: Path) -> bool:
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write_test"
        probe.write_bytes(b"")
        probe.unlink()
        return True
    except OSError:
        return False


def app_home() -> Path:
    """配置、状态与日志的保存位置：优先使用程序目录下的 data（绿色版），否则使用 %LOCALAPPDATA%。"""
    env = os.environ.get("LOLAUDIO_HOME")
    if env:
        p = Path(env)
        p.mkdir(parents=True, exist_ok=True)
        return p
    portable = app_dir() / "data"
    if _writable(portable):
        return portable
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    p = Path(base) / "LOLAudio"
    p.mkdir(parents=True, exist_ok=True)
    return p


@dataclass
class Config:
    game_root: str = ""               # 留空则自动检测
    language: str = "ko_KR"
    replace_champions: bool = True    # 英雄语音
    replace_maps: bool = True         # 播报员 / 地图 / 云顶之弈语音
    replace_lcu: bool = True          # 客户端选人、禁用英雄语音
    keep_cache: bool = True           # 保留下载缓存，更新时只下载变化部分
    keep_backup: bool = True          # 替换前备份原始中文语音
    auto_update: bool = True          # 客户端更新后自动重新替换
    check_interval: int = 60          # 后台检测间隔（秒）
    minimize_to_tray: bool = True
    storage_dir: str = ""             # 缓存与备份目录，留空则使用程序数据目录
    proxy: str = ""                   # 代理，如 http://127.0.0.1:7890；留空使用系统代理
    download_workers: int = 8
    custom_manifest_url: str = ""     # 高级：指定游戏资源清单
    accepted_disclaimer: bool = False
    _path: Path | None = field(default=None, repr=False, compare=False)

    @classmethod
    def load(cls, path: str | os.PathLike) -> "Config":
        data = read_json(path, {})
        cfg = cls()
        for f in fields(cls):
            if f.name.startswith("_") or f.name not in data:
                continue
            value, default = data[f.name], getattr(cfg, f.name)
            if isinstance(default, bool):
                value = bool(value)
            elif isinstance(default, int):
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    continue
            elif not isinstance(value, str):
                continue
            setattr(cfg, f.name, value)
        cfg._path = Path(path)
        cfg.normalize()
        return cfg

    def normalize(self) -> None:
        if self.language not in LANGUAGES:
            self.language = "ko_KR"
        self.check_interval = min(max(self.check_interval, 15), 3600)
        self.download_workers = min(max(self.download_workers, 1), 32)

    def save(self) -> None:
        if self._path is None:
            return
        self.normalize()
        write_json_atomic(self._path, {f.name: getattr(self, f.name) for f in fields(self)
                                       if not f.name.startswith("_")})
