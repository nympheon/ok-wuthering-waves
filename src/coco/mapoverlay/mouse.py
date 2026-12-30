"""听鼠标动了多少, 换算成镜头转了多少。用 Raw Input(系统抄送一份给登记过的窗口), 不在输入链路上, 不影响游戏收到的。

2026-12-29 实机:
- 转 计数 * (SLOW + FAST * 1/60 秒里动了几个计数) 度, 上下再乘 UPRIGHT; 灵敏度玩家能改, look 照小地图和画面学着改 across、upright。
- 系统给后台程序的鼠标消息是 8 毫秒攒一批(每次停下后的第一条不攒), 一批要摊开在这段时间里, 不然会一顿一顿的。
- 画面不是马上转到位, 见 turned 的 late。
用手柄的话这里一直是 0, 全靠画面。按住 Alt、开着界面时有鼠标箭头, 那时动鼠标不转镜头。
"""
import bisect
import ctypes
import math
import threading
import time
from ctypes import wintypes

from . import rawmouse as raw

SLOW, FAST, UPRIGHT = .0624, 4.16e-4, .74
BATCH = .0095  # 离上一批不到这么多秒: 是系统攒着一起给的
KEEP_SECONDS = 3


class _Pointer(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.DWORD), ('flags', wintypes.DWORD), ('hCursor', wintypes.HANDLE),
                ('ptScreenPos', wintypes.POINT)]


def _pointing():
    """屏幕上有没有鼠标箭头。"""
    pointer = _Pointer(ctypes.sizeof(_Pointer))
    return bool(raw.user32.GetCursorInfo(ctypes.byref(pointer)) and pointer.flags & 1)


class Mouse(threading.Thread):
    def __init__(self, game=None):
        self._game = game
        super().__init__(name='map-overlay-mouse', daemon=True)
        self.across, self.upright = 1.0, UPRIGHT
        self._lock, self._stopping = threading.Lock(), False
        self._times, self._sums = [0.], [(0., 0.)]  # 到哪一刻一共转了 (朝向, 俯仰), 两个时刻中间是匀着转的
        self._last = 0.  # 上一批的时刻

    def stop(self):
        self._stopping = True
        if self.is_alive():
            self.join(1)

    def add(self, x, y, when):
        """收到一批; 测试也从这里喂。"""
        with self._lock:
            times, sums = self._times, self._sums
            gap = when - self._last
            together = gap < BATCH
            start = self._last if together else when - 1e-6
            yaw, pitch = sums[-1]
            pace = math.hypot(x, y) / 60 / max(gap, .002) if together else math.hypot(x, y)
            share = math.radians(SLOW + FAST * pace) * self.across
            if not together:
                times.append(start)
                sums.append((yaw, pitch))
            times.append(when)
            sums.append((yaw + x * share, pitch - y * share * self.upright))
            self._last = when
            if times[0] < when - 2 * KEEP_SECONDS:
                old = bisect.bisect_left(times, when - KEEP_SECONDS) - 1
                del times[:old], sums[:old]

    def _sum(self, when):
        after = bisect.bisect_right(self._times, when)
        if after == 0 or after == len(self._times):
            return self._sums[min(after, len(self._times) - 1)]
        (yaw, pitch), (next_yaw, next_pitch) = self._sums[after - 1:after + 1]
        start, end = self._times[after - 1:after + 1]
        share = (when - start) / (end - start)
        return yaw + (next_yaw - yaw) * share, pitch + (next_pitch - pitch) * share

    def turned(self, when, late=(0.,)):
        """到这一刻一共转了 (朝向, 俯仰), 弧度; 只有两次的差有意思。late: 分成几份, 每一份晚多少秒才看得到。"""
        with self._lock:
            sums = [self._sum(when - by) for by in late]
        return sum(yaw for yaw, _ in sums) / len(late), sum(pitch for _, pitch in sums) / len(late)

    def run(self):
        instance = raw.kernel32.GetModuleHandleW(None)
        name = f'MapOverlayMouse{id(self)}'
        kind = raw.WNDCLASSW(lpfnWndProc=raw.DEF_WINDOW_PROC, hInstance=instance, lpszClassName=name)
        raw.user32.RegisterClassW(ctypes.byref(kind))
        window = raw.user32.CreateWindowExW(0, name, name, 0, 0, 0, 0, 0, raw.HWND_MESSAGE, None, instance, None)
        try:
            if window and self._listen(raw.RIDEV_INPUTSINK, window):
                self._loop()
                self._listen(raw.RIDEV_REMOVE, None)
        finally:
            if window:
                raw.user32.DestroyWindow(window)
            raw.user32.UnregisterClassW(name, instance)

    @staticmethod
    def _listen(flags, window):
        device = raw.RAWINPUTDEVICE(raw.HID_USAGE_PAGE_GENERIC, raw.HID_USAGE_MOUSE, flags, window)
        return raw.user32.RegisterRawInputDevices(ctypes.byref(device), 1, ctypes.sizeof(device))

    def _loop(self):
        event, size, message = raw.RAWINPUT(), wintypes.UINT(), wintypes.MSG()
        header = ctypes.sizeof(raw.RAWINPUTHEADER)
        while not self._stopping:
            raw.user32.MsgWaitForMultipleObjects(0, None, False, 100, raw.QS_ALLINPUT)
            while raw.user32.PeekMessageW(ctypes.byref(message), None, 0, 0, raw.PM_REMOVE):
                if message.message == raw.WM_INPUT and raw.user32.GetForegroundWindow() == self._game and not _pointing():
                    size.value = ctypes.sizeof(event)
                    got = raw.user32.GetRawInputData(message.lParam, raw.RID_INPUT, ctypes.byref(event),
                                                     ctypes.byref(size), header)
                    moved = event.mouse
                    if got == ctypes.sizeof(event) and event.header.dwType == raw.RIM_TYPEMOUSE \
                            and not moved.usFlags & 1 and (moved.lLastX or moved.lLastY):  # 1: 数位板那种绝对位置
                        self.add(moved.lLastX, moved.lLastY, time.perf_counter())
                raw.user32.DefWindowProcW(message.hWnd, message.message, message.wParam, message.lParam)
