"""游戏画面里的光标: 钉在下一个要去的点上。脚下一个圈, 竖线上面顶着序号, 边上写多远、高低差多少。

- 不知道那个点多高(见 heights), 或者镜头俯仰还没量准(见 look): 不画脚下的圈, 只有序号和一小段往下淡掉的竖线, 只对准左右。
- 不在画面里: 贴着画面边, 箭头指着往哪边转。
只是一个跟着跑的小窗口, 整个画面那么大的透明窗口每次都重画太慢。每次屏幕要刷新时算一次位置。
"""
import ctypes
import math
import threading
import time

from PySide6.QtCore import QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QLinearGradient, QPainter, QPen, QPolygonF, QRegion
from PySide6.QtWidgets import QWidget

from . import CURSOR, HEIGHT, ROUTE, RUNNING, SHOWN
from .aim import Aim
from .camera import TALL
from .draw import GOLD, INK, LEVEL_NAMES, WHITE, _disc, _faded, _text
from .place import NEEDED

WIDE, HIGH = 620, 340  # 小窗口多大; 下面的数都是 1440p 的像素
FOOT = QPointF(310, 262)  # 钉的那一点在小窗口里的位置
STEM, RADIUS = 150, 27  # 序号圆圈的正中比脚下高这么多; 圆圈多大
EDGE, TEAM = 70, 300  # 不在画面里时离画面边这么远; 右边让开队伍头像
UPPER = 330  # 不知道多高时, 序号放在画面顶上往下这么多
SLIGHT = 1.5  # 高低差不到这么多米就不写
AHEAD = .006  # 现在挪的, 大约这么多秒以后才显示出来
NAILED, SIDEWAYS, OUTSIDE = 'nailed', 'sideways', 'outside'

_flush = ctypes.WinDLL('dwmapi').DwmFlush  # 等到下一次屏幕刷新


