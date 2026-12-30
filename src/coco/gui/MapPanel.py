"""「悬浮大地图」页面，左边是预览，右边是控制项，下方是套装路线和热键。

功能在 src/coco/mapoverlay/, 这里只管显示和改设置。预览在 MapPreview, 拖滑条、开关路线时马上跟着变。
「重新规划路线」只动路线和到过记录(套装路线的先后会重新排,「全部标记」里手动排的不变), 「清空底图和标记」才动底图和标记, 名字里写明动的是什么(用户要一眼分清)。
"""
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QSlider, QVBoxLayout, QWidget

from ok import og
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import Pill, StatusDot, show_toast
from ok.ui.qt.kit.inputs import require_focus_for_wheel
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.layout import FlowLayout
from ok.ui.qt.kit.switch import Switch
from ok.ui.qt.kit.theme import theme
from src.coco.gui.MapPreview import Preview
from src.coco.gui.MapTrails import TrailCard
from src.coco.mapoverlay import (BACKGROUND, BAD_SIZE, CLEAR, CURSOR, DEFAULTS, DONE, FAILED, FILES_BUSY, KEEP, LOCAL_ONLY, NO_GAME,
                                 NO_MARKS, NO_POSITION, ON, OPACITY, OPACITY_RANGE, REPLAN, ROUTE, SCALE, SCALE_RANGE,
                                 SHOWN)
from src.coco.mapoverlay.world import ALL

CONTROLS_WIDTH = 330
SAVE_MS = 80  # 拖滑条时隔这么久才传一次
# 和 Ctrl+Alt 一起按的键(写了加号的就是那几个), 名字和 mapoverlay.window 里的一样; EDIT 那个被占时会换一个键, 用哪个看状态里的 edit_key
EDIT = 'E'
HOTKEYS = (('H', '显示 / 隐藏'), ('E', '标标记, 挪位置'), ('G', '路线提示'), ('Alt+J', '站到怪那记位置'),
           ('↑ ↓', '缩放'), ('← →', '透明度'), ('退格', '清空底图和标记, 连按两次'), ('Q', '关闭'))
RESULTS = {(CLEAR, DONE): ('success', '已清空, 开一次大地图重新识别'),
           (CLEAR, FILES_BUSY): ('danger', '没清成: 文件被占用, 请再试一次'),
           (REPLAN, DONE): ('success', '路线已重新规划'),
           (REPLAN, NO_POSITION): ('neutral', '读到角色位置后就重新规划'),
           (REPLAN, NO_MARKS): ('neutral', '附近没有标记')}


def status_line(settings, status):
    """开关底下那句: (颜色, 字)。"""
    state = status.get('state')
    if state == LOCAL_ONLY:
        return 'warning', '云游戏和子会话暂不支持悬浮地图，仍可管理路线'
    if not settings[ON]:
        return 'neutral', '没打开 · 仅支持本机前台运行的原生客户端'
    if state is None:
        return 'neutral', '正在启动'
    if state == FAILED:
        return 'danger', '没起来, 关掉再开一次'
    kept = status.get('kept')
    marks = f"标记 {status.get('marks', 0)} 个" + (f', {kept} 个游戏里已删' if kept else '')
    if state == NO_GAME:
        return 'warning', '没找到游戏，请在本机前台运行原生客户端' + (f' · {marks}' if status.get('marks') else '')
    if state == BAD_SIZE:
        return 'warning', '游戏画面要 16:9, 不小于 1280×720'
    if not settings[SHOWN]:
        return 'neutral', '已隐藏, 按 Ctrl+Alt+H 显示'
    if state == BACKGROUND:
        return 'neutral', f'将本机原生客户端切回前台即可显示 · {marks}'
    if not status.get('tiles') or status.get('found') and not status.get('map'):  # 没底图, 或者不知道在哪张地图
        return 'warning', '先在游戏里开一次大地图'
    return 'success', f'已打开 · {marks}'


