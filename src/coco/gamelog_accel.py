"""High-speed Client.log decryption and ciphertext-space scanning accelerator.

Loads the optional local C DLL (src/coco/gamelog_native/gamelog_accel_x64.dll) built
for AVX2 + GFNI (VGF2P8AFFINEQB) via ctypes.CDLL (which releases the GIL on every call),
and transparently falls back to a pure-Python ciphertext-space scanner when the DLL is
absent or unavailable.
"""
import ctypes
import os
import re
import threading
from pathlib import Path

_XOR_DEC = bytes(b ^ (0xA5 if b & 1 else 0xEF) for b in range(256))
_XOR_ENC = bytes(_XOR_DEC.index(b) for b in range(256))

GL_FEAT_AVX2 = 1
GL_FEAT_GFNI = 2
GL_ERR_OVERFLOW = -2

_DLL_PATH = Path(__file__).resolve().parent / 'gamelog_native' / 'gamelog_accel_x64.dll'
_LOAD_LOCK = threading.Lock()
_LIB = None
_LIB_CHECKED = False
_CPU_FEATS = 0
_MATCHER_CACHE = {}
_MATCHER_LOCK = threading.Lock()


def _configure_lib(lib):
    c_u8_p = ctypes.POINTER(ctypes.c_uint8)
    c_u32_p = ctypes.POINTER(ctypes.c_uint32)

    lib.gl_cpu_features.argtypes = []
    lib.gl_cpu_features.restype = ctypes.c_int

    lib.gl_decrypt_buffer.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    lib.gl_decrypt_buffer.restype = None

    lib.gl_decrypt_buffer_mode.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
    lib.gl_decrypt_buffer_mode.restype = None

    lib.gl_encrypt_buffer.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    lib.gl_encrypt_buffer.restype = None

    lib.gl_rfind_needle.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
    lib.gl_rfind_needle.restype = ctypes.c_int64

    lib.gl_matcher_create.argtypes = [ctypes.c_void_p, c_u32_p, c_u32_p, ctypes.c_int, ctypes.c_int]
    lib.gl_matcher_create.restype = ctypes.c_void_p

    lib.gl_matcher_free.argtypes = [ctypes.c_void_p]
    lib.gl_matcher_free.restype = None

    lib.gl_filter_chunk.argtypes = [
        ctypes.c_void_p,   # matcher
        ctypes.c_void_p,   # raw
        ctypes.c_size_t,   # len
        ctypes.c_int,      # require_csharp
        ctypes.c_void_p,   # start_ts
        ctypes.c_size_t,   # start_len
        ctypes.c_void_p,   # end_ts
        ctypes.c_size_t,   # end_len
        ctypes.c_void_p,   # out_buf
        ctypes.c_size_t,   # out_cap
        ctypes.POINTER(ctypes.c_size_t),  # out_written
        ctypes.c_void_p,   # out_last_stamp (23B)
        ctypes.POINTER(ctypes.c_int32),   # out_has_last
    ]
    lib.gl_filter_chunk.restype = ctypes.c_int32
    # Keep unused alias quiet
    _ = c_u8_p


def _load_native():
    global _LIB, _LIB_CHECKED, _CPU_FEATS
    if _LIB_CHECKED:
        return _LIB
    with _LOAD_LOCK:
        if _LIB_CHECKED:
            return _LIB
        _LIB_CHECKED = True
        if os.name != 'nt' or not _DLL_PATH.is_file():
            return None
        try:
            lib = ctypes.CDLL(str(_DLL_PATH))
            _configure_lib(lib)
            _CPU_FEATS = int(lib.gl_cpu_features())
            _LIB = lib
        except OSError:
            _LIB = None
            _CPU_FEATS = 0
        return _LIB


