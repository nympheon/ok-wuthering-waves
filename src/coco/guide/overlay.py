"""Non-activating rotation queue. Layout is relative to the game's client area."""
import ctypes
import time
from ctypes import wintypes
from dataclasses import dataclass, replace
from functools import lru_cache
from math import ceil

from PySide6.QtCore import QRectF, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from src.coco.mapoverlay.grab import client_rect
from .motion import GuideMotion, MotionFrame

_user32 = ctypes.WinDLL('user32', use_last_error=True)
_user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
_ACCENTS = ('#72EACB', '#94BEFF', '#E5AEFF')
_QUEUE_OPACITY = (.85, .65, .45, .35)
_FLASH_COLORS = {'success': '#49FF93', 'error': '#FFB235'}
_FAST_MS, _BREATH_MS = 16, 40
_HEIGHT = 106


@dataclass(frozen=True)
class GuideLayout:
    x: float = .5
    y: float = .12
    scale: int = 100
    opacity: int = 90
    count: int = 3

    @property
    def width(self):
        return 182 + self.count * 62

    def bounds(self, width, height):
        factor = self.scale / 100 * max(.78, height / 1080)
        factor = min(factor, width / self.width, height / _HEIGHT)
        w, h = round(self.width * factor), round(_HEIGHT * factor)
        return round((width - w) * self.x), round((height - h) * self.y), w, h


def _short(label):
    if label.startswith('切 '):
        return '切' + label.split()[1]
    return label


@lru_cache(maxsize=48)
def _font(size, bold):
    font = QFont('Microsoft YaHei UI')
    font.setWeight(QFont.Bold if bold else QFont.Medium)
    font.setPixelSize(size)
    return font


