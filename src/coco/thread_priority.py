"""Lower Windows priority for EchoDesk background worker threads (favors E-cores on hybrid CPUs)."""

import ctypes
from ctypes import wintypes
import os

THREAD_PRIORITY_BELOW_NORMAL = -1

_kernel32 = None


def _get_kernel32():
    global _kernel32
    if _kernel32 is None:
        lib = ctypes.WinDLL('kernel32', use_last_error=True)
        lib.GetCurrentThread.argtypes = []
        lib.GetCurrentThread.restype = wintypes.HANDLE
        lib.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
        lib.SetThreadPriority.restype = wintypes.BOOL
        _kernel32 = lib
    return _kernel32


def set_background_thread_priority():
    """Hint Windows scheduler to keep background work off latency-sensitive P-cores."""
    if os.name != 'nt':
        return False
    try:
        lib = _get_kernel32()
        return bool(lib.SetThreadPriority(lib.GetCurrentThread(), THREAD_PRIORITY_BELOW_NORMAL))
    except Exception:
        return False
