import os

from conftest import LCU_VO, VO

from lolaudio.engine import LCU_REL, ApplyOptions
from lolaudio.utils import Reporter
from lolaudio.wad import WadFile

AHRI = "DATA/FINAL/Champions/Ahri.zh_CN.wad.client"
ANNIE = "DATA/FINAL/Champions/Annie.zh_CN.wad.client"
MAP11 = "DATA/FINAL/Maps/Shipping/Map11.zh_CN.wad.client"
ZED = "DATA/FINAL/Champions/Zed.zh_CN.wad.client"


def ko(rel):
    return rel.replace("zh_CN", "ko_KR")


def ja(rel):
    return rel.replace("zh_CN", "ja_JP")


def lcu_entry(env, kind, cid, d="zh_cn"):
    with WadFile(env.root / LCU_REL) as w:
        return w.read(w.find(LCU_VO.format(d=d, kind=kind, id=cid)))


def test_apply_update_restore(env):
    eng = env.engine
    msg = eng.apply("ko_KR", ApplyOptions(), Reporter())
    assert "韩语" in msg
    # 版本一致：直接使用官方韩语文件
    assert env.read(AHRI) == env.official[ko(AHRI)]
    assert env.read(MAP11) == env.official[ko(MAP11)]
    # 官方没有韩语版本的文件保持不变
    assert env.read(ZED) == env.zed
    # 韩语缺少的条目用中文补齐
    with WadFile(env.path(ANNIE)) as w:
        missing = VO.format(c="annie", s="skin01", k="audio.wpk")
        assert w.read(w.find(missing)).startswith(b"zh:")
        assert w.read(w.find(VO.format(c="annie", s="base", k="audio.wpk"))).startswith(b"ko:")
    # 客户端选人语音
    assert lcu_entry(env, "champion-choose-vo", 1).startswith(b"ko-")
    assert lcu_entry(env, "champion-ban-vo", 103).startswith(b"ko-")
    with WadFile(env.root / LCU_REL) as w:
        assert w.read(w.find("plugins/rcp-be-lol-game-data/global/zh_cn/v1/other.png")).startswith(b"zh-image")

    st = eng.status()
    assert st.language == "ko_KR" and st.total == st.applied == 3 and st.lcu == "applied"
    assert not st.needs_update, st.reasons

    # 再次应用：全部已是最新，不需要下载
    env.fetched.clear()
    msg = eng.apply("ko_KR", ApplyOptions(), Reporter())
    assert "均已是最新" in msg and not env.fetched

    # 模拟客户端更新 / 修复把文件还原成中文
    env.path(AHRI).write_bytes(env.official[AHRI])
    env.age(env.path(AHRI))
    need, reason = eng.auto_check()
    assert need and "还原" in reason
    env.fetched.clear()
    eng.apply_recorded(Reporter())
    assert env.read(AHRI) == env.official[ko(AHRI)]
    assert not env.fetched, "应从缓存复用，不应重新下载"
    assert not eng.auto_check()[0]

    # 还原
    eng.restore(Reporter())
    assert env.read(AHRI) == env.official[AHRI]
    assert env.read(ANNIE) == env.official[ANNIE]
    assert env.read(MAP11) == env.official[MAP11]
    assert (env.root / LCU_REL).read_bytes() == env.lcu_zh
    st = eng.status()
    assert st.language is None
    assert not any(eng.backup_dir().rglob("*.wad*"))


def test_switch_language_keeps_original_backup(env):
    eng = env.engine
    eng.apply("ko_KR", ApplyOptions(), Reporter())
    eng.apply("ja_JP", ApplyOptions(), Reporter())
    assert env.read(AHRI) == env.official[ja(AHRI)]
    assert lcu_entry(env, "champion-choose-vo", 1).startswith(b"ja-")
    eng.restore(Reporter())
    assert env.read(AHRI) == env.official[AHRI]
    assert (env.root / LCU_REL).read_bytes() == env.lcu_zh


