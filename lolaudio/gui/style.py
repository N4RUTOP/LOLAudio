"""海克斯科技风格的深色主题。"""
from __future__ import annotations

from pathlib import Path

from .icons import render_check

QSS = """
* { font-family: "Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif; }
QMainWindow, QDialog { background: #0A0F16; }
QWidget { color: #D5DCE4; font-size: 13px; }
QWidget#central { background: #0A0F16; }
QFrame#card { background: #101823; border: 1px solid #1D2A38; border-radius: 10px; }
QLabel { background: transparent; }
QLabel#appTitle { font-size: 20px; font-weight: 700; color: #F0E6D2; }
QLabel#appSubtitle { color: #7F8B99; }
QLabel#sectionTitle { color: #C8AA6E; font-weight: 700; }
QLabel#muted { color: #7F8B99; }
QLabel#statusLine { font-size: 15px; color: #F0E6D2; font-weight: 600; }
QLabel#stageLabel { color: #F0E6D2; }
QLineEdit, QSpinBox {
    background: #0A0F16; border: 1px solid #263445; border-radius: 6px; padding: 6px 8px;
    selection-background-color: #0AC8B9; selection-color: #06141A;
}
QLineEdit:focus, QSpinBox:focus { border-color: #C8AA6E; }
QLineEdit:read-only { color: #AEB8C4; }
QPushButton {
    background: #17212D; border: 1px solid #2A3A4C; border-radius: 6px; padding: 7px 14px; color: #D5DCE4;
}
QPushButton:hover { border-color: #C8AA6E; color: #F0E6D2; }
QPushButton:pressed { background: #111922; }
QPushButton:disabled { color: #4E5967; border-color: #1C2733; background: #121A23; }
QPushButton#primary {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #DCC089, stop:1 #B8975A);
    color: #0E141B; border: 1px solid #E6CD96; font-weight: 700; font-size: 14px; padding: 9px 26px;
}
QPushButton#primary:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #EBD3A0, stop:1 #C9A867);
}
QPushButton#primary:disabled { background: #3A3528; color: #6E6654; border-color: #4A4433; }
QPushButton#danger:hover { border-color: #E06C6C; color: #FFB4B4; }
QPushButton#lang {
    min-height: 48px; padding: 10px 16px; font-size: 14px; font-weight: 600;
    border: 2px solid #2A3A4C; border-radius: 8px; background: #121B26;
}
QPushButton#lang:checked { background: #0D2A2D; border: 2px solid #0AC8B9; color: #F0E6D2; }
QPushButton#lang:disabled { color: #5B6673; }
QPushButton#lang:checked:disabled { border-color: #1E5F5B; color: #8FA3A8; }
QPushButton#link { background: transparent; border: none; color: #0AC8B9; padding: 2px 4px; }
QPushButton#link:hover { color: #5FE3D8; text-decoration: underline; }
QCheckBox { spacing: 7px; background: transparent; }
QCheckBox::indicator {
    width: 16px; height: 16px; border-radius: 4px; border: 1px solid #3A4B5E; background: #0A0F16;
}
QCheckBox::indicator:hover { border-color: #C8AA6E; }
QCheckBox::indicator:checked { background: #0AC8B9; border-color: #0AC8B9; image: url("{CHECK}"); }
QCheckBox::indicator:checked:disabled { background: #1E5F5B; border-color: #1E5F5B; }
QCheckBox:disabled { color: #56616E; }
QProgressBar {
    background: #0A0F16; border: 1px solid #1D2A38; border-radius: 5px;
    min-height: 10px; max-height: 10px; color: transparent;
}
QProgressBar::chunk {
    border-radius: 4px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0AC8B9, stop:1 #C8AA6E);
}
QPlainTextEdit {
    background: #070B10; border: 1px solid #18222E; border-radius: 8px; padding: 6px; color: #AEB8C4;
    font-family: "Cascadia Mono", Consolas, "Microsoft YaHei UI"; font-size: 12px;
    selection-background-color: #1F4E57;
}
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px; }
QScrollBar::handle:vertical { background: #263445; border-radius: 4px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #34475C; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QToolTip { background: #101823; color: #D5DCE4; border: 1px solid #C8AA6E; padding: 4px 6px; }
QMenu { background: #101823; border: 1px solid #263445; padding: 4px; }
QMenu::item { padding: 6px 24px; border-radius: 4px; }
QMenu::item:selected { background: #1B2836; color: #F0E6D2; }
QMenu::separator { height: 1px; background: #263445; margin: 4px 8px; }
QMessageBox QLabel { color: #D5DCE4; }
"""


def build_stylesheet(asset_dir: Path) -> str:
    asset_dir.mkdir(parents=True, exist_ok=True)
    check = asset_dir / "check.png"
    if not check.exists():
        render_check(32).save(str(check), "PNG")
    return QSS.replace("{CHECK}", check.resolve().as_posix())
