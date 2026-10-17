"""常量：支持的语言、Riot 接口地址、游戏内路径等。"""
from __future__ import annotations

from dataclasses import dataclass

# 国服客户端使用的语言
BASE_LOCALE = "zh_CN"


@dataclass(frozen=True)
class Language:
    code: str                 # 游戏语言代码，如 ko_KR
    name: str                 # 中文名
    native: str               # 本地名称
    lcu_dirs: tuple[str, ...]  # 客户端 game-data 插件中该语言的目录名（按优先级）
    lcu_wads: tuple[str, ...]  # 可能包含该语言选人语音的客户端 WAD 文件
    lcu_local: bool           # 国服客户端自带这些 WAD（可直接读取本地文件）
    lcu_region: str           # 获取 Riot 客户端清单时优先使用的大区


LANGUAGES: dict[str, Language] = {
    "ko_KR": Language("ko_KR", "韩语", "한국어", ("ko_kr",), ("ko_KR-assets.wad",), False, "KR"),
    "ja_JP": Language("ja_JP", "日语", "日本語", ("ja_jp",), ("ja_JP-assets.wad",), False, "JP"),
    # 英语选人语音在 default 目录（default-assets2.wad），国服客户端本身就带有
    "en_US": Language("en_US", "英语", "English", ("default", "en_us"),
                      ("default-assets2.wad", "default-assets.wad"), True, "NA"),
}

# ---- Riot 官方接口 ----
SIEVE_URL = ("https://sieve.services.riotcdn.net/api/v1/products/lol/version-sets/{region}"
             "?q[platform]=windows&q[published]=true")
SIEVE_REGIONS = ("KR", "EUW1", "NA1", "JP1")
CONTENT_ARTIFACT = "lol-standalone-client-content"   # 游戏资源（DATA/FINAL 下的 WAD）
PATCHLINES_URL = ("https://clientconfig.rpg.riotgames.com/api/v1/config/public"
                  "?namespace=keystone.products.league_of_legends.patchlines")
PATCHLINE_LIVE = "keystone.products.league_of_legends.patchlines.live"
BUNDLES_URL = "https://lol.dyn.riotcdn.net/channels/public/bundles"

# 社区维护的历史清单索引（国服版本落后于 Riot 时，用于找到完全一致的版本）
HISTORY_URLS = (
    "https://raw.githubusercontent.com/Morilli/riot-manifests/master/LoL/{region}/windows/"
    "lol-standalone-client-content/{version}.txt",
    "https://cdn.jsdelivr.net/gh/Morilli/riot-manifests@master/LoL/{region}/windows/"
    "lol-standalone-client-content/{version}.txt",
)
HISTORY_REGIONS = ("KR", "EUW1", "NA1")

# ---- 游戏内路径 ----
CHAMPIONS_DIR = "DATA/FINAL/Champions"
MAPS_DIR = "DATA/FINAL/Maps/Shipping"
LCU_PLUGIN_REL = "LeagueClient/Plugins/rcp-be-lol-game-data"
LCU_MANIFEST_DIR = "Plugins/rcp-be-lol-game-data"
LCU_VO_KINDS = ("champion-choose-vo", "champion-ban-vo")
LCU_VO_PATH = "plugins/rcp-be-lol-game-data/global/{dir}/v1/{kind}/{id}.ogg"
LCU_SUMMARY_PATH = "plugins/rcp-be-lol-game-data/global/{dir}/v1/champion-summary.json"

# ---- 进程名 ----
GAME_PROCESS = "league of legends.exe"
CLIENT_PROCESSES = ("leagueclient.exe", "leagueclientux.exe", "leagueclientuxrender.exe")
