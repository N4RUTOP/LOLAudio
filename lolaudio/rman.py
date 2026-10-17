"""Riot RMAN 清单（.manifest）解析。

文件结构：28 字节文件头 + zstd 压缩的 FlatBuffers 数据（可能由多个帧组成）。
根表字段：0=数据包(bundles) 1=语言 2=文件 3=目录 4=密钥 5=分块参数。
每个文件由若干数据块（chunk）顺序拼接而成，数据块以 zstd 压缩后存放在 bundle 中，
可通过 HTTP Range 请求单独下载。
"""
from __future__ import annotations

import io
import struct
from dataclasses import dataclass

import zstandard

try:
    import blake3 as _blake3
except ImportError:  # pragma: no cover - 缺少时跳过数据块校验
    _blake3 = None

_U16 = struct.Struct("<H").unpack_from
_U32 = struct.Struct("<I").unpack_from
_I32 = struct.Struct("<i").unpack_from
_U64 = struct.Struct("<Q").unpack_from
_QII = struct.Struct("<QII").unpack_from

HASH_BLAKE3 = 4  # 当前清单使用的数据块哈希：BLAKE3 前 8 字节（小端）


class ManifestError(Exception):
    """清单数据无效。"""


@dataclass(slots=True, frozen=True)
class ChunkInfo:
    chunk_id: int
    bundle_id: int
    bundle_offset: int
    compressed_size: int
    size: int


@dataclass(slots=True)
class RFile:
    path: str                     # 相对路径，使用 /
    size: int
    chunk_ids: tuple[int, ...]
    locales: frozenset[str]
    param_index: int
    link: str


def chunk_hash(data: bytes, hash_type: int) -> int | None:
    """计算数据块 ID；不支持的哈希类型返回 None（跳过校验）。"""
    if hash_type == HASH_BLAKE3 and _blake3 is not None:
        return int.from_bytes(_blake3.blake3(data).digest()[:8], "little")
    return None


def can_verify(hash_type: int) -> bool:
    return hash_type == HASH_BLAKE3 and _blake3 is not None


class _Table:
    """FlatBuffers 表的最小读取器。"""
    __slots__ = ("buf", "pos", "vt", "vtsize")

    def __init__(self, buf: bytes, pos: int):
        self.buf = buf
        self.pos = pos
        self.vt = pos - _I32(buf, pos)[0]
        self.vtsize = _U16(buf, self.vt)[0]

    def _field(self, idx: int) -> int:
        o = 4 + 2 * idx
        if o + 2 > self.vtsize:
            return 0
        return _U16(self.buf, self.vt + o)[0]

    def u8(self, idx: int, default: int = 0) -> int:
        o = self._field(idx)
        return self.buf[self.pos + o] if o else default

    def u16(self, idx: int, default: int = 0) -> int:
        o = self._field(idx)
        return _U16(self.buf, self.pos + o)[0] if o else default

    def u32(self, idx: int, default: int = 0) -> int:
        o = self._field(idx)
        return _U32(self.buf, self.pos + o)[0] if o else default

    def u64(self, idx: int, default: int = 0) -> int:
        o = self._field(idx)
        return _U64(self.buf, self.pos + o)[0] if o else default

    def ref(self, idx: int) -> int | None:
        o = self._field(idx)
        if not o:
            return None
        p = self.pos + o
        return p + _U32(self.buf, p)[0]

    def string(self, idx: int) -> str:
        p = self.ref(idx)
        if p is None:
            return ""
        n = _U32(self.buf, p)[0]
        return bytes(self.buf[p + 4:p + 4 + n]).decode("utf-8", "replace")

    def tables(self, idx: int) -> list["_Table"]:
        p = self.ref(idx)
        if p is None:
            return []
        n = _U32(self.buf, p)[0]
        offs = struct.unpack_from(f"<{n}I", self.buf, p + 4)
        return [_Table(self.buf, p + 4 + 4 * i + o) for i, o in enumerate(offs)]

    def u64_vector(self, idx: int) -> tuple[int, ...]:
        p = self.ref(idx)
        if p is None:
            return ()
        n = _U32(self.buf, p)[0]
        return struct.unpack_from(f"<{n}Q", self.buf, p + 4)


def _vtable_fields(buf: bytes, vt: int, count: int) -> tuple[int, ...]:
    size = _U16(buf, vt)[0]
    out = []
    for i in range(count):
        o = 4 + 2 * i
        out.append(_U16(buf, vt + o)[0] if o + 2 <= size else 0)
    return tuple(out)


