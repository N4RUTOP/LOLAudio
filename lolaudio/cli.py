"""命令行模式：python main.py apply ko_KR / restore / status / update / check。"""
from __future__ import annotations

import argparse
import signal
import sys
import threading

from . import APP_TITLE, __version__
from .config import Config, app_home
from .constants import LANGUAGES
from .engine import ApplyOptions, VoiceEngine
from .logsetup import setup_logging
from .utils import CancelledError, Reporter, Throttle, UserError


class ConsoleReporter(Reporter):
    def __init__(self) -> None:
        super().__init__()
        self._throttle = Throttle(0.25)
        self._lock = threading.Lock()
        self._width = 0

    def _clear(self) -> None:
        if self._width:
            sys.stdout.write("\r" + " " * self._width + "\r")
            self._width = 0

    def stage(self, title: str) -> None:
        with self._lock:
            self._clear()
            print(f"==> {title}", flush=True)

    def progress(self, done: float, total: float, detail: str = "") -> None:
        if not self._throttle.ready(force=total > 0 and done >= total):
            return
        pct = done / total * 100 if total else 0.0
        line = f"    {pct:5.1f}%  {detail}"[:110]
        with self._lock:
            sys.stdout.write("\r" + line.ljust(self._width))
            sys.stdout.flush()
            self._width = len(line)

    def finish(self) -> None:
        with self._lock:
            self._clear()


def _options(args) -> ApplyOptions:
    return ApplyOptions(champions=not args.no_champions, maps=not args.no_maps, lcu=not args.no_lcu)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="LOLAudio", description=f"{APP_TITLE} v{__version__}（命令行模式）")
    parser.add_argument("--game-root", help="英雄联盟安装目录（默认自动检测）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, help_text in (("apply", "替换语音"), ("check", "检查是否需要更新（不下载）")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("lang", choices=list(LANGUAGES), help=" / ".join(f"{c} {L.name}" for c, L in LANGUAGES.items()))
        p.add_argument("--no-champions", action="store_true", help="不替换英雄语音")
        p.add_argument("--no-maps", action="store_true", help="不替换播报员 / 地图语音")
        p.add_argument("--no-lcu", action="store_true", help="不替换客户端选人语音")
    sub.add_parser("restore", help="还原中文语音")
    sub.add_parser("status", help="查看当前状态")
    sub.add_parser("update", help="客户端更新后按上次的设置重新替换")
    args = parser.parse_args(argv)

    home = app_home()
    setup_logging(home, console=True)
    config = Config.load(home / "config.json")
    engine = VoiceEngine(config, home)
    if args.game_root:
        engine.set_game_root(args.game_root)
    rep = ConsoleReporter()
    signal.signal(signal.SIGINT, lambda *_: rep.cancel.cancel())
    try:
        if args.cmd == "status":
            st = engine.status()
            if st.game is None:
                print("未找到英雄联盟国服安装目录")
                return 1
            print(f"安装目录：{st.game.root}")
            print(f"客户端版本：{st.game.display_version}")
            if st.language:
                print(f"当前语音：{LANGUAGES[st.language].name}（替换时客户端版本 {st.applied_version}）")
                print(f"已替换文件：{st.applied}/{st.total}，选人语音：{st.lcu or '未替换'}")
                for r in st.reasons:
                    print(f"需要更新：{r}")
            else:
                print("当前语音：中文（未替换）")
            return 0
        if args.cmd == "apply":
            msg = engine.apply(args.lang, _options(args), rep)
        elif args.cmd == "check":
            msg = engine.check_updates(args.lang, _options(args), rep).message
        elif args.cmd == "restore":
            msg = engine.restore(rep)
        else:
            need, reason = engine.auto_check()
            if not need:
                msg = reason or "无需更新"
            else:
                print(f"需要更新：{reason}")
                msg = engine.apply_recorded(rep)
        rep.finish()
        print(msg)
        return 0
    except UserError as e:
        rep.finish()
        print(f"错误：{e}")
        return 1
    except CancelledError:
        rep.finish()
        print("已取消")
        return 130
