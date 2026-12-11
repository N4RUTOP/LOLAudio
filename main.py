"""LOL 国服语音替换工具 - 程序入口。

    python main.py                 启动图形界面
    python main.py --minimized     启动并最小化到托盘（开机自启使用）
    python main.py apply ko_KR     命令行替换为韩语（ja_JP 日语 / en_US 英语）
    python main.py restore         命令行还原中文语音
    python main.py status          查看状态
    python main.py update          客户端更新后按上次设置重新替换
"""
from __future__ import annotations

import sys

CLI_COMMANDS = {"apply", "check", "restore", "status", "update", "-h", "--help"}


def _attach_console() -> None:
    """打包成窗口程序后，从命令行调用时把输出接到父控制台。"""
    if getattr(sys, "frozen", False) and sys.platform == "win32":
        import ctypes
        import os
        if ctypes.windll.kernel32.AttachConsole(-1):
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
            sys.stderr = sys.stdout
        # 单文件启动器可能继承重定向输出；其默认编码不一定支持中文。
        for name in ("stdout", "stderr"):
            stream = getattr(sys, name)
            if stream is None:
                setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
            elif hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")


def main() -> int:
    args = sys.argv[1:]
    if any(a in CLI_COMMANDS for a in args):
        _attach_console()
        from lolaudio.cli import main as cli_main
        return cli_main(args)
    from lolaudio.gui.app import run
    return run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
