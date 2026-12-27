"""Application icon drawn with QPainter (tray, taskbar and window icon).

The icon is generated at runtime so the app ships without binary assets.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap


def app_icon(accent: str = "#5E6AD2") -> QIcon:
    """Return a rounded accent tile with two opposing forwarding arrows."""
    result = QIcon()
    color = QColor(accent)
    for size in (16, 20, 24, 32, 48, 64, 128, 256):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawRoundedRect(0, 0, size, size, size * 0.24, size * 0.24)

        pen = QPen(QColor("#FFFFFF"))
        pen.setWidthF(max(1.2, size * 0.075))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)

        # Top arrow points right, bottom arrow points left: exchange / forwarding.
        y_top = size * 0.35
        p.drawLine(QPointF(size * 0.21, y_top), QPointF(size * 0.74, y_top))
        p.drawLine(QPointF(size * 0.74, y_top), QPointF(size * 0.60, size * 0.22))
        p.drawLine(QPointF(size * 0.74, y_top), QPointF(size * 0.60, size * 0.48))

        y_bottom = size * 0.65
        p.drawLine(QPointF(size * 0.79, y_bottom), QPointF(size * 0.26, y_bottom))
        p.drawLine(QPointF(size * 0.26, y_bottom), QPointF(size * 0.40, size * 0.52))
        p.drawLine(QPointF(size * 0.26, y_bottom), QPointF(size * 0.40, size * 0.78))
        p.end()
        result.addPixmap(pm)
    return result
