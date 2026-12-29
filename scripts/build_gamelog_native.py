"""Build src/coco/gamelog_native/gamelog_accel_x64.dll offline using local MSVC."""

import glob
import os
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
    with tempfile.TemporaryDirectory(prefix='gamelog_build_') as tmp:
        tmp_dir = Path(tmp)
        obj_file = tmp_dir / 'gamelog_accel.obj'
        tmp_dll = tmp_dir / 'gamelog_accel_x64.dll'
        implib = tmp_dir / 'gamelog_accel.lib'
        exp_file = tmp_dir / 'gamelog_accel.exp'
        bat_file = tmp_dir / 'build.bat'
        bat_file.write_text(
            '@echo off\r\n'
            f'call "{vcvars}" >nul\r\n'
            'if errorlevel 1 exit /b 1\r\n'
            f'cl /nologo /O2 /Oi /Ot /GL /arch:AVX2 /W4 /WX /D_CRT_SECURE_NO_WARNINGS '
            f'/Fo"{obj_file}" /LD "{SRC_FILE}" '
            f'/link /LTCG /OPT:REF /OPT:ICF /OUT:"{tmp_dll}" /IMPLIB:"{implib}"\r\n',
            encoding='utf-8',
        )
        print(f'Building {OUT_DLL.name} via {vcvars}...')
        proc = subprocess.run(['cmd', '/c', str(bat_file)], capture_output=True, text=True)
        if proc.stdout.strip():
            print(proc.stdout.strip())
        if proc.returncode != 0:
            if proc.stderr.strip():
                print(proc.stderr.strip(), file=sys.stderr)
            return proc.returncode
        # Atomic swap (also removes stale .exp if any)
        exp_file.unlink(missing_ok=True)
        part = OUT_DLL.with_suffix('.dll.part')
        part.write_bytes(tmp_dll.read_bytes())
        os.replace(part, OUT_DLL)

    print(f'Built {OUT_DLL} ({OUT_DLL.stat().st_size:,} bytes)')
    # Smoke-test load and 256-byte verification
    sys.path.insert(0, str(ROOT))
    from src.coco import gamelog_accel
    gamelog_accel.reload_native()
    info = gamelog_accel.engine_info()
    print(f'Self-check: {info}')
    if not info['native']:
        print('ERROR: DLL compiled but failed to load!', file=sys.stderr)
        return 2
    expected = bytes(b ^ (0xA5 if b & 1 else 0xEF) for b in range(256))
    for mode_name, mode in (('auto', 0), ('scalar', 1), ('avx2', 2), ('gfni', 3)):
        got = gamelog_accel.decrypt_bytes(bytes(range(256)), force_mode=mode)
        if got != expected:
            print(f'ERROR: 256-byte verify failed for mode={mode_name}', file=sys.stderr)
            return 3
    print('All 256-byte decrypt modes verified OK.')
    return 0


if __name__ == '__main__':
    raise SystemExit(build())
