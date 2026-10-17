"""后台任务线程与日志桥接。"""
from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QThread, Signal

from ..utils import CancelledError, CancelToken, Reporter, Throttle, UserError

log = logging.getLogger(__name__)


class _GuiReporter(Reporter):
    def __init__(self, thread: "TaskThread", cancel: CancelToken) -> None:
        super().__init__(cancel)
        self._thread = thread
        self._throttle = Throttle(0.1)

    def stage(self, title: str) -> None:
        self._thread.stage.emit(title)

    def progress(self, done: float, total: float, detail: str = "") -> None:
        if total <= 0:
            return
        if self._throttle.ready(force=done >= total):
            self._thread.progress.emit(min(float(done) / float(total), 1.0), detail)


class TaskThread(QThread):
    """在后台线程执行 fn(*args, rep=reporter)。"""

    stage = Signal(str)
    progress = Signal(float, str)
    succeeded = Signal(object)
    failed = Signal(str, str)     # 类型（cancelled / user / error），消息

    def __init__(self, name: str, fn, *args, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.name = name
        self.fn = fn
        self.args = args
        self.cancel_token = CancelToken()

    def cancel(self) -> None:
        self.cancel_token.cancel()

    def run(self) -> None:
        rep = _GuiReporter(self, self.cancel_token)
        try:
            result = self.fn(*self.args, rep=rep)
        except CancelledError:
            self.failed.emit("cancelled", "操作已取消")
        except UserError as e:
            log.warning("%s", e)
            self.failed.emit("user", str(e))
        except Exception as e:  # noqa: BLE001 - 任何异常都要反馈到界面
            log.exception("任务“%s”出错", self.name)
            self.failed.emit("error", f"{type(e).__name__}: {e}")
        else:
            self.succeeded.emit(result)


class _LogBridge(QObject):
    message = Signal(str, int)


class QtLogHandler(logging.Handler):
    """把日志转发到界面（可在任意线程调用）。"""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.bridge = _LogBridge()
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.bridge.message.emit(self.format(record), record.levelno)
        except Exception:  # noqa: BLE001
            pass
