"""悬浮按键框的窗口: 点得穿、不抢焦点。游戏在前台时置顶; 在后台时只比游戏高一层, 盖住游戏的窗口也盖住它。
截图是按游戏窗口截的, 截不到它。

按键从 watch 来: 轴的线程把事件放下就走, 界面线程取来整理、重画。
普攻打出来几下从游戏日志来, 打的时候每 TICK_MS 顺带读一次。
"""
import collections
import ctypes
import threading
import time
from ctypes import wintypes

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QWidget

from ok import og
from src.coco.gamelog_hub import get_gamelog_hub
from src.coco.recorder.gamelog import LiveLog, find_log_dir
from src.coco.thread_priority import set_background_thread_priority

from . import PLACE, PLACES, SHOW
from .flow import KeyFlow, flow_path, load_runs, save_runs
from .row import ABOVE, HEIGHT, WIDTH, KeyRow
from .watch import Watch

TICK_MS = 50
# 换键、换人时滑动、长按时填充的帧率, 不动了就停
FRAME_MS = 16
LOG_POLL_INTERVAL = 0.18


class _HubKeyBarLog:
    """Zero-polling adapter from GameLogHub subscription to KeyBar relative-time events."""

    def __init__(self, hub, wall0):
        self._wall0 = wall0
        self._sub = hub.subscribe(include_lines=False)

    def drain(self):
        events, last_wall = self._sub.drain()
        if not events and last_wall is None:
            return [], None
        rel = []
        for ev in events:
            k = ev.get('k')
            if k in ('swap', 'skill'):
                item = dict(ev)
                item['t'] = round(ev['t'] - self._wall0, 3)
                rel.append(item)
        at = round(last_wall - self._wall0, 3) if last_wall is not None else None
        return rel, at

    def close(self):
        self._sub.close()


class _AsyncLiveLog:
    """Poll LiveLog on a low-priority background thread so Qt UI never blocks on disk I/O."""

    def __init__(self, log):
        self._log = log
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._events = []
        self._at = None
        self._failed = False
        self._thread = threading.Thread(target=self._run, name='KeyBarLiveLog', daemon=True)
        self._thread.start()

    def _run(self):
        set_background_thread_priority()
        while not self._stop.is_set():
            try:
                events, at = self._log.read()
            except (OSError, ValueError):
                with self._lock:
                    self._failed = True
                break
            if at is not None:
                with self._lock:
                    if events:
                        self._events.extend(events)
                    self._at = at
            self._stop.wait(LOG_POLL_INTERVAL)
        self._log.close()

    def drain(self):
        with self._lock:
            if self._failed:
                raise OSError('LiveLog read failed')
            events, at = self._events, self._at
            self._events = []
            self._at = None
            return events, at

    def close(self):
        self._stop.set()
        self._thread.join(timeout=0.3)
        self._log.close()

# 用自己的 WinDLL 实例声明签名, 不碰队伍代码也在用的 ctypes.windll.user32
user32 = ctypes.WinDLL('user32', use_last_error=True)
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindow.argtypes, user32.GetWindow.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.IsIconic.argtypes = [wintypes.HWND]
dwmapi = ctypes.WinDLL('dwmapi')
dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
GW_HWNDPREV, GWL_EXSTYLE, WS_EX_TOPMOST = 3, -20, 0x0008
DWMWA_CLOAKED = 14
SWP_NOACTIVATE, SWP_NOZORDER = 0x0010, 0x0004