def paint_guide(painter, rect, layout, view, role, reset, con, editing=False, names=None,
                frame: MotionFrame | None = None, primary_only=False):
    """Paint the exact same queue into the editor preview and the live window."""
    p, v, w = painter, view, layout.width
    accent = '#FFD173' if v.stopped else _ACCENTS[v.slot - 1]

    def box(x, y, width, height, color, border=None, radius=8):
        p.setPen(QPen(QColor(border), 1.5) if border else Qt.NoPen)
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(x, y, width, height), radius, radius)

    def text(x, y, width, height, value, size, color, align=Qt.AlignLeft, bold=False, minimum=None):
        p.setFont(_font(size, bold))
        while minimum and size > minimum and p.fontMetrics().horizontalAdvance(value) > width:
            size -= 1
            p.setFont(_font(size, bold))
        p.setPen(QColor(color))
        label = p.fontMetrics().elidedText(value, Qt.ElideRight, int(width))
        p.drawText(QRectF(x, y, width, height), align | Qt.AlignVCenter, label)

    p.save()
    try:
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(rect.topLeft())
        p.scale(rect.width() / w, rect.height() / _HEIGHT)
        opacity = layout.opacity / 100
        p.setOpacity(opacity)
        box(1, 1, w - 2, _HEIGHT - 2, '#0D1521', '#B2FFEA' if editing else '#536274', 12)
        if frame:
            # Concentric vector strokes avoid a full-window blur or texture copy.
            glow = _FLASH_COLORS.get(frame.feedback, accent) if frame.flash else accent
            power = .17 + .33 * frame.breath + .45 * frame.flash
            p.setBrush(Qt.NoBrush)
            for spread, weight in ((5, .11), (3, .23), (1, .45)):
                p.setOpacity(opacity * weight * power)
                p.setPen(QPen(QColor(glow), 2.3))
                p.drawRoundedRect(QRectF(9 - spread, 8 - spread, 161 + spread * 2, 62 + spread * 2),
                                  8 + spread, 8 + spread)
            p.setOpacity(opacity)
        box(9, 8, 161, 62, '#192938', accent)
        if frame and frame.flash:
            p.setOpacity(opacity * frame.flash)
            p.setPen(QPen(QColor(glow), 2.6))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(9, 8, 161, 62), 8, 8)
            p.setOpacity(opacity * frame.flash * .16)
            box(10, 9, 159, 60, glow)
            p.setOpacity(opacity)
        text(17, 10, 86, 19, f'{v.slot}  {role}', 13, accent, bold=True)
        stage = v.section + (f' · {v.lap}' if v.lap else '')
        text(94, 10, 70, 19, stage, 12, '#C3CDDB', Qt.AlignRight)
        # Keep the current key legible from the first paint. The outgoing key
        # only occupies a short strip on the left and never covers the cue.
        p.save()
        p.setClipRect(QRectF(10, 28, 159, 38), Qt.IntersectClip)
        shift, scale = 0., 1.
        title = '跟轴中止' if v.stopped else v.current
        if frame and frame.slide and not v.stopped:
            # Never shorten a combo just to make room for the outgoing key.
            p.setFont(_font(27, True))
            spare = max(0., 151 - p.fontMetrics().horizontalAdvance(title))
            if frame.previous and frame.exit_alpha and spare >= 41:
                p.setOpacity(opacity * .55 * frame.exit_alpha)
                x = -25 + 39 * frame.exit_alpha
                text(x, 28, 38, 38, _short(frame.previous), 16, '#C3CDDB', Qt.AlignCenter, True, 11)
                p.setOpacity(opacity)
                shift = 41 * frame.exit_alpha
            else:
                shift = min(12., spare) * frame.slide
            scale += min(frame.pop, (spare - shift) / 151)
        p.translate(89.5 + shift / 2, 47)
        p.scale(scale, scale)
        text(-75.5, -19, 151, 38, title, 27, '#FFFFFF', Qt.AlignCenter, True, 15)
        p.restore()
        progress = frame.progress if frame else (v.progress[0] / v.progress[1] if v.progress else 0)
        if progress:
            p.setOpacity(opacity * (frame.progress_alpha if frame else 1))
            p.fillRect(QRectF(18, 66, 143 * progress, 3), QColor(accent))
            p.setOpacity(opacity)
        if primary_only:
            return
        if v.stopped:
            text(179, 8, w - 190, 62, f'{reset} 重置', 16, accent, Qt.AlignCenter, True, 12)
        else:
            p.save()
            p.setClipRect(QRectF(174, 8, w - 178, 62), Qt.IntersectClip)
            for i, action in enumerate(v.upcoming[:layout.count]):
                slot = v.future_slots[i] if i < len(v.future_slots) else v.slot
                tint = _ACCENTS[slot - 1]
                x = 178 + i * 62
                alpha = _QUEUE_OPACITY[i]
                if frame:
                    # A one-cell queue must show the very next input immediately.
                    x += frame.slide * (9 if layout.count == 1 else 32)
                    if i == layout.count - 1:
                        alpha *= max(.65 if i == 0 else 0, frame.entering)
                p.setOpacity(opacity * alpha)
                box(x, 12, 55, 54, '#243140')
                label = names.get(slot) if names else None
                text(x + 3, 14, 49, 16, label or f'{slot} 号位', 11, tint, Qt.AlignCenter, minimum=9)
                text(x + 2, 29, 51, 33, _short(action), 20,
                     tint if action.startswith('切') else '#EDF3FB', Qt.AlignCenter, True, 11)
            p.restore()
        if editing:
            text(8, 73, w - 16, 28, '按住左键拖动   ·   松开 Ctrl + Alt 锁定', 14, accent, Qt.AlignCenter, True, 11)
        else:
            note = '' if v.stopped else v.note
            status = v.warning or v.status
            if con == 100 and not v.warning and layout.count >= 3:
                status += ' · 协奏满'
            right = min(157, int(w * .48)) if note else w - 22
            if note:
                text(12, 73, w - 26 - right, 28, note, 15, '#FAFCFF', minimum=12)
            text(w - 11 - right, 73, right, 28, status, 14,
                 '#FFD173' if v.warning or v.stopped else accent,
                 Qt.AlignRight if note else Qt.AlignCenter, minimum=11)
    finally:
        p.restore()


