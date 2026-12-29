"""一条路线整个画在地图上: 导入之前先看清楚走哪儿。底图用自带的(见 mapoverlay.base), 玩家自己扫的不用。"""
import math

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from ok.ui.qt.kit.tabs import TabStrip
from ok.ui.qt.kit.theme import theme
from src.coco.gui.Background import Background
from src.coco.mapoverlay import base, maps
from src.coco.mapoverlay.world import SCALE

AROUND = 250  # 路线外面留多少米
CLOSEST = .7  # 1 米最多几个像素: 只有几个点的也不放太大
FAR = .15  # 两点隔得比图宽的这么多还远, 多半是传送过去的, 画淡一点的虚线
BEHIND, SHADE, LINE = QColor('#1B1E22'), QColor(0, 0, 0, 70), QColor('#F2C14E')
DOT, START = QColor('#FFFFFF'), QColor('#4CC38A')
FOOT = 34


def fit(spots, width, height):
    """正好放下这些点: (左边是 x 几, 上边是 y 几, 1 米几个像素)。底下留出写字的一条。"""
    (left, right), (top, bottom) = ((min(places) - AROUND, max(places) + AROUND) for places in zip(*spots))
    height = max(1, height - FOOT)
    scale = min(width / (right - left), height / (bottom - top), CLOSEST)
    return (left + right - width / scale) / 2, (top + bottom - height / scale) / 2, scale


def ground(map_id, view, width, height, ratio):
    """view 见 fit。这一块底图, 没有自带底图的地方是 BEHIND。能在后台线程里画。"""
    left, top, scale = view
    wide, tall = round(width * ratio), round(height * ratio)
    image = np.full((tall, wide, 3), (BEHIND.blue(), BEHIND.green(), BEHIND.red()), np.uint8)
    under = base.of(map_id)
    if under is not None:
        picture, known = under.small(left * SCALE, top * SCALE, SCALE / scale / ratio, wide, tall)
        image[known > 0] = picture[known > 0]
    image = np.ascontiguousarray(image)
    picture = QImage(image.data, wide, tall, wide * 3, QImage.Format.Format_BGR888).copy()
    picture.setDevicePixelRatio(ratio)
    return picture


class RoutePicture(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._points, self._title, self._message = [], '', ''
        self._map, self._view, self._ground = maps.WORLD, None, None
        self._background = Background(self)
        self.tabs = TabStrip()
        self.tabs.setParent(self)
        self.tabs.move(10, 10)
        self.tabs.hide()
        self.tabs.current_changed.connect(lambda key: key and self._show_map(int(key)))

    def show_message(self, text):
        """还没有路线可看: 正在下, 或者没下来。"""
        self._points, self._message, self._ground = [], text, None
        self.tabs.hide()
        self.update()

    def show_route(self, points, title):
        """points 见 trails.parse, title 写在底下。在好几张地图上的, 左上角能换着看, 先看点最多的。"""
        self._points, self._title, self._message = points, title, ''
        counts = {map_id: sum(point[4] == map_id for point in points) for map_id in {point[4] for point in points}}
        most = max(counts, key=counts.get)
        self.tabs.hide()  # 露着的时候往里加, 大小会算早了
        self.tabs.blockSignals(True)
        self.tabs.clear()
        for map_id in sorted(counts, key=maps.rank):
            self.tabs.add_tab(str(map_id), maps.name(map_id), counts[map_id])
        self.tabs.set_current(str(most))
        self.tabs.blockSignals(False)
        self.tabs.setVisible(len(counts) > 1)
        self.tabs.adjustSize()
        self._show_map(most)

    def set_title(self, title):
        self._title = title
        self.update()

    def _show_map(self, map_id):
        self._map, self._ground = map_id, None
        size, ratio = (self.width(), self.height()), self.devicePixelRatioF()
        view = self._view = fit(self._spots(), *size)

        def done(picture, error):
            if view is self._view and error is None:  # 等的时候没换成别的
                self._ground = picture
                self.update()

        self._background.run(lambda: ground(map_id, view, *size, ratio), done)
        self.update()

    def _spots(self):
        return [point[:2] for point in self._points if point[4] == self._map]

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._points:
            self._show_map(self._map)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        corners, whole = QPainterPath(), QRectF(self.rect())
        corners.addRoundedRect(whole, 8, 8)
        painter.setClipPath(corners)
        painter.fillRect(whole, BEHIND)
        font = painter.font()
        font.setPixelSize(12)
        painter.setFont(font)
        if self._points:
            if self._ground is not None:
                painter.drawImage(QPointF(0, 0), self._ground)
                painter.fillRect(whole, SHADE)
            self._paint_route(painter)
            foot = QRectF(0, self.height() - FOOT, self.width(), FOOT)
            painter.fillRect(foot, QColor(0, 0, 0, 150))
            painter.setPen(DOT)
            text = painter.fontMetrics().elidedText(self._title, Qt.TextElideMode.ElideRight, self.width() - 24)
            painter.drawText(foot.adjusted(12, 0, -12, 0), Qt.AlignmentFlag.AlignVCenter, text)
        else:
            painter.setPen(theme.color('text_secondary') if theme.is_dark() else QColor('#A6A6B3'))
            painter.drawText(whole.adjusted(30, 0, -30, 0), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                             self._message)
        painter.end()

    def _paint_route(self, painter):
        left, top, scale = self._view
        spots = [QPointF((x - left) * scale, (y - top) * scale) for x, y in self._spots()]
        near, far = QPen(LINE, 2.2), QPen(QColor(LINE.red(), LINE.green(), LINE.blue(), 110), 1.2, Qt.PenStyle.DashLine)
        for start, end in zip(spots, spots[1:]):
            painter.setPen(far if math.dist(start.toTuple(), end.toTuple()) > self.width() * FAR else near)
            painter.drawLine(start, end)
        painter.setPen(QPen(BEHIND, 1))
        painter.setBrush(DOT)
        for spot in spots[1:]:
            painter.drawEllipse(spot, 2.8, 2.8)
        painter.setBrush(START)
        painter.drawEllipse(spots[0], 5.5, 5.5)