def on_screen(game):
    """在后台的游戏还摆在桌面上: 没最小化, 也不在别的虚拟桌面里。"""
    cloaked = wintypes.DWORD()
    dwmapi.DwmGetWindowAttribute(game, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return not user32.IsIconic(game) and not cloaked.value


def layer(bar, game, front):
    """框该排到哪个窗口后面(SetWindowPos 的 hWndInsertAfter), 已经在该在的那层就是 None。"""
    topmost = user32.GetWindowLongW(bar, GWL_EXSTYLE) & WS_EX_TOPMOST
    if front or user32.GetWindowLongW(game, GWL_EXSTYLE) & WS_EX_TOPMOST:
        return None if topmost else HWND_TOPMOST
    above = user32.GetWindow(game, GW_HWNDPREV)
    if above == bar:
        return None
    if above:
        ctypes.set_last_error(0)
        ex = user32.GetWindowLongW(above, GWL_EXSTYLE)
        if not (ex & WS_EX_TOPMOST) and (ex or not ctypes.get_last_error()):
            return above
    # 游戏上面只有置顶(或跨权限不可读)的窗口: 排在它们后面会跟着变成置顶或失败, 改成不置顶的里面最高的。
    # HWND_TOP 越不过正用着的窗口, 可能还在游戏下面: 先置顶, 下一次再取消
    return HWND_NOTOPMOST if topmost else HWND_TOPMOST


class KeyBar(QWidget):
    heard = Signal()

    def __init__(self, config):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowTransparentForInput
                         | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.resize(WIDTH, HEIGHT)  # 定过大小, 显示时 Qt 才不会自己改
        self._config = config
        self._events = collections.deque()
        self._fight = self._flow = self._path = self._log = None
        self._row = KeyRow()
        self._drawn = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)
        self._motion = QTimer(self)
        self._motion.setTimerType(Qt.TimerType.PreciseTimer)
        self._motion.setInterval(FRAME_MS)
        self._motion.timeout.connect(self._animate)
        self.heard.connect(self._on_heard)
        self._watch = Watch(lambda: self._config.get(SHOW), self._hear)
        self._watch.install()

    def dispose(self):
        self._watch.uninstall()
        if self._log is not None:
            self._log.close()
            self._log = None
        self._timer.stop()
        self._motion.stop()
        self.close()

    def _hear(self, fight, event):
        """轴的线程里。"""
        self._events.append((fight, event))
        self.heard.emit()

    # --- 界面线程 ---------------------------------------------------------------------

    def _on_heard(self):
        if self._events:  # 挨着来的几条, 头一次就一起取走了
            self._tick(reposition=not self.isVisible())

    def _begin(self, fight, event):
        self._finish()
        self._path = flow_path([char['cls'] for char in event['team']])
        self._fight, self._flow = fight, KeyFlow(load_runs(self._path))
        log = self._open_log(event['wall'])
        self._log = _AsyncLiveLog(log) if isinstance(log, LiveLog) else log
        self._row.turn = None
        self._timer.start()

    def _finish(self):
        if self._fight is None:
            return
        runs = self._flow.runs()
        if runs:
            save_runs(self._path, runs)
        if self._log is not None:
            self._log.close()
        self._fight = self._flow = self._log = None
        self._timer.stop()
        self._motion.stop()
        self.hide()

    @staticmethod
    def _open_log(wall):
        try:
            hub = get_gamelog_hub(auto_start=True)
            if hub is not None and hub.running:
                return _HubKeyBarLog(hub, wall)
        except Exception:
            pass
        folder = find_log_dir()
        try:
            return LiveLog(folder, wall) if folder else None
        except OSError:
            return None

    def _tick(self, reposition=True):
        moved = False
        while self._events:
            fight, event = self._events.popleft()
            if event['e'] == 'start':
                self._begin(fight, event)
            if fight is self._fight:
                moved |= self._flow.feed(event)
        fight, flow = self._fight, self._flow
        if fight is None:
            return
        if not self._config.get(SHOW) or fight.gone:
            self._watch.stop(fight)
        if self._watch.fight is not fight:
            self._finish()
            return
        if self._log is not None:
            try:
                events, at = self._log.drain() if hasattr(self._log, 'drain') else self._log.read()
            except (OSError, ValueError):  # 读不了就退回一串只算一下
                self._log.close()
                self._log = events = at = None
            if at is not None:
                moved |= flow.feed_log(events, at)
        now = fight.now
        moved |= flow.tick(now)
        if flow.turn is not None and moved:
            self._row.show((fight, len(flow.turns)), flow.cls, flow.pressed, flow.coming,
                           flow.held and (now - flow.held[0], flow.held[1]))
        if reposition:
            self._place()
        if moved and not self._motion.isActive():
            self._drawn = time.perf_counter()
            self._motion.start()

    def _animate(self):
        now = time.perf_counter()
        if not self._row.step(now - self._drawn):
            self._motion.stop()
        self._drawn = now
        self.update()

    def _place(self):
        """跟着游戏窗口走。坐标都是物理像素, 直接交给 Windows, 免得几块屏幕缩放不一样时算错。"""
        window = getattr(getattr(og, 'device_manager', None), 'hwnd_window', None)
        top = PLACES.get(self._config.get(PLACE))
        if (top is None or window is None or getattr(window, 'is_child_session', False)
                or not hasattr(window, 'get_capture_origin')
                or not window.hwnd or not window.height
                or (not window.visible and not on_screen(window.hwnd))):
            self.hide()
            return
        x, y = window.get_capture_origin()
        scale = window.height / 1440
        width, height = round(WIDTH * scale), round(HEIGHT * scale)
        want = (x + (window.width - width) // 2, y + round(window.height * top - ABOVE * scale), width, height)
        hwnd = int(self.winId())
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        shown = self.isVisible()
        after = layer(hwnd, window.hwnd, window.visible)
        if (not shown or after is not None
                or want != (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)):
            user32.SetWindowPos(hwnd, after, *want, SWP_NOACTIVATE | (SWP_NOZORDER if after is None else 0))
        if not shown:
            self.show()

    def paintEvent(self, _event):
        if self._row.turn is None:
            return
        painter = QPainter(self)
        self._row.paint(painter, self.width() / WIDTH, self.devicePixelRatioF())