class Manifest:
    def __init__(self, data: bytes):
        if len(data) < 28 or data[:4] != b"RMAN":
            raise ManifestError("不是有效的 RMAN 清单")
        major, minor, _flags, offset, csize, manifest_id, usize = struct.unpack_from("<BBHIIQI", data, 4)
        if major != 2:
            raise ManifestError(f"不支持的清单版本 {major}.{minor}")
        if offset + csize > len(data):
            raise ManifestError("清单数据不完整")
        try:
            reader = zstandard.ZstdDecompressor().stream_reader(
                io.BytesIO(data[offset:offset + csize]), read_across_frames=True)
            body = reader.read()
        except zstandard.ZstdError as e:
            raise ManifestError(f"清单解压失败：{e}") from e
        if usize and len(body) != usize:
            raise ManifestError("清单数据长度不符")

        self.manifest_id = manifest_id
        self._buf = body
        try:
            self._root = root = _Table(body, _U32(body, 0)[0])
            self.languages = {t.u8(0): t.string(1) for t in root.tables(1)}
            self.hash_types = [t.u8(1) for t in root.tables(5)]
            dirs = {t.u64(0): (t.u64(1), t.string(2)) for t in root.tables(3)}
            self.files = self._parse_files(root, dirs)
        except (struct.error, IndexError) as e:
            raise ManifestError(f"清单结构损坏：{e}") from e
        self._by_path = {f.path.lower(): f for f in self.files}

    def _parse_files(self, root: _Table, dirs: dict[int, tuple[int, str]]) -> list[RFile]:
        dir_cache: dict[int, str] = {}

        def dir_path(did: int) -> str:
            if did in dir_cache:
                return dir_cache[did]
            parts, cur, guard = [], did, 0
            while cur and cur in dirs and guard < 256:
                parent, name = dirs[cur]
                if name:
                    parts.append(name)
                cur, guard = parent, guard + 1
            dir_cache[did] = p = "/".join(reversed(parts))
            return p

        files = []
        for t in root.tables(2):
            name = t.string(3)
            d = dir_path(t.u64(1))
            flags = t.u64(4)
            locales = frozenset(self.languages[i + 1] for i in range(64)
                                if flags >> i & 1 and (i + 1) in self.languages)
            files.append(RFile(f"{d}/{name}" if d else name, t.u32(2), t.u64_vector(7),
                               locales, t.u8(11), t.string(9)))
        return files

    @property
    def id_hex(self) -> str:
        return f"{self.manifest_id:016X}"

    def find(self, path: str) -> RFile | None:
        return self._by_path.get(path.replace("\\", "/").lower())

    def hash_type(self, rfile: RFile) -> int:
        if 0 <= rfile.param_index < len(self.hash_types):
            return self.hash_types[rfile.param_index]
        return 0

    def resolve_chunks(self, chunk_ids) -> dict[int, ChunkInfo]:
        """查找给定数据块所在的 bundle 及偏移。"""
        want = set(chunk_ids)
        out: dict[int, ChunkInfo] = {}
        if not want:
            return out
        buf = self._buf
        vec = self._root.ref(0)
        if vec is None:
            raise ManifestError("清单中没有数据包信息")
        n = _U32(buf, vec)[0]
        bundle_offs = struct.unpack_from(f"<{n}I", buf, vec + 4)
        vtc: dict[int, tuple] = {}
        for i, rel in enumerate(bundle_offs):
            bp = vec + 4 + 4 * i + rel
            bvt = bp - _I32(buf, bp)[0]
            bf = vtc.get(bvt)
            if bf is None:
                bf = vtc[bvt] = _vtable_fields(buf, bvt, 2)
            if not bf[1]:
                continue
            bundle_id = _U64(buf, bp + bf[0])[0] if bf[0] else 0
            cvp = bp + bf[1]
            cvec = cvp + _U32(buf, cvp)[0]
            cn = _U32(buf, cvec)[0]
            base = cvec + 4
            coffs = struct.unpack_from(f"<{cn}I", buf, base)
            boff = 0
            for j, crel in enumerate(coffs):
                cp = base + 4 * j + crel
                cvt = cp - _I32(buf, cp)[0]
                cf = vtc.get(cvt)
                if cf is None:
                    f = _vtable_fields(buf, cvt, 3)
                    fast = bool(f[0]) and f[1] == f[0] + 8 and f[2] == f[0] + 12
                    cf = vtc[cvt] = f + (fast,)
                if cf[3]:
                    cid, cs, us = _QII(buf, cp + cf[0])
                else:
                    cid = _U64(buf, cp + cf[0])[0] if cf[0] else 0
                    cs = _U32(buf, cp + cf[1])[0] if cf[1] else 0
                    us = _U32(buf, cp + cf[2])[0] if cf[2] else 0
                if cid in want and cid not in out:
                    out[cid] = ChunkInfo(cid, bundle_id, boff, cs, us)
                boff += cs
            if len(out) == len(want):
                break
        return out

    def layout(self, rfile: RFile, chunks: dict[int, ChunkInfo]) -> list[tuple[ChunkInfo, int]]:
        """文件的数据块布局：[(数据块, 文件内偏移)]。"""
        out, off = [], 0
        for cid in rfile.chunk_ids:
            info = chunks.get(cid)
            if info is None:
                raise ManifestError(f"清单中缺少数据块 {cid:016X}")
            out.append((info, off))
            off += info.size
        if off != rfile.size:
            raise ManifestError(f"文件大小与数据块不一致：{rfile.path}")
        return out
