"""按清单构建文件：优先复用本地已有的数据块，缺失部分从 Riot CDN 分块下载。"""
from __future__ import annotations

import base64
import bisect
import io
import logging
import os
import struct
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

import requests
import zstandard

from .constants import BUNDLES_URL
from .net import Http
from .rman import ChunkInfo, can_verify, chunk_hash
from .utils import (CancelledError, CancelToken, Reporter, SpeedMeter, Throttle, UserError,
                    fmt_size, norm_key, read_json, write_json_atomic)

log = logging.getLogger(__name__)

MAX_GAP = 64 * 1024            # 同一 bundle 内相距不超过该值的数据块合并为一个请求
MAX_RANGE = 16 * 1024 * 1024   # 单个请求的最大范围
RETRIES = 5

Layout = list[tuple[ChunkInfo, int]]   # [(数据块, 文件内偏移)]


class DownloadError(UserError):
    pass


class _ChunkCorrupt(Exception):
    pass


class ChunkFetcher:
    """从 bundle 中按 HTTP Range 并发下载数据块，自动重试并校验。"""

    def __init__(self, http: Http, bundles_url: str = BUNDLES_URL, workers: int = 8,
                 cancel: CancelToken | None = None) -> None:
        self.http = http
        self.bundles_url = (bundles_url or BUNDLES_URL).rstrip("/")
        self.workers = max(1, int(workers))
        self.cancel = cancel or CancelToken()
        self._tls = threading.local()

    def _dctx(self) -> zstandard.ZstdDecompressor:
        d = getattr(self._tls, "dctx", None)
        if d is None:
            d = self._tls.dctx = zstandard.ZstdDecompressor()
        return d

    @staticmethod
    def plan_ranges(chunks: Iterable[tuple[ChunkInfo, int]]):
        by_bundle: dict[int, dict[int, tuple[ChunkInfo, int]]] = defaultdict(dict)
        for info, ht in chunks:
            by_bundle[info.bundle_id][info.chunk_id] = (info, ht)
        ranges = []
        for bid, items in by_bundle.items():
            cur: list[tuple[ChunkInfo, int]] = []
            start = end = 0
            for info, ht in sorted(items.values(), key=lambda x: x[0].bundle_offset):
                o, e = info.bundle_offset, info.bundle_offset + info.compressed_size
                if cur and o - end <= MAX_GAP and e - start <= MAX_RANGE:
                    cur.append((info, ht))
                    end = max(end, e)
                else:
                    if cur:
                        ranges.append((bid, start, end, cur))
                    cur, start, end = [(info, ht)], o, e
            if cur:
                ranges.append((bid, start, end, cur))
        # 大请求先发，便于并发均衡
        ranges.sort(key=lambda r: r[2] - r[1], reverse=True)
        return ranges

    def fetch(self, chunks: Iterable[tuple[ChunkInfo, int]],
              on_chunk: Callable[[ChunkInfo, bytes], None],
              on_bytes: Callable[[int], None] | None = None) -> None:
        """下载数据块；on_chunk(数据块, 解压后的数据) 会在下载线程中调用。"""
        ranges = self.plan_ranges(chunks)
        if not ranges:
            return
        abort = threading.Event()
        workers = self.workers
        sizes = sorted(r[2] - r[1] for r in ranges)
        if len(ranges) > workers * 4 and sizes[len(sizes) // 2] < 512 * 1024:
            workers = min(workers * 3, 32)   # 大量零散的小请求时耗时主要在网络延迟，提高并发

        def task(rng):
            if abort.is_set():
                return
            self._fetch_range(rng, on_chunk, on_bytes, abort)

        with ThreadPoolExecutor(max_workers=min(workers, len(ranges)),
                                thread_name_prefix="download") as pool:
            futures = [pool.submit(task, r) for r in ranges]
            try:
                for fut in as_completed(futures):
                    fut.result()
            except BaseException:
                abort.set()
                for fut in futures:
                    fut.cancel()
                raise

    def _fetch_range(self, rng, on_chunk, on_bytes, abort: threading.Event) -> None:
        bid, start, end, items = rng
        url = f"{self.bundles_url}/{bid:016X}.bundle"
        last_error: Exception | None = None
        for attempt in range(RETRIES):
            if self.cancel.cancelled:
                raise CancelledError()
            if abort.is_set():
                return
            try:
                data = self.http.get_range(url, start, end - 1, self.cancel, on_bytes)
                decoded = []
                for info, ht in items:
                    rel = info.bundle_offset - start
                    raw = self._decompress(data[rel:rel + info.compressed_size], info.size)
                    h = chunk_hash(raw, ht) if ht else None
                    if h is not None and h != info.chunk_id:
                        raise _ChunkCorrupt(f"数据块 {info.chunk_id:016X} 校验失败")
                    decoded.append((info, raw))
                break
            except CancelledError:
                raise
            except (requests.RequestException, _ChunkCorrupt, zstandard.ZstdError) as e:
                last_error = e
                log.debug("下载 %s 失败（第 %d 次）：%s", url, attempt + 1, e)
                for _ in range(int(min(1.5 * 2 ** attempt, 15) * 10)):
                    if self.cancel.cancelled or abort.is_set():
                        break
                    time.sleep(0.1)
        else:
            raise DownloadError(f"下载失败：{url}\n{last_error}")
        for info, raw in decoded:
            on_chunk(info, raw)

    def _decompress(self, comp: bytes, size: int) -> bytes:
        raw = self._dctx().decompress(comp, max_output_size=max(size, 1))
        if len(raw) != size:
            raise _ChunkCorrupt("数据块大小不符")
        return raw


def _pack_layout(layout: Layout) -> tuple[str, str]:
    ids = [info.chunk_id for info, _ in layout]
    sizes = [info.size for info, _ in layout]
    return (base64.b64encode(struct.pack(f"<{len(ids)}Q", *ids)).decode(),
            base64.b64encode(struct.pack(f"<{len(sizes)}I", *sizes)).decode())


def _unpack_layout(rec: dict) -> list[tuple[int, int, int]]:
    ids_raw = base64.b64decode(rec["ids"])
    sizes_raw = base64.b64decode(rec["sizes"])
    n = len(ids_raw) // 8
    ids = struct.unpack(f"<{n}Q", ids_raw)
    sizes = struct.unpack(f"<{n}I", sizes_raw)
    out, off = [], 0
    for cid, size in zip(ids, sizes):
        out.append((cid, off, size))
        off += size
    return out


def layout_signature(layout: Layout) -> str:
    import hashlib
    h = hashlib.sha1()
    for info, _ in layout:
        h.update(struct.pack("<QI", info.chunk_id, info.size))
    return h.hexdigest()


class LayoutStore:
    """记录由本工具写出的文件的数据块布局，供之后的增量更新复用。

    只有文件大小与修改时间都未变化时，记录才被视为可信。
    """

    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(path)
        self._files: dict[str, dict] = read_json(self.path, {}).get("files", {})
        self._lock = threading.Lock()

    def _valid(self, rec: dict) -> bool:
        try:
            st = os.stat(rec["path"])
        except OSError:
            return False
        return st.st_size == rec["size"] and st.st_mtime_ns == rec["mtime_ns"]

    def put(self, path: str | os.PathLike, layout: Layout) -> None:
        st = os.stat(path)
        ids, sizes = _pack_layout(layout)
        with self._lock:
            self._files[norm_key(path)] = {"path": os.fspath(path), "size": st.st_size,
                                           "mtime_ns": st.st_mtime_ns, "ids": ids, "sizes": sizes}

    def remove(self, path: str | os.PathLike) -> None:
        with self._lock:
            self._files.pop(norm_key(path), None)

    def rename(self, old: str | os.PathLike, new: str | os.PathLike) -> None:
        """文件被移动（保留修改时间）后更新记录。"""
        with self._lock:
            rec = self._files.pop(norm_key(old), None)
            if rec is not None:
                rec["path"] = os.fspath(new)
                self._files[norm_key(new)] = rec

    def matches(self, path: str | os.PathLike, layout: Layout) -> bool:
        rec = self._files.get(norm_key(path))
        if not rec or not self._valid(rec):
            return False
        ids, sizes = _pack_layout(layout)
        return rec["ids"] == ids and rec["sizes"] == sizes

    def chunk_index(self) -> dict[int, tuple[str, int, int]]:
        """所有可信文件中的数据块：{数据块 ID: (文件, 偏移, 大小)}。"""
        index: dict[int, tuple[str, int, int]] = {}
        with self._lock:
            recs = list(self._files.values())
        for rec in recs:
            if not self._valid(rec):
                continue
            for cid, off, size in _unpack_layout(rec):
                index.setdefault(cid, (rec["path"], off, size))
        return index

    def prune(self) -> None:
        with self._lock:
            self._files = {k: v for k, v in self._files.items() if os.path.exists(v["path"])}

    def save(self) -> None:
        with self._lock:
            data = {"files": dict(self._files)}
        write_json_atomic(self.path, data, indent=None)


@dataclass
class BuildJob:
    dest: Path
    layout: Layout
    size: int
    hash_type: int
    candidates: list[Path] = field(default_factory=list)  # 可能含有相同数据的本地文件（按偏移校验后复用）
    label: str = ""


@dataclass
class BuildStats:
    files: int = 0       # 实际写出的文件数
    skipped: int = 0     # 已是最新而跳过的文件数
    total: int = 0       # 需要写出的总字节数
    reused: int = 0      # 复用本地数据的字节数
    downloaded: int = 0  # 实际下载的（压缩后）字节数


class _Readers:
    def __init__(self) -> None:
        self._files: dict[str, io.BufferedReader] = {}
        self._sizes: dict[str, int] = {}

    def size(self, path: str) -> int:
        if path not in self._sizes:
            try:
                self._sizes[path] = os.path.getsize(path)
            except OSError:
                self._sizes[path] = -1
        return self._sizes[path]

    def read(self, path: str, offset: int, length: int) -> bytes | None:
        f = self._files.get(path)
        if f is None:
            try:
                f = self._files[path] = open(path, "rb")
            except OSError:
                return None
        f.seek(offset)
        data = f.read(length)
        return data if len(data) == length else None

    def close(self) -> None:
        for f in self._files.values():
            f.close()
        self._files.clear()


class FileBuilder:
    def __init__(self, fetcher: ChunkFetcher, layouts: LayoutStore, reporter: Reporter) -> None:
        self.fetcher = fetcher
        self.layouts = layouts
        self.rep = reporter

    def build(self, jobs: list[BuildJob]) -> BuildStats:
        stats = BuildStats()
        pending = []
        for job in jobs:
            if self.layouts.matches(job.dest, job.layout):
                stats.skipped += 1
            else:
                pending.append(job)
        if not pending:
            return stats
        stats.total = sum(j.size for j in pending)
        rep = self.rep
        trusted = self.layouts.chunk_index()
        readers = _Readers()
        handles: dict[int, io.BufferedRandom] = {}
        locks: dict[int, threading.Lock] = {}
        missing: dict[int, list[tuple[int, int]]] = defaultdict(list)
        infos: dict[int, tuple[ChunkInfo, int]] = {}
        throttle = Throttle(0.15)
        done = 0
        try:
            rep.stage("检查本地可复用的数据")
            for idx, job in enumerate(pending):
                job.dest.parent.mkdir(parents=True, exist_ok=True)
                part = job.dest.with_name(job.dest.name + ".part")
                f = open(part, "w+b")
                f.truncate(job.size)
                handles[idx], locks[idx] = f, threading.Lock()
                verify = can_verify(job.hash_type)
                cands = [os.fspath(c) for c in job.candidates if verify and c.is_file()]
                for info, off in job.layout:
                    rep.check()
                    data = None
                    src = trusted.get(info.chunk_id)
                    if src is not None and src[2] == info.size:
                        data = readers.read(src[0], src[1], src[2])
                    if data is None:
                        for c in cands:
                            if readers.size(c) >= off + info.size:
                                d = readers.read(c, off, info.size)
                                if d is not None and chunk_hash(d, job.hash_type) == info.chunk_id:
                                    data = d
                                    break
                    if data is not None:
                        f.seek(off)
                        f.write(data)
                        done += info.size
                        stats.reused += info.size
                        if throttle.ready():
                            rep.progress(done, stats.total, job.label)
                    else:
                        missing[info.chunk_id].append((idx, off))
                        infos[info.chunk_id] = (info, job.hash_type)
            readers.close()

            if missing:
                need = sum(infos[c][0].compressed_size for c in missing)
                log.info("需要下载 %s（%d 个数据块），复用本地数据 %s",
                         fmt_size(need), len(missing), fmt_size(stats.reused))
                rep.stage(f"下载语音文件（{fmt_size(need)}）")
                meter = SpeedMeter()
                lock = threading.Lock()
                counter = {"done": done, "dl": 0}

                def on_bytes(n: int) -> None:
                    meter.add(n)
                    with lock:
                        counter["dl"] += n

                def on_chunk(info: ChunkInfo, data: bytes) -> None:
                    targets = missing[info.chunk_id]
                    for i, off in targets:
                        with locks[i]:
                            h = handles[i]
                            h.seek(off)
                            h.write(data)
                    with lock:
                        counter["done"] += info.size * len(targets)
                        cur, dl = counter["done"], counter["dl"]
                    if throttle.ready():
                        rep.progress(cur, stats.total,
                                     f"已下载 {fmt_size(dl)} / {fmt_size(need)} · {fmt_size(meter.rate())}/s")

                self.fetcher.fetch(list(infos.values()), on_chunk, on_bytes)
                stats.downloaded = counter["dl"]
                rep.progress(stats.total, stats.total, f"已下载 {fmt_size(counter['dl'])}")

            for idx, job in enumerate(pending):
                handles.pop(idx).close()
                os.replace(job.dest.with_name(job.dest.name + ".part"), job.dest)
                self.layouts.put(job.dest, job.layout)
            stats.files = len(pending)
            return stats
        except BaseException:
            for f in handles.values():
                try:
                    f.close()
                except OSError:
                    pass
            for job in pending:
                try:
                    job.dest.with_name(job.dest.name + ".part").unlink()
                except OSError:
                    pass
            raise
        finally:
            readers.close()
            self.layouts.save()


class RemoteFile(io.RawIOBase):
    """把 CDN 上的清单文件包装成只读、可随机访问的文件对象，按需下载涉及的数据块。"""

    def __init__(self, fetcher: ChunkFetcher, layout: Layout, hash_type: int, name: str = "") -> None:
        super().__init__()
        self._fetcher = fetcher
        self._layout = layout
        self._hash_type = hash_type
        self._starts = [off for _, off in layout]
        self.size = layout[-1][1] + layout[-1][0].size if layout else 0
        self._cache: dict[int, bytes] = {}
        self._lock = threading.Lock()
        self._pos = 0
        self.name = name
        self.downloaded = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, pos: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            self._pos = pos
        elif whence == io.SEEK_CUR:
            self._pos += pos
        else:
            self._pos = self.size + pos
        return self._pos

    def _indices(self, offset: int, length: int) -> range:
        end = min(offset + length, self.size)
        if length <= 0 or offset >= end:
            return range(0)
        first = bisect.bisect_right(self._starts, offset) - 1
        last = bisect.bisect_right(self._starts, end - 1) - 1
        return range(max(first, 0), last + 1)

    def prefetch(self, ranges: Iterable[tuple[int, int]]) -> None:
        need: dict[int, tuple[ChunkInfo, int]] = {}
        for off, length in ranges:
            for i in self._indices(off, length):
                info = self._layout[i][0]
                if info.chunk_id not in self._cache:
                    need[info.chunk_id] = (info, self._hash_type)
        if not need:
            return

        def on_chunk(info: ChunkInfo, data: bytes) -> None:
            with self._lock:
                self._cache[info.chunk_id] = data
                self.downloaded += info.compressed_size

        self._fetcher.fetch(list(need.values()), on_chunk)

    def read_at(self, offset: int, length: int) -> bytes:
        self.prefetch([(offset, length)])
        end = min(offset + length, self.size)
        out = bytearray()
        for i in self._indices(offset, length):
            info, start = self._layout[i]
            data = self._cache[info.chunk_id]
            out += data[max(offset, start) - start:min(end, start + info.size) - start]
        return bytes(out)

    def readinto(self, b) -> int:
        data = self.read_at(self._pos, len(b))
        n = len(data)
        b[:n] = data
        self._pos += n
        return n
