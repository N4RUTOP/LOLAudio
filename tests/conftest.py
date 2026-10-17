"""测试夹具：伪造的国服安装目录、伪造的 Riot 清单与下载器。"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest
import zstandard

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lolaudio import game as gamemod  # noqa: E402
from lolaudio import engine as enginemod  # noqa: E402
from lolaudio.cdn import Release  # noqa: E402
from lolaudio.config import Config  # noqa: E402
from lolaudio.engine import VoiceEngine  # noqa: E402
from lolaudio.rman import ChunkInfo, Manifest, RFile, chunk_hash  # noqa: E402
from lolaudio.wad import WadWriter, path_hash  # noqa: E402

VERSION = "16.20.1234567"
VO = "assets/sounds/wwise2016/vo/en_us/characters/{c}/skins/{s}/{c}_{s}_vo_{k}"
LCU_VO = "plugins/rcp-be-lol-game-data/global/{d}/v1/{kind}/{id}.ogg"


def wad_bytes(tmp: Path, entries: dict[str, bytes]) -> bytes:
    w = WadWriter((3, 4))
    for p, d in entries.items():
        w.add_bytes(path_hash(p), d, compress=not p.endswith(".wpk"))
    out = tmp / f"_w{time.perf_counter_ns()}.wad"
    w.write(out)
    data = out.read_bytes()
    out.unlink()
    return data


def vo_entries(champ: str, lang_tag: str, skins=("base", "skin01"), drop: tuple = ()) -> dict[str, bytes]:
    out = {}
    for s in skins:
        for k in ("audio.wpk", "events.bnk", "audio.bnk"):
            p = VO.format(c=champ, s=s, k=k)
            if p in drop:
                continue
            out[p] = f"{lang_tag}:{champ}:{s}:{k}:".encode() * 40
    return out


class FakeManifest:
    def __init__(self, files: dict[str, bytes], chunk_size: int = 700, mid: int = 0xC0FFEE):
        self.manifest_id = mid
        self.files: list[RFile] = []
        self._by: dict[str, RFile] = {}
        self.chunks: dict[int, ChunkInfo] = {}
        self.data: dict[int, bytes] = {}
        cctx = zstandard.ZstdCompressor()
        boff = 0
        for path, content in files.items():
            ids = []
            for i in range(0, len(content), chunk_size):
                piece = content[i:i + chunk_size]
                cid = chunk_hash(piece, 4)
                if cid not in self.chunks:
                    comp = cctx.compress(piece)
                    self.chunks[cid] = ChunkInfo(cid, 0xB0, boff, len(comp), len(piece))
                    self.data[cid] = piece
                    boff += len(comp)
                ids.append(cid)
            rf = RFile(path, len(content), tuple(ids), frozenset(), 0, "")
            self.files.append(rf)
            self._by[path.lower()] = rf

    @property
    def id_hex(self) -> str:
        return f"{self.manifest_id:016X}"

    def find(self, path):
        return self._by.get(path.replace("\\", "/").lower())

    def hash_type(self, rfile):
        return 4

    def resolve_chunks(self, ids):
        return {c: self.chunks[c] for c in ids}

    def layout(self, rfile, chunks):
        return Manifest.layout(self, rfile, chunks)


class FakeFetcher:
    def __init__(self, data: dict[int, bytes], log: list):
        self.data = data
        self.log = log

    def fetch(self, chunks, on_chunk, on_bytes=None):
        for info, _ht in chunks:
            self.log.append(info.chunk_id)
            if on_bytes:
                on_bytes(info.compressed_size)
            on_chunk(info, self.data[info.chunk_id])


class FakeCDN:
    http = None

    def __init__(self, content: FakeManifest, lcu: FakeManifest, version: str = VERSION):
        self.content, self.lcu, self.version = content, lcu, version

    def resolve_content_release(self, game_version, custom_url=""):
        return Release(self.version, self.version, "fake://content.manifest", "live"), game_version == self.version

    def load_manifest(self, url, cancel=None):
        return self.content if "content" in url else self.lcu

    def lcu_release(self, region):
        return Release("lcu", "", "fake://lcu.manifest", "live")


class Env:
    """一套伪造的国服客户端 + 官方数据。"""

    def __init__(self, tmp: Path, monkeypatch):
        self.tmp = tmp
        self.root = tmp / "英雄联盟"
        self.game = self.root / "Game"
        champs = self.game / "DATA/FINAL/Champions"
        maps = self.game / "DATA/FINAL/Maps/Shipping"
        plugin = self.root / "LeagueClient/Plugins/rcp-be-lol-game-data"
        for d in (champs, maps, plugin):
            d.mkdir(parents=True)
        (self.game / "content-metadata.json").write_text(json.dumps({"version": VERSION + "+branch.test"}))
        (self.game / "League of Legends.exe").write_bytes(b"")

        b = lambda e: wad_bytes(tmp, e)  # noqa: E731
        annie_drop = (VO.format(c="annie", s="skin01", k="audio.wpk"),)
        self.official = {
            "DATA/FINAL/Champions/Ahri.zh_CN.wad.client": b(vo_entries("ahri", "zh")),
            "DATA/FINAL/Champions/Ahri.ko_KR.wad.client": b(vo_entries("ahri", "ko")),
            "DATA/FINAL/Champions/Ahri.ja_JP.wad.client": b(vo_entries("ahri", "ja")),
            "DATA/FINAL/Champions/Annie.zh_CN.wad.client": b(vo_entries("annie", "zh")),
            "DATA/FINAL/Champions/Annie.ko_KR.wad.client": b(vo_entries("annie", "ko", drop=annie_drop)),
            "DATA/FINAL/Champions/Annie.ja_JP.wad.client": b(vo_entries("annie", "ja")),
            "DATA/FINAL/Maps/Shipping/Map11.zh_CN.wad.client": b(vo_entries("announcer", "zh", ("base",))),
            "DATA/FINAL/Maps/Shipping/Map11.ko_KR.wad.client": b(vo_entries("announcer", "ko", ("base",))),
            "DATA/FINAL/Maps/Shipping/Map11.ja_JP.wad.client": b(vo_entries("announcer", "ja", ("base",))),
        }
        for rel in ("Champions/Ahri", "Champions/Annie", "Maps/Shipping/Map11"):
            key = f"DATA/FINAL/{rel}.zh_CN.wad.client"
            (self.game / key).write_bytes(self.official[key])
        # 只有中文、官方没有其他语言的文件
        self.zed = b(vo_entries("zed", "zh"))
        (champs / "Zed.zh_CN.wad.client").write_bytes(self.zed)
        (champs / "Ahri.wad.client").write_bytes(b(vo_entries("ahri", "neutral")))

        lcu_entries = lambda d, tag: {  # noqa: E731
            **{LCU_VO.format(d=d, kind=k, id=i): f"{tag}-{k}-{i}".encode() * 30
               for i in (1, 103) for k in ("champion-choose-vo", "champion-ban-vo")},
            f"plugins/rcp-be-lol-game-data/global/{d}/v1/champion-summary.json":
                json.dumps([{"id": -1}, {"id": 1}, {"id": 103}]).encode(),
            f"plugins/rcp-be-lol-game-data/global/{d}/v1/other.png": f"{tag}-image".encode() * 10,
        }
        self.lcu_zh = b(lcu_entries("zh_cn", "zh"))
        (plugin / "zh_CN-assets.wad").write_bytes(self.lcu_zh)
        self.lcu_official = {
            "Plugins/rcp-be-lol-game-data/zh_CN-assets.wad": self.lcu_zh,
            "Plugins/rcp-be-lol-game-data/ko_KR-assets.wad": b(lcu_entries("ko_kr", "ko")),
            "Plugins/rcp-be-lol-game-data/ja_JP-assets.wad": b(lcu_entries("ja_jp", "ja")),
        }
        self.content = FakeManifest(self.official)
        self.lcu = FakeManifest(self.lcu_official, mid=0xBEEF)
        self.fetched: list[int] = []
        data = {**self.content.data, **self.lcu.data}

        self.client_running = False
        monkeypatch.setattr(gamemod, "is_game_running", lambda: False)
        monkeypatch.setattr(gamemod, "is_client_running", lambda: self.client_running)
        monkeypatch.setattr(gamemod, "is_launcher_busy", lambda root: False)
        monkeypatch.setattr(enginemod, "STABLE_SECONDS", 0)

        self.home = tmp / "home"
        self.home.mkdir()
        self.config = Config.load(self.home / "config.json")
        self.config.game_root = str(self.root)
        self.engine = VoiceEngine(self.config, self.home)
        self.engine._cdn = FakeCDN(self.content, self.lcu)
        self.engine._fetcher = lambda rep, url: FakeFetcher(data, self.fetched)

    def path(self, rel: str) -> Path:
        return self.game / rel

    def read(self, rel: str) -> bytes:
        return self.path(rel).read_bytes()

    def age(self, path: Path, seconds: int = 3600) -> None:
        t = time.time() - seconds
        os.utime(path, (t, t))


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)
