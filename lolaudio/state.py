"""替换状态记录：哪些文件被替换过、替换前后的文件指纹、备份情况。"""
from __future__ import annotations

import os
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

from .utils import norm_key, read_json, write_json_atomic
from .wad import toc_digest


@dataclass
class Fingerprint:
    size: int
    mtime_ns: int
    toc: str

    @classmethod
    def of(cls, path: str | os.PathLike) -> "Fingerprint | None":
        try:
            st = os.stat(path)
        except OSError:
            return None
        return cls(st.st_size, st.st_mtime_ns, toc_digest(path))

    @classmethod
    def from_dict(cls, d: dict | None) -> "Fingerprint | None":
        if not d:
            return None
        try:
            return cls(int(d["size"]), int(d["mtime_ns"]), str(d.get("toc", "")))
        except (KeyError, TypeError, ValueError):
            return None

    def to_dict(self) -> dict:
        return asdict(self)

    def matches(self, path: str | os.PathLike) -> bool:
        """文件是否仍是记录时的那一个（大小相同，且修改时间或内容指纹相同）。"""
        try:
            st = os.stat(path)
        except OSError:
            return False
        if st.st_size != self.size:
            return False
        if st.st_mtime_ns == self.mtime_ns:
            return True
        return bool(self.toc) and toc_digest(path) == self.toc


def fp_matches(d: dict | None, path: str | os.PathLike) -> bool:
    fp = Fingerprint.from_dict(d)
    return fp is not None and fp.matches(path)


class StateStore:
    """state.json：按安装目录分别记录。"""

    VERSION = 1

    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(path)
        data = read_json(self.path, {})
        self._installs: dict[str, dict] = data.get("installs", {}) if isinstance(data, dict) else {}
        self._lock = threading.RLock()

    @staticmethod
    def _key(root: str | os.PathLike) -> str:
        return norm_key(root)

    def peek(self, root: str | os.PathLike) -> dict | None:
        return self._installs.get(self._key(root))

    def install(self, root: str | os.PathLike) -> dict:
        with self._lock:
            rec = self._installs.setdefault(self._key(root), {})
            rec.setdefault("root", os.fspath(root))
            rec.setdefault("language", None)
            rec.setdefault("files", {})
            rec.setdefault("skipped", [])
            rec.setdefault("options", {})
            rec.setdefault("lcu_pending", False)
            return rec

    def save(self) -> None:
        with self._lock:
            write_json_atomic(self.path, {"version": self.VERSION, "installs": self._installs})
