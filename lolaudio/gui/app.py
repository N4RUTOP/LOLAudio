"""图形界面入口：单实例、主题、托盘。"""
from __future__ import annotations

import ctypes
import getpass
import logging
import sys

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from .. import APP_NAME, APP_TITLE, __version__
from ..config import Config, app_home
from ..engine import VoiceEngine
from ..logsetup import setup_logging
from .icons import app_icon
from .main_window import MainWindow
from .style import build_stylesheet

log = logging.getLogger(__name__)


class SingleInstance(QObject):
    """保证只运行一个实例；再次启动时唤起已运行的窗口。"""

    activated = Signal()

    def __init__(self, key: str) -> None:
        super().__init__()
        self.key = key
        self.server: QLocalServer | None = None

    def notify_existing(self) -> bool:
        sock = QLocalSocket()
        sock.connectToServer(self.key)
        if not sock.waitForConnected(400):
            return False
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(400)
        sock.disconnectFromServer()
        return True

    def listen(self) -> None:
        QLocalServer.removeServer(self.key)
        self.server = QLocalServer(self)
        self.server.newConnection.connect(self._on_connection)
        self.server.listen(self.key)

    def _on_connection(self) -> None:
        conn = self.server.nextPendingConnection()
        if conn is not None:
            conn.disconnected.connect(conn.deleteLater)
            self.activated.emit()

    def close(self) -> None:
        if self.server is not None:
            self.server.close()
            self.server = None


def run(argv: list[str]) -> int:
    start_hidden = "--minimized" in argv
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{APP_NAME}.App")
        except (AttributeError, OSError):
            pass
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_TITLE)
    app.setApplicationVersion(__version__)
    app.setQuitOnLastWindowClosed(False)

    instance = SingleInstance(f"{APP_NAME}-{getpass.getuser()}")
    if instance.notify_existing():
        return 0
    instance.listen()

    home = app_home()
    setup_logging(home)
    config = Config.load(home / "config.json")
    engine = VoiceEngine(config, home)
    app.setWindowIcon(app_icon())
    app.setStyleSheet(build_stylesheet(home / "ui"))

    window = MainWindow(engine, start_hidden=start_hidden)
    window.release_instance = instance.close
    instance.activated.connect(window.show_and_raise)
    if not start_hidden:
        window.show()
    code = app.exec()
    instance.close()
    return code
