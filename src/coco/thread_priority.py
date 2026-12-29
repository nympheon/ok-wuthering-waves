"""Windows background thread scheduling helpers (priority + E-Core CPU-set pinning on hybrid CPUs)."""

import ctypes
from ctypes import wintypes
import os
import struct
import threading

THREAD_PRIORITY_BELOW_NORMAL = -1
_RELATION_PROCESSOR_CORE = 0

_kernel32 = None
_ecore_lock = threading.Lock()
_ecore_info_cached = None


def _get_kernel32():
    global _kernel32
    if _kernel32 is None:
        lib = ctypes.WinDLL('kernel32', use_last_error=True)
        lib.GetCurrentThread.argtypes = []
        lib.GetCurrentThread.restype = wintypes.HANDLE
        lib.SetThreadPriority.argtypes = [wintypes.HANDLE, ctypes.c_int]
        lib.SetThreadPriority.restype = wintypes.BOOL
        lib.GetLogicalProcessorInformationEx.argtypes = [
            wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
        ]
        lib.GetLogicalProcessorInformationEx.restype = wintypes.BOOL
        if hasattr(lib, 'GetSystemCpuSetInformation'):
            lib.GetSystemCpuSetInformation.argtypes = [
                ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG),
                wintypes.HANDLE, wintypes.ULONG,
            ]
            lib.GetSystemCpuSetInformation.restype = wintypes.BOOL
        if hasattr(lib, 'SetThreadSelectedCpuSets'):
            lib.SetThreadSelectedCpuSets.argtypes = [
                wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG), wintypes.ULONG,
            ]
            lib.SetThreadSelectedCpuSets.restype = wintypes.BOOL
        _kernel32 = lib
    return _kernel32


def _query_ecore_cpu_sets():
    """Detect hybrid CPU E-Core (minimum EfficiencyClass) CPU Set IDs on Windows 10/11."""
    if os.name != 'nt':
        return {'hybrid': False, 'ecore_count': 0, 'total_cores': os.cpu_count() or 0, 'cpu_set_ids': ()}
    lib = _get_kernel32()
    if not hasattr(lib, 'GetSystemCpuSetInformation') or not hasattr(lib, 'SetThreadSelectedCpuSets'):
        return {'hybrid': False, 'ecore_count': 0, 'total_cores': os.cpu_count() or 0, 'cpu_set_ids': ()}
    needed = wintypes.ULONG(0)
    lib.GetSystemCpuSetInformation(None, 0, ctypes.byref(needed), None, 0)
    if needed.value == 0:
        return {'hybrid': False, 'ecore_count': 0, 'total_cores': os.cpu_count() or 0, 'cpu_set_ids': ()}
    buf = ctypes.create_string_buffer(needed.value)
    if not lib.GetSystemCpuSetInformation(buf, needed.value, ctypes.byref(needed), None, 0):
        return {'hybrid': False, 'ecore_count': 0, 'total_cores': os.cpu_count() or 0, 'cpu_set_ids': ()}
    raw = buf.raw[:needed.value]
    off = 0
    entries = []
    # SYSTEM_CPU_SET_INFORMATION: Size(4), Type(4), Id(4), Group(2), LogicalProcessorIndex(1),
    # CoreIndex(1), LastLevelCacheIndex(1), NumaNodeIndex(1), EfficiencyClass(1), ...
    while off + 20 <= len(raw):
        size, info_type = struct.unpack_from('<II', raw, off)
        if size == 0:
            break
        if info_type == 0 and off + 19 <= len(raw):
            cpu_set_id = struct.unpack_from('<I', raw, off + 8)[0]
            eff_class = raw[off + 18]
            entries.append((cpu_set_id, eff_class))
        off += size
    if not entries:
        return {'hybrid': False, 'ecore_count': 0, 'total_cores': os.cpu_count() or 0, 'cpu_set_ids': ()}
    classes = {eff for _, eff in entries}
    if len(classes) <= 1:
        return {'hybrid': False, 'ecore_count': 0, 'total_cores': len(entries), 'cpu_set_ids': ()}
    min_eff = min(classes)
    ecore_ids = tuple(cid for cid, eff in entries if eff == min_eff)
    return {
        'hybrid': True,
        'ecore_count': len(ecore_ids),
        'total_cores': len(entries),
        'cpu_set_ids': ecore_ids,
    }


def ecore_topology():
    """Return cached hybrid CPU E-Core topology dictionary."""
    global _ecore_info_cached
    if _ecore_info_cached is None:
        with _ecore_lock:
            if _ecore_info_cached is None:
                try:
                    _ecore_info_cached = _query_ecore_cpu_sets()
                except Exception:
                    _ecore_info_cached = {
                        'hybrid': False, 'ecore_count': 0,
                        'total_cores': os.cpu_count() or 0, 'cpu_set_ids': (),
                    }
    return _ecore_info_cached


def set_background_thread_priority():
    """Hint Windows scheduler to keep background work off latency-sensitive P-cores."""
    if os.name != 'nt':
        return False
    try:
        lib = _get_kernel32()
        return bool(lib.SetThreadPriority(lib.GetCurrentThread(), THREAD_PRIORITY_BELOW_NORMAL))
    except Exception:
        return False


def pin_background_thread_to_ecores():
    """Soft-pin the current thread to E-Cores via SetThreadSelectedCpuSets + below-normal priority.

    Returns dict {'pinned': bool, 'ecore_count': int, 'hybrid': bool}.
    """
    set_background_thread_priority()
    info = ecore_topology()
    ids = info['cpu_set_ids']
    if not info['hybrid'] or not ids:
        return {'pinned': False, 'ecore_count': 0, 'hybrid': False}
    try:
        lib = _get_kernel32()
        arr = (wintypes.ULONG * len(ids))(*ids)
        ok = bool(lib.SetThreadSelectedCpuSets(lib.GetCurrentThread(), arr, len(ids)))
        return {'pinned': ok, 'ecore_count': len(ids), 'hybrid': True}
    except Exception:
        return {'pinned': False, 'ecore_count': len(ids), 'hybrid': True}