def _cursor():
    pt = wintypes.POINT()
    _user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


class GuideOverlay(QWidget):
    moved = Signal(object)

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                         Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_QuitOnClose, False)
        self._data = self._position = self._drag = self._game = None
        self._layout = GuideLayout()
        self._editing = False
        self._motion = GuideMotion()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._animate)
        self.resize(self._layout.width, _HEIGHT)

    def set_layout(self, layout):
        self._layout = layout
        self.update()

    def set_editing(self, editing):
        if self._editing == editing:
            return
        self._finish_drag()
        self._editing = editing
        self.setWindowFlag(Qt.WindowTransparentForInput, not editing)
        self.setCursor(Qt.OpenHandCursor if editing else Qt.ArrowCursor)
        self._position = None
        self._sync_motion(None)
        self.update()

    def place(self, game):
        self._game = game
        x, y, width, height = client_rect(game)
        if min(width, height) <= 0:
            self.hide()
            return
        left, top, w, h = self._layout.bounds(width, height)
        bounds = (x + left, y + top, w, h)
        if not self.isVisible():
            self.show()
            self._position = None
        if self._position != bounds:
            # Win32 client and cursor coordinates stay physical across mixed-DPI monitors.
            _user32.SetWindowPos(int(self.winId()), -1, *bounds, 0x0010)
            self._position = bounds

    def mousePressEvent(self, event):
        if self._editing and self._position and event.button() == Qt.LeftButton:
            x, y = _cursor()
            self._drag = x - self._position[0], y - self._position[1]
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self._drag and self._editing:
            x, y = _cursor()
            left, top, width, height = client_rect(self._game)
            _, _, w, h = self._layout.bounds(width, height)
            rx = (x - left - self._drag[0]) / max(width - w, 1)
            ry = (y - top - self._drag[1]) / max(height - h, 1)
            self._layout = replace(self._layout, x=min(1., max(0., rx)), y=min(1., max(0., ry)))
            self.place(self._game)

    def mouseReleaseEvent(self, event):
        self._finish_drag()

    def _finish_drag(self):
        if self._drag:
            self._drag = None
            self.setCursor(Qt.OpenHandCursor)
            self.moved.emit(self._layout)

    def display(self, view, role, reset, concerto=None, names=None):
        data = (view, role, reset, int(concerto * 100) if concerto is not None else None, names)
        if self._data != data:
            old = self._data[0] if self._data else None
            self._data = data
            self._sync_motion(old)
            self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_motion(None)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def _sync_motion(self, old):
        if not self._data or not self.isVisible() or self._editing or not self._data[0].active:
            self._timer.stop()
            return
        now = time.perf_counter()
        self._motion.change(old, self._data[0], now)
        self._set_rate(now)

    def _set_rate(self, now):
        if self._motion.moving(now):
            interval = _FAST_MS
        elif self._data[0].stopped:
            self._timer.stop()
            return
        else:
            interval = _BREATH_MS
        if not self._timer.isActive() or self._timer.interval() != interval:
            self._timer.start(interval)

    def _animate(self):
        # Timers only schedule paints. Input replaces the view immediately,
        # even if the last paint request is still pending in Qt.
        if self._timer.interval() == _FAST_MS:
            self._set_rate(time.perf_counter())
            self.update()  # also paint the last settled frame
        else:
            self.update(0, 0, ceil(177 * self.width() / self._layout.width), ceil(77 * self.height() / _HEIGHT))

    def paintEvent(self, event):
        if self._data:
            frame = self._motion.frame(time.perf_counter()) if self._timer.isActive() else None
            primary_only = (event.rect().right() < 177 * self.width() / self._layout.width
                            and event.rect().bottom() < 77 * self.height() / _HEIGHT)
            painter = QPainter(self)
            try:
                paint_guide(painter, QRectF(self.rect()), self._layout, *self._data[:4],
                            editing=self._editing, names=self._data[4], frame=frame, primary_only=primary_only)
            finally:
                painter.end()
