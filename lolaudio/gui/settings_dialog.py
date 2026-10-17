"""设置对话框。"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox,
                               QVBoxLayout, QWidget)

from ..engine import VoiceEngine
from ..utils import fmt_size


class SettingsDialog(QDialog):
    def __init__(self, engine: VoiceEngine, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.engine = engine
        cfg = engine.config
        self.setWindowTitle("设置")
        self.setMinimumWidth(620)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)

        card = QFrame(objectName="card")
        form = QFormLayout(card)
        form.setContentsMargins(16, 14, 16, 14)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.storage = QLineEdit(cfg.storage_dir or str(engine.home))
        browse = QPushButton("浏览…")
        browse.clicked.connect(self._browse_storage)
        row = QHBoxLayout()
        row.addWidget(self.storage, 1)
        row.addWidget(browse)
        form.addRow("数据目录", row)
        hint = QLabel("用于保存下载缓存与原文件备份。放在游戏所在的磁盘上时，替换与还原几乎瞬间完成。",
                      objectName="muted")
        hint.setWordWrap(True)
        form.addRow("", hint)

        self.keep_cache = QCheckBox("保留下载缓存（约 4 GB，客户端更新后只需下载变化的部分）")
        self.keep_cache.setChecked(cfg.keep_cache)
        form.addRow("缓存", self.keep_cache)
        self.keep_backup = QCheckBox("替换前备份原始中文语音（关闭后，还原时需要重新下载）")
        self.keep_backup.setChecked(cfg.keep_backup)
        form.addRow("备份", self.keep_backup)
        self.tray = QCheckBox("关闭窗口时最小化到系统托盘，继续在后台检测客户端更新")
        self.tray.setChecked(cfg.minimize_to_tray)
        form.addRow("托盘", self.tray)

        self.interval = QSpinBox()
        self.interval.setRange(15, 3600)
        self.interval.setSuffix(" 秒")
        self.interval.setValue(cfg.check_interval)
        form.addRow("检测间隔", self.interval)
        self.workers = QSpinBox()
        self.workers.setRange(1, 32)
        self.workers.setValue(cfg.download_workers)
        form.addRow("下载线程", self.workers)
        self.proxy = QLineEdit(cfg.proxy)
        self.proxy.setPlaceholderText("例如 http://127.0.0.1:7890，留空则使用系统代理")
        form.addRow("代理服务器", self.proxy)
        self.manifest = QLineEdit(cfg.custom_manifest_url)
        self.manifest.setPlaceholderText("留空自动匹配客户端版本（高级选项，一般无需填写）")
        form.addRow("资源清单", self.manifest)
        root.addWidget(card)

        usage_card = QFrame(objectName="card")
        ul = QHBoxLayout(usage_card)
        ul.setContentsMargins(16, 10, 16, 10)
        self.usage = QLabel(objectName="muted")
        ul.addWidget(self.usage, 1)
        open_btn = QPushButton("打开数据目录")
        open_btn.clicked.connect(lambda: self._open(self.engine.storage_dir))
        clear_btn = QPushButton("清理下载缓存", objectName="danger")
        clear_btn.clicked.connect(self._clear_cache)
        ul.addWidget(open_btn)
        ul.addWidget(clear_btn)
        root.addWidget(usage_card)
        self._update_usage()

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _browse_storage(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择数据目录", self.storage.text())
        if d:
            self.storage.setText(os.path.normpath(d))

    def _update_usage(self) -> None:
        u = self.engine.storage_usage()
        self.usage.setText(f"当前占用：下载缓存 {fmt_size(u['cache'])} · 原文件备份 {fmt_size(u['backup'])}")

    def _clear_cache(self) -> None:
        if QMessageBox.question(self, "清理缓存", "删除下载缓存后，下次更新需要重新下载变化的文件。\n"
                                "（不会影响已替换的语音和备份）确定要清理吗？") != QMessageBox.StandardButton.Yes:
            return
        size = self.engine.clear_cache()
        self._update_usage()
        QMessageBox.information(self, "清理缓存", f"已释放 {fmt_size(size)}")

    @staticmethod
    def _open(path) -> None:
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)  # type: ignore[attr-defined]
        except OSError:
            pass

    def values(self) -> dict:
        storage = os.path.normpath(self.storage.text().strip()) if self.storage.text().strip() else ""
        if storage and os.path.normcase(os.path.abspath(storage)) == os.path.normcase(os.path.abspath(self.engine.home)):
            storage = ""
        return {
            "storage_dir": storage,
            "keep_cache": self.keep_cache.isChecked(),
            "keep_backup": self.keep_backup.isChecked(),
            "minimize_to_tray": self.tray.isChecked(),
            "check_interval": self.interval.value(),
            "download_workers": self.workers.value(),
            "proxy": self.proxy.text().strip(),
            "custom_manifest_url": self.manifest.text().strip(),
        }
