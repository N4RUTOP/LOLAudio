"""Riot 官方版本信息与清单获取。"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import requests

from .constants import (BUNDLES_URL, CONTENT_ARTIFACT, HISTORY_REGIONS, HISTORY_URLS,
                        PATCHLINE_LIVE, PATCHLINES_URL, SIEVE_REGIONS, SIEVE_URL)
from .net import Http
from .rman import Manifest, ManifestError
from .utils import CancelToken, UserError

log = logging.getLogger(__name__)

_CACHE_SECONDS = 600
_KEEP_MANIFESTS = 8


@dataclass
class Release:
    version: str          # 完整版本号
    short: str            # 如 16.20.8248524
    manifest_url: str
    source: str           # live / history / custom
    region: str = ""
    bundles_url: str = BUNDLES_URL


def short_version(version: str) -> str:
    """16.20.8248524+branch.releases-16-20.content.release -> 16.20.8248524"""
    m = re.match(r"\s*(\d+(?:\.\d+)+)", version or "")
    return m.group(1) if m else (version or "").strip()


def patch_of(version: str) -> str:
    """16.20.8248524 -> 16.20"""
    return ".".join(short_version(version).split(".")[:2])


class RiotCDN:
    def __init__(self, http: Http, manifest_dir: str | os.PathLike) -> None:
        self.http = http
        self.manifest_dir = Path(manifest_dir)
        self._lock = threading.Lock()
        self._live: tuple[float, Release] | None = None
        self._patchlines: tuple[float, dict] | None = None
        self._manifests: dict[str, Manifest] = {}

    # ---- 游戏资源版本 ----
    def live_content_release(self) -> Release:
        with self._lock:
            if self._live and time.monotonic() - self._live[0] < _CACHE_SECONDS:
                return self._live[1]
        last_error: Exception | None = None
        for region in SIEVE_REGIONS:
            try:
                data = self.http.get_json(SIEVE_URL.format(region=region), timeout=(8, 20))
            except (requests.RequestException, ValueError) as e:
                last_error = e
                continue
            for item in data.get("releases", []):
                labels = item.get("release", {}).get("labels", {})
                artifact = (labels.get("riot:artifact_type_id", {}).get("values") or [""])[0]
                if artifact != CONTENT_ARTIFACT:
                    continue
                version = (labels.get("riot:artifact_version_id", {}).get("values") or [""])[0]
                url = item.get("download", {}).get("url")
                if url:
                    rel = Release(version, short_version(version), url, "live", region)
                    with self._lock:
                        self._live = (time.monotonic(), rel)
                    return rel
        raise UserError(f"无法获取 Riot 官方版本信息，请检查网络或代理设置。\n{last_error or '没有找到游戏资源版本'}")

    def history_content_release(self, short: str) -> Release | None:
        """在社区维护的历史清单索引中查找指定版本。"""
        for region in HISTORY_REGIONS:
            for template in HISTORY_URLS:
                url = template.format(region=region, version=short)
                try:
                    text = self.http.get_text(url, timeout=(6, 15))
                except requests.RequestException:
                    continue
                m = re.search(r"https?://\S+?\.manifest", text)
                if m:
                    return Release(short, short, m.group(0), "history", region)
        return None

    def resolve_content_release(self, game_version: str, custom_url: str = "") -> tuple[Release, bool]:
        """找到与国服客户端版本一致的官方清单。返回 (版本, 是否完全一致)。"""
        if custom_url:
            # 是否与客户端一致由调用方读取清单中的版本号后判断
            return Release("自定义", "", custom_url.strip(), "custom"), False
        live = self.live_content_release()
        if not game_version or live.short == game_version:
            return live, bool(game_version)
        log.info("Riot 当前版本 %s 与客户端 %s 不同，正在查找历史版本……", live.short, game_version)
        hist = self.history_content_release(game_version)
        if hist:
            return hist, True
        return live, False

    # ---- 客户端（LCU）版本 ----
    def lcu_release(self, region: str) -> Release:
        with self._lock:
            cached = self._patchlines
        if cached and time.monotonic() - cached[0] < _CACHE_SECONDS:
            data = cached[1]
        else:
            try:
                data = self.http.get_json(PATCHLINES_URL, timeout=(8, 20))
            except (requests.RequestException, ValueError) as e:
                raise UserError(f"无法获取 Riot 客户端版本信息：{e}") from e
            with self._lock:
                self._patchlines = (time.monotonic(), data)
        configs = data.get(PATCHLINE_LIVE, {}).get("platforms", {}).get("win", {}).get("configurations", [])
        if not configs:
            raise UserError("Riot 客户端版本信息格式异常")
        by_id = {c.get("id"): c for c in configs}
        cfg = by_id.get(region) or by_id.get("NA") or configs[0]
        url = cfg.get("patch_url")
        if not url:
            raise UserError("Riot 客户端版本信息中没有清单地址")
        return Release(url.rsplit("/", 1)[-1], "", url, "live", cfg.get("id", ""),
                       cfg.get("bundles_url") or BUNDLES_URL)

    # ---- 清单 ----
    def load_manifest(self, url: str, cancel: CancelToken | None = None) -> Manifest:
        name = re.sub(r"[^0-9A-Za-z._-]", "_", url.rsplit("/", 1)[-1]) or "manifest"
        with self._lock:
            if name in self._manifests:
                return self._manifests[name]
        path = self.manifest_dir / name
        data = None
        if path.is_file():
            try:
                data = path.read_bytes()
                manifest = Manifest(data)
            except (OSError, ManifestError):
                data = None
        if data is None:
            log.info("下载清单 %s", url)
            try:
                data = self.http.get_bytes(url, timeout=(10, 120), cancel=cancel)
            except requests.RequestException as e:
                raise UserError(f"下载官方清单失败：{e}") from e
            try:
                manifest = Manifest(data)
            except ManifestError as e:
                raise UserError(f"官方清单无法解析：{e}") from e
            self.manifest_dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)
            self._prune_manifests()
        with self._lock:
            # 内存中只保留最近两个（游戏资源清单 + 客户端清单）
            self._manifests.pop(name, None)
            self._manifests[name] = manifest
            while len(self._manifests) > 2:
                self._manifests.pop(next(iter(self._manifests)))
        return manifest

    def _prune_manifests(self) -> None:
        try:
            files = sorted(self.manifest_dir.glob("*.manifest"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            return
        for old in files[_KEEP_MANIFESTS:]:
            try:
                old.unlink()
            except OSError:
                pass
