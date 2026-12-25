"""Shared HiDPI character portrait & team-strip pixmap caches (used by EndgameTab and CharacterCodeTab)."""

from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QIcon, QPainter, QPen, QPixmap

from src.coco.endgame.characters import Elements, ROVER

HEAD_FOLDER = Path('assets') / 'char_heads'
HEAD_SIZE = 56
TEAM_HEAD_SIZE = 32
TEAM_HEAD_GAP = 2

ELEMENT_COLORS = {
    Elements.SPECTRO: '#B8860B',  # darkened slightly for >= 3.3:1 contrast with white text
    Elements.WIND: '#2FA67A',
    Elements.HAVOC: '#B4306A',
    Elements.ELECTRIC: '#8457E0',
}
ROVER_BADGES = {Elements.SPECTRO: '光', Elements.WIND: '风', Elements.HAVOC: '暗', Elements.ELECTRIC: '雷'}

_pixmap_cache = {}
_icon_cache = {}
_dimmed_cache = {}


def screen_ratio(widget=None):
    """Return the highest DPR across active screens and the target widget (at least 1.0)."""
    ratio = 1.0
    app = QGuiApplication.instance()
    if app is not None:
        ratio = max(ratio, float(app.devicePixelRatio()))
    if widget is not None:
        ratio = max(ratio, float(widget.devicePixelRatioF()))
    return ratio


def _draw_rover_badge(pixmap, size, form):
    diameter = max(12.0, size * 0.42)
    rect = QRectF(size - diameter, size - diameter, diameter, diameter).adjusted(0.5, 0.5, -0.5, -0.5)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    painter.setPen(QPen(QColor('white'), max(1.0, size / 40)))
    painter.setBrush(QColor(ELEMENT_COLORS[form]))
    painter.drawEllipse(rect)
    font = painter.font()
    font.setPixelSize(max(8, round(diameter * 0.6)))
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, ROVER_BADGES[form])
    painter.end()


def head_pixmap(class_name, size=HEAD_SIZE, ratio=1.0, rover_form=None):
    key = (class_name, size, round(ratio, 3), rover_form)
    cached = _pixmap_cache.get(key)
    if cached is not None:
        return cached
    physical = max(1, round(size * ratio))
    source = QPixmap(str(HEAD_FOLDER / f'{class_name}.png'))
    if source.isNull():
        pixmap = QPixmap(physical, physical)
        pixmap.fill(Qt.GlobalColor.gray)
    else:
        pixmap = source.scaled(physical, physical, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
    pixmap.setDevicePixelRatio(ratio)
    if rover_form in ROVER_BADGES:
        _draw_rover_badge(pixmap, size, rover_form)
    _pixmap_cache[key] = pixmap
    return pixmap


def dimmed(pixmap, opacity=0.3):
    key = (pixmap.cacheKey(), round(opacity, 3), round(pixmap.devicePixelRatio(), 3))
    cached = _dimmed_cache.get(key)
    if cached is not None:
        return cached
    result = QPixmap(pixmap.size())
    result.setDevicePixelRatio(pixmap.devicePixelRatio())
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    painter.setOpacity(opacity)
    painter.drawPixmap(QPointF(0, 0), pixmap)
    painter.end()
    _dimmed_cache[key] = result
    return result


def team_strip(members, rover_form=None, ratio=1.0, size=TEAM_HEAD_SIZE):
    width = size * 3 + TEAM_HEAD_GAP * 2
    strip = QPixmap(max(1, round(width * ratio)), max(1, round(size * ratio)))
    strip.setDevicePixelRatio(ratio)
    strip.fill(Qt.GlobalColor.transparent)
    painter = QPainter(strip)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    for index, name in enumerate(members):
        head = head_pixmap(name, size, ratio, rover_form if name == ROVER else None)
        painter.drawPixmap(QPointF(index * (size + TEAM_HEAD_GAP), 0), head)
    painter.end()
    return strip


def team_icon(members, rover_form=None, ratio=1.0, size=TEAM_HEAD_SIZE):
    key = (tuple(members), rover_form, round(ratio, 3), size)
    cached = _icon_cache.get(key)
    if cached is None:
        cached = _icon_cache[key] = QIcon(team_strip(members, rover_form, ratio, size))
    return cached