def test_restore_without_backup_downloads_original(env):
    env.config.keep_backup = False
    eng = env.engine
    eng.apply("ko_KR", ApplyOptions(lcu=False), Reporter())
    assert not any(eng.backup_dir().rglob("*.wad*"))
    eng.restore(Reporter())
    assert env.read(AHRI) == env.official[AHRI]
    assert env.read(MAP11) == env.official[MAP11]


def test_modified_original_gets_pristine_backup(env):
    # 中文文件已被其他工具改过：备份应使用官方原版
    env.path(AHRI).write_bytes(env.official[ko(AHRI)])
    eng = env.engine
    eng.apply("ja_JP", ApplyOptions(lcu=False), Reporter())
    eng.restore(Reporter())
    assert env.read(AHRI) == env.official[AHRI]


def test_scope_change_restores_deselected(env):
    eng = env.engine
    eng.apply("ko_KR", ApplyOptions(), Reporter())
    eng.apply("ko_KR", ApplyOptions(maps=False, lcu=False), Reporter())
    assert env.read(MAP11) == env.official[MAP11]
    assert (env.root / LCU_REL).read_bytes() == env.lcu_zh
    assert env.read(AHRI) == env.official[ko(AHRI)]


def test_lcu_pending_while_client_running(env):
    env.client_running = True
    eng = env.engine
    msg = eng.apply("ko_KR", ApplyOptions(), Reporter())
    assert "关闭客户端后" in msg
    assert eng.status().lcu == "pending"
    assert eng.auto_check()[0] is False      # 只剩选人语音且客户端在运行：等待
    env.client_running = False
    need, _ = eng.auto_check()
    assert need
    eng.apply_recorded(Reporter())
    assert eng.status().lcu == "applied"
    assert lcu_entry(env, "champion-choose-vo", 103).startswith(b"ko-")


def test_without_cache_reuses_game_files(env):
    env.config.keep_cache = False
    eng = env.engine
    eng.apply("ko_KR", ApplyOptions(lcu=False), Reporter())
    assert not eng.cache_dir().exists()
    assert env.read(AHRI) == env.official[ko(AHRI)]
    # 版本号变化但文件未变：重新应用时不需要下载
    env.fetched.clear()
    rec = eng.state.install(env.root)
    rec["content_version"] = "16.19.0"
    assert eng.auto_check()[0]
    eng.apply_recorded(Reporter())
    assert not env.fetched


def test_uses_local_same_language_file(env):
    # 客户端目录里已有与官方一致的韩语包（类似国服自带的英语包）：直接使用，不下载、不另存缓存
    local = env.path(ko(AHRI))
    local.write_bytes(env.official[ko(AHRI)])
    ahri_chunks = set(env.content.find(ko(AHRI)).chunk_ids)
    eng = env.engine
    eng.apply("ko_KR", ApplyOptions(lcu=False), Reporter())
    assert env.read(AHRI) == env.official[ko(AHRI)]
    assert local.read_bytes() == env.official[ko(AHRI)]
    assert not (eng.cache_dir("ko_KR") / ko(AHRI)).exists()
    assert not ahri_chunks & set(env.fetched)
    eng.restore(Reporter())
    assert env.read(AHRI) == env.official[AHRI]
    assert local.exists()


def test_check_updates(env):
    eng = env.engine
    res = eng.check_updates("ko_KR", ApplyOptions(), Reporter())
    assert res.outdated == 3 and res.exact and res.lcu_outdated
    eng.apply("ko_KR", ApplyOptions(), Reporter())
    res = eng.check_updates("ko_KR", ApplyOptions(), Reporter())
    assert res.outdated == 0 and not res.lcu_outdated


def test_new_voice_file_triggers_update(env):
    eng = env.engine
    eng.apply("ko_KR", ApplyOptions(lcu=False), Reporter())
    assert not eng.auto_check()[0]
    extra = env.path("DATA/FINAL/Champions/Nami.zh_CN.wad.client")
    extra.write_bytes(env.zed)
    env.age(extra)
    need, reason = eng.auto_check()
    assert need and "新的语音文件" in reason
    eng.apply_recorded(Reporter())   # 官方没有 Nami 韩语版：记为跳过
    assert not eng.auto_check()[0]
    assert os.path.exists(extra)
