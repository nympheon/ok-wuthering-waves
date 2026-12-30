"""游戏画面上的那个窗口: 点得穿、不抢焦点; 还有全局热键。

不能用 SetWindowDisplayAffinity 让截屏看不到它: 只要有一个窗口设了, NVIDIA 就当成受保护的内容, 整个桌面都不给录。
所以截桌面会截到它, 摆放时让开定位要看的几处(见 place), 大地图上等它收起来再看(见 worker.Worker.window_shown)。

这个进程关了 Qt 的高 DPI 缩放, 坐标都是物理像素; 字和箭头的大小按游戏画面的高度算, 不跟框的大小和系统缩放变。
"""
import ctypes
import time
from ctypes import wintypes

import numpy as np
from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import CURSOR, OPACITY, OPACITY_RANGE, ROUTE, SCALE, SCALE_RANGE, SHOWN, grab, maps, trails
from .draw import draw_overlay, draw_status, draw_walking, map_font
from .editor import EDIT_KEYS, Ground
from .place import frame_box

FRAME_MS = 33
STALE_SECONDS = 1.5  # 这么久没读到位置, 箭头变灰
CONFIRM_SECONDS = 4  # 清空要在这几秒里按两次
TIP_SECONDS = 20  # 编辑的热键换了, 刚开那会儿说一声

WM_HOTKEY = 0x0312
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x0001, 0x0002, 0x4000
HIDE, ZOOM_IN, ZOOM_OUT, FAINTER, STRONGER, QUIT, TOGGLE_ROUTE, CLEAR, EDIT, RECORD = range(1, 11)
# (热键号, 键, 显示的名字, 按住不放会不会连着触发); 都要同时按 Ctrl+Alt
HOTKEYS = ((HIDE, 0x48, 'H', False), (ZOOM_IN, 0x26, '↑', True), (ZOOM_OUT, 0x28, '↓', True),
           (FAINTER, 0x25, '←', True), (STRONGER, 0x27, '→', True), (QUIT, 0x51, 'Q', False),
           (TOGGLE_ROUTE, 0x47, 'G', False), (CLEAR, 0x08, '退格', False))
RECORD_KEY = 'J', 0x4A  # 只要同时按 Alt: 刷的时候常按, 而 Ctrl 在游戏里是走、跑切换

user32 = ctypes.WinDLL('user32', use_last_error=True)
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]


