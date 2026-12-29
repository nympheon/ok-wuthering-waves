"""找游戏窗口, 从桌面上拷它的画面。游戏要露在外面(在前台)才拷得到, 悬浮地图也只在这时候显示。"""
import ctypes
import os
from ctypes import wintypes

import cv2
import numpy as np

from . import HEIGHT, WIDTH

GAME_CLASS, GAME_EXE = 'UnrealWindow', 'client-win64-shipping.exe'
# 离屏 Qt 会话只处理路线和进程通信，不能采集桌面或占用系统热键。
OFFSCREEN = os.environ.get('QT_QPA_PLATFORM') == 'offscreen'
MIN_HEIGHT = 700  # 再小水印就糊得读不出了
SRCCOPY = 0x00CC0020
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# 用自己的 WinDLL 实例声明签名, 不影响别处在用的 ctypes.windll
user32 = ctypes.WinDLL('user32', use_last_error=True)
gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [ENUM_PROC, wintypes.LPARAM]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
for _name in ('IsWindow', 'IsWindowVisible', 'IsIconic'):
    getattr(user32, _name).argtypes = [wintypes.HWND]
user32.GetDC.argtypes, user32.GetDC.restype = [wintypes.HWND], wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
gdi32.CreateCompatibleDC.argtypes, gdi32.CreateCompatibleDC.restype = [wintypes.HDC], wintypes.HDC
gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
                                   wintypes.HANDLE, wintypes.DWORD]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes, gdi32.SelectObject.restype = [wintypes.HDC, wintypes.HGDIOBJ], wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.BitBlt.argtypes = [wintypes.HDC] + [ctypes.c_int] * 4 + [wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def exe_name(hwnd):
    """窗口是哪个程序的(小写文件名); 查不到是空的。"""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    process = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not process:
        return ''
    try:
        path, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        if not kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size)):
            return ''
        return os.path.basename(path.value).lower()
    finally:
        kernel32.CloseHandle(process)


def find_game():
    """游戏窗口的句柄, 没开是 None。按程序名认, 国服国际服标题不一样; 开了几个就要正在用的那个。"""
    if OFFSCREEN:
        return None
    found = []

    def check(hwnd, _):
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        if name.value == GAME_CLASS and user32.IsWindowVisible(hwnd) and exe_name(hwnd) == GAME_EXE:
            found.append(hwnd)
        return True

    user32.EnumWindows(ENUM_PROC(check), 0)
    front = user32.GetForegroundWindow()
    return front if front in found else found[0] if found else None


def client_rect(hwnd):
    """游戏画面在桌面上的 (x, y, 宽, 高), 物理像素。"""
    rect, origin = wintypes.RECT(), wintypes.POINT(0, 0)
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    user32.ClientToScreen(hwnd, ctypes.byref(origin))
    return origin.x, origin.y, rect.right, rect.bottom


def supported(width, height):
    """画面能不能用: 16:9(差几个像素没关系), 而且不太小。"""
    return height >= MIN_HEIGHT and abs(width * 9 - height * 16) <= 16 * 9


class BitmapInfo(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('width', wintypes.LONG), ('height', wintypes.LONG),
                ('planes', wintypes.WORD), ('bits', wintypes.WORD), ('compression', wintypes.DWORD),
                ('image_size', wintypes.DWORD), ('x_per_meter', wintypes.LONG), ('y_per_meter', wintypes.LONG),
                ('colors_used', wintypes.DWORD), ('colors_important', wintypes.DWORD)]


class Bitmap:
    """一块能当 numpy 数组读的位图。"""

    def __init__(self, width, height):
        info = BitmapInfo(40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        self.dc = gdi32.CreateCompatibleDC(None)
        self.handle = gdi32.CreateDIBSection(None, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
        if not self.dc or not self.handle:
            raise OSError('建不了截图用的位图')
        self.old = gdi32.SelectObject(self.dc, self.handle)
        self.pixels = np.ctypeslib.as_array(ctypes.cast(bits, ctypes.POINTER(ctypes.c_ubyte)), (height, width, 4))

    def close(self):
        self.pixels = None
        gdi32.SelectObject(self.dc, self.old)
        gdi32.DeleteObject(self.handle)
        gdi32.DeleteDC(self.dc)


class Screen:
    """截游戏画面的一块。框都用 1440p 的坐标, 截出来也缩放到 1440p。"""

    def __init__(self):
        self.hwnd = None
        self.rect = None
        self._bitmaps = {}

    def update(self):
        """跟上窗口的位置, 返回 (x, y, 宽, 高)。"""
        rect = client_rect(self.hwnd)
        if self.rect is None or rect[2:] != self.rect[2:]:
            self.close()
        self.rect = rect
        return rect

    def close(self):
        for bitmap in self._bitmaps.values():
            bitmap.close()
        self._bitmaps.clear()

    def _copy(self, x, y, width, height):
        bitmap = self._bitmaps.get((width, height))
        if bitmap is None:
            bitmap = self._bitmaps[width, height] = Bitmap(width, height)
        desktop = user32.GetDC(None)
        try:
            if not gdi32.BitBlt(bitmap.dc, 0, 0, width, height, desktop, self.rect[0] + x, self.rect[1] + y, SRCCOPY):
                raise OSError('截不到屏幕')
        finally:
            user32.ReleaseDC(None, desktop)
        gdi32.GdiFlush()
        return bitmap.pixels[:, :, :3].copy()

    def take(self, box=(0, 0, WIDTH, HEIGHT)):
        """box: (x, y, 宽, 高)。返回 BGR。"""
        scale = self.rect[3] / HEIGHT
        image = self._copy(*(int(round(value * scale)) for value in box))
        if abs(scale - 1) < 1e-6:
            return image
        return cv2.resize(image, box[2:], interpolation=cv2.INTER_AREA if scale > 1 else cv2.INTER_CUBIC)
