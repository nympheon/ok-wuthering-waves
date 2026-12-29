"""Non-activating rotation queue. Layout is relative to the game's client area."""
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, replace

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from src.coco.mapoverlay.grab import client_rect

_user32 = ctypes.WinDLL('user32', use_last_error=True)
_user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
_ACCENTS = ('#72EACB', '#94BEFF', '#E5AEFF')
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


def paint_guide(painter, rect, layout, view, role, reset, con, editing=False, names=None):
    """Paint the exact same queue into the editor preview and the live window."""
    p, v, w = painter, view, layout.width
    accent = '#FFD173' if v.stopped else _ACCENTS[v.slot - 1]

    def box(x, y, width, height, color, border=None, radius=8):
        p.setPen(QPen(QColor(border), 1.5) if border else Qt.NoPen)
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(x, y, width, height), radius, radius)

    def text(x, y, width, height, value, size, color, align=Qt.AlignLeft, bold=False, minimum=None):
        font = QFont('Microsoft YaHei UI')
        font.setWeight(QFont.Bold if bold else QFont.Medium)
        font.setPixelSize(size)
        p.setFont(font)
        while minimum and size > minimum and p.fontMetrics().horizontalAdvance(value) > width:
            size -= 1
            font.setPixelSize(size)
            p.setFont(font)
        p.setPen(QColor(color))
        label = p.fontMetrics().elidedText(value, Qt.ElideRight, int(width))
        p.drawText(QRectF(x, y, width, height), align | Qt.AlignVCenter, label)

    p.save()
    try:
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(rect.topLeft())
        p.scale(rect.width() / w, rect.height() / _HEIGHT)
        p.setOpacity(layout.opacity / 100)
        box(1, 1, w - 2, _HEIGHT - 2, '#0D1521', '#B2FFEA' if editing else '#536274', 12)
        box(9, 8, 161, 62, '#192938', accent)
        text(17, 10, 86, 19, f'{v.slot}  {role}', 13, accent, bold=True)
        stage = v.section + (f' · {v.lap}' if v.lap else '')
        text(94, 10, 70, 19, stage, 12, '#C3CDDB', Qt.AlignRight)
        text(14, 28, 151, 38, '跟轴中止' if v.stopped else v.current, 27,
             '#FFFFFF', Qt.AlignCenter, True, 15)
        if v.progress and v.progress[1]:
            done, total = v.progress
            p.fillRect(QRectF(18, 66, round(143 * min(1, done / total)), 3), QColor(accent))
        if v.stopped:
            text(179, 8, w - 190, 62, f'{reset} 重置', 16, accent, Qt.AlignCenter, True, 12)
        else:
            for i, action in enumerate(v.upcoming[:layout.count]):
                slot = v.future_slots[i] if i < len(v.future_slots) else v.slot
                tint = _ACCENTS[slot - 1]
                x = 178 + i * 62
                box(x, 12, 55, 54, '#243140')
                label = names.get(slot) if names else None
                text(x + 3, 14, 49, 16, label or f'{slot} 号位', 11, tint, Qt.AlignCenter, minimum=9)
                text(x + 2, 29, 51, 33, _short(action), 20,
                     tint if action.startswith('切') else '#EDF3FB', Qt.AlignCenter, True, 11)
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
            self._data = data
            self.update()

    def paintEvent(self, event):
        if self._data:
            painter = QPainter(self)
            try:
                paint_guide(painter, QRectF(self.rect()), self._layout, *self._data[:4],
                            editing=self._editing, names=self._data[4])
            finally:
                painter.end()
