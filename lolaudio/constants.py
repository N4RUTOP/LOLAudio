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


def _lang(code: str, name: str, native: str, region: str) -> Language:
    """普通语言：选人语音在 <语言>-assets.wad 的同名目录中，需从 Riot 官方下载。"""
    return Language(code, name, native, (code.lower(),), (f"{code}-assets.wad",), False, region)


LANGUAGES: dict[str, Language] = {
    "ko_KR": _lang("ko_KR", "韩语", "한국어", "KR"),
    "ja_JP": _lang("ja_JP", "日语", "日本語", "JP"),
    # 英语选人语音在 default 目录（default-assets2.wad），国服客户端本身就带有
    "en_US": Language("en_US", "英语", "English", ("default", "en_us"),
                      ("default-assets2.wad", "default-assets.wad"), True, "NA"),
    # 台服配音；Riot 客户端中没有台配选人语音，该部分会自动跳过
    "zh_TW": _lang("zh_TW", "台配中文", "繁體中文", "NA"),
    "de_DE": _lang("de_DE", "德语", "Deutsch", "EUW"),
    "fr_FR": _lang("fr_FR", "法语", "Français", "EUW"),
    "es_ES": _lang("es_ES", "西班牙语", "Español (ES)", "EUW"),
    "es_MX": _lang("es_MX", "拉美西语", "Español (LATAM)", "NA"),
    "it_IT": _lang("it_IT", "意大利语", "Italiano", "EUW"),
    "pt_BR": _lang("pt_BR", "巴西葡语", "Português", "BR"),
    "ru_RU": _lang("ru_RU", "俄语", "Русский", "RU"),
    "pl_PL": _lang("pl_PL", "波兰语", "Polski", "EUW"),
    "tr_TR": _lang("tr_TR", "土耳其语", "Türkçe", "TR"),
    # 泰语、越南语同样没有官方选人语音，该部分会自动跳过
    "th_TH": _lang("th_TH", "泰语", "ภาษาไทย", "NA"),
    "vi_VN": _lang("vi_VN", "越南语", "Tiếng Việt", "NA"),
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
