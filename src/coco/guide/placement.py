"""手动跟轴悬浮窗设置。预览使用与游戏相同的相对位置、布局和绘制函数。"""
from collections import deque
from dataclasses import replace
from time import perf_counter

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QBoxLayout, QHBoxLayout, QSizePolicy, QWidget

from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import show_toast
from ok.ui.qt.kit.labels import Label
from src.coco.gui.MapPanel import Slider

from .engine import Engine
from .model import parse
from .motion import GuideMotion
from .overlay import GuideLayout, paint_guide

_WIDTH, _HEIGHT = 1920, 1080
_PLAN = parse('[循环 A]\n1 E(接普攻) A1 A2 A3 R\n2 Q E')
_VIEW = Engine(_PLAN).view()
_NAMES = {1: '安娜', 2: '莫宁'}
_ZONES = {
    '小地图': QRectF(32, 28, 294, 296),
    '首领血条': QRectF(630, 10, 660, 90),
    '队伍栏': QRectF(1700, 150, 180, 460),
    '战斗视野': QRectF(628, 325, 664, 420),
    '协奏与生命条': QRectF(697, 931, 535, 110),
    '技能栏': QRectF(1550, 902, 340, 152),
}


def _demo_views():
    """独立样例。错打 A3 后补 A2，最后快速接 Q、E 并切回一号位。"""
    engine = Engine(_PLAN)
    for at, key in ((.55, 'E'), (1.15, 'A1'), (1.8, 'A3'), (2.8, 'A2'), (3.45, 'A3'), (4.15, 'R'),
                    (4.95, '2'), (5.75, 'Q'), (5.84, 'E'), (5.94, '1')):
        if key.isdigit():
            engine.press(key, at)
            engine.observe(int(key), at)
        else:
            slot = engine.view().slot
            if key in ('E', 'Q', 'R'):
                engine.press(key, at)
            engine.feed([{'k': 'skill', 't': at, 'slot': slot, 'n': key, 'how': 'in'}])
        yield at, engine.view()


def _draw_hud(p, unit, conflict):
    """标出会遮挡战斗信息的位置。所有坐标相对于 1080p 游戏画面。"""
    gradient = QLinearGradient(0, 0, 0, _HEIGHT)
    gradient.setColorAt(0, QColor('#111D31'))
    gradient.setColorAt(.65, QColor('#263F51'))
    gradient.setColorAt(1, QColor('#0E1A2B'))
    p.fillRect(QRectF(0, 0, _WIDTH, _HEIGHT), gradient)
    p.setPen(QPen(QColor('#294359'), 1 / unit))
    for x in range(-720, 2880, 240):
        p.drawLine(QPointF(960 + (x - 960) * .20, 713), QPointF(x, 1080))
    for y in (713, 735, 770, 830, 930):
        p.drawLine(0, y, _WIDTH, y)

    def label(name, x, y, size=34):
        font = p.font()
        font.setPixelSize(max(size, round(9 / unit)))
        p.setFont(font)
        p.setPen(QColor('#FFC784' if name == conflict else '#BDD1DF'))
        p.drawText(QRectF(x - 220, y - 42, 440, 84), Qt.AlignCenter, name)

    def ring(x, y, radius):
        p.setPen(QPen(QColor('#6E899D'), 1 / unit))
        p.setBrush(QColor('#142537'))
        p.drawEllipse(QPointF(x, y), radius, radius)

    ring(174, 143, 102)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor('#91C9DE'))
    p.drawPolygon(QPolygonF([QPointF(174, 88), QPointF(213, 177), QPointF(174, 159), QPointF(135, 177)]))
    label('小地图', 174, 287)
    label('首领血条', 960, 44)
    p.fillRect(QRectF(644, 80, 632, 11), QColor('#704D5A'))
    p.fillRect(QRectF(644, 80, 498, 11), QColor('#E78E8D'))
    label('队伍栏', 1790, 179)
    for i in range(3):
        y = 270 + i * 131
        ring(1790, y, 49)
        label(str(i + 1), 1790, y)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor('#648399'), 1 / unit, Qt.DashLine))
    p.drawRoundedRect(_ZONES['战斗视野'], 56, 56)
    label('战斗视野', 960, 535, 44)
    ring(748, 993, 31)
    p.fillRect(QRectF(804, 986, 391, 14), QColor('#8BBDAD'))
    label('技能栏', 1720, 921)
    for i, key in enumerate('EQR'):
        x = 1610 + 110 * i
        ring(x, 1000, 43)
        label(key, x, 1000)


