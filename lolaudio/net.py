"""HTTP 访问（每线程独立会话、自动重试、支持代理与取消）。"""
from __future__ import annotations

import threading
from typing import Callable

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from . import APP_NAME, __version__
from .utils import CancelledError, CancelToken


class IncompleteDownload(requests.RequestException):
    """响应数据长度不符。"""


class Http:
    # 读超时指两次收到数据之间的最长等待；连接卡住时尽快放弃并重试
    def __init__(self, proxy: str = "", timeout: tuple[float, float] = (10, 25)) -> None:
        self.proxy = (proxy or "").strip()
        self.timeout = timeout
        self._local = threading.local()

    def session(self) -> requests.Session:
        s = getattr(self._local, "session", None)
        if s is None:
            s = requests.Session()
            s.headers["User-Agent"] = f"{APP_NAME}/{__version__}"
            retry = Retry(total=3, connect=3, read=2, backoff_factor=0.6,
                          status_forcelist=(429, 500, 502, 503, 504),
                          allowed_methods=frozenset(["GET", "HEAD"]))
            adapter = HTTPAdapter(max_retries=retry, pool_connections=16, pool_maxsize=16)
            s.mount("https://", adapter)
            s.mount("http://", adapter)
            if self.proxy:
                # 未设置时 requests 会自动使用系统代理 / 环境变量中的代理
                s.proxies = {"http": self.proxy, "https": self.proxy}
            self._local.session = s
        return s

    def get_json(self, url: str, timeout=None):
        r = self.session().get(url, timeout=timeout or self.timeout)
        r.raise_for_status()
        return r.json()

    def get_text(self, url: str, timeout=None) -> str:
        r = self.session().get(url, timeout=timeout or self.timeout)
        r.raise_for_status()
        return r.text

    def get_bytes(self, url: str, timeout=None, cancel: CancelToken | None = None,
                  on_bytes: Callable[[int], None] | None = None) -> bytes:
        with self.session().get(url, timeout=timeout or self.timeout, stream=True) as r:
            r.raise_for_status()
            expected = r.headers.get("Content-Length")
            buf = bytearray()
            for block in r.iter_content(256 * 1024):
                if cancel is not None and cancel.cancelled:
                    raise CancelledError()
                buf += block
                if on_bytes:
                    on_bytes(len(block))
            if expected and expected.isdigit() and int(expected) != len(buf) \
                    and not r.headers.get("Content-Encoding"):
                raise IncompleteDownload(f"数据不完整（{len(buf)}/{expected}）")
            return bytes(buf)

    def get_range(self, url: str, start: int, end: int, cancel: CancelToken | None = None,
                  on_bytes: Callable[[int], None] | None = None) -> bytes:
        """下载 [start, end]（含两端）字节范围。"""
        want = end - start + 1
        headers = {"Range": f"bytes={start}-{end}"}
        with self.session().get(url, headers=headers, timeout=self.timeout, stream=True) as r:
            if r.status_code not in (200, 206):
                r.raise_for_status()
                raise requests.HTTPError(f"HTTP {r.status_code}", response=r)
            whole = r.status_code == 200   # 服务器忽略了 Range，返回整个文件
            buf = bytearray()
            for block in r.iter_content(128 * 1024):
                if cancel is not None and cancel.cancelled:
                    raise CancelledError()
                buf += block
                if on_bytes:
                    on_bytes(len(block))
            if whole:
                buf = buf[start:end + 1]
            if len(buf) != want:
                raise IncompleteDownload(f"数据不完整（{len(buf)}/{want}）")
            return bytes(buf)
