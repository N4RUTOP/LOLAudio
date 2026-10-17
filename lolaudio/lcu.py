"""客户端（LCU）选人 / 禁用英雄语音。

这些语音存放在 LeagueClient/Plugins/rcp-be-lol-game-data/zh_CN-assets.wad 中，
内部路径带有语言目录（global/zh_cn/v1/champion-choose-vo/<英雄ID>.ogg），
因此需要把目标语言的条目改名后重新打包。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from .constants import LCU_SUMMARY_PATH, LCU_VO_KINDS, LCU_VO_PATH
from .utils import CancelToken
from .wad import WadEntry, WadFile, WadWriter, path_hash

log = logging.getLogger(__name__)

BASE_DIR = "zh_cn"
_MAX_ID = 5000


def champion_ids(wad: WadFile, dirname: str = BASE_DIR) -> set[int]:
    ids = set(range(_MAX_ID))
    entry = wad.find(LCU_SUMMARY_PATH.format(dir=dirname))
    if entry is not None:
        try:
            for item in json.loads(wad.read(entry)):
                if isinstance(item, dict) and isinstance(item.get("id"), int):
                    ids.add(item["id"])
        except (ValueError, TypeError, OSError) as e:
            log.debug("读取 champion-summary 失败：%s", e)
    return ids


def vo_targets(base: WadFile) -> dict[int, tuple[str, int]]:
    """中文客户端 WAD 中的语音条目：{路径哈希: (类型, 英雄ID)}。"""
    out = {}
    for i in champion_ids(base):
        for kind in LCU_VO_KINDS:
            h = path_hash(LCU_VO_PATH.format(dir=BASE_DIR, kind=kind, id=i))
            if h in base.by_hash:
                out[h] = (kind, i)
    return out


def match_sources(targets: dict[int, tuple[str, int]],
                  sources: list[tuple[WadFile, tuple[str, ...]]]) -> dict[int, tuple[WadFile, WadEntry]]:
    """在目标语言的 WAD 中查找对应条目：{中文条目哈希: (来源 WAD, 来源条目)}。"""
    found: dict[int, tuple[WadFile, WadEntry]] = {}
    for wad, dirs in sources:
        for h, (kind, cid) in targets.items():
            if h in found:
                continue
            for d in dirs:
                e = wad.by_hash.get(path_hash(LCU_VO_PATH.format(dir=d, kind=kind, id=cid)))
                if e is not None:
                    found[h] = (wad, e)
                    break
    return found


def build(base: WadFile, replacements: dict[int, tuple[WadFile, WadEntry]], out: Path,
          cancel: CancelToken | None = None) -> None:
    writer = WadWriter(base.version)
    for e in base.entries:
        if e.path_hash in replacements:
            src, se = replacements[e.path_hash]
            writer.add_entry(src, se, path_hash=e.path_hash)
        else:
            writer.add_entry(base, e, keep_subchunks=True)
    writer.write(out, cancel)
