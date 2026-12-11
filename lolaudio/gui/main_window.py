"""主窗口。"""
from __future__ import annotations

import html
import logging
import os
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QFileDialog, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSystemTrayIcon,
                               QVBoxLayout, QWidget)

from .. import APP_TITLE, __version__, autostart
from ..constants import LANGUAGES
from ..engine import ApplyOptions, Status, UpdateCheck, VoiceEngine
from .icons import app_icon, render_icon
from .settings_dialog import SettingsDialog
from .workers import QtLogHandler, TaskThread

log = logging.getLogger(__name__)

AUTO_RETRY_SECONDS = 30 * 60
LANG_COLUMNS = 4
LEVEL_COLORS = {logging.WARNING: "#E3B341", logging.ERROR: "#F07178", logging.CRITICAL: "#F07178"}


def _card() -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame(objectName="card")
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(16, 14, 16, 14)
    lay.setSpacing(10)
    return frame, lay


def _title(text: str) -> QLabel:
    return QLabel(text, objectName="sectionTitle")


class MainWindow(QMainWindow):
    def __init__(self, engine: VoiceEngine, start_hidden: bool = False) -> None:
        super().__init__()
        self.engine = engine
        self.config = engine.config
        self.task: TaskThread | None = None
        self.task_auto = False
        self.release_instance = lambda: None   # 由 app.py 设置，以管理员身份重启前释放单实例锁
        self._auto_retry_at = 0.0
        self._quitting = False
        self._tray_hint_shown = start_hidden
        self._status: Status | None = None

        self.setWindowTitle(f"{APP_TITLE}  v{__version__}")
        self.setWindowIcon(app_icon())
        self.resize(900, 860)
        self.setMinimumSize(780, 660)
        self._build_ui()
        self._build_tray()
        self._attach_log()

        self.monitor = QTimer(self)
        self.monitor.timeout.connect(self._on_monitor_tick)
        self._restart_monitor()
        QTimer.singleShot(0, self._initial_load)

    # ================================================================ 界面
    def _build_ui(self) -> None:
        central = QWidget(objectName="central")
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(central)
        self.setCentralWidget(scroll)
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)
        root.addWidget(self._build_header())
        root.addWidget(self._build_game_card())
        root.addWidget(self._build_voice_card())
        root.addWidget(self._build_action_card())
        root.addWidget(self._build_log_card(), 1)
        root.addLayout(self._build_footer())

    def _build_header(self) -> QWidget:
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(12)
        icon = QLabel()
        icon.setPixmap(render_icon(48))
        lay.addWidget(icon)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(QLabel(APP_TITLE, objectName="appTitle"))
        col.addWidget(QLabel("把英雄、播报员与选人语音换成韩语 / 日语 / 英语等原声，文字界面保持中文",
                             objectName="appSubtitle"))
        lay.addLayout(col, 1)
        lay.addWidget(QLabel(f"v{__version__}", objectName="muted"), 0, Qt.AlignmentFlag.AlignTop)
        return w

    def _build_game_card(self) -> QFrame:
        frame, lay = _card()
        lay.addWidget(_title("游戏目录"))
        row = QHBoxLayout()
        self.game_edit = QLineEdit(readOnly=True)
        self.game_edit.setPlaceholderText("未找到英雄联盟国服客户端，请点击“浏览”选择安装目录")
        self.browse_btn = QPushButton("浏览…")
        self.browse_btn.clicked.connect(self.on_browse_game)
        self.detect_btn = QPushButton("自动检测")
        self.detect_btn.clicked.connect(self.on_detect_game)
        row.addWidget(self.game_edit, 1)
        row.addWidget(self.browse_btn)
        row.addWidget(self.detect_btn)
        lay.addLayout(row)
        self.game_info = QLabel(objectName="muted")
        lay.addWidget(self.game_info)
        return frame

    def _build_voice_card(self) -> QFrame:
        frame, lay = _card()
        lay.setSpacing(16)
        lay.addWidget(_title("选择语音"))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(12)
        for column in range(LANG_COLUMNS):
            grid.setColumnStretch(column, 1)
        self.lang_group = QButtonGroup(self)
        self.lang_group.setExclusive(True)
        self.lang_buttons: dict[str, QPushButton] = {}
        for i, (code, lang) in enumerate(LANGUAGES.items()):
            btn = QPushButton(f"{lang.name}\n{lang.native}", frame, objectName="lang")
            btn.ensurePolished()
            btn.setCheckable(True)
            # 多行文字的默认最小宽度偏大，由等宽网格分配实际宽度。
            btn.setMinimumWidth(1)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setChecked(code == self.config.language)
            btn.clicked.connect(lambda _=False, c=code: self.on_language(c))
            self.lang_group.addButton(btn)
            self.lang_buttons[code] = btn
            grid.addWidget(btn, i // LANG_COLUMNS, i % LANG_COLUMNS)
        lay.addLayout(grid)

        row = QHBoxLayout()
        row.setSpacing(18)
        row.addWidget(QLabel("替换内容", objectName="muted"))
        self.chk_champions = QCheckBox("英雄语音")
        self.chk_maps = QCheckBox("播报员 / 地图语音（含云顶之弈）")
        self.chk_lcu = QCheckBox("客户端选人语音")
        self.chk_champions.setToolTip("英雄台词、技能语音（Champions 目录下的语音包）")
        self.chk_maps.setToolTip("峡谷、大乱斗、斗魂竞技场、云顶之弈等的播报员语音（Maps 目录下的语音包）")
        self.chk_lcu.setToolTip("客户端选择、禁用英雄时的台词（需要客户端关闭时才能替换）")
        for chk, attr in ((self.chk_champions, "replace_champions"), (self.chk_maps, "replace_maps"),
                          (self.chk_lcu, "replace_lcu")):
            chk.setChecked(getattr(self.config, attr))
            chk.toggled.connect(lambda v, a=attr: self._set_config(a, v))
            row.addWidget(chk)
        row.addStretch(1)
        lay.addLayout(row)
        return frame

    def _build_action_card(self) -> QFrame:
        frame, lay = _card()
        self.status_line = QLabel(objectName="statusLine")
        self.status_line.setTextFormat(Qt.TextFormat.RichText)
        self.status_detail = QLabel(objectName="muted")
        self.status_detail.setWordWrap(True)
        lay.addWidget(self.status_line)
        lay.addWidget(self.status_detail)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.apply_btn = QPushButton("应用语音", objectName="primary")
        self.apply_btn.clicked.connect(self.on_apply)
        self.check_btn = QPushButton("检查更新")
        self.check_btn.clicked.connect(self.on_check)
        self.restore_btn = QPushButton("还原中文语音", objectName="danger")
        self.restore_btn.clicked.connect(self.on_restore)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.clicked.connect(self.on_cancel)
        self.cancel_btn.hide()
        row.addWidget(self.apply_btn)
        row.addWidget(self.check_btn)
        row.addWidget(self.restore_btn)
        row.addStretch(1)
        row.addWidget(self.cancel_btn)
        lay.addLayout(row)

        self.stage_label = QLabel("就绪", objectName="stageLabel")
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.detail_label = QLabel(objectName="muted")
        lay.addWidget(self.stage_label)
        lay.addWidget(self.progress)
        lay.addWidget(self.detail_label)
        return frame

    def _build_log_card(self) -> QFrame:
        frame, lay = _card()
        head = QHBoxLayout()
        head.addWidget(_title("运行日志"))
        head.addStretch(1)
        open_logs = QPushButton("打开日志文件夹", objectName="link")
        open_logs.clicked.connect(lambda: self._open_path(self.engine.home / "logs"))
        head.addWidget(open_logs)
        lay.addLayout(head)
        self.log_view = QPlainTextEdit(readOnly=True)
        self.log_view.setMaximumBlockCount(3000)
        lay.addWidget(self.log_view, 1)
        return frame

    def _build_footer(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(18)
        self.chk_auto = QCheckBox("客户端更新后自动重新替换")
        self.chk_auto.setToolTip("后台定时检测：客户端更新或修复导致语音变回中文时，自动下载对应版本并重新替换")
        self.chk_auto.setChecked(self.config.auto_update)
        self.chk_auto.toggled.connect(self.on_auto_update)
        self.chk_autostart = QCheckBox("开机自动启动（最小化到托盘）")
        self.chk_autostart.setChecked(autostart.is_enabled())
        self.chk_autostart.toggled.connect(self.on_autostart)
        row.addWidget(self.chk_auto)
        row.addWidget(self.chk_autostart)
        row.addStretch(1)
        data_btn = QPushButton("打开数据目录")
        data_btn.clicked.connect(lambda: self._open_path(self.engine.storage_dir))
        self.settings_btn = QPushButton("设置")
        self.settings_btn.clicked.connect(self.on_settings)
        row.addWidget(data_btn)
        row.addWidget(self.settings_btn)
        return row

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(app_icon(), self)
        menu = QMenu(self)
        menu.addAction("显示主界面", self.show_and_raise)
        menu.addAction("立即检查并更新语音", self.on_tray_check)
        menu.addSeparator()
        menu.addAction("退出", self.quit_app)
        self.tray.setContextMenu(menu)
        self.tray.setToolTip(APP_TITLE)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _attach_log(self) -> None:
        self.log_handler = QtLogHandler()
        self.log_handler.bridge.message.connect(self._append_log)
        logging.getLogger().addHandler(self.log_handler)

    def _detach_log(self) -> None:
        logging.getLogger().removeHandler(self.log_handler)

    # ================================================================ 状态显示
    def _initial_load(self) -> None:
        log.info("%s v%s 已启动，数据目录：%s", APP_TITLE, __version__, self.engine.storage_dir)
        self.refresh_status()
        self.apply_btn.setFocus()
        game = self._status.game if self._status else None
        if game is None:
            log.warning("未自动找到英雄联盟国服安装目录，请点击“浏览”手动选择")
        elif not self.config.game_root:
            self.config.game_root = str(game.root)
            self.config.save()
        if self.config.auto_update:
            QTimer.singleShot(4000, self._on_monitor_tick)

    def refresh_status(self) -> None:
        if self.task is not None:   # 任务进行中，状态正在变化，结束后再刷新
            return
        try:
            st = self.engine.status()
        except Exception:  # noqa: BLE001
            log.exception("读取状态失败")
            return
        self._status = st
        self._render_status(st)

    def _render_status(self, st: Status) -> None:
        game = st.game
        if game is None:
            self.game_edit.clear()
            self.game_info.setText("")
            self._set_status_line("#7F8B99", "未找到英雄联盟国服客户端", "请点击“浏览”选择安装目录（包含 Game 文件夹的目录）")
        else:
            self.game_edit.setText(str(game.root))
            n = len(game.voice_files())
            self.game_info.setText(f"客户端版本 {game.display_version}  ·  中文语音包 {n} 个"
                                   + ("" if game.lcu_wad_rel else "  ·  未找到客户端选人语音文件"))
            if not st.language:
                self._set_status_line("#7F8B99", "当前语音：中文（未替换）", "选择语音后点击“应用”，首次会从 Riot 官方 CDN 下载语音包")
            else:
                name = LANGUAGES[st.language].name
                lcu = {"applied": "选人语音已替换", "reverted": "选人语音已被还原", "pending": "选人语音等待客户端关闭后替换"}.get(st.lcu, "")
                when = st.applied_at.replace("T", " ")[:16]
                base = f"{st.applied}/{st.total} 个语音包已替换" + (f" · {lcu}" if lcu else "") + (f" · 上次替换 {when}" if when else "")
                if st.needs_update:
                    self._set_status_line("#E3B341", f"当前语音：{name} · 需要更新", "；".join(st.reasons) + "\n" + base)
                else:
                    extra = "" if st.exact else " · 官方暂无完全一致的版本，部分语音可能保留中文"
                    self._set_status_line("#0AC8B9", f"当前语音：{name} · 已是最新", base + extra)
        self._update_apply_text()
        self._update_enabled()
        tip = APP_TITLE
        if st.language:
            tip += f"\n当前语音：{LANGUAGES[st.language].name}" + ("（需要更新）" if st.needs_update else "")
        self.tray.setToolTip(tip)

    def _set_status_line(self, color: str, text: str, detail: str) -> None:
        self.status_line.setText(f'<span style="color:{color}">●</span>&nbsp; {html.escape(text)}')
        self.status_detail.setText(detail)

    def _update_apply_text(self) -> None:
        name = LANGUAGES[self.config.language].name
        st = self._status
        if st and st.language == self.config.language:
            text = f"更新{name}语音" if st.needs_update else f"重新应用{name}语音"
        elif st and st.language:
            text = f"切换为{name}语音"
        else:
            text = f"应用{name}语音"
        self.apply_btn.setText(text)

    def _update_enabled(self) -> None:
        busy = self.task is not None
        has_game = bool(self._status and self._status.game)
        for btn in self.lang_buttons.values():
            btn.setEnabled(not busy)
        for w in (self.chk_champions, self.chk_maps, self.chk_lcu, self.browse_btn, self.detect_btn,
                  self.settings_btn):
            w.setEnabled(not busy)
        self.apply_btn.setEnabled(not busy and has_game)
        self.check_btn.setEnabled(not busy and has_game)
        self.restore_btn.setEnabled(not busy and has_game and bool(self._status and self._status.language))
        self.cancel_btn.setVisible(busy)

    def _append_log(self, text: str, level: int) -> None:
        color = LEVEL_COLORS.get(level)
        safe = html.escape(text).replace("\n", "<br>")
        self.log_view.appendHtml(f'<span style="color:{color}">{safe}</span>' if color else safe)

    # ================================================================ 操作
    def _set_config(self, attr: str, value) -> None:
        setattr(self.config, attr, value)
        self.config.save()

    def on_language(self, code: str) -> None:
        self._set_config("language", code)
        self._update_apply_text()

    def current_options(self) -> ApplyOptions:
        return ApplyOptions(self.chk_champions.isChecked(), self.chk_maps.isChecked(), self.chk_lcu.isChecked())

    def on_browse_game(self) -> None:
        start = self.game_edit.text() or "C:\\"
        path = QFileDialog.getExistingDirectory(self, "选择英雄联盟安装目录（包含 Game 文件夹）", start)
        if not path:
            return
        try:
            game = self.engine.set_game_root(path)
        except Exception as e:  # noqa: BLE001
            QMessageBox.warning(self, "目录无效", str(e))
            return
        log.info("已选择游戏目录：%s", game.root)
        self.refresh_status()

    def on_detect_game(self) -> None:
        self.config.game_root = ""
        game = self.engine.detect_game(refresh=True)
        if game:
            self.config.game_root = str(game.root)
            log.info("检测到游戏目录：%s", game.root)
        else:
            log.warning("没有检测到英雄联盟国服安装目录")
        self.config.save()
        self.refresh_status()

    def on_apply(self) -> None:
        if not self._accept_disclaimer():
            return
        opts = self.current_options()
        if not opts.any():
            QMessageBox.information(self, APP_TITLE, "请至少勾选一项替换内容")
            return
        self._start_task("apply", self.engine.apply, self.config.language, opts)

    def on_check(self) -> None:
        self._start_task("check", self.engine.check_updates, self.config.language, self.current_options())

    def on_restore(self) -> None:
        if QMessageBox.question(self, "还原中文语音", "确定要把已替换的语音全部还原为中文吗？") \
                != QMessageBox.StandardButton.Yes:
            return
        self._start_task("restore", self.engine.restore)

    def on_cancel(self) -> None:
        if self.task is not None:
            self.task.cancel()
            self.stage_label.setText("正在取消……")

    def on_tray_check(self) -> None:
        if self.task is not None:
            self.tray.showMessage(APP_TITLE, "已有任务正在进行", QSystemTrayIcon.MessageIcon.Information, 3000)
            return
        st = self.engine.status()
        if not st.language:
            self.show_and_raise()
            return
        self._auto_retry_at = 0
        self._start_task("apply", self.engine.apply_recorded, auto=True)

    def on_auto_update(self, value: bool) -> None:
        self._set_config("auto_update", value)
        self._restart_monitor()

    def on_autostart(self, value: bool) -> None:
        try:
            autostart.set_enabled(value)
        except OSError as e:
            QMessageBox.warning(self, APP_TITLE, f"设置开机启动失败：{e}")
            self.chk_autostart.blockSignals(True)
            self.chk_autostart.setChecked(autostart.is_enabled())
            self.chk_autostart.blockSignals(False)

    def on_settings(self) -> None:
        dlg = SettingsDialog(self.engine, self)
        if dlg.exec() != SettingsDialog.DialogCode.Accepted:
            return
        values = dlg.values()
        new_storage = values.pop("storage_dir")
        proxy_changed = values["proxy"] != self.config.proxy
        for k, v in values.items():
            setattr(self.config, k, v)
        self.config.save()
        if proxy_changed:
            self.engine.reset_network()
        self._restart_monitor()
        if os.path.normcase(os.path.abspath(new_storage or str(self.engine.home))) != \
                os.path.normcase(os.path.abspath(self.engine.storage_dir)):
            self._start_task("storage", self.engine.move_storage, new_storage)

    # ================================================================ 后台任务
    def _start_task(self, name: str, fn, *args, auto: bool = False) -> bool:
        if self.task is not None:
            return False
        task = TaskThread(name, fn, *args, parent=self)
        task.stage.connect(self._on_stage)
        task.progress.connect(self._on_progress)
        task.succeeded.connect(lambda result, n=name: self._on_task_ok(n, result))
        task.failed.connect(lambda kind, msg, n=name: self._on_task_failed(n, kind, msg))
        task.finished.connect(self._on_task_finished)
        self.task = task
        self.task_auto = auto
        self.progress.setValue(0)
        self.detail_label.clear()
        self.stage_label.setText("准备中……")
        self._update_enabled()
        task.start()
        return True

    def _on_stage(self, title: str) -> None:
        self.stage_label.setText(title)
        self.progress.setValue(0)
        self.detail_label.clear()

    def _on_progress(self, fraction: float, detail: str) -> None:
        self.progress.setValue(int(fraction * 1000))
        self.detail_label.setText(f"{fraction * 100:.1f}%  {detail}" if detail else f"{fraction * 100:.1f}%")

    def _on_task_ok(self, name: str, result) -> None:
        self.progress.setValue(1000)
        if name == "check" and isinstance(result, UpdateCheck):
            self.stage_label.setText("检查完成")
            self.detail_label.setText("")
            log.info(result.message.replace("\n", "；"))
            if result.outdated or result.lcu_outdated:
                box = QMessageBox.question(self, "检查更新", result.message + "\n\n是否立即更新？")
                if box == QMessageBox.StandardButton.Yes:
                    QTimer.singleShot(0, self.on_apply)
            else:
                QMessageBox.information(self, "检查更新", result.message)
            return
        text = str(result)
        self.stage_label.setText("完成")
        self.detail_label.setText(text.splitlines()[0] if text else "")
        if self.task_auto or not self.isVisible():
            self.tray.showMessage(APP_TITLE, text, QSystemTrayIcon.MessageIcon.Information, 6000)
        else:
            QMessageBox.information(self, "完成", text)

    def _on_task_failed(self, name: str, kind: str, message: str) -> None:
        if kind == "cancelled":
            log.info("操作已取消")
            self.stage_label.setText("已取消")
            return
        self.stage_label.setText("失败")
        self.detail_label.setText(message.splitlines()[0])
        if kind == "error":
            message = f"发生错误：{message}\n\n详细信息已写入日志文件。"
        if self.task_auto:
            self._auto_retry_at = time.time() + AUTO_RETRY_SECONDS
            self.tray.showMessage(f"{APP_TITLE} - 自动更新失败", message, QSystemTrayIcon.MessageIcon.Warning, 8000)
            return
        if "管理员" in message and not autostart.is_admin():
            box = QMessageBox.question(self, "需要管理员权限", message + "\n\n是否以管理员身份重新启动本程序？")
            if box == QMessageBox.StandardButton.Yes:
                self._relaunch_as_admin()
            return
        QMessageBox.warning(self, "操作失败", message)

    def _on_task_finished(self) -> None:
        task, self.task = self.task, None
        if task is not None:
            task.deleteLater()
        self.task_auto = False
        self.refresh_status()

    # ================================================================ 后台检测
    def _restart_monitor(self) -> None:
        self.monitor.stop()
        if self.config.auto_update:
            self.monitor.start(self.config.check_interval * 1000)

    def _on_monitor_tick(self) -> None:
        if self.task is not None or not self.config.auto_update or self._quitting:
            return
        if time.time() < self._auto_retry_at:
            return
        try:
            need, reason = self.engine.auto_check()
        except Exception:  # noqa: BLE001
            log.exception("后台检测失败")
            return
        if need:
            log.info("检测到需要更新：%s，开始自动重新替换", reason)
            self._start_task("apply", self.engine.apply_recorded, auto=True)
        else:
            if reason:
                log.debug(reason)
            if self.isVisible():
                self.refresh_status()

    # ================================================================ 窗口与托盘
    def _accept_disclaimer(self) -> bool:
        if self.config.accepted_disclaimer:
            return True
        box = QMessageBox(self)
        box.setWindowTitle("使用须知")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText("本工具通过替换游戏目录中的语音包来更换语音。")
        box.setInformativeText(
            "· 语音包取自 Riot 官方 CDN，只替换语音，不修改文字和游戏程序。\n"
            "· 修改客户端文件可能违反《英雄联盟》用户协议，存在一定风险（包括但不限于账号处罚），"
            "请自行评估并承担风险。\n"
            "· 可随时一键还原中文语音，也可以在 WeGame / 客户端中使用“修复”恢复。")
        ok = box.addButton("我已了解，继续", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is ok:
            self._set_config("accepted_disclaimer", True)
            return True
        return False

    def show_and_raise(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self.refresh_status()

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_and_raise()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._quitting:
            event.accept()
            return
        event.ignore()
        if self.config.minimize_to_tray and QSystemTrayIcon.isSystemTrayAvailable():
            self.hide()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray.showMessage(APP_TITLE, "程序已最小化到系统托盘，将在后台检测客户端更新。",
                                      QSystemTrayIcon.MessageIcon.Information, 4000)
            return
        self.quit_app()

    def quit_app(self) -> None:
        if self.task is not None:
            if QMessageBox.question(self, "退出", "有任务正在进行，确定要取消并退出吗？") \
                    != QMessageBox.StandardButton.Yes:
                return
            self.task.cancel()
            self.task.wait(20000)
        self._quitting = True
        self.monitor.stop()
        self.tray.hide()
        self._detach_log()
        QApplication.quit()

    def _relaunch_as_admin(self) -> None:
        self.release_instance()
        if autostart.relaunch_as_admin([]):
            self._quitting = True
            self.tray.hide()
            self._detach_log()
            QApplication.quit()
        else:
            QMessageBox.warning(self, APP_TITLE, "无法以管理员身份启动，请右键程序选择“以管理员身份运行”。")

    @staticmethod
    def _open_path(path) -> None:
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)  # type: ignore[attr-defined]
        except OSError as e:
            log.warning("无法打开 %s：%s", path, e)