def reload_native():
    """Force reload of the native DLL (used by build script and tests)."""
    global _LIB, _LIB_CHECKED, _CPU_FEATS
    with _LOAD_LOCK, _MATCHER_LOCK:
        for handle in _MATCHER_CACHE.values():
            if _LIB is not None and handle:
                try:
                    _LIB.gl_matcher_free(handle)
                except Exception:
                    pass
        _MATCHER_CACHE.clear()
        _LIB = None
        _LIB_CHECKED = False
        _CPU_FEATS = 0
    return _load_native() is not None


def engine_info():
    """Describe the active Client.log decryption/scanning backend."""
    lib = _load_native()
    if lib is None:
        return {
            'native': False,
            'name': 'python_cipher',
            'label': 'Python 密文回退',
            'avx2': False,
            'gfni': False,
        }
    has_avx2 = bool(_CPU_FEATS & GL_FEAT_AVX2)
    has_gfni = bool(_CPU_FEATS & GL_FEAT_GFNI)
    if has_avx2 and has_gfni:
        name, label = 'native_gfni', 'C-DLL (AVX2+GFNI)'
    elif has_avx2:
        name, label = 'native_avx2', 'C-DLL (AVX2)'
    else:
        name, label = 'native_scalar', 'C-DLL (Scalar)'
    return {
        'native': True,
        'name': name,
        'label': label,
        'avx2': has_avx2,
        'gfni': has_gfni,
    }


class _PyBuffer(ctypes.Structure):
    _fields_ = [
        ('buf', ctypes.c_void_p),
        ('obj', ctypes.py_object),
        ('len', ctypes.c_ssize_t),
        ('itemsize', ctypes.c_ssize_t),
        ('readonly', ctypes.c_int),
        ('ndim', ctypes.c_int),
        ('format', ctypes.c_char_p),
        ('shape', ctypes.POINTER(ctypes.c_ssize_t)),
        ('strides', ctypes.POINTER(ctypes.c_ssize_t)),
        ('suboffsets', ctypes.POINTER(ctypes.c_ssize_t)),
        ('internal', ctypes.c_void_p),
    ]


_PY_BUF_SIMPLE = 0
_get_buffer = ctypes.pythonapi.PyObject_GetBuffer
_get_buffer.argtypes = [ctypes.py_object, ctypes.POINTER(_PyBuffer), ctypes.c_int]
_get_buffer.restype = ctypes.c_int
_release_buffer = ctypes.pythonapi.PyBuffer_Release
_release_buffer.argtypes = [ctypes.POINTER(_PyBuffer)]
_release_buffer.restype = None
_bytes_alloc = ctypes.pythonapi.PyBytes_FromStringAndSize
_bytes_alloc.argtypes = [ctypes.c_char_p, ctypes.c_ssize_t]
_bytes_alloc.restype = ctypes.py_object
_bytes_as_ptr = ctypes.pythonapi.PyBytes_AsString
_bytes_as_ptr.argtypes = [ctypes.py_object]
_bytes_as_ptr.restype = ctypes.c_void_p


class _PinnedReadBuffer:
    """Zero-copy C pointer to any contiguous Python buffer (bytes, bytearray, memoryview, mmap)."""

    __slots__ = ('_view', '_acquired', 'ptr', 'length')

    def __init__(self, obj):
        self._view = _PyBuffer()
        self._acquired = False
        self.ptr = None
        self.length = 0
        if _get_buffer(obj, ctypes.byref(self._view), _PY_BUF_SIMPLE) != 0:
            raise TypeError(f'Object {type(obj).__name__} does not support contiguous buffer protocol')
        self._acquired = True
        self.ptr = self._view.buf
        self.length = int(self._view.len)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        if self._acquired:
            _release_buffer(ctypes.byref(self._view))
            self._acquired = False


