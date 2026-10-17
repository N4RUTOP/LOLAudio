import os

import pytest
import xxhash

from lolaudio.wad import RAW, ZSTD, WadError, WadFile, WadWriter, path_hash, subchunk_toc_path


def test_path_hash_is_case_insensitive():
    assert path_hash("ASSETS/Sounds/A.wpk") == path_hash("assets/sounds/a.wpk")
    assert path_hash("a") == xxhash.xxh64_intdigest(b"a")


def test_subchunk_toc_path():
    assert subchunk_toc_path("DATA/FINAL/Champions/Ahri.wad.client") == "data/final/champions/ahri.wad.subchunktoc"


def test_roundtrip(tmp_path):
    w = WadWriter((3, 4))
    data = {
        "a/raw.bin": b"x" * 10,                       # 太小，不压缩
        "a/text.txt": b"hello world " * 200,          # 可压缩
        "a/dup1.bin": b"same-content" * 50,
        "a/dup2.bin": b"same-content" * 50,           # 与 dup1 相同，应共享数据
    }
    for p, d in data.items():
        w.add_bytes(path_hash(p), d)
    out = tmp_path / "t.wad.client"
    w.write(out)
    with WadFile(out) as wad:
        assert wad.version == (3, 4)
        assert len(wad) == 4
        hashes = [e.path_hash for e in wad.entries]
        assert hashes == sorted(hashes)
        for p, d in data.items():
            e = wad.find(p)
            assert wad.read(e) == d
            assert wad.verify(e)
        assert wad.find("a/raw.bin").type == RAW
        assert wad.find("a/text.txt").type == ZSTD
        d1, d2 = wad.find("a/dup1.bin"), wad.find("a/dup2.bin")
        assert d1.offset == d2.offset and (d1.duplicate or d2.duplicate)


def test_copy_entries_between_wads(tmp_path):
    src = WadWriter()
    src.add_bytes(path_hash("x"), b"payload" * 100)
    src.write(tmp_path / "src.wad")
    with WadFile(tmp_path / "src.wad") as s:
        w = WadWriter(s.version)
        w.add_entry(s, s.entries[0], path_hash=path_hash("renamed"))
        w.write(tmp_path / "dst.wad")
    with WadFile(tmp_path / "dst.wad") as d:
        assert d.find("x") is None
        assert d.read(d.find("renamed")) == b"payload" * 100


def test_invalid_file(tmp_path):
    p = tmp_path / "bad.wad"
    p.write_bytes(b"not a wad")
    with pytest.raises(WadError):
        WadFile(p)


def test_toc_digest_changes_with_content(tmp_path):
    for name, payload in (("a", b"1" * 100), ("b", b"2" * 100)):
        w = WadWriter()
        w.add_bytes(path_hash("f"), payload)
        w.write(tmp_path / name)
    with WadFile(tmp_path / "a") as a, WadFile(tmp_path / "b") as b:
        assert a.toc_digest() != b.toc_digest()
    assert os.path.getsize(tmp_path / "a") == os.path.getsize(tmp_path / "b")