class _Preview(QWidget):
    changed = Signal()

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self._offset = None
        self.view = _VIEW
        self.frame = None
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self._tick)
        self.setMouseTracking(True)
        self.setAccessibleName('拖动提示栏调整位置')

    def toggle_demo(self):
        if self.timer.isActive():
            self._stop_demo()
            return
        self._events = deque(_demo_views())
        self._motion = GuideMotion()
        self._started = perf_counter()
        self._motion.change(None, self.view, self._started)
        self.timer.start(16)
        self.changed.emit()
        self._tick()

    def _tick(self):
        now = perf_counter()
        elapsed = now - self._started
        if elapsed >= 7:
            self._stop_demo()
            return
        # 同一计时周期内有多次切换时，保留样例原本的时间间隔。
        previous = self.view
        while self._events and self._events[0][0] <= elapsed:
            at, view = self._events.popleft()
            self._motion.change(self.view, view, self._started + at)
            self.view = view
        if previous != self.view:
            self.changed.emit()
        self.frame = self._motion.frame(now)
        self.update(self.queue_rect().adjusted(-4, -4, 4, 4).toAlignedRect())

    def _stop_demo(self):
        self.timer.stop()
        self.view, self.frame = _VIEW, None
        self.changed.emit()
        self.update()

    def hideEvent(self, event):
        if self.timer.isActive():
            self._stop_demo()
        super().hideEvent(event)

    def _unit(self):
        return min(self.width() / _WIDTH, self.height() / _HEIGHT)

    def queue_rect(self):
        x, y, w, h = self.settings.bounds(_WIDTH, _HEIGHT)
        u = self._unit()
        return QRectF((self.width() - _WIDTH * u) / 2 + x * u, y * u, w * u, h * u)

    def conflict(self):
        queue = QRectF(*self.settings.bounds(_WIDTH, _HEIGHT))
        return next((name for name, zone in _ZONES.items() if zone.intersects(queue)), '')

    def set_layout(self, settings):
        self.settings = settings
        self.changed.emit()
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.queue_rect().contains(event.position()):
            self._offset = event.position() - self.queue_rect().topLeft()
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self._offset is None:
            self.setCursor(Qt.OpenHandCursor if self.queue_rect().contains(event.position()) else Qt.ArrowCursor)
            return
        pos = event.position() - self._offset
        u, queue = self._unit(), self.queue_rect()
        x = (pos.x() - (self.width() - _WIDTH * u) / 2) / (_WIDTH * u - queue.width())
        y = pos.y() / (_HEIGHT * u - queue.height())
        self.set_layout(replace(self.settings, x=min(1., max(0., x)), y=min(1., max(0., y))))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._offset = None
            self.setCursor(Qt.OpenHandCursor if self.queue_rect().contains(event.position()) else Qt.ArrowCursor)

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing)
            u = self._unit()
            p.translate((self.width() - _WIDTH * u) / 2, 0)
            p.scale(u, u)
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(0, 0, _WIDTH, _HEIGHT), 12 / u, 12 / u)
            p.setClipPath(clip)
            conflict = self.conflict()
            _draw_hud(p, u, conflict)
            queue = QRectF(*self.settings.bounds(_WIDTH, _HEIGHT))
            paint_guide(p, queue, self.settings, self.view, _NAMES[self.view.slot], 'F8', 78,
                        names=_NAMES, frame=self.frame)
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor('#FFC784' if conflict else '#77E8CD'), 1.5 / u))
            p.drawRoundedRect(queue, 12, 12)
        finally:
            p.end()


