"""运行时绘制的程序图标（无需额外的图片文件）。"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap

GOLD = QColor("#C8AA6E")
GOLD_LIGHT = QColor("#F0E6D2")
TEAL = QColor("#0AC8B9")
NAVY = QColor("#091220")
NAVY_LIGHT = QColor("#1E2F42")


def render_icon(size: int) -> QPixmap:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = float(size)
    cx = cy = s / 2

    # 六边形底板
    r = s * 0.47
    hexagon = QPainterPath()
    for i in range(6):
        a = math.radians(60 * i - 90)
        pt = QPointF(cx + r * math.cos(a), cy + r * math.sin(a))
        if i == 0:
            hexagon.moveTo(pt)
        else:
            hexagon.lineTo(pt)
    hexagon.closeSubpath()
    grad = QLinearGradient(0, 0, 0, s)
    grad.setColorAt(0, NAVY_LIGHT)
    grad.setColorAt(1, NAVY)
    p.fillPath(hexagon, grad)
    pen = QPen(GOLD)
    pen.setWidthF(max(1.0, s * 0.05))
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.drawPath(hexagon)

    # 喇叭
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(GOLD_LIGHT)
    x0, w, h = s * 0.22, s * 0.11, s * 0.17
    y0 = cy - h / 2
    speaker = QPainterPath()
    speaker.addRect(QRectF(x0, y0, w, h))
    cone = QPainterPath()
    cone.moveTo(x0 + w, y0)
    cone.lineTo(x0 + w + s * 0.15, y0 - s * 0.11)
    cone.lineTo(x0 + w + s * 0.15, y0 + h + s * 0.11)
    cone.lineTo(x0 + w, y0 + h)
    cone.closeSubpath()
    p.drawPath(speaker.united(cone))

    # 声波
    wave = QPen(TEAL)
    wave.setWidthF(max(1.3, s * 0.06))
    wave.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(wave)
    p.setBrush(Qt.BrushStyle.NoBrush)
    ox = x0 + w + s * 0.13
    for rr in (0.12, 0.21):
        rad = s * rr
        p.drawArc(QRectF(ox - rad, cy - rad, rad * 2, rad * 2), -48 * 16, 96 * 16)
    p.end()
    return pm


_ICON: QIcon | None = None


def app_icon() -> QIcon:
    global _ICON
    if _ICON is None:
        icon = QIcon()
        for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
            icon.addPixmap(render_icon(size))
        _ICON = icon
    return _ICON


def render_check(size: int = 32) -> QPixmap:
    """复选框选中时的对勾。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor("#06141A"))
    pen.setWidthF(size * 0.14)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    path = QPainterPath()
    path.moveTo(size * 0.24, size * 0.52)
    path.lineTo(size * 0.43, size * 0.70)
    path.lineTo(size * 0.77, size * 0.32)
    p.drawPath(path)
    p.end()
    return pm
