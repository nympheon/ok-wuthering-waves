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
from src.coco.gamelog_hub import get_gamelog_hub, is_live_fusion_enabled, local_log_allowed
from src.coco.recorder.gamelog import LiveLog, find_log_dir
from src.coco.thread_priority import pin_background_thread_to_ecores

from . import PLACE, PLACES, SHOW
from .flow import LOG_DEAD, KeyFlow, flow_path, load_runs, save_runs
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
        self.gap = False

    def drain(self):
        events, last_wall, self.gap = self._sub.drain(with_gap=True)
        if not events and last_wall is None:
            return [], None
        rel = []
        for ev in events:
            k = ev.get('k')
            if k in ('swap', 'skill', 'skill_end', 'rej'):
                item = dict(ev)
                item['t'] = round(ev['t'] - self._wall0, 3)
                if 't0' in ev:
                    item['t0'] = round(ev['t0'] - self._wall0, 3)
                rel.append(item)
        at = round(last_wall - self._wall0, 3) if last_wall is not None else None
        return rel, at

    def close(self):
        self._sub.close()


class _AsyncLiveLog:
    """Poll LiveLog on a low-priority background thread so Qt UI never blocks on disk I/O."""

    def __init__(self, wall0):
        self._wall0 = wall0
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._events = []
        self._at = None
        self._failed = False
        self.gap = self._pending_gap = False
        self._thread = threading.Thread(target=self._run, name='KeyBarLiveLog', daemon=True)
        self._thread.start()

    def _run(self):
        pin_background_thread_to_ecores()
        try:
            folder = find_log_dir()
            if not folder:
                return
            log = LiveLog(folder, self._wall0)
            try:
                generation = log.generation
                while not self._stop.is_set():
                    events, at = log.read()
                    if at is not None or generation != log.generation:
                        with self._lock:
                            if generation != log.generation or len(self._events) + len(events) > 4096:
                                generation = log.generation
                                self._pending_gap = True
                                self._events.clear()
                            self._events.extend(events[-4096:])
                            self._at = at
                    self._stop.wait(LOG_POLL_INTERVAL)
            finally:
                log.close()
        except (OSError, ValueError):
            with self._lock:
                self._failed = True

    def drain(self):
        with self._lock:
            if self._failed:
                raise OSError('LiveLog read failed')
            events, at = self._events, self._at
            self._events = []
            self._at = None
            self.gap, self._pending_gap = self._pending_gap, False
            return events, at

    def close(self):
        # The worker owns the handle. Never wait for disk I/O on the Qt thread.
        self._stop.set()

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
        self._log = self._open_log(event['wall'], fight.task)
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
    def _open_log(wall, task=None):
        if not local_log_allowed(task):
            return None
        try:
            hub = get_gamelog_hub(auto_start=True) if is_live_fusion_enabled() else None
            if hub is not None and hub.running:
                return _HubKeyBarLog(hub, wall)
        except (OSError, RuntimeError):
            pass
        return _AsyncLiveLog(wall)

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
                if not local_log_allowed(fight.task):
                    raise OSError('Non-local game window')
                events, at = self._log.drain()
                if self._log.gap:
                    flow.reset_log()
            except (OSError, ValueError):  # 读不了就退回一串只算一下
                self._log.close()
                self._log = events = at = None
                flow.reset_log()
            if at is not None and -0.1 <= fight.now - at <= LOG_DEAD:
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
