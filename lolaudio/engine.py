"""核心流程：应用 / 更新 / 还原语音，以及状态检查。

原理：国服与 Riot 各服的游戏资源完全相同，各语言的语音包（*.<语言>.wad.client）
内部路径也一致，游戏只按文件名中的语言代码加载。因此把 Riot 官方 CDN 上的
韩语 / 日语 / 英语语音包放到 *.zh_CN.wad.client 的位置，即可替换语音而保留中文文字。
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import logging
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import game as gamemod
from . import lcu
from .cdn import Release, RiotCDN, short_version
from .config import Config
from .constants import BASE_LOCALE, LANGUAGES, LCU_MANIFEST_DIR, LCU_PLUGIN_REL
from .game import GameInstall, swap_locale
from .net import Http
from .patcher import BuildJob, ChunkFetcher, FileBuilder, LayoutStore, RemoteFile, layout_signature
from .rman import Manifest, RFile, can_verify, chunk_hash
from .state import Fingerprint, StateStore, fp_matches
from .utils import (Reporter, Throttle, UserError, dir_size, fmt_duration, fmt_size, free_space, move_file,
                    norm_key, remove_empty_dirs, same_volume)
from .wad import ZSTD_MULTI, WadError, WadFile, WadWriter, path_hash, subchunk_toc_path

log = logging.getLogger(__name__)

TMP_SUFFIX = ".lolaudio-new"
STABLE_SECONDS = 90           # 文件刚被修改过，说明客户端可能仍在更新
LCU_REL = f"{LCU_PLUGIN_REL}/{BASE_LOCALE}-assets.wad"


@dataclass
class ApplyOptions:
    champions: bool = True
    maps: bool = True
    lcu: bool = True

    @classmethod
    def from_config(cls, cfg: Config) -> "ApplyOptions":
        return cls(cfg.replace_champions, cfg.replace_maps, cfg.replace_lcu)

    @classmethod
    def from_dict(cls, d: dict | None) -> "ApplyOptions":
        d = d or {}
        return cls(bool(d.get("champions", True)), bool(d.get("maps", True)), bool(d.get("lcu", True)))

    def to_dict(self) -> dict:
        return {"champions": self.champions, "maps": self.maps, "lcu": self.lcu}

    def any(self) -> bool:
        return self.champions or self.maps or self.lcu


@dataclass
class Status:
    game: GameInstall | None = None
    language: str | None = None
    applied_version: str = ""
    source_version: str = ""
    exact: bool = True
    applied_at: str = ""
    total: int = 0            # 记录为已替换的游戏语音文件数
    applied: int = 0          # 其中仍保持替换状态的文件数
    lcu: str = ""             # applied / reverted / pending / ""
    needs_update: bool = False
    reasons: list[str] = field(default_factory=list)


@dataclass
class UpdateCheck:
    game_version: str
    riot_version: str
    exact: bool
    total: int
    outdated: int
    download: int
    lcu_outdated: bool
    message: str


@dataclass
class _Plan:
    rel: str                      # 相对安装目录，如 Game/DATA/FINAL/Champions/Ahri.zh_CN.wad.client
    path: Path
    target: RFile                 # 官方目标语言文件
    zh: RFile | None              # 官方中文原版（仅版本一致时）
    kind: str = "original"        # applied / original / missing
    record: dict | None = None
    layout: list | None = None
    zh_layout: list | None = None
    sig: str = ""
    action: str = "install"       # install / keep
    source: Path | None = None
    local_exact: bool = False     # 客户端目录中已有与官方完全一致的同语言文件，直接用它
    backup_path: Path | None = None
    do_backup: bool = False       # 替换时把当前文件移入备份
    need_pristine: bool = False   # 需要下载官方中文原版作为备份


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


class VoiceEngine:
    def __init__(self, config: Config, home: str | os.PathLike) -> None:
        self.config = config
        self.home = Path(home)
        self.state = StateStore(self.home / "state.json")
        self.layouts = LayoutStore(self.home / "layouts.json")
        self._cdn: RiotCDN | None = None
        self._game: GameInstall | None = None

    # ================================================================ 目录与网络
    @property
    def storage_dir(self) -> Path:
        return Path(self.config.storage_dir) if self.config.storage_dir else self.home

    def cache_dir(self, lang: str | None = None) -> Path:
        base = self.storage_dir / "cache"
        return base / lang if lang else base

    def backup_dir(self, game: GameInstall | None = None) -> Path:
        base = self.storage_dir / "backup"
        if game is None:
            return base
        tag = hashlib.sha1(norm_key(game.root).encode("utf-8")).hexdigest()[:10]
        return base / tag

    def staging_dir(self) -> Path:
        return self.storage_dir / "staging"

    @property
    def cdn(self) -> RiotCDN:
        if self._cdn is None:
            self._cdn = RiotCDN(Http(self.config.proxy), self.home / "manifests")
        return self._cdn

    def reset_network(self) -> None:
        self._cdn = None

    def _fetcher(self, rep: Reporter, bundles_url: str) -> ChunkFetcher:
        return ChunkFetcher(self.cdn.http, bundles_url, self.config.download_workers, rep.cancel)

    # ================================================================ 游戏目录
    def detect_game(self, refresh: bool = False) -> GameInstall | None:
        if self._game is not None and not refresh:
            return self._game
        root = gamemod.normalize_root(self.config.game_root) if self.config.game_root else None
        if root is None:
            root = gamemod.find_game_root()
        self._game = gamemod.load_install(root) if root else None
        return self._game

    def set_game_root(self, path: str) -> GameInstall:
        root = gamemod.normalize_root(path)
        if root is None:
            raise UserError("所选目录不是英雄联盟安装目录（目录下应包含 Game\\DATA\\FINAL）")
        self.config.game_root = str(root)
        self.config.save()
        self._game = gamemod.load_install(root)
        return self._game

    def require_game(self) -> GameInstall:
        game = self.detect_game(refresh=True)
        if game is None:
            raise UserError("未找到英雄联盟国服安装目录，请在界面中手动选择")
        if not game.voice_files():
            raise UserError(f"游戏目录中没有中文语音文件（*.{BASE_LOCALE}.wad.client）：\n{game.data_dir}")
        return game

    # ================================================================ 状态
    def status(self, refresh: bool = True) -> Status:
        game = self.detect_game(refresh=refresh)
        st = Status(game=game)
        if game is None:
            return st
        rec = self.state.peek(game.root) or {}
        st.language = rec.get("language")
        st.applied_version = rec.get("content_version", "")
        st.source_version = rec.get("source_version", "")
        st.exact = rec.get("exact", True)
        st.applied_at = rec.get("applied_at", "")
        for rel, frec in rec.get("files", {}).items():
            ok = fp_matches(frec.get("applied"), game.root / rel)
            if rel == LCU_REL:
                st.lcu = "applied" if ok else "reverted"
            else:
                st.total += 1
                st.applied += ok
        if rec.get("lcu_pending"):
            st.lcu = "pending"
        if st.language:
            st.reasons = [text for _code, text in self._update_reasons(game, rec)]
            st.needs_update = bool(st.reasons)
        return st

    def _update_reasons(self, game: GameInstall, rec: dict) -> list[tuple[str, str]]:
        reasons: list[tuple[str, str]] = []
        opts = ApplyOptions.from_dict(rec.get("options"))
        lang = rec.get("language")
        if rec.get("content_version") and game.content_version and rec["content_version"] != game.content_version:
            reasons.append(("version", f"客户端已更新到 {game.content_version}"))
        files = rec.get("files", {})
        game_files = {rel: f for rel, f in files.items() if rel != LCU_REL}
        reverted = [rel for rel, f in game_files.items() if not fp_matches(f.get("applied"), game.root / rel)]
        if reverted:
            reasons.append(("reverted", f"{len(reverted)} 个语音文件已被还原为中文"))
        other = [rel for rel, f in game_files.items() if f.get("lang") != lang]
        if other:
            reasons.append(("language", f"{len(other)} 个语音文件不是当前所选语言"))
        if opts.champions or opts.maps:
            known = set(files) | set(rec.get("skipped", []))
            new = [rel for rel in game.voice_files(opts.champions, opts.maps) if rel not in known]
            if new:
                reasons.append(("new", f"发现 {len(new)} 个新的语音文件"))
        if opts.lcu and game.lcu_wad_rel:
            f = files.get(LCU_REL)
            if rec.get("lcu_pending") or (f is None and not rec.get("lcu_skipped")) or (
                    f is not None and (f.get("lang") != lang or not fp_matches(f.get("applied"), game.root / LCU_REL))):
                reasons.append(("lcu", "客户端选人语音需要替换"))
        return reasons

    def auto_check(self) -> tuple[bool, str]:
        """后台检测：是否需要（并且现在适合）自动重新替换。"""
        game = self.detect_game(refresh=True)
        if game is None:
            return False, ""
        rec = self.state.peek(game.root)
        if not rec or not rec.get("language"):
            return False, ""
        reasons = self._update_reasons(game, rec)
        if not reasons:
            return False, ""
        if gamemod.is_game_running():
            return False, "游戏进行中，稍后再更新"
        client_up = gamemod.is_client_running()
        if all(code == "lcu" for code, _ in reasons) and client_up:
            return False, "等待客户端关闭后替换选人语音"
        # 客户端已启动说明更新已完成，只需短暂确认文件不再变化
        if self._recently_modified(game, rec, min(STABLE_SECONDS, 20) if client_up else STABLE_SECONDS):
            return False, "客户端可能正在更新，稍后再试"
        if gamemod.is_launcher_busy(game.root):
            return False, "客户端启动器正在运行，稍后再试"
        return True, "；".join(text for _code, text in reasons)

    @staticmethod
    def _recently_modified(game: GameInstall, rec: dict, seconds: float) -> bool:
        now = time.time()
        paths = [game.game_dir / "content-metadata.json"] + [game.root / rel for rel in rec.get("files", {})]
        for p in paths:
            try:
                if now - p.stat().st_mtime < seconds:
                    return True
            except OSError:
                pass
        return False

    # ================================================================ 应用
    def apply_recorded(self, rep: Reporter) -> str:
        """按上次的语言与范围重新替换（客户端更新后使用）。"""
        game = self.require_game()
        rec = self.state.peek(game.root)
        if not rec or not rec.get("language"):
            raise UserError("还没有替换过语音")
        return self.apply(rec["language"], ApplyOptions.from_dict(rec.get("options")), rep)

    def apply(self, lang: str, opts: ApplyOptions, rep: Reporter) -> str:
        if lang not in LANGUAGES:
            raise UserError(f"不支持的语言：{lang}")
        if not opts.any():
            raise UserError("请至少选择一项替换内容")
        started = time.monotonic()
        game = self.require_game()
        self._ensure_game_closed()
        self._cleanup_temp(game)
        name = LANGUAGES[lang].name
        log.info("===== 开始替换为%s语音（客户端版本 %s）=====", name, game.display_version)
        rec = self.state.install(game.root)
        lines: list[str] = []
        try:
            # 取消勾选的范围：还原之前替换过的文件
            wanted = set(game.voice_files(opts.champions, opts.maps))
            stale = [rel for rel in rec["files"] if rel != LCU_REL and rel not in wanted]
            if not opts.lcu and LCU_REL in rec["files"]:
                if gamemod.is_client_running():
                    log.info("客户端正在运行，选人语音将在下次操作时还原")
                else:
                    stale.append(LCU_REL)
            if stale:
                n = self._restore_files(game, rec, stale, rep)
                if n:
                    lines.append(f"已还原 {n} 个不在替换范围内的文件")
            if opts.champions or opts.maps:
                lines.append(self._apply_game_voice(game, lang, opts, rec, rep))
            if opts.lcu:
                lines.append(self._apply_lcu(game, lang, rec, rep))
            else:
                rec["lcu_pending"] = False
        finally:
            self.state.save()
            shutil.rmtree(self.staging_dir(), ignore_errors=True)
            self.layouts.prune()
            self.layouts.save()
        rec["language"] = lang
        rec["options"] = opts.to_dict()
        rec["content_version"] = game.content_version
        rec["applied_at"] = _now()
        self.state.save()
        msg = f"已替换为{name}语音，用时 {fmt_duration(time.monotonic() - started)}\n" + "\n".join(lines)
        log.info(msg.replace("\n", "；"))
        return msg

    def _plan_game_voice(self, game: GameInstall, lang: str, opts: ApplyOptions, rec: dict, rep: Reporter):
        rep.stage("获取官方版本信息")
        release, exact = self.cdn.resolve_content_release(game.content_version, self.config.custom_manifest_url)
        rep.stage("解析官方文件清单")
        manifest = self.cdn.load_manifest(release.manifest_url, rep.cancel)
        rep.check()
        if release.source == "custom":
            release.short = self._manifest_version(manifest, release, rep)
            exact = bool(release.short) and release.short == game.content_version
            log.info("使用自定义清单（版本 %s）", release.short or "未知")
        if exact:
            log.info("官方资源版本：%s（与客户端一致）", release.short)
        else:
            log.warning("没有找到与客户端 %s 一致的官方版本，改用 %s；缺失的语音会保留中文",
                        game.display_version, release.short or "自定义清单")
        plans: list[_Plan] = []
        skipped: list[str] = []
        for rel in game.voice_files(opts.champions, opts.maps):
            game_rel = rel.split("/", 1)[1]
            target = manifest.find(swap_locale(game_rel, BASE_LOCALE, lang))
            if target is None:
                skipped.append(rel)
                continue
            plans.append(_Plan(rel, game.root / rel, target, manifest.find(game_rel) if exact else None))
        if not plans:
            raise UserError("官方清单中没有找到对应的语音文件")
        ids: set[int] = set()
        for p in plans:
            ids.update(p.target.chunk_ids)
            if p.zh:
                ids.update(p.zh.chunk_ids)
        chunks = manifest.resolve_chunks(ids)
        broot = self.backup_dir(game)
        for p in plans:
            p.layout = manifest.layout(p.target, chunks)
            p.sig = layout_signature(p.layout)
            if p.zh:
                p.zh_layout = manifest.layout(p.zh, chunks)
            p.backup_path = broot / p.rel
            p.record = rec["files"].get(p.rel)
            p.kind = self._classify(p.path, p.record)
            r = p.record or {}
            if (p.kind == "applied" and r.get("lang") == lang and r.get("layout") == p.sig
                    and (not r.get("merged") or r.get("content_version") == game.content_version)):
                p.action = "keep"
        return release, exact, manifest, plans, skipped

    def _apply_game_voice(self, game: GameInstall, lang: str, opts: ApplyOptions, rec: dict, rep: Reporter) -> str:
        L = LANGUAGES[lang]
        self._ensure_writable(game.data_dir / "Champions")
        release, exact, manifest, plans, skipped = self._plan_game_voice(game, lang, opts, rec, rep)
        rec["skipped"] = skipped
        if skipped:
            names = ", ".join(Path(r).name for r in skipped[:5]) + (" 等" if len(skipped) > 5 else "")
            log.info("%d 个文件在官方清单中没有%s版本，保持中文：%s", len(skipped), L.name, names)
        installs = [p for p in plans if p.action == "install"]
        kept = len(plans) - len(installs)
        rec["source_version"] = release.short
        rec["manifest"] = manifest.id_hex
        rec["exact"] = exact
        if not installs:
            rec["language"] = lang
            rec["options"] = opts.to_dict()
            log.info("英雄/地图语音均已是最新（%d 个文件）", kept)
            return f"英雄/地图语音：{kept} 个文件均已是最新"
        log.info("需要更新 %d 个语音文件，%d 个已是最新", len(installs), kept)

        # ---- 备份规划 ----
        keep_backup = self.config.keep_backup
        for p in installs:
            if not keep_backup:
                continue
            if p.kind == "original":
                p.do_backup = True
            elif p.kind == "applied" and not fp_matches((p.record or {}).get("orig"), p.backup_path):
                if p.zh_layout:
                    p.need_pristine = True
                else:
                    log.warning("%s 的备份已丢失，且无法下载与客户端一致的原始文件", p.path.name)
        verify = [p for p in installs if p.do_backup and p.zh_layout and p.kind == "original"]
        if verify:
            self._verify_originals(verify, manifest, rep)

        # ---- 下载 / 复用 ----
        keep_cache = self.config.keep_cache
        src_root = self.cache_dir(lang) if keep_cache else self.staging_dir() / lang
        self._use_local_copies(game, installs, manifest, rep)
        jobs: list[BuildJob] = []
        for p in installs:
            if p.local_exact:
                p.source = game.game_dir / p.target.path
            else:
                p.source = src_root / p.target.path
                cands = [p.source, game.game_dir / p.target.path]   # 旧缓存、客户端目录中已有的同语言文件
                if p.kind == "applied":
                    cands.append(p.path)
                jobs.append(BuildJob(p.source, p.layout, p.target.size, manifest.hash_type(p.target),
                                     cands, Path(p.target.path).name))
            if p.need_pristine:
                jobs.append(BuildJob(p.backup_path, p.zh_layout, p.zh.size, manifest.hash_type(p.zh),
                                     [p.path, p.backup_path], p.path.name))
        self._check_space(game, installs, jobs, keep_cache)
        stats = FileBuilder(self._fetcher(rep, release.bundles_url), self.layouts, rep).build(jobs)

        # ---- 替换 ----
        rep.stage("替换语音文件")
        rec["language"] = lang
        rec["options"] = opts.to_dict()
        merged_count = 0
        for i, p in enumerate(installs):
            rep.check()
            rep.progress(i, len(installs), p.path.name)
            src, merged = self._prepare_source(p, L)
            merged_count += merged
            move = merged or (not keep_cache and not p.local_exact)
            orig = self._install(p.path, src, move=move, backup_path=p.backup_path,
                                 do_backup=p.do_backup, have_backup=p.need_pristine)
            prev = p.record or {}
            if orig is None and p.kind == "applied":
                orig_d, backed = prev.get("orig"), bool(prev.get("backup"))
            else:
                orig_d, backed = (orig.to_dict() if orig else None), orig is not None
            rec["files"][p.rel] = {
                "lang": lang, "applied": Fingerprint.of(p.path).to_dict(), "orig": orig_d, "backup": backed,
                "layout": p.sig, "merged": merged, "content_version": game.content_version,
            }
            if merged:
                self.layouts.remove(p.path)
            else:
                self.layouts.put(p.path, p.layout)
            self.state.save()
        rep.progress(len(installs), len(installs), "")
        if not keep_cache:
            shutil.rmtree(src_root, ignore_errors=True)

        parts = [f"英雄/地图语音：替换 {len(installs)} 个文件"]
        if kept:
            parts.append(f"{kept} 个已是最新")
        if stats.downloaded:
            parts.append(f"下载 {fmt_size(stats.downloaded)}")
        if stats.reused:
            parts.append(f"复用本地数据 {fmt_size(stats.reused)}")
        if merged_count:
            parts.append(f"{merged_count} 个文件补充了缺失的中文语音")
        return "，".join(parts)

    def _manifest_version(self, manifest: Manifest, release: Release, rep: Reporter) -> str:
        """读取清单中 content-metadata.json 记录的资源版本号（只下载这一个小文件）。"""
        rf = manifest.find("content-metadata.json")
        if rf is None or rf.size > 1 << 20:
            return ""
        try:
            layout = manifest.layout(rf, manifest.resolve_chunks(rf.chunk_ids))
            remote = RemoteFile(self._fetcher(rep, release.bundles_url), layout, manifest.hash_type(rf))
            return short_version(str(json.loads(remote.read_at(0, rf.size)).get("version", "")))
        except (UserError, ValueError, OSError) as e:
            log.debug("读取清单版本失败：%s", e)
            return ""

    def _use_local_copies(self, game: GameInstall, installs: list[_Plan], manifest: Manifest,
                          rep: Reporter) -> None:
        """客户端目录中已有与官方完全一致的同语言语音包（如国服自带的英语）时直接使用，不再另存一份。"""
        cands = []
        for p in installs:
            local = game.game_dir / p.target.path
            try:
                if local.is_file() and local.stat().st_size == p.target.size:
                    cands.append((p, local))
            except OSError:
                continue
        if not cands:
            return
        rep.stage("校验客户端目录中已有的语音包")
        total = sum(p.target.size for p, _ in cands)
        done = 0
        throttle = Throttle(0.15)
        for p, local in cands:
            if self.layouts.matches(local, p.layout):
                p.local_exact = True
                done += p.target.size
                continue
            ht = manifest.hash_type(p.target)
            if not can_verify(ht):
                continue
            ok = True
            try:
                with open(local, "rb") as f:
                    for info, off in p.layout:
                        rep.check()
                        f.seek(off)
                        if chunk_hash(f.read(info.size), ht) != info.chunk_id:
                            ok = False
                            break
                        done += info.size
                        if throttle.ready():
                            rep.progress(done, total, local.name)
            except OSError:
                ok = False
            if ok:
                p.local_exact = True
                self.layouts.put(local, p.layout)
        rep.progress(total, total, "")
        n = sum(p.local_exact for p, _ in cands)
        if n:
            log.info("客户端目录中已有 %d 个与官方一致的语音包，直接使用", n)

    def _verify_originals(self, plans: list[_Plan], manifest: Manifest, rep: Reporter) -> None:
        """确认待备份的中文文件与官方原版一致，避免把被其他工具改过的文件当作原版备份。"""
        rep.stage("校验原始中文语音文件")
        total = sum(p.zh.size for p in plans)
        done, bad = 0, []
        throttle = Throttle(0.15)
        for p in plans:
            ht = manifest.hash_type(p.zh)
            if not can_verify(ht):
                done += p.zh.size
                continue
            ok = True
            try:
                if os.path.getsize(p.path) != p.zh.size:
                    ok = False
                else:
                    with open(p.path, "rb") as f:
                        for info, off in p.zh_layout:
                            rep.check()
                            f.seek(off)
                            if chunk_hash(f.read(info.size), ht) != info.chunk_id:
                                ok = False
                                break
                            done += info.size
                            if throttle.ready():
                                rep.progress(done, total, p.path.name)
            except OSError:
                ok = False
            if not ok:
                bad.append(p.path.name)
                p.do_backup = False
                p.need_pristine = True
        rep.progress(total, total, "")
        if bad:
            log.warning("%d 个中文语音文件与官方原版不一致（可能被其他工具修改过），将下载官方原版作为备份：%s",
                        len(bad), ", ".join(bad[:5]) + (" 等" if len(bad) > 5 else ""))

    def _prepare_source(self, p: _Plan, L) -> tuple[Path, bool]:
        """通常直接使用官方文件；若官方文件缺少中文版中存在的条目（版本不一致时），合并补齐。"""
        src = p.source
        base = None
        has_backup = p.backup_path is not None and p.backup_path.is_file()
        if has_backup and (p.need_pristine or p.kind == "applied"):
            base = p.backup_path          # 有效的中文原版备份
        elif p.kind == "original" and p.path.is_file():
            base = p.path                 # 当前文件就是中文原版（旧备份可能已过期）
        elif has_backup:
            base = p.backup_path
        game_rel = p.rel.split("/", 1)[1]
        src_sub = path_hash(subchunk_toc_path(p.target.path))
        dst_sub = path_hash(subchunk_toc_path(game_rel))
        try:
            with contextlib.ExitStack() as stack:
                s = stack.enter_context(WadFile(src))
                multi = any(e.type == ZSTD_MULTI for e in s.entries)
                src_hashes = set(s.by_hash) - {src_sub}
                b = None
                missing: set[int] = set()
                if base is not None:
                    try:
                        b = stack.enter_context(WadFile(base))
                    except (OSError, WadError) as e:
                        log.debug("无法读取 %s：%s", base, e)
                    if b is not None:
                        base_hashes = set(b.by_hash) - {dst_sub}
                        missing = base_hashes - src_hashes
                        if base_hashes and len(base_hashes & src_hashes) < len(base_hashes) * 0.5:
                            log.warning("%s：与中文文件的结构差异较大，替换后可能仍有部分中文语音", p.path.name)
                if not missing and not multi:
                    return src, False
                out = self.staging_dir() / "merged" / p.path.name
                writer = WadWriter(s.version)
                for e in s.entries:
                    writer.add_entry(s, e, path_hash=dst_sub if e.path_hash == src_sub else None,
                                     keep_subchunks=True)
                if missing and b is not None:
                    b.load_subchunk_toc(subchunk_toc_path(game_rel))
                    for h in missing:
                        writer.add_entry(b, b.by_hash[h])
                    log.info("%s：官方%s版缺少 %d 条语音，保留中文", p.path.name, L.name, len(missing))
                writer.write(out)
                return out, True
        except WadError as e:
            raise UserError(f"{Path(src).name} 文件无效：{e}") from e

    def _install(self, path: Path, src: Path, move: bool, backup_path: Path | None,
                 do_backup: bool, have_backup: bool = False) -> Fingerprint | None:
        """原子替换游戏文件；do_backup 时先把原文件移入备份。返回原文件（备份）的指纹。"""
        tmp = path.with_name(path.name + TMP_SUFFIX)
        try:
            if move:
                move_file(src, tmp)
            else:
                shutil.copyfile(src, tmp)
        except OSError as e:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise self._io_error(path, e) from e
        moved = False
        try:
            if do_backup and path.exists():
                backup_path.parent.mkdir(parents=True, exist_ok=True)
                if same_volume(path, backup_path):
                    os.replace(path, backup_path)
                    moved = True
                else:
                    shutil.copy2(path, backup_path)
            os.replace(tmp, path)
        except OSError as e:
            if moved and not path.exists():
                with contextlib.suppress(OSError):
                    os.replace(backup_path, path)
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise self._io_error(path, e) from e
        if (do_backup or have_backup) and backup_path is not None and backup_path.exists():
            return Fingerprint.of(backup_path)
        return None

    # ================================================================ 客户端选人语音
    def _apply_lcu(self, game: GameInstall, lang: str, rec: dict, rep: Reporter) -> str:
        L = LANGUAGES[lang]
        if game.lcu_wad_rel is None:
            rec["lcu_skipped"] = True
            return "客户端选人语音：未找到 zh_CN-assets.wad，已跳过"
        path = game.root / LCU_REL
        frec = rec["files"].get(LCU_REL)
        kind = self._classify(path, frec)
        if kind == "applied" and frec.get("lang") == lang:
            rec["lcu_pending"] = False
            return "客户端选人语音：已是最新"
        if gamemod.is_client_running():
            rec["lcu_pending"] = True
            log.info("客户端正在运行，选人语音将在客户端关闭后自动替换")
            return "客户端选人语音：客户端正在运行，关闭客户端后将自动替换"
        self._ensure_writable(path.parent)
        rep.stage("替换客户端选人语音")
        bpath = self.backup_dir(game) / LCU_REL
        if kind == "applied":
            if not fp_matches(frec.get("orig"), bpath):
                self._redownload_lcu_original(rec, bpath, rep)
            base_path = bpath
        else:
            base_path = path
        out = self.staging_dir() / "lcu" / path.name
        with contextlib.ExitStack() as stack:
            base = stack.enter_context(WadFile(base_path))
            targets = lcu.vo_targets(base)
            if not targets:
                rec["lcu_skipped"] = True
                rec["lcu_pending"] = False
                return "客户端选人语音：中文文件中没有找到语音条目，已跳过"
            sources: list[tuple[WadFile, tuple[str, ...], RemoteFile | None]] = []
            if L.lcu_local:
                for name in L.lcu_wads:
                    local = game.lcu_plugin_dir / name
                    if local.is_file():
                        try:
                            sources.append((stack.enter_context(WadFile(local)), L.lcu_dirs, None))
                        except (OSError, WadError) as e:
                            log.debug("无法读取 %s：%s", local, e)
            repl = lcu.match_sources(targets, [(w, d) for w, d, _ in sources])
            if len(repl) < len(targets) * 0.8:
                sources += self._lcu_official_sources(L, rep, stack)
                repl = lcu.match_sources(targets, [(w, d) for w, d, _ in sources])
            if not repl:
                rec["lcu_skipped"] = True
                rec["lcu_pending"] = False
                return f"客户端选人语音：官方没有{L.name}版本，已跳过"
            for wad, _dirs, remote in sources:
                if remote is None:
                    continue
                ranges = [(e.offset, e.compressed_size) for w, e in repl.values() if w is wad]
                if ranges:
                    rep.stage(f"下载{L.name}选人语音")
                    remote.prefetch(ranges)
            lcu.build(base, repl, out, rep.cancel)
        do_backup = kind != "applied" and self.config.keep_backup
        orig = self._install(path, out, move=True, backup_path=bpath, do_backup=do_backup)
        prev = frec or {}
        if orig is None and kind == "applied":
            orig_d, backed = prev.get("orig"), bool(prev.get("backup"))
        else:
            orig_d, backed = (orig.to_dict() if orig else None), orig is not None
        rec["files"][LCU_REL] = {"lang": lang, "applied": Fingerprint.of(path).to_dict(), "orig": orig_d,
                                 "backup": backed, "layout": None, "merged": False,
                                 "content_version": game.content_version}
        rec["lcu_pending"] = False
        rec["lcu_skipped"] = False
        self.state.save()
        log.info("客户端选人语音：已替换 %d/%d 条", len(repl), len(targets))
        return f"客户端选人语音：已替换 {len(repl)}/{len(targets)} 条"

    def _lcu_official_sources(self, L, rep: Reporter, stack: contextlib.ExitStack):
        """从 Riot 官方客户端清单获取选人语音来源。

        较小的语言包（约 20 MB）整包下载到缓存，之后切换或更新时可直接复用；
        很大的文件（如 3 GB 的 default-assets2.wad）只按需读取目录与所需条目。
        """
        rep.stage("获取官方客户端清单")
        release = self.cdn.lcu_release(L.lcu_region)
        manifest = self.cdn.load_manifest(release.manifest_url, rep.cancel)
        fetcher = self._fetcher(rep, release.bundles_url)
        out = []
        for name in L.lcu_wads:
            rf = manifest.find(f"{LCU_MANIFEST_DIR}/{name}")
            if rf is None:
                continue
            layout = manifest.layout(rf, manifest.resolve_chunks(rf.chunk_ids))
            try:
                if rf.size <= 64 * 1024 * 1024:
                    root = self.cache_dir(L.code) if self.config.keep_cache else self.staging_dir() / L.code
                    dest = root / "LeagueClient" / rf.path
                    rep.stage(f"下载{L.name}选人语音")
                    FileBuilder(fetcher, self.layouts, rep).build(
                        [BuildJob(dest, layout, rf.size, manifest.hash_type(rf), [dest], name)])
                    out.append((stack.enter_context(WadFile(dest)), L.lcu_dirs, None))
                else:
                    remote = RemoteFile(fetcher, layout, manifest.hash_type(rf), name)
                    out.append((stack.enter_context(WadFile(remote)), L.lcu_dirs, remote))
            except WadError as e:
                log.warning("官方 %s 无法读取：%s", name, e)
        return out

    def _redownload_lcu_original(self, rec: dict, bpath: Path, rep: Reporter) -> None:
        """备份丢失时，从 Riot 官方下载 zh_CN-assets.wad 作为原版。"""
        rep.stage("下载官方中文选人语音文件")
        release = self.cdn.lcu_release("NA")
        manifest = self.cdn.load_manifest(release.manifest_url, rep.cancel)
        rf = manifest.find(f"{LCU_MANIFEST_DIR}/{BASE_LOCALE}-assets.wad")
        if rf is None:
            raise UserError("选人语音文件的备份已丢失，且无法从官方获取原版。\n请使用客户端的“修复”功能恢复。")
        chunks = manifest.resolve_chunks(rf.chunk_ids)
        job = BuildJob(bpath, manifest.layout(rf, chunks), rf.size, manifest.hash_type(rf), [bpath], bpath.name)
        FileBuilder(self._fetcher(rep, release.bundles_url), self.layouts, rep).build([job])
        frec = rec["files"].get(LCU_REL)
        if frec is not None:
            frec["orig"] = Fingerprint.of(bpath).to_dict()
            frec["backup"] = True

    # ================================================================ 还原
    def restore(self, rep: Reporter) -> str:
        game = self.require_game()
        rec = self.state.install(game.root)
        if not rec["files"]:
            rec.update(language=None, lcu_pending=False)
            self.state.save()
            return "当前没有被替换的文件，无需还原"
        self._ensure_game_closed()
        self._cleanup_temp(game)
        try:
            n = self._restore_files(game, rec, list(rec["files"]), rep)
        finally:
            self.state.save()
            self.layouts.save()
            shutil.rmtree(self.staging_dir(), ignore_errors=True)
        if not rec["files"]:
            rec.update(language=None, lcu_pending=False, lcu_skipped=False, skipped=[])
        self.state.save()
        msg = f"已还原 {n} 个文件为中文语音" if n else "语音文件均已是中文（可能已被客户端更新覆盖）"
        log.info(msg)
        return msg

    def _restore_files(self, game: GameInstall, rec: dict, rels: list[str], rep: Reporter) -> int:
        files = rec["files"]
        broot = self.backup_dir(game)
        todo = []
        for rel in rels:
            frec = files.get(rel)
            if frec is None:
                continue
            path = game.root / rel
            if self._classify(path, frec) != "applied":
                # 已被客户端更新或修复覆盖，本身就是中文原版
                with contextlib.suppress(OSError):
                    (broot / rel).unlink()
                files.pop(rel, None)
                self.layouts.remove(path)
                continue
            todo.append(rel)
        self.state.save()
        if not todo:
            return 0
        if LCU_REL in todo and gamemod.is_client_running():
            raise UserError("客户端正在运行，无法还原选人语音文件。\n请先关闭英雄联盟客户端再还原。")
        for d in {(game.root / rel).parent for rel in todo}:
            self._ensure_writable(d)
        missing = [rel for rel in todo if not fp_matches(files[rel].get("orig"), broot / rel)]
        if missing:
            log.info("%d 个文件没有可用的备份，将从官方下载中文原版", len(missing))
            self._redownload_originals(game, rec, missing, rep)
        rep.stage("还原中文语音")
        for i, rel in enumerate(todo):
            rep.check()
            rep.progress(i, len(todo), Path(rel).name)
            path, bpath = game.root / rel, broot / rel
            tmp = path.with_name(path.name + TMP_SUFFIX)
            try:
                move_file(bpath, tmp)
                os.replace(tmp, path)
            except OSError as e:
                raise self._io_error(path, e) from e
            files.pop(rel, None)
            self.layouts.remove(path)
            self.state.save()
        rep.progress(len(todo), len(todo), "")
        remove_empty_dirs(broot)
        return len(todo)

    def _redownload_originals(self, game: GameInstall, rec: dict, rels: list[str], rep: Reporter) -> None:
        broot = self.backup_dir(game)
        game_rels = [r for r in rels if r != LCU_REL]
        if game_rels:
            rep.stage("获取官方版本信息")
            release, exact = self.cdn.resolve_content_release(game.content_version)
            if not exact:
                raise UserError(f"有 {len(game_rels)} 个文件没有备份，且官方没有与客户端 {game.display_version} "
                                "一致的原版文件可供下载。\n请在 WeGame / 客户端中使用“修复游戏”恢复中文语音。")
            manifest = self.cdn.load_manifest(release.manifest_url, rep.cancel)
            pairs = []
            for rel in game_rels:
                rf = manifest.find(rel.split("/", 1)[1])
                if rf is None:
                    raise UserError(f"官方清单中没有 {Path(rel).name}，无法恢复。\n请使用客户端的“修复游戏”功能。")
                pairs.append((rel, rf))
            chunks = manifest.resolve_chunks({c for _, rf in pairs for c in rf.chunk_ids})
            jobs = [BuildJob(broot / rel, manifest.layout(rf, chunks), rf.size, manifest.hash_type(rf),
                             [broot / rel], Path(rel).name) for rel, rf in pairs]
            FileBuilder(self._fetcher(rep, release.bundles_url), self.layouts, rep).build(jobs)
            for rel, _ in pairs:
                rec["files"][rel]["orig"] = Fingerprint.of(broot / rel).to_dict()
        if LCU_REL in rels:
            self._redownload_lcu_original(rec, broot / LCU_REL, rep)
        self.state.save()

    # ================================================================ 检查更新
    def check_updates(self, lang: str, opts: ApplyOptions, rep: Reporter) -> UpdateCheck:
        """不下载语音，只检查哪些文件需要更新并估算下载量。"""
        game = self.require_game()
        rec = self.state.peek(game.root) or {"files": {}}
        rec.setdefault("files", {})
        release, exact, manifest, plans, _skipped = None, True, None, [], []
        if opts.champions or opts.maps:
            release, exact, manifest, plans, _skipped = self._plan_game_voice(game, lang, opts, rec, rep)
        installs = [p for p in plans if p.action == "install"]
        trusted = self.layouts.chunk_index()
        need: dict[int, int] = {}
        for p in installs:
            local = game.game_dir / p.target.path
            try:
                if local.is_file() and local.stat().st_size == p.target.size:
                    continue   # 客户端目录中已有同语言文件（如国服自带的英语），多半可直接复用
            except OSError:
                pass
            for info, _off in p.layout:
                if info.chunk_id not in trusted:
                    need[info.chunk_id] = info.compressed_size
        download = sum(need.values())
        lcu_outdated = False
        if opts.lcu and game.lcu_wad_rel:
            f = rec["files"].get(LCU_REL)
            lcu_outdated = not (f and f.get("lang") == lang and fp_matches(f.get("applied"), game.root / LCU_REL))
        riot = release.short if release else ""
        lines = [f"客户端版本：{game.display_version}"]
        if release:
            lines.append(f"官方版本：{riot}" + ("（一致）" if exact else "（不一致，缺失的语音会保留中文）"))
        if installs:
            lines.append(f"需要更新 {len(installs)}/{len(plans)} 个语音文件，预计下载约 {fmt_size(download)}")
        elif plans:
            lines.append(f"{len(plans)} 个语音文件均已是最新")
        if lcu_outdated:
            lines.append("客户端选人语音需要替换")
        return UpdateCheck(game.display_version, riot, exact, len(plans), len(installs), download,
                           lcu_outdated, "\n".join(lines))

    # ================================================================ 缓存与目录
    def storage_usage(self) -> dict[str, int]:
        return {"cache": dir_size(self.cache_dir()), "backup": dir_size(self.backup_dir())}

    def clear_cache(self) -> int:
        d = self.cache_dir()
        size = dir_size(d)
        shutil.rmtree(d, ignore_errors=True)
        self.layouts.prune()
        self.layouts.save()
        log.info("已清理缓存 %s", fmt_size(size))
        return size

    def move_storage(self, new_dir: str, rep: Reporter) -> str:
        """更改缓存与备份目录，并迁移已有数据。"""
        old = self.storage_dir.resolve()
        new = Path(new_dir).resolve() if new_dir else self.home.resolve()
        if old == new:
            return "目录未变化"
        if norm_key(new).startswith(norm_key(old) + os.sep):
            raise UserError("新目录不能位于当前数据目录之内")
        rep.stage("迁移缓存与备份")
        new.mkdir(parents=True, exist_ok=True)
        for sub in ("cache", "backup"):
            src = old / sub
            if not src.exists():
                continue
            for root, _dirs, names in os.walk(src):
                for name in names:
                    rep.check()
                    s = Path(root) / name
                    d = new / sub / s.relative_to(src)
                    move_file(s, d)
                    self.layouts.rename(s, d)
            remove_empty_dirs(src)
        self.config.storage_dir = "" if new == self.home.resolve() else str(new)
        self.config.save()
        self.layouts.prune()
        self.layouts.save()
        return f"数据目录已更改为：{new}"

    # ================================================================ 工具
    @staticmethod
    def _classify(path: Path, frec: dict | None) -> str:
        if not path.exists():
            return "missing"
        if frec and fp_matches(frec.get("applied"), path):
            return "applied"
        return "original"

    @staticmethod
    def _ensure_game_closed() -> None:
        if gamemod.is_game_running():
            raise UserError("游戏正在进行中，请在对局结束、游戏关闭后再操作")

    @staticmethod
    def _ensure_writable(directory: Path) -> None:
        probe = directory / f".lolaudio-write-test-{os.getpid()}"
        try:
            probe.write_bytes(b"")
            probe.unlink()
        except OSError as e:
            raise UserError(f"没有写入权限：{directory}\n请以管理员身份运行本程序。（{e.strerror or e}）") from e

    @staticmethod
    def _io_error(path: Path, e: OSError) -> UserError:
        return UserError(f"无法写入 {path.name}：{e.strerror or e}\n"
                         "请确认游戏与客户端没有占用该文件；如果游戏装在受保护的目录，请以管理员身份运行本程序。")

    @staticmethod
    def _cleanup_temp(game: GameInstall) -> None:
        for d in (game.data_dir / "Champions", game.data_dir / "Maps" / "Shipping", game.lcu_plugin_dir):
            try:
                names = os.listdir(d)
            except OSError:
                continue
            for name in names:
                if name.endswith(TMP_SUFFIX):
                    with contextlib.suppress(OSError):
                        (d / name).unlink()

    def _check_space(self, game: GameInstall, installs: list[_Plan], jobs: list[BuildJob], keep_cache: bool) -> None:
        margin = 300 * 1024 * 1024
        need_store = sum(j.size for j in jobs if not self.layouts.matches(j.dest, j.layout))
        if not same_volume(self.storage_dir, game.root):
            need_store += sum(p.path.stat().st_size for p in installs if p.do_backup and p.path.exists())
        free = free_space(self.storage_dir)
        if need_store and free < need_store + margin:
            raise UserError(f"数据目录所在磁盘空间不足：需要约 {fmt_size(need_store)}，剩余 {fmt_size(free)}。\n"
                            "可在“设置”中更换数据目录或关闭“保留下载缓存”。")
        largest = max((p.target.size for p in installs), default=0)
        free_game = free_space(game.root)
        if free_game < largest + margin:
            raise UserError(f"游戏所在磁盘空间不足：至少需要 {fmt_size(largest + margin)}，剩余 {fmt_size(free_game)}")
