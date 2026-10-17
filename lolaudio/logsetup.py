"""日志配置：写入 data/logs/lolaudio.log（自动轮转）。"""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


def setup_logging(home: Path, console: bool = False) -> Path:
    logdir = Path(home) / "logs"
    logdir.mkdir(parents=True, exist_ok=True)
    logfile = logdir / "lolaudio.log"
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    for h in list(root.handlers):
        root.removeHandler(h)
    fh = RotatingFileHandler(logfile, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    root.addHandler(fh)
    if console:
        sh = logging.StreamHandler(sys.stdout)
        sh.setLevel(logging.INFO)
        sh.setFormatter(logging.Formatter("%(message)s"))
        root.addHandler(sh)
    for noisy in ("urllib3", "requests", "PySide6"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return logfile