class MapWindow(QWidget):
    def __init__(self, worker, settings):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.settings = settings
        self.busy_keys = []  # 被别的软件占用的热键
        self.edit_key = EDIT_KEYS[0][0]  # 放大来标的那个键, 都被占是空的
        self.tip = 0, ''  # (显示到几时, 状态行后面的提示)
        self._worker = worker
        self._ground = Ground(clear=True, most=0)
        self._position = None  # 画在正中的位置, 比读到的走得平滑
        self._drawn = None
        self._scale = 1.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(FRAME_MS)

    # --- 什么时候显示 -----------------------------------------------------------------

    def _map_shown(self):
        worker = self._worker
        return bool(self.settings[SHOWN] and worker.position is not None and not worker.in_map)

    def _tick(self):
        worker, rect, now = self._worker, self._worker.rect, time.time()
        # 有大字提示时, 开着大地图或框藏起来了也露一下
        show = bool(rect and not worker.editing and (self._map_shown() or now < worker.message[0]))
        if show:
            x, y, width, height = rect
            left, top, wide, tall = frame_box(self.settings, width, height)
            self._scale = height / 1440
            if self.geometry().getRect() != (x + left, y + top, wide, tall):
                self.setGeometry(x + left, y + top, wide, tall)
            self._follow()
            state = self._state(now)
            if state != self._drawn:  # 站着不动时不用一直重画
                self._drawn = state
                self.update()
        if show != self.isVisible():
            if show:
                worker.window_shown = True
            self.setVisible(show)
            if not show:
                worker.hid_at, worker.window_shown = time.time(), False

    def _follow(self):
        if self._worker.position is None:
            return
        target = np.array(self._worker.position, float)
        if self._position is None or np.abs(target - self._position).max() > 60:
            self._position = target
        else:
            self._position = self._position + (target - self._position) * .25

    def _state(self, now):
        worker = self._worker
        position = None if self._position is None else tuple(np.round(self._position, 1))
        return (position, worker.heading, self._map_shown(), worker.showing.view, worker.atlas.here, worker.atlas.walking,
                self._map_key(), worker.atlas.covered,
                self._status(now), now < worker.message[0] and worker.message[1], tuple(self.settings.items()),
                self.size())

    def _map_key(self):
        worker = self._worker
        return worker.cleared, worker.atlas.index, worker.atlas.current.version

    # --- 画 ---------------------------------------------------------------------------

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.SmoothPixmapTransform | QPainter.RenderHint.Antialiasing)
        now = time.time()
        if self._map_shown() and self._position is not None:
            frame = QRectF(self.rect())
            zoom = self.settings[SCALE] * self._scale
            painter.setOpacity(self.settings[OPACITY])
            self._ground.paint(painter, self._map_key(), self._worker.atlas.current, frame, self._position, zoom,
                               self._worker.atlas.covered)
            painter.setOpacity(1)
            x, y = self._position

            def to_frame(wx, wy):
                return frame.center() + QPointF((wx - x) * zoom, (wy - y) * zoom)

            draw_overlay(painter, self._worker.atlas.shown, self._worker.showing.view if self.settings[ROUTE] else None,
                         frame.center(), to_frame, frame, self._scale, self._worker.position, self._worker.heading,
                         now - self._worker.position_at > STALE_SECONDS, self._goal())
            draw_status(painter, frame, self._scale, self._status(now))
            draw_walking(painter, self._trail(), self._scale)
        if now < self._worker.message[0]:
            self._paint_message(painter, self._worker.message[1])
        painter.end()

    def _goal(self):
        """画面里有光标时, 距离和它写的一样, 都算到怪那里。"""
        goal = self._worker.goal if self.settings[CURSOR] else None
        return goal and goal[1:3]

    def _trail(self):
        """要显示的套装路线; 关了路线提示、走的是「全部标记」就是 None。"""
        return self._worker.atlas.walking if self.settings[ROUTE] else None

    def _status(self, now):
        worker = self._worker
        if worker.position is None:
            return ''
        stale = now - worker.position_at > STALE_SECONDS
        if not worker.sure and not stale:
            parts = ['正在确认位置']
        else:
            parts = [f'{worker.position[0]:.0f}, {worker.position[1]:.0f}  '
                     + ('位置暂时读不到' if stale else worker.source)]
            if worker.atlas.map == maps.UNKNOWN:
                parts.append('左上角的地区名没认出来, 不知道在哪张地图' if worker.unnamed
                             else '还不知道在哪张地图, 打开一次大地图就知道了')
            elif worker.atlas.current.empty:
                parts.append('在游戏里打开一次大地图就有底图了')
            elif self._trail() and not self._trail()['stops']:
                parts.append('这条路线还没有点' + ', 先走你自己标的' * bool(worker.showing.view) + (f', 按 Ctrl+Alt+{self.edit_key} 去点' if self.edit_key else ''))
            elif self._trail():
                parts += self._elsewhere()
        if self.busy_keys:
            parts.append('热键被占用: ' + ' '.join(key if '+' in key else f'Ctrl+Alt+{key}' for key in self.busy_keys))
        if now < self.tip[0]:
            parts.append(self.tip[1])
        return '   '.join(parts)

    def _elsewhere(self):
        """走套装路线, 这附近没有要走的了: 说一声剩下的在哪。"""
        worker, stops = self._worker, set(self._trail()['stops'])
        if worker.route.view and worker.route.view[0]:
            return []
        left = [mark for mark in worker.atlas.marks if mark['id'] in stops and mark['map'] != worker.atlas.map
                and mark['id'] not in worker.route.reached]
        others = ', '.join(f'{maps.name(map_id)} {count} 个' for map_id, count in trails.spread(left))
        if worker.route.view:
            return ['这里走完了, 还有 ' + others] * bool(left)
        if any(mark['id'] in stops for mark in worker.atlas.here):
            return ['附近没有这条路线的点']
        return ['这张地图没有这条路线的点, 在' + others] if left else ['这张地图没有这条路线的点']

    def _paint_message(self, painter, text):
        scale, lines = self._scale, text.split('\n')

        def width_at(scale):
            painter.setFont(map_font(24 * scale, bold=True))
            return max(map(painter.fontMetrics().horizontalAdvance, lines)) + 48 * scale

        width = width_at(scale)
        if width > self.width() - 8:  # 框小了放不下, 整块缩小
            scale *= (self.width() - 8) / width
            width = width_at(scale)
        rect = QRectF((self.width() - width) / 2, 24 * scale, width, (20 + 36 * len(lines)) * scale)
        painter.setPen(QPen(QColor(255, 210, 74), 2 * scale))
        painter.setBrush(QColor(22, 26, 32, 235))
        painter.drawRoundedRect(rect, 10 * scale, 10 * scale)
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)


