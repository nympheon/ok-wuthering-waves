"""「悬浮大地图」页左边的效果预览: 一块真的游戏地图, 只有地图, 没有角色、队伍和特征码。

路线、箭头和真的是同一套画法; 拖缩放、透明度, 开关路线时马上跟着变。
"""
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from src.coco.mapoverlay import ASSETS, DEFAULTS, FRAME_SIZE, HEIGHT, OPACITY, ROUTE, SCALE
from src.coco.mapoverlay.arrow import draw_player
from src.coco.mapoverlay.draw import draw_route, draw_status

MAX_WIDTH = 1100
MAP_FILE = ASSETS / 'preview_map.jpg'  # 1 米 1 像素, 图的正中就是 CENTER
CENTER = 11450, -4690  # 角色站的地方
HEADING = 200
# 图上那些自定义标记离角色多远(米), 按路线先后排
MARKS = ((-182, -73), (-82, -153), (15, -107), (70, -155), (118, -125), (115, -25), (259, -277), (370, -43), (406, 30),
         (481, 152), (586, 403), (279, 594), (-112, 579), (-466, 585), (-370, 547))
TALL = FRAME_SIZE[1] * HEIGHT  # 和真的框一样高, 字和序号才一样大
WIDE = TALL * 16 / 9
BEHIND = QColor('#242A31')  # 地图后面垫的颜色, 透明度才看得出来


@lru_cache(maxsize=1)
def _map():
    return QPixmap(str(MAP_FILE))


class Preview(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.settings = dict(DEFAULTS)
        self._route = [(number, x, y, 0) for number, (x, y) in enumerate(MARKS, 1)], []
        self.setMaximumWidth(MAX_WIDTH)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMinimumWidth(256)

    def show_settings(self, settings):
        if settings != self.settings:
            self.settings = dict(settings)
            self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setMinimumHeight(round(self.width() * TALL / WIDE))

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        corners = QPainterPath()
        corners.addRoundedRect(QRectF(self.rect()), 10, 10)
        painter.setClipPath(corners)
        painter.fillRect(self.rect(), BEHIND)
        # 窄窗口与右侧控制栏等高，保持地图和箭头的比例。
        scale = self.height() / TALL
        painter.scale(scale, scale)
        self._paint_overlay(painter, QRectF(0, 0, self.width() / scale, TALL))
        painter.end()

    def _paint_overlay(self, painter, frame):
        zoom, picture = self.settings[SCALE], _map()

        def to_frame(x, y):
            return frame.center() + QPointF(x, y) * zoom

        seen = QRectF(QPointF(0, 0), frame.size() / zoom)
        seen.moveCenter(QRectF(picture.rect()).center())
        painter.setOpacity(self.settings[OPACITY])
        painter.drawPixmap(frame, picture, seen)
        painter.setOpacity(1)
        if self.settings[ROUTE]:
            draw_route(painter, self._route, frame.center(), to_frame, frame, 1, (0, 0))
        draw_player(painter, frame.center(), 1, HEADING)
        draw_status(painter, frame, 1, '{}, {}  水印'.format(*CENTER))
