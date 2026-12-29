"""Build src/coco/gamelog_native/gamelog_accel_x64.dll offline using local MSVC."""

import glob
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE_DIR = ROOT / 'src' / 'coco' / 'gamelog_native'
SRC_FILE = NATIVE_DIR / 'gamelog_accel.c'
OUT_DLL = NATIVE_DIR / 'gamelog_accel_x64.dll'


def find_vcvars64():
    patterns = [
        r'C:\Program Files\Microsoft Visual Studio\*\*\VC\Auxiliary\Build\vcvars64.bat',
        r'C:\Program Files (x86)\Microsoft Visual Studio\*\*\VC\Auxiliary\Build\vcvars64.bat',
    ]
    candidates = []
    for pattern in patterns:
        candidates.extend(glob.glob(pattern))
    if not candidates:
        return None
    # Prefer newest VS installation.
    candidates.sort(reverse=True)
    return Path(candidates[0])


def _check_baseline(listing):
    # MSVC emits the explicit intrinsics in the five noinline functions even
    # with the x64 SSE2 baseline. Verify that no AVX instruction escaped them.
    expected = {'decrypt_avx2', 'decrypt_gfni', 'encrypt_gfni', 'rfind_avx2', 'filter_chunk_avx2_teddy'}
    vectorized = set()
    name = None
    for line in listing.read_text(encoding='ascii', errors='replace').splitlines():
        if match := re.match(r'^(\w+)\s+PROC\b', line):
            name = match[1]
        elif re.match(r'^\s+v\w+\b', line):
            vectorized.add(name)
    if vectorized != expected:
        raise RuntimeError(f'Unexpected SIMD code generation in {vectorized ^ expected}')


def _self_check(path):
    sys.path.insert(0, str(ROOT))
    from src.coco import gamelog_accel as accel

    accel._DLL_PATH = path
    info = accel.engine_info()
    print(f'Self-check: {info}')
    if not info['native']:
        raise RuntimeError('DLL failed to load')
    data = bytes(range(256))
    expected = accel.decrypt_bytes(data, use_native=False)
    modes = [0, 1]
    if info['avx2']:
        modes.append(2)
    if info['gfni']:
        modes.append(3)
    for mode in modes:
        if accel.decrypt_bytes(data, force_mode=mode) != expected:
            raise RuntimeError(f'Byte transform mismatch for mode {mode}')
    needle = b'NotifyInFight:'
    raw = accel.encrypt_bytes(b'[2026.12.29-00.00.00:000][C#] NotifyInFight: True\r\n' * 128)
    hits = accel.filter_chunk(raw, (needle,))
    if len(hits[0]) != 128 or hits != accel.filter_chunk(raw, (needle,), use_native=False):
        raise RuntimeError('Native filter mismatch')
    if accel.rfind_ciphertext(raw, needle) != accel.rfind_ciphertext(raw, needle, use_native=False):
        raise RuntimeError('Native reverse search mismatch')


def build():
    if os.name != 'nt':
        print('Native build script targets Windows x64 MSVC.', file=sys.stderr)
        return 1
    vcvars = find_vcvars64()
    if vcvars is None:
        print('Could not find vcvars64.bat (Visual Studio C++ build tools).', file=sys.stderr)
        return 1
    if not SRC_FILE.is_file():
        print(f'Missing source file: {SRC_FILE}', file=sys.stderr)
        return 1

    NATIVE_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='gamelog_build_', dir=NATIVE_DIR) as tmp:
        tmp_dir = Path(tmp)
        tmp_dll = tmp_dir / 'gamelog_accel_x64.dll'
        bat_file = tmp_dir / 'build.bat'
        bat_file.write_text(
            '@echo off\n'
            f'call "{vcvars}" >nul\n'
            'if errorlevel 1 exit /b 1\n'
            'cl /nologo /O2 /Oi /Ot /GL- /arch:SSE2 /W4 /WX /FAs /D_CRT_SECURE_NO_WARNINGS '
            f'/LD "..\\{SRC_FILE.name}" /link /OPT:REF /OPT:ICF /OUT:"{tmp_dll.name}"\n',
            encoding='mbcs',
        )
        print(f'Building {OUT_DLL.name} via {vcvars}...')
        proc = subprocess.run(['cmd', '/d', '/c', bat_file.name], cwd=tmp_dir)
        if proc.returncode != 0:
            return proc.returncode
        _check_baseline(tmp_dir / 'gamelog_accel.asm')
        # A separate process releases Windows' image mapping before publication.
        subprocess.run([sys.executable, '-X', 'utf8', __file__, '--self-check', str(tmp_dll)], check=True)
        os.replace(tmp_dll, OUT_DLL)

    print(f'Built {OUT_DLL} ({OUT_DLL.stat().st_size:,} bytes)')
    return 0


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--self-check':
        _self_check(Path(sys.argv[2]))
    else:
        raise SystemExit(build())