class Slider(QSlider):
    """横的滑条, 点哪儿就跳到哪儿。"""

    KNOB = 8

    def __init__(self, low, high, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setRange(low, high)
        self.setPageStep(max(1, (high - low) // 10))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        require_focus_for_wheel(self)
        theme.changed.connect(self.update)

    def sizeHint(self):
        return QSize(160, 22)

    minimumSizeHint = sizeHint

    def _value_at(self, x):
        share = (x - self.KNOB) / max(1, self.width() - 2 * self.KNOB)
        return self.minimum() + round(min(1, max(0, share)) * (self.maximum() - self.minimum()))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self.setValue(self._value_at(event.position().x()))

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self.setValue(self._value_at(event.position().x()))

    def mouseReleaseEvent(self, _event):
        self.setSliderDown(False)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        middle, length = self.height() / 2, self.width() - 2 * self.KNOB
        knob = QPointF(self.KNOB + length * (self.value() - self.minimum()) / (self.maximum() - self.minimum()), middle)
        painter.setBrush(theme.color('border_strong'))
        painter.drawRoundedRect(QRectF(0, middle - 2, self.width(), 4), 2, 2)
        painter.setBrush(theme.color('accent' if self.isEnabled() else 'text_disabled'))
        painter.drawRoundedRect(QRectF(0, middle - 2, knob.x(), 4), 2, 2)
        painter.drawEllipse(knob, self.KNOB, self.KNOB)
        painter.setBrush(theme.color('surface'))
        painter.drawEllipse(knob, 3.5, 3.5)
        if self.hasFocus():
            painter.setPen(QPen(theme.color('text_secondary'), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(knob, self.KNOB - .5, self.KNOB - .5)
        painter.end()


class KeyCap(QWidget):
    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.text, self.busy = text, False
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self.update)

    def _font(self):
        font = self.font()
        font.setPixelSize(12)
        font.setBold(True)
        return font

    def sizeHint(self):
        return QSize(max(24, QFontMetrics(self._font()).horizontalAdvance(self.text) + 16), 24)

    def set_text(self, text):
        if text != self.text:
            self.text = text
            self.updateGeometry()
            self.update()

    def set_busy(self, busy):
        self.busy = busy
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        edge = theme.color('danger' if self.busy else 'border_strong')
        rect = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(edge)
        painter.drawRoundedRect(rect, 5, 5)  # 底边厚一点, 像键帽
        painter.setPen(QPen(edge, 1))
        painter.setBrush(theme.color('control'))
        painter.drawRoundedRect(rect.adjusted(0, 0, 0, -2), 5, 5)
        painter.setFont(self._font())
        painter.setPen(theme.color('danger' if self.busy else 'text'))
        painter.drawText(rect.adjusted(0, 0, 0, -2), Qt.AlignmentFlag.AlignCenter, self.text)
        painter.end()


def _row(*widgets, spacing=10):
    """一行; None 是撑开的空。"""
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(spacing)
    for widget in widgets:
        row.addStretch(1) if widget is None else row.addWidget(widget)
    return row


class MapPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._host = None
        self._refreshing = False
        self._unsaved = {}  # 滑条刚拖到的, 还没传过去
        self._asked = set()  # 在这页点的, 做完了要说一声
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_MS)
        self._save_timer.timeout.connect(self._save)
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(16)
        page.addWidget(self._build_main())
        self.trail_card = TrailCard()
        page.addWidget(self.trail_card)
        page.addWidget(self._build_hotkeys())
        page.addStretch(1)
        self._refresh()

    # --- 搭页面 -----------------------------------------------------------------------

    def _build_main(self):
        card = Card(look='inset')
        layout = QHBoxLayout(card)
        layout.setContentsMargins(16, 16, 22, 16)
        layout.setSpacing(26)
        self.preview = Preview()
        layout.addWidget(self.preview, 100)
        controls = QWidget()
        controls.setMinimumWidth(CONTROLS_WIDTH)
        layout.addWidget(controls, 1)  # 预览到顶了, 多出来的宽度才归它
        column = QVBoxLayout(controls)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)

        self.on_switch, self.route_switch, self.keep_switch = Switch(), Switch(), Switch()
        self.cursor_switch = Switch()
        self.on_switch.setAccessibleName('悬浮大地图')
        self.route_switch.setAccessibleName('路线提示')
        self.cursor_switch.setAccessibleName('画面里的光标')
        self.keep_switch.setAccessibleName('保留标记')
        self.on_switch.toggled.connect(lambda on: self._set(ON, on))
        self.route_switch.toggled.connect(lambda on: self._set(ROUTE, on))
        self.cursor_switch.toggled.connect(lambda on: self._set(CURSOR, on))
        self.keep_switch.toggled.connect(lambda on: self._set(KEEP, on))
        self.status_dot, self.status_label = StatusDot(), Label('', 'secondary', word_wrap=True)
        column.addLayout(_row(Label('悬浮大地图', 'title'), None, self.on_switch))
        column.addSpacing(6)
        column.addLayout(_row(self.status_dot, self.status_label, spacing=7))
        column.addSpacing(18)

        column.addLayout(_row(Label('路线提示', 'strong'), None, self.route_switch))
        column.addSpacing(10)
        self.replan_button = Button('重新规划路线', icon='refresh')
        self.replan_button.clicked.connect(self._replan)
        column.addLayout(_row(self.replan_button, None))
        column.addSpacing(5)
        column.addWidget(Label('从离你最近的点重新排, 到过的也重新算', 'caption'))
        column.addSpacing(16)

        column.addLayout(_row(Label('画面里的光标', 'strong'), Pill('测试中', 'warning'), None, self.cursor_switch))
        column.addWidget(Label('在游戏画面里标出下一个点, 位置可能不准', 'caption'))
        column.addSpacing(16)

        column.addLayout(_row(Label('保留标记', 'strong'), None, self.keep_switch))
        column.addWidget(Label('游戏里删掉的也留着, 总数能超过 100', 'caption'))
        column.addSpacing(16)

        self.scale_slider, self.scale_label = self._add_slider(column, '地图缩放', SCALE, SCALE_RANGE)
        column.addSpacing(12)
        self.opacity_slider, self.opacity_label = self._add_slider(column, '不透明度', OPACITY, OPACITY_RANGE)
        column.addStretch(1)
        column.addSpacing(16)

        self.clear_button = Button('清空底图和标记', icon='trash', variant='danger')
        self.clear_button.clicked.connect(self._clear)
        column.addLayout(_row(self.clear_button, None))
        return card

    def _add_slider(self, column, title, key, limits):
        slider, label = Slider(*(round(value * 100) for value in limits)), Label('', 'secondary')
        slider.setAccessibleName(title)
        slider.valueChanged.connect(lambda value: self._drag(key, value / 100))
        column.addLayout(_row(Label(title, 'strong'), None, label))
        column.addSpacing(6)
        column.addWidget(slider)
        return slider, label

    def _build_hotkeys(self):
        card = Card(look='inset')
        row = FlowLayout(card, spacing=12)
        row.setContentsMargins(20, 14, 20, 14)
        self.hotkeys = []
        for keys, title in HOTKEYS:
            cell = QWidget()
            column = QVBoxLayout(cell)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(6)
            *held, key = keys.split('+')
            cap, label = KeyCap(key), Label(title, 'caption')
            column.addLayout(_row(*map(KeyCap, held or ('Ctrl', 'Alt')), cap, None, spacing=4))
            column.addWidget(label)
            row.addWidget(cell)
            self.hotkeys.append((set(keys.split()), cap, label, title))
        return card

    # --- 和功能那头连上 ---------------------------------------------------------------

    def showEvent(self, event):
        super().showEvent(event)
        self._connect_host()
        self._refresh()

    def _connect_host(self):
        """主窗口出来以后才建的, 所以页面露出来时再取。"""
        host = getattr(getattr(og, 'my_app', None), 'map_overlay', None)
        if host is not None and host is not self._host:
            self._host = host
            host.changed.connect(self._refresh)
            host.done.connect(self._on_done)

    def _refresh(self):
        host = self._host
        settings, status = (host.settings, host.status) if host else (dict(DEFAULTS), {})
        settings.update(self._unsaved)
        self._refreshing = True
        self.on_switch.setChecked(settings[ON])
        self.route_switch.setChecked(settings[ROUTE])
        self.cursor_switch.setChecked(settings[CURSOR])
        self.keep_switch.setChecked(settings[KEEP])
        self.scale_slider.setValue(round(settings[SCALE] * 100))
        self.opacity_slider.setValue(round(settings[OPACITY] * 100))
        self._refreshing = False
        self._show_look(settings)
        tone, text = status_line(settings, status) if host else ('danger', '没建起来, 看日志页')
        self.status_dot.set_tone(tone)
        self.status_label.setText(text)
        for widget in (self.on_switch, self.route_switch, self.keep_switch, self.scale_slider, self.opacity_slider,
                       self.clear_button):
            widget.setEnabled(host is not None)
        self.cursor_switch.setEnabled(bool(host is not None and settings[ROUTE]))
        self.replan_button.setEnabled(bool(settings[ON] and settings[ROUTE] and status.get('state') != LOCAL_ONLY
                                           and (status.get('marks') or status.get('trail', ALL) != ALL)))
        self.trail_card.refresh(host)
        busy = set(status.get('busy_keys', ())) if settings[ON] else set()
        for keys, cap, label, title in self.hotkeys:
            taken = bool(keys & busy)
            if EDIT in keys:
                cap.set_text(settings[ON] and status.get('edit_key') or EDIT)
            cap.set_busy(taken)
            label.setText('被别的软件占用' if taken else title)
            label.setToolTip(title if taken else '')

    def _show_look(self, settings):
        self.scale_label.setText(f'{settings[SCALE]:.1f} 倍')
        self.opacity_label.setText(f'{settings[OPACITY]:.0%}')
        self.preview.show_settings(settings)

    # --- 操作 -------------------------------------------------------------------------

    def _set(self, key, value):
        if not self._refreshing and self._host is not None:
            self._host.set(key, value)

    def _drag(self, key, value):
        """预览马上变; 存盘和悬浮地图隔一会儿跟一次。"""
        if self._refreshing or self._host is None:
            return
        self._unsaved[key] = value
        self._show_look({**self._host.settings, **self._unsaved})
        if not self._save_timer.isActive():
            self._save_timer.start()

    def _save(self):
        unsaved, self._unsaved = self._unsaved, {}
        for key, value in unsaved.items():
            self._host.set(key, value)

    def _replan(self):
        self._asked.add(REPLAN)
        self._host.replan()

    def _clear(self):
        lost, trails = self._host.lost(), self._host.trails()[0]
        message = '标的高低、排的先后和到过记录也会一起清掉, 之后要重新开大地图识别。自带的底图还在。'
        if any(trail['count'] for trail in trails):
            message += '套装路线和它们用到的标记会留着。'
        if lost:
            message += f'有 {lost} 个标记游戏里已经删了, 清掉后认不回来。'
        dialog = Dialog(self, '清空底图和标记?', message, ok_text='清空', cancel_text='取消', danger=True)
        if dialog.exec():
            self._asked.add(CLEAR)
            self._host.clear()
        dialog.deleteLater()

    def _on_done(self, what, result):
        if what in self._asked:  # 按热键清空的, 悬浮地图上自己会说
            self._asked.discard(what)
            tone, text = RESULTS[what, result]
            show_toast(self, text, tone=tone)
