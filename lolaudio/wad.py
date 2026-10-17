"""WAD v3 资源包读写（英雄联盟的 .wad / .wad.client 文件）。

文件结构：272 字节文件头 + N 个 32 字节目录项 + 数据区。
目录项按路径哈希（小写路径的 XXH64）升序排列，游戏通过二分查找定位资源。
"""
from __future__ import annotations

import gzip
import hashlib
import io
import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import xxhash
import zstandard

from .utils import CancelToken

HEADER = struct.Struct("<2sBB256sQI")   # magic, major, minor, 签名, 校验和, 条目数
ENTRY = struct.Struct("<QIIIBBHQ")      # 哈希, 偏移, 压缩大小, 原始大小, 类型, 重复标记, 子块索引, 校验和
SUBCHUNK = struct.Struct("<IIQ")        # 压缩大小, 原始大小, 校验和

RAW, GZIP, LINK, ZSTD, ZSTD_MULTI = 0, 1, 2, 3, 4


class WadError(Exception):
    """WAD 文件损坏或格式不受支持。"""


def path_hash(path: str) -> int:
    """WAD 内部路径哈希：小写路径的 XXH64。"""
    return xxhash.xxh64_intdigest(path.lower().encode("utf-8"))


def subchunk_toc_path(wad_rel_path: str) -> str:
    """WAD 子块目录的内部路径，如 DATA/FINAL/Champions/Ahri.wad.client -> data/final/champions/ahri.wad.subchunktoc。"""
    p = wad_rel_path.replace("\\", "/").lower()
    if p.endswith(".client"):
        p = p[: -len(".client")]
    return p + ".subchunktoc"


def data_checksum(raw: bytes, version: tuple[int, int]) -> int:
    """目录项中记录的数据校验和：v3.1 起为 XXH3-64，v3.0 为 SHA-256 前 8 字节。"""
    if version >= (3, 1):
        return xxhash.xxh3_64_intdigest(raw)
    return int.from_bytes(hashlib.sha256(raw).digest()[:8], "little")


def _zstd_decompress(raw: bytes, size: int) -> bytes:
    dctx = zstandard.ZstdDecompressor()
    try:
        out = dctx.decompress(raw, max_output_size=max(size, 1))
    except zstandard.ZstdError as e:
        raise WadError(f"zstd 解压失败：{e}") from e
    if len(out) != size:
        # 少数条目由多个 zstd 帧组成
        out = dctx.stream_reader(io.BytesIO(raw), read_across_frames=True).read()
        if len(out) != size:
            raise WadError("解压后大小不符")
    return out


@dataclass(slots=True)
class WadEntry:
    path_hash: int
    offset: int
    compressed_size: int
    size: int
    type: int
    subchunk_count: int
    duplicate: int
    subchunk_index: int
    checksum: int


class WadFile:
    """只读打开 WAD。source 可以是路径，也可以是可随机读取的文件对象。"""

    def __init__(self, source: str | os.PathLike | BinaryIO):
        if isinstance(source, (str, os.PathLike)):
            self.path: Path | None = Path(source)
            self._f: BinaryIO | None = open(self.path, "rb")
            self._owns = True
        else:
            self.path = None
            self._f = source
            self._owns = False
        self._subchunks: list[tuple[int, int, int]] | None = None
        try:
            self._read_toc()
        except Exception:
            self.close()
            raise

    def _read_toc(self) -> None:
        f = self._f
        f.seek(0)
        head = f.read(HEADER.size)
        if len(head) < 4 or head[:2] != b"RW":
            raise WadError("不是有效的 WAD 文件")
        major, minor = head[2], head[3]
        if major != 3:
            raise WadError(f"不支持的 WAD 版本 {major}.{minor}")
        if len(head) < HEADER.size:
            raise WadError("WAD 文件头不完整")
        _, _, _, self.signature, self.header_checksum, count = HEADER.unpack(head)
        toc = f.read(ENTRY.size * count)
        if len(toc) != ENTRY.size * count:
            raise WadError("WAD 目录不完整")
        self.version = (major, minor)
        self._toc_bytes = head + toc
        self.entries: list[WadEntry] = [
            WadEntry(h, off, cs, us, t & 0x0F, t >> 4, dup, sub, ck)
            for h, off, cs, us, t, dup, sub, ck in ENTRY.iter_unpack(toc)
        ]
        self.by_hash: dict[int, WadEntry] = {e.path_hash: e for e in self.entries}

    # ---- 基本操作 ----
    def close(self) -> None:
        if self._owns and self._f is not None:
            self._f.close()
        self._f = None

    def __enter__(self) -> "WadFile":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __len__(self) -> int:
        return len(self.entries)

    def toc_digest(self) -> str:
        """文件头 + 目录的指纹。目录中含每个条目的数据校验和，可作为整个文件的内容指纹。"""
        return xxhash.xxh64_hexdigest(self._toc_bytes)

    def find(self, path: str) -> WadEntry | None:
        return self.by_hash.get(path_hash(path))

    def read_raw(self, entry: WadEntry) -> bytes:
        """读取条目在文件中存储的原始（可能已压缩）数据。"""
        self._f.seek(entry.offset)
        data = self._f.read(entry.compressed_size)
        if len(data) != entry.compressed_size:
            raise WadError("WAD 数据不完整")
        return data

    def read(self, entry: WadEntry) -> bytes:
        """读取并解压条目数据。"""
        raw = self.read_raw(entry)
        t = entry.type
        if t == RAW:
            return raw
        if t == ZSTD:
            return _zstd_decompress(raw, entry.size)
        if t == GZIP:
            return gzip.decompress(raw)
        if t == ZSTD_MULTI:
            return self._read_multi(entry, raw)
        if t == LINK:
            raise WadError("链接类型的条目没有数据")
        raise WadError(f"未知的数据类型 {t}")

    def verify(self, entry: WadEntry, raw: bytes | None = None) -> bool:
        if raw is None:
            raw = self.read_raw(entry)
        return data_checksum(raw, self.version) == entry.checksum

    # ---- 子块（类型 4） ----
    def load_subchunk_toc(self, toc_path: str) -> bool:
        e = self.find(toc_path)
        if e is None:
            return False
        data = self.read(e)
        self._subchunks = list(SUBCHUNK.iter_unpack(data[: len(data) - len(data) % SUBCHUNK.size]))
        return True

    def _read_multi(self, entry: WadEntry, raw: bytes) -> bytes:
        if self._subchunks is None:
            raise WadError("缺少子块目录，无法读取该条目")
        out = bytearray()
        pos = 0
        end = entry.subchunk_index + entry.subchunk_count
        if entry.subchunk_count == 0 or end > len(self._subchunks):
            raise WadError("子块索引无效")
        for cs, us, _ck in self._subchunks[entry.subchunk_index:end]:
            piece = raw[pos:pos + cs]
            pos += cs
            out += piece if cs == us else _zstd_decompress(piece, us)
        if len(out) != entry.size:
            raise WadError("子块数据大小不符")
        return bytes(out)