class Beacon(QWidget):
    _beat = Signal()

    def __init__(self, worker, settings):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.settings, self.aim = settings, Aim(worker)
        self._worker = worker
        self._looks = None  # 现在画的样子
        self._scale = 1.0
        self._beating, self._waiting, self._closed = threading.Event(), False, False
        self._beat.connect(self._follow)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(200)
        threading.Thread(target=self._keep_beat, name='map-overlay-beat', daemon=True).start()

    def close(self):
        self._closed = True
        self._beating.set()
        self._timer.stop()
        self.aim.stop()
        return super().close()

    def _tick(self):
        worker = self._worker
        wanted = bool(self.settings[CURSOR] and self.settings[ROUTE] and self.settings[SHOWN]
                      and worker.state == RUNNING and worker.goal)
        self.aim.run(wanted)
        if wanted:
            self._beating.set()
        else:
            self._beating.clear()
            self.setVisible(False)

    def _keep_beat(self):
        """每次屏幕刷新叫一声; 上一声还没忙完就跳过。"""
        last = 0
        while not self._closed:
            self._beating.wait()
            if _flush():  # 没有桌面合成(远程桌面)
                time.sleep(.015)
            now = time.perf_counter()
            if not self._waiting and now - last > .004 and not self._closed:
                last, self._waiting = now, True
                self._beat.emit()

    def _follow(self):
        self._waiting = False
        worker, rect = self._worker, self._worker.rect
        goal = worker.goal
        seen = None
        if goal and rect and not worker.in_map and not worker.editing and self._beating.is_set():
            seen = self.aim.place(goal[1:4], time.perf_counter() + AHEAD, rect[3] / TALL)
        if not seen:
            self.setVisible(False)
            return
        scale = self._scale = rect[3] / HEIGHT
        at, looks = self._arrange(goal, seen, rect[2] / scale, scale)
        size = round(WIDE * scale), round(HIGH * scale)
        corner = round(rect[0] + (at.x() - FOOT.x()) * scale), round(rect[1] + (at.y() - FOOT.y()) * scale)
        if (self.x(), self.y(), self.width(), self.height()) != (*corner, *size):
            self.setGeometry(*corner, *size)
        cut = self._cut(at)
        if (looks, cut) != self._looks:
            self._looks = looks, cut
            self.update()
        if not self.isVisible():
            self.setVisible(True)

    def _arrange(self, goal, seen, wide, scale):
        """(脚下那一点在画面的哪里, 画成什么样), 都是 1440p 的像素。"""
        number, x, y, z, level = goal
        right, down, before, feet, exact = seen
        right, down = right / scale, down / scale
        text = f'{math.dist(self._worker.position, (x, y)):.0f}米'  # 和悬浮图上写的一样
        if z is None:
            text += LEVEL_NAMES[level]
        elif abs(z - feet[2]) > SLIGHT:
            text += f"  {'上' if z > feet[2] else '下'}{abs(z - feet[2]):.0f}米"
        middle = QPointF(wide / 2, HEIGHT / 2)
        spot = middle + QPointF(right, down)
        inner = QRectF(EDGE, EDGE, wide - EDGE - TEAM, HEIGHT - 2 * EDGE - 30)
        across = before and inner.left() < spot.x() < wide - EDGE
        if across and not exact:
            return QPointF(spot.x(), UPPER + STEM), (SIDEWAYS, number, text)
        if across and inner.top() + STEM < spot.y() < inner.bottom():
            return spot, (NAILED, number, text)
        away = QPointF(right, down if exact and before else 0)  # 在身后: 只说往哪边转
        length = math.hypot(away.x(), away.y()) or 1
        away /= length
        share = min((inner.width() / 2 / abs(away.x())) if away.x() else math.inf,
                    (inner.height() / 2 / abs(away.y())) if away.y() else math.inf)
        at = inner.center() + away * share
        return at, (OUTSIDE, number, text, round(math.degrees(math.atan2(away.y(), away.x())) / 3) * 3)

    @staticmethod
    def _cut(at):
        """定位要看的那几处不能盖住, 小窗口里要空出来的 (x, y, 宽, 高)。"""
        found = []
        for left, top, wide, high in NEEDED:
            box = QRectF(left - at.x() + FOOT.x(), top - at.y() + FOOT.y(), wide, high) & QRectF(0, 0, WIDE, HIGH)
            if not box.isEmpty():
                found.append(tuple(map(round, box.getRect())))
        return tuple(found)

    def paintEvent(self, _event):
        painter = QPainter(self)
        if self._looks:
            (kind, number, text, *angle), cut = self._looks
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.scale(self._scale, self._scale)
            if cut:
                region = QRegion(0, 0, WIDE, HIGH)
                for box in cut:
                    region -= QRegion(QRect(*box).adjusted(-2, -2, 2, 2))
                painter.setClipRegion(region)
            if kind == OUTSIDE:
                self._paint_outside(painter, number, text, *angle)
            else:
                self._paint_standing(painter, number, text, kind == NAILED)
        painter.end()

    @staticmethod
    def _paint_standing(painter, number, text, nailed):
        head = FOOT - QPointF(0, STEM)
        if nailed:
            for color, width in ((_faded(INK, .75), 7), (GOLD, 3.5)):
                painter.setPen(QPen(color, width))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(FOOT, 25, 9)
                painter.drawLine(head, FOOT)
            painter.setPen(QPen(INK, 2))
            painter.setBrush(GOLD)
            painter.drawEllipse(FOOT, 7, 7)
        else:
            fade = QLinearGradient(head, FOOT)
            fade.setColorAt(0, GOLD)
            fade.setColorAt(1, _faded(GOLD, 0))
            painter.setPen(QPen(fade, 4))
            painter.drawLine(head, FOOT)
        _disc(painter, head, RADIUS, str(number), GOLD, INK, WHITE, 3)
        _beside(painter, head + QPointF(RADIUS + 14, 0), text, 1)

    @staticmethod
    def _paint_outside(painter, number, text, angle):
        painter.save()
        painter.translate(FOOT)
        painter.rotate(angle)
        painter.setPen(QPen(_faded(INK, .8), 2))
        painter.setBrush(GOLD)
        painter.drawPolygon(QPolygonF([QPointF(RADIUS + 22, 0), QPointF(RADIUS + 3, -17), QPointF(RADIUS + 3, 17)]))
        painter.restore()
        _disc(painter, FOOT, RADIUS, str(number), GOLD, INK, WHITE, 3)
        side = -1 if abs(angle) < 90 else 1  # 字写在画面里面那一侧
        _beside(painter, FOOT + QPointF(side * (RADIUS + 14), 0), text, side)


def _beside(painter, at, text, side):
    """at: 字靠着的那一头; side: 1 往右写, -1 往左写。"""
    path = _text(text, 29)
    path = path.translated(at + QPointF(side * path.boundingRect().width() / 2, 0))
    painter.setPen(QPen(_faded(INK, .9), 7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(GOLD)
    painter.drawPath(path)