def decrypt_bytes(data, *, force_mode=0, use_native=True):
    """Decrypt XOR-obfuscated Client.log bytes into plaintext bytes (zero-copy single alloc)."""
    if not data:
        return b''
    lib = _load_native() if use_native else None
    if lib is not None:
        with _PinnedReadBuffer(data) as pin:
            out = _bytes_alloc(None, pin.length)
            out_ptr = _bytes_as_ptr(out)
            lib.gl_decrypt_buffer_mode(out_ptr, pin.ptr, pin.length, int(force_mode))
            return out
    if isinstance(data, bytes):
        return data.translate(_XOR_DEC)
    return bytes(data).translate(_XOR_DEC)


def encrypt_bytes(data, *, use_native=True):
    """Encode plaintext bytes into Client.log XOR ciphertext (zero-copy single alloc)."""
    if not data:
        return b''
    lib = _load_native() if use_native else None
    if lib is not None:
        with _PinnedReadBuffer(data) as pin:
            out = _bytes_alloc(None, pin.length)
            out_ptr = _bytes_as_ptr(out)
            lib.gl_encrypt_buffer(out_ptr, pin.ptr, pin.length)
            return out
    if isinstance(data, bytes):
        return data.translate(_XOR_ENC)
    return bytes(data).translate(_XOR_ENC)


def rfind_ciphertext(raw_buf, plain_needle, *, end=None, is_xor=True, use_native=True):
    """Find the last occurrence of plain_needle in raw_buf[:end] without decrypting."""
    needle = plain_needle.translate(_XOR_ENC) if is_xor else plain_needle
    if not needle:
        return -1
    lib = _load_native() if use_native else None
    if lib is not None:
        with _PinnedReadBuffer(raw_buf) as pin, _PinnedReadBuffer(needle) as npin:
            limit = pin.length if end is None else min(pin.length, max(0, int(end)))
            if limit < npin.length:
                return -1
            return int(lib.gl_rfind_needle(pin.ptr, limit, npin.ptr, npin.length))
    if end is None:
        return raw_buf.rfind(needle)
    return raw_buf.rfind(needle, 0, max(0, int(end)))


def _get_native_matcher(needles, is_xor):
    key = (tuple(needles), bool(is_xor))
    with _MATCHER_LOCK:
        handle = _MATCHER_CACHE.get(key)
        if handle is not None:
            return handle
        lib = _load_native()
        if lib is None:
            return None
        blob = bytearray()
        offs = []
        lens = []
        for n in needles:
            offs.append(len(blob))
            lens.append(len(n))
            blob.extend(n)
        c_offs = (ctypes.c_uint32 * len(offs))(*offs)
        c_lens = (ctypes.c_uint32 * len(lens))(*lens)
        with _PinnedReadBuffer(blob) as bpin:
            handle = lib.gl_matcher_create(bpin.ptr, c_offs, c_lens, len(needles), 1 if is_xor else 0)
        if handle:
            _MATCHER_CACHE[key] = handle
        return handle


_PY_FILTER_CACHE = {}


def _get_py_filter(needles, is_xor):
    key = (tuple(needles), bool(is_xor))
    cached = _PY_FILTER_CACHE.get(key)
    if cached is not None:
        return cached
    enc_needles = tuple(n.translate(_XOR_ENC) if is_xor else n for n in needles)
    # Build ciphertext regex for pure-Python fallback
    enc_re = re.compile(b'|'.join(re.escape(n) for n in enc_needles))
    nl = b'\n'.translate(_XOR_ENC) if is_xor else b'\n'
    csharp = b'[C#]'.translate(_XOR_ENC) if is_xor else b'[C#]'
    cached = (enc_re, nl, csharp)
    _PY_FILTER_CACHE[key] = cached
    return cached


def _py_last_stamp(raw, is_xor, nl):
    le = len(raw)
    while le >= 26:
        if raw[le - 1] == nl[0]:
            le -= 1
            continue
        ls = raw.rfind(nl, 0, le) + 1
        if le - ls >= 26:
            hdr = raw[ls:ls + 26]
            if is_xor:
                hdr = hdr.translate(_XOR_DEC)
            if hdr[0] == 0x5B and hdr[24] == 0x5D:
                return hdr[1:24]
        le = ls - 1 if ls > 0 else 0
    return None