@dataclass(slots=True)
class _Item:
    source: tuple[WadFile, WadEntry] | None
    data: bytes | None
    type: int
    subchunk_count: int
    subchunk_index: int
    size: int


class WadWriter:
    """写出新的 WAD。条目数据按原样复制或由调用方提供。"""

    def __init__(self, version: tuple[int, int] = (3, 4)) -> None:
        if version[0] != 3:
            raise WadError(f"不支持写出 WAD 版本 {version}")
        self.version = version
        self._items: dict[int, _Item] = {}

    def __len__(self) -> int:
        return len(self._items)

    def add_entry(self, wad: WadFile, entry: WadEntry, path_hash: int | None = None,
                  keep_subchunks: bool = False) -> None:
        """复制另一个 WAD 中的条目（不重新压缩）。

        子块类型的条目引用的是源 WAD 的子块目录；除非新文件会保留同一份子块目录
        （keep_subchunks=True），否则先解压后再写入。
        """
        h = entry.path_hash if path_hash is None else path_hash
        if entry.type == ZSTD_MULTI and not keep_subchunks:
            self.add_bytes(h, wad.read(entry))
            return
        self._items[h] = _Item((wad, entry), None, entry.type, entry.subchunk_count,
                               entry.subchunk_index, entry.size)

    def add_bytes(self, path_hash: int, data: bytes, compress: bool = True) -> None:
        """添加新数据，可压缩时使用 zstd。"""
        if compress and len(data) > 64:
            packed = zstandard.ZstdCompressor(level=3).compress(data)
            if len(packed) < len(data) * 0.95:
                self._items[path_hash] = _Item(None, packed, ZSTD, 0, 0, len(data))
                return
        self._items[path_hash] = _Item(None, bytes(data), RAW, 0, 0, len(data))

    def write(self, path: str | os.PathLike, cancel: CancelToken | None = None) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".writing")
        items = sorted(self._items.items())
        data_start = HEADER.size + ENTRY.size * len(items)
        toc: list[bytes] = []
        seen: dict[tuple[int, int, int, int], int] = {}
        try:
            with open(tmp, "wb") as out:
                out.write(b"\0" * data_start)
                pos = data_start
                for h, it in items:
                    if cancel is not None:
                        cancel.check()
                    raw = it.data if it.data is not None else it.source[0].read_raw(it.source[1])
                    ck = data_checksum(raw, self.version)
                    key = (ck, len(raw), it.size, it.type)
                    offset = seen.get(key)
                    dup = 1 if offset is not None else 0
                    if offset is None:
                        offset = pos
                        out.write(raw)
                        pos += len(raw)
                        seen[key] = offset
                    if pos > 0xFFFFFFFF:
                        raise WadError("WAD 文件超过 4 GB")
                    toc.append(ENTRY.pack(h, offset, len(raw), it.size,
                                          (it.subchunk_count << 4) | (it.type & 0x0F),
                                          dup, it.subchunk_index, ck))
                out.seek(0)
                out.write(HEADER.pack(b"RW", self.version[0], self.version[1], b"\0" * 256, 0, len(items)))
                out.write(b"".join(toc))
            os.replace(tmp, path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise


def toc_digest(path: str | os.PathLike) -> str:
    """WAD 文件指纹；文件不存在或不是 WAD 时返回空串。"""
    try:
        with WadFile(path) as w:
            return w.toc_digest()
    except (OSError, WadError):
        return ""
