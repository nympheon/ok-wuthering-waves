"""Win32 directory wakeups for the read-only Client.log hub."""
import ctypes
from ctypes import wintypes
import os
import threading


class _DirWatcher:
    """Directory notifications are hints only. The hub still polls on timeouts."""

    def __init__(self, folder):
        self._stop_lock = threading.Lock()
        self._dir_handle = None
        self._dir_event = None
        self._stop_event = None
        self._buf = None
        self._ov = None
        self._pending = False
        self._k32 = None
        if os.name != 'nt' or not folder or not os.path.isdir(folder):
            return
        try:
            k32 = ctypes.WinDLL('kernel32', use_last_error=True)
            k32.CreateFileW.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
            ]
            k32.CreateFileW.restype = wintypes.HANDLE
            k32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
            k32.CreateEventW.restype = wintypes.HANDLE
            k32.SetEvent.argtypes = [wintypes.HANDLE]
            k32.SetEvent.restype = wintypes.BOOL
            k32.ResetEvent.argtypes = [wintypes.HANDLE]
            k32.ResetEvent.restype = wintypes.BOOL
            k32.CancelIoEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
            k32.CancelIoEx.restype = wintypes.BOOL
            k32.GetOverlappedResult.argtypes = [
                wintypes.HANDLE, wintypes.LPVOID, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
            ]
            k32.GetOverlappedResult.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            k32.WaitForMultipleObjects.argtypes = [
                wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD,
            ]
            k32.WaitForMultipleObjects.restype = wintypes.DWORD
            k32.ReadDirectoryChangesW.argtypes = [
                wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID, wintypes.LPVOID,
            ]
            k32.ReadDirectoryChangesW.restype = wintypes.BOOL

            invalid = wintypes.HANDLE(-1).value
            # FILE_LIST_DIRECTORY (1), FILE_SHARE_READ|WRITE|DELETE (7),
            # OPEN_EXISTING (3), FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OVERLAPPED (0x42000000)
            hdir = k32.CreateFileW(os.fsdecode(folder), 0x0001, 0x7, None, 3, 0x42000000, None)
            if not hdir or hdir == invalid:
                return
            self._k32 = k32
            self._dir_handle = hdir
            self._dir_event = k32.CreateEventW(None, True, False, None)
            self._stop_event = k32.CreateEventW(None, True, False, None)
            if not self._dir_event or not self._stop_event:
                self.close()
                return

            class _OVERLAPPED(ctypes.Structure):
                _fields_ = [
                    ('Internal', ctypes.c_size_t),
                    ('InternalHigh', ctypes.c_size_t),
                    ('Offset', wintypes.DWORD),
                    ('OffsetHigh', wintypes.DWORD),
                    ('hEvent', wintypes.HANDLE),
                ]

            self._buf = ctypes.create_string_buffer(4096)
            self._ov = _OVERLAPPED()
            self._ov.hEvent = self._dir_event
            self._arm()
        except Exception:
            self.close()

    @property
    def usable(self):
        return self._dir_handle is not None

    def _arm(self):
        if not self._dir_handle or self._pending:
            return
        if not self._k32.ResetEvent(self._dir_event):
            self.close()
            return
        self._ov.Internal = 0
        self._ov.InternalHigh = 0
        # FILE_NOTIFY_CHANGE_FILE_NAME | SIZE | LAST_WRITE
        self._pending = bool(self._k32.ReadDirectoryChangesW(
            self._dir_handle, self._buf, len(self._buf), False, 0x19,
            None, ctypes.byref(self._ov), None,
        ))
        if not self._pending:
            self.close()

    def wait(self, timeout_sec):
        if not self.usable:
            return False
        handles = (wintypes.HANDLE * 2)(self._stop_event, self._dir_event)
        rc = self._k32.WaitForMultipleObjects(2, handles, False, max(1, int(timeout_sec * 1000)))
        if rc == 0:
            return True
        if rc == 1:
            size = wintypes.DWORD()
            ok = self._k32.GetOverlappedResult(self._dir_handle, ctypes.byref(self._ov), ctypes.byref(size), False)
            error = 0 if ok else ctypes.get_last_error()
            self._pending = error == 996  # ERROR_IO_INCOMPLETE
            if ok or error == 1022:  # ERROR_NOTIFY_ENUM_DIR: scan the path, as on any wakeup
                self._arm()
            else:
                self.close()
        elif rc != 258:  # WAIT_TIMEOUT
            self.close()
        return False

    def signal_stop(self):
        with self._stop_lock:
            if self._stop_event:
                self._k32.SetEvent(self._stop_event)

    def close(self):
        # Only the watching thread closes the handles. Other threads may signal it.
        k32 = self._k32
        if not k32:
            return
        if self._pending:
            # Cancellation is asynchronous, and normal completion can win the race.
            # Keep both the OVERLAPPED and its output buffer alive until completion.
            ov = ctypes.byref(self._ov)
            k32.CancelIoEx(self._dir_handle, ov)
            size = wintypes.DWORD()
            k32.GetOverlappedResult(self._dir_handle, ov, ctypes.byref(size), True)
            self._pending = False
        with self._stop_lock:
            for handle in (self._dir_handle, self._dir_event, self._stop_event):
                if handle:
                    k32.CloseHandle(handle)
            self._dir_handle = self._dir_event = self._stop_event = self._k32 = None