def _filter_chunk_python(raw, needles, is_xor, require_csharp, start_b, end_b):
    if not raw:
        return [], None
    enc_re, nl, csharp = _get_py_filter(needles, is_xor)
    last_stamp = _py_last_stamp(raw, is_xor, nl)
    out = []
    last_end = -1
    n = len(raw)
    for m in enc_re.finditer(raw):
        pos = m.start()
        if pos < last_end:
            continue
        ls = raw.rfind(nl, 0, pos) + 1
        le = raw.find(nl, m.end())
        if le == -1:
            le = n
        last_end = le
        if le - ls < 26:
            continue
        if require_csharp and raw.find(csharp, ls, le) == -1:
            continue
        line_enc = raw[ls:le]
        line = line_enc.translate(_XOR_DEC) if is_xor else line_enc
        if line[0] != 0x5B or line[24] != 0x5D:
            continue
        stamp = line[1:24]
        if (start_b and stamp < start_b) or (end_b and stamp > end_b):
            continue
        out.append((stamp.decode('ascii', 'replace'), line.decode('utf-8', 'replace').rstrip('\r')))
    return out, last_stamp


_TLS = threading.local()


def _scratch_buffer(min_cap):
    buf = getattr(_TLS, 'out_buf', None)
    if buf is None or len(buf) < min_cap:
        cap = max(min_cap, 256 << 10)
        buf = bytearray(cap)
        _TLS.out_buf = buf
    return buf


def filter_chunk(raw, needles, *, is_xor=True, require_csharp=True, start_b=b'', end_b=b'', use_native=True):
    """Filter raw log bytes for lines matching any needle, decrypting ONLY matched lines.

    Returns: ([(stamp_str, line_str), ...], last_stamp_bytes_or_None)
    """
    if not raw:
        return [], None
    lib = _load_native() if use_native else None
    matcher = _get_native_matcher(needles, is_xor) if lib is not None else None
    if lib is None or not matcher:
        raw_bytes = raw if isinstance(raw, bytes) else bytes(raw)
        return _filter_chunk_python(raw_bytes, needles, is_xor, require_csharp, start_b, end_b)

    out_written = ctypes.c_size_t(0)
    last_stamp_buf = (ctypes.c_uint8 * 23)()
    has_last = ctypes.c_int32(0)

    with _PinnedReadBuffer(raw) as rpin:
        cap = min(max(rpin.length // 4 + 4096, 64 << 10), max(rpin.length + 64, 64 << 10))
        start_ptr = ctypes.c_char_p(start_b) if start_b else None
        end_ptr = ctypes.c_char_p(end_b) if end_b else None
        while True:
            out_buf = _scratch_buffer(cap)
            out_arr = (ctypes.c_uint8 * len(out_buf)).from_buffer(out_buf)
            rc = lib.gl_filter_chunk(
                matcher,
                rpin.ptr,
                rpin.length,
                1 if require_csharp else 0,
                start_ptr,
                len(start_b),
                end_ptr,
                len(end_b),
                ctypes.addressof(out_arr),
                len(out_buf),
                ctypes.byref(out_written),
                ctypes.addressof(last_stamp_buf),
                ctypes.byref(has_last),
            )
            if rc == GL_ERR_OVERFLOW:
                cap = max(len(out_buf) * 2, rpin.length + 1024)
                continue
            if rc < 0:
                raw_bytes = raw if isinstance(raw, bytes) else bytes(raw)
                return _filter_chunk_python(raw_bytes, needles, is_xor, require_csharp, start_b, end_b)
            break

    last_stamp = bytes(last_stamp_buf) if has_last.value else None
    if rc == 0 or out_written.value == 0:
        return [], last_stamp
    text = memoryview(out_buf)[:out_written.value].tobytes().decode('utf-8', 'replace')
    lines = [(ln[1:24], ln) for ln in text.split('\n') if ln]
    return lines, last_stamp
