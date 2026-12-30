"""Win32 declarations for relative mouse motion in the map overlay process."""
import ctypes
from ctypes import wintypes as w

user32 = ctypes.WinDLL('user32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)

WM_INPUT = 0x00FF
PM_REMOVE = 1
QS_ALLINPUT = 0x04FF
RIM_TYPEMOUSE = 0
RID_INPUT = 0x10000003
RIDEV_REMOVE = 0x00000001
RIDEV_INPUTSINK = 0x00000100
HID_USAGE_PAGE_GENERIC = 0x01
HID_USAGE_MOUSE = 0x02
HWND_MESSAGE = -3

LRESULT = w.LPARAM
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [('style', w.UINT), ('lpfnWndProc', WNDPROC), ('cbClsExtra', ctypes.c_int),
                ('cbWndExtra', ctypes.c_int), ('hInstance', w.HINSTANCE), ('hIcon', w.HICON),
                ('hCursor', w.HANDLE), ('hbrBackground', w.HBRUSH), ('lpszMenuName', w.LPCWSTR),
                ('lpszClassName', w.LPCWSTR)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [('usUsagePage', w.USHORT), ('usUsage', w.USHORT), ('dwFlags', w.DWORD), ('hwndTarget', w.HWND)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [('dwType', w.DWORD), ('dwSize', w.DWORD), ('hDevice', w.HANDLE), ('wParam', w.WPARAM)]


class RAWMOUSE(ctypes.Structure):
    # usFlags 后面那个联合体按 ULONG 对齐, 中间空 2 字节
    _fields_ = [('usFlags', w.USHORT), ('_pad', w.USHORT), ('usButtonFlags', w.USHORT),
                ('usButtonData', ctypes.c_short), ('ulRawButtons', w.ULONG), ('lLastX', w.LONG),
                ('lLastY', w.LONG), ('ulExtraInformation', w.ULONG)]


class RAWINPUT(ctypes.Structure):
    _fields_ = [('header', RAWINPUTHEADER), ('mouse', RAWMOUSE)]


def _sig(dll, name, restype, *argtypes):
    function = getattr(dll, name)
    function.restype = restype
    function.argtypes = argtypes
    return function


_sig(user32, 'DefWindowProcW', LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
_sig(user32, 'RegisterClassW', w.ATOM, ctypes.POINTER(WNDCLASSW))
_sig(user32, 'UnregisterClassW', w.BOOL, w.LPCWSTR, w.HINSTANCE)
_sig(user32, 'CreateWindowExW', w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
     ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
_sig(user32, 'DestroyWindow', w.BOOL, w.HWND)
_sig(user32, 'RegisterRawInputDevices', w.BOOL, ctypes.POINTER(RAWINPUTDEVICE), w.UINT, w.UINT)
_sig(user32, 'GetRawInputData', w.UINT, w.HANDLE, w.UINT, w.LPVOID, ctypes.POINTER(w.UINT), w.UINT)
_sig(user32, 'MsgWaitForMultipleObjects', w.DWORD, w.DWORD, w.LPVOID, w.BOOL, w.DWORD, w.DWORD)
_sig(user32, 'PeekMessageW', w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
_sig(user32, 'GetForegroundWindow', w.HWND)
_sig(kernel32, 'GetModuleHandleW', w.HMODULE, w.LPCWSTR)
# 窗口过程直接用 DefWindowProcW: WM_INPUT 在消息循环里取, 不用 Python 回调
DEF_WINDOW_PROC = WNDPROC(ctypes.cast(user32.DefWindowProcW, ctypes.c_void_p).value)
