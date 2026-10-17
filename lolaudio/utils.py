"""通用工具：错误类型、取消令牌、进度回调、文件操作与格式化。"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


class UserError(Exception):
    """可以直接展示给用户的错误。"""


class CancelledError(Exception):
    """任务被用户取消。"""


class CancelToken:
    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set():
            raise CancelledError()


class Reporter:
    """任务进度回调接口，GUI 与命令行各自实现。

    progress() 可能在下载线程中被调用，实现必须线程安全。
    """

    def __init__(self, cancel: CancelToken | None = None) -> None:
        self.cancel = cancel or CancelToken()

    def stage(self, title: str) -> None:
        """进入新的阶段。"""

    def progress(self, done: float, total: float, detail: str = "") -> None:
        """当前阶段的进度。"""

    def check(self) -> None:
        self.cancel.check()


class Throttle:
    """限制回调频率。"""

    def __init__(self, interval: float = 0.1) -> None:
        self.interval = interval
        self._last = 0.0
        self._lock = threading.Lock()

    def ready(self, force: bool = False) -> bool:
        now = time.monotonic()
        with self._lock:
            if force or now - self._last >= self.interval:
                self._last = now
                return True
        return False


class SpeedMeter:
    """最近若干秒的平均速度。"""

    def __init__(self, window: float = 4.0) -> None:
        self.window = window
        self._samples: deque[tuple[float, int]] = deque()
        self._total = 0
        self._lock = threading.Lock()

    def add(self, n: int) -> None:
        now = time.monotonic()
        with self._lock:
            self._samples.append((now, n))
            self._total += n
            while self._samples and now - self._samples[0][0] > self.window:
                self._total -= self._samples.popleft()[1]

    def rate(self) -> float:
        now = time.monotonic()
        with self._lock:
            while self._samples and now - self._samples[0][0] > self.window:
                self._total -= self._samples.popleft()[1]
            if not self._samples:
                return 0.0
            span = max(now - self._samples[0][0], 0.5)
            return self._total / span


def fmt_size(n: float) -> str:
    n = float(n)
    if n < 1024:
        return f"{n:.0f} B"
    for unit in ("KB", "MB", "GB", "TB"):
        n /= 1024
        if n < 1024 or unit == "TB":
            return f"{n:.2f} {unit}" if unit in ("GB", "TB") else f"{n:.1f} {unit}"
    return f"{n:.2f} TB"


def fmt_duration(seconds: float) -> str:
    seconds = int(max(seconds, 0))
    if seconds < 60:
        return f"{seconds} 秒"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"{m} 分 {s} 秒"
    h, m = divmod(m, 60)
    return f"{h} 小时 {m} 分"


def norm_key(path: str | os.PathLike) -> str:
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def same_volume(a: str | os.PathLike, b: str | os.PathLike) -> bool:
    da = os.path.splitdrive(os.path.abspath(os.fspath(a)))[0]
    db = os.path.splitdrive(os.path.abspath(os.fspath(b)))[0]
    return da.lower() == db.lower()


def read_json(path: str | os.PathLike, default: Any) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        log.warning("读取 %s 失败（%s），将使用默认值", path, e)
        try:
            shutil.copyfile(path, os.fspath(path) + ".broken")
        except OSError:
            pass
        return default


def write_json_atomic(path: str | os.PathLike, data: Any, indent: int | None = 1) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent)
    os.replace(tmp, path)


def move_file(src: str | os.PathLike, dst: str | os.PathLike) -> None:
    """移动文件（同一磁盘为瞬时重命名，跨盘则复制后删除），目标存在时覆盖。"""
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if same_volume(src, dst):
        os.replace(src, dst)
        return
    tmp = dst.with_name(dst.name + ".copying")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)
    src.unlink()


def dir_size(path: str | os.PathLike) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def remove_empty_dirs(path: str | os.PathLike) -> None:
    """自底向上删除空目录（含 path 本身）。"""
    path = Path(path)
    if not path.is_dir():
        return
    for root, dirs, files in os.walk(path, topdown=False):
        if not dirs and not files:
            try:
                os.rmdir(root)
            except OSError:
                pass
        else:
            try:
                if not os.listdir(root):
                    os.rmdir(root)
            except OSError:
                pass


def free_space(path: str | os.PathLike) -> int:
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    try:
        return shutil.disk_usage(p).free
    except OSError:
        return 1 << 62