class _PlacementDialog(Dialog):
    def __init__(self, parent, store):
        super().__init__(parent, '调整悬浮窗', ok_text='确定', cancel_text='取消', width=728)
        self.store = store
        self.preview = _Preview(store.layout)
        self.demo = Button('演示动效', icon='play', variant='tonal', size='small')
        self.demo.clicked.connect(self.preview.toggle_demo)
        header = QHBoxLayout()
        self.panel.layout().removeWidget(self.title_label)
        header.addWidget(self.title_label, 1)
        header.addWidget(self.demo)
        self.panel.layout().insertLayout(0, header)
        self.body.addWidget(self.preview)
        hints = QHBoxLayout()
        self.hint = Label('', 'secondary', word_wrap=True)
        self.dimensions = Label('', 'caption')
        hints.addWidget(self.hint, 1)
        hints.addWidget(self.dimensions)
        self.body.addLayout(hints)
        self.preview.changed.connect(self._hint)
        self.controls = QHBoxLayout()
        self.body.addLayout(self.controls)
        self.sliders = {}
        self.groups = []
        for key, title, low, high, suffix in [('scale', '大小', 75, 140, '%'), ('opacity', '不透明度', 45, 100, '%'),
                                              ('count', '后续动作', 1, 4, ' 格')]:
            group = QBoxLayout(QBoxLayout.TopToBottom)
            row = QHBoxLayout()
            row.addWidget(Label(title, 'strong'))
            row.addStretch()
            value = Label('', 'secondary')
            row.addWidget(value)
            group.addLayout(row)
            slider = Slider(low, high)
            slider.setAccessibleName(title)
            slider.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            slider.setMinimumWidth(60)
            group.addWidget(slider)
            self.controls.addLayout(group, 1)
            self.groups.append(group)
            self.sliders[key] = slider
            slider.valueChanged.connect(lambda n, k=key: self.preview.set_layout(replace(self.preview.settings, **{k: n})))
            slider.valueChanged.connect(lambda n, label=value, unit=suffix: label.setText(f'{n}{unit}'))
            slider.setValue(getattr(self.preview.settings, key))
            value.setText(f'{slider.value()}{suffix}')
        self.body.addWidget(Label('游戏中按住 Ctrl + Alt 可直接拖动，松开后锁定位置并恢复点击穿透。', 'caption',
                                  word_wrap=True))
        self.reset = Button('恢复默认', icon='reset', variant='subtle', size='small')
        self.reset.clicked.connect(self._restore)
        self._buttons.insertWidget(0, self.reset)
        self._hint()

    def _fit(self):
        width = min(self._width, max(320, self.parentWidget().width() - 48)) - 48
        compact = width < 480
        self.controls.setDirection(QBoxLayout.TopToBottom if compact else QBoxLayout.LeftToRight)
        self.controls.setSpacing(6 if compact else 24)
        for group in self.groups:
            group.setDirection(QBoxLayout.LeftToRight if compact else QBoxLayout.TopToBottom)
            group.setStretch(0, 2 if compact else 0)
            group.setStretch(1, 3 if compact else 0)
            group.setSpacing(14 if compact else 4)
        self.preview.setFixedHeight(round(width * 9 / 16))
        super()._fit()
        overflow = self.panel.height() + 48 - self.height()
        if overflow > 0:
            self.preview.setFixedHeight(max(96, self.preview.height() - overflow))
            super()._fit()

    def _hint(self):
        playing = self.preview.timer.isActive()
        label = '停止演示' if playing else '演示动效'
        if self.demo.accessibleName() != label:
            self.demo.setText(label)
            self.demo.setAccessibleName(label)
            self.demo.setToolTip('停止演示，恢复静态预览' if playing else '用示例演示普攻、错段和快速切人，不影响当前跟轴')
            self.demo.set_icon('stop' if playing else 'play')
        zone = self.preview.conflict()
        _, _, width, height = self.preview.settings.bounds(3840, 2160)
        self.dimensions.setText(f'4K · {width} × {height} px')
        if zone:
            self.hint.setText(f'提示栏可能遮挡{zone}，拖动可调整位置。')
        elif playing:
            view = self.preview.view
            detail = '快速合轴完成' if view.lap > 1 else view.warning or view.status
            self.hint.setText(f'演示 · {detail}')
        else:
            self.hint.setText('拖动上方的提示栏调整位置。')

    def _restore(self):
        default = GuideLayout()
        self.preview.set_layout(default)
        for key, control in self.sliders.items():
            control.setValue(getattr(default, key))

    def validate(self):
        try:
            self.store.layout = self.preview.settings
        except OSError as exc:
            show_toast(self, f'无法保存悬浮窗设置：{exc}', tone='danger')
            return False
        return True


def configure_overlay(parent, store) -> None:
    dialog = _PlacementDialog(parent, store)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()