class _Listener(QAbstractNativeEventFilter):
    def __init__(self, pressed):
        super().__init__()
        self._pressed = pressed

    def nativeEventFilter(self, _kind, message):
        event = wintypes.MSG.from_address(int(message))
        if event.message == WM_HOTKEY:
            self._pressed(event.wParam)
        return False, 0


class Hotkeys(QObject):
    """Ctrl+Alt 加一个键(RECORD 只要 Alt)。只在悬浮地图开着时占用, 要在界面线程里建。"""

    changed = Signal()  # 设置变了
    quit_asked = Signal()

    def __init__(self, window, worker, editor):
        super().__init__()
        self._window, self._worker, self._editor, self._settings = window, worker, editor, window.settings
        self._clear_until = 0
        self._held = []
        for number, key, name, repeat in HOTKEYS:
            if not self._take(number, key, repeat):
                window.busy_keys.append(name)
        # 放大来标的那个键, 前面的被占就用后面的; 都被占是空的
        self.edit_key = window.edit_key = next((name for name, key in EDIT_KEYS if self._take(EDIT, key)), '')
        wanted = EDIT_KEYS[0][0]
        if not self.edit_key:
            window.busy_keys.append(wanted)
        elif self.edit_key != wanted:
            window.tip = time.time() + TIP_SECONDS, f'Ctrl+Alt+{wanted} 被占用, 标标记和挪位置改按 Ctrl+Alt+{self.edit_key}'
        if not self._take(RECORD, RECORD_KEY[1], modifiers=MOD_ALT):
            window.busy_keys.append(f'Alt+{RECORD_KEY[0]}')
        self._listener = _Listener(self.press)
        QCoreApplication.instance().installNativeEventFilter(self._listener)

    def _take(self, number, key, repeat=False, modifiers=MOD_ALT | MOD_CONTROL):
        if grab.OFFSCREEN:
            return False
        modifiers |= 0 if repeat else MOD_NOREPEAT
        taken = bool(user32.RegisterHotKey(None, number, modifiers, key))
        if taken:
            self._held.append(number)
        return taken

    def release(self):
        for number in self._held:
            user32.UnregisterHotKey(None, number)
        self._held.clear()
        QCoreApplication.instance().removeNativeEventFilter(self._listener)

    def press(self, number):
        if number == QUIT:
            self.quit_asked.emit()
        elif number == EDIT:
            self._editor.toggle()
        elif self._worker.editing:  # 平时那个框正藏着, 别的键先不管
            return
        elif number == CLEAR:
            self._press_clear()
        elif number == RECORD:
            self._worker.record()
        else:
            self._change(number)
            self.changed.emit()

    def _change(self, number):
        settings = self._settings
        if number == HIDE:
            settings[SHOWN] = not settings[SHOWN]
        elif number == TOGGLE_ROUTE:
            settings[ROUTE] = not settings[ROUTE]
            self._window.tip = time.time() + 2.5, '路线提示 ' + ('开' if settings[ROUTE] else '关')
        elif number in (ZOOM_IN, ZOOM_OUT):
            zoomed = settings[SCALE] * 1.15 if number == ZOOM_IN else settings[SCALE] / 1.15
            settings[SCALE] = min(SCALE_RANGE[1], max(SCALE_RANGE[0], round(zoomed, 3)))
        elif number in (FAINTER, STRONGER):
            opacity = settings[OPACITY] + (.08 if number == STRONGER else -.08)
            settings[OPACITY] = min(OPACITY_RANGE[1], max(OPACITY_RANGE[0], round(opacity, 2)))

    def _press_clear(self):
        """清空底图和标记: 几秒内按两次才算, 免得误按。"""
        now = time.time()
        if now < self._clear_until:
            self._clear_until = 0
            self._worker.clear()
        else:
            self._clear_until = now + CONFIRM_SECONDS
            atlas = self._worker.atlas
            kept, used = trails.lost(atlas), atlas.used()
            touched = any(mark['turn'] or mark['level'] and mark['id'] not in used for mark in atlas.marks)
            notes = ([f'{kept} 个游戏里已经删了'] * bool(kept) + ['标的高低和路线也会没'] * touched
                     + ['套装路线留着'] * bool(used))
            self._worker.message = self._clear_until, ('再按一次 Ctrl+Alt+退格, 清空底图和标记'
                                                       + ('\n' + ', '.join(notes) if notes else ''))
