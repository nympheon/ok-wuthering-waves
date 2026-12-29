"""角色箭头: 照游戏大地图上的画, 一样大, 光晕比原版稍亮。

形状朝右, 原点是角色站的地方, 单位是 1440p 画面的像素; 是照十来张大地图截图对齐叠出来的高清图描的。
"""
from functools import lru_cache
from typing import NamedTuple

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QLinearGradient, QPainterPath, QPen, QPolygonF


def _shape(*half):
    """上半边的点 -> 上下对称的一圈; 头尾两个点在中线上。"""
    return QPolygonF([QPointF(x, y) for x, y in half] + [QPointF(x, -y) for x, y in half[-2:0:-1]])


BODY = _shape((34.8, 0), (-27.6, -28.6), (-19.5, -7.9), (-20.4, -19.75), (-10, 0))
FOLD = _shape((-5.75, 0), (-17.1, -15.4), (-20.4, -19.75), (-10, 0))  # 尾巴凹进去那道暗边
CORE = _shape((15.5, 0), (-17.25, -15.6), (-6, 0))
BRIGHT = _shape((7.4, 0), (-17, -15.25), (-6, 0))  # 芯里更亮的那半
GLOW_HALF, GLOW_BLUR, GLOW_GAIN, GLOW_MOST = 64, 7.5, 2.0, .93  # 光晕的图从正中往外多大; 抹开多宽、多浓、最浓多不透明


class Look(NamedTuple):
    body: tuple  # 从尾到尖的渐变 (位置, 颜色)
    fold: str
    seam: QColor  # 芯和身子之间那条细线
    core: str
    bright: str
    glow: str
    strength: float  # 光晕有多浓


GOLD = Look(((0, '#F8EC58'), (.2, '#F6E651'), (.45, '#EED447'), (.72, '#EED346'), (.9, '#F6E551'), (1, '#FBEF5C')),
            '#DEB507', QColor(226, 168, 48, 130), '#F0E9A9', '#FFFCE3', '#E8B400', 1)
GREY = Look(((0, '#B9BDC3'), (.45, '#9A9FA6'), (.72, '#9A9FA6'), (1, '#BCC0C6')),
            '#6E737A', QColor(96, 101, 108, 130), '#C9CCD1', '#DFE1E4', '#4A4E55', .7)  # 位置暂时读不到


@lru_cache(maxsize=None)
def _glow(color, strength):
    """身子抹开成的光晕, 正中是原点, 1 个像素画成 2 个。"""
    mask = np.zeros((4 * GLOW_HALF, 4 * GLOW_HALF), np.float32)
    points = np.array([[(point.x() + GLOW_HALF) * 2, (point.y() + GLOW_HALF) * 2] for point in BODY])
    cv2.fillPoly(mask, [np.round(points * 16).astype(np.int32)], 1, cv2.LINE_AA, 4)
    alpha = np.minimum(cv2.GaussianBlur(mask, (0, 0), GLOW_BLUR * 2) * GLOW_GAIN, GLOW_MOST) * strength
    color = QColor(color)
    pixels = np.dstack([alpha * value for value in (color.blue(), color.green(), color.red(), 255)])
    pixels = np.ascontiguousarray(pixels.round().astype(np.uint8))
    return QImage(pixels.data, pixels.shape[1], pixels.shape[0], pixels.shape[1] * 4,
                  QImage.Format.Format_ARGB32_Premultiplied).copy()


def draw_player(painter, center, scale, heading, stale=False):
    """heading: 朝向, 度, 0 是右边、顺时针, 不知道是 None; stale: 位置暂时读不到, 画成灰的。"""
    look = GREY if stale else GOLD
    painter.save()
    painter.translate(center)
    if heading is not None:
        painter.rotate(heading)
    painter.scale(scale, scale)
    painter.drawImage(QRectF(-GLOW_HALF, -GLOW_HALF, 2 * GLOW_HALF, 2 * GLOW_HALF), _glow(look.glow, look.strength))
    painter.setPen(Qt.PenStyle.NoPen)
    body = QLinearGradient(BODY[1].x(), 0, BODY[0].x(), 0)
    for at, color in look.body:
        body.setColorAt(at, QColor(color))
    painter.setBrush(body)
    painter.drawPolygon(BODY)
    painter.setBrush(QColor(look.fold))
    painter.drawPolygon(FOLD)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(look.seam, .9))
    painter.drawPolyline(QPolygonF([CORE[1], CORE[0], CORE[-1]]))
    painter.setPen(Qt.PenStyle.NoPen)
    for color, shape in ((look.core, CORE), (look.bright, BRIGHT)):
        painter.setBrush(QColor(color))
        painter.drawPolygon(shape)
    _draw_rim(painter)
    painter.restore()


def _draw_rim(painter):
    """两条长边越靠近尖越白。"""
    inside = QPainterPath()
    inside.addPolygon(BODY)
    inside.closeSubpath()
    painter.setClipPath(inside, Qt.ClipOperation.IntersectClip)
    white = QLinearGradient(1, 0, 33, 0)
    for at, opacity in ((0, 0), (.45, 120), (.8, 240), (1, 255)):
        white.setColorAt(at, QColor(255, 255, 250, opacity))
    pen = QPen(QBrush(white), 3.4)
    pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPolyline(QPolygonF([BODY[1], BODY[0], BODY[-1]]))
