"""Install the locked source-app environment with its reviewed overrides."""

from importlib import metadata
from pathlib import Path
import subprocess
import sys
import time
import tomllib

ROOT = Path(__file__).resolve().parents[2]
# Each pair shares an import directory. Remove the old wheel before installing its replacement.
BACKEND_REPLACEMENTS = {'opencv-python': 'ok-opencv-minimal', 'openvino-minimal': 'openvino'}


def pip_install(arguments, attempts=10, retry_delay=30):
    command = [sys.executable, '-m', 'pip', 'install', '--no-cache-dir', *arguments]
    for attempt in range(1, attempts + 1):
        result = subprocess.run(command)
        if result.returncode == 0:
            return 0
        if attempt == attempts:
            return result.returncode
        print(f'依赖安装失败（第 {attempt}/{attempts} 次尝试），'
              f'将在 {retry_delay} 秒后禁用 pip 缓存重试。', flush=True)
        time.sleep(retry_delay)


def run_with_retry(command, attempts=3, retry_delay=10, label='uv 依赖安装'):
    for attempt in range(1, attempts + 1):
        result = subprocess.run(command)
        if result.returncode == 0:
            return 0
        if attempt == attempts:
            return result.returncode
        print(f'{label}失败（第 {attempt}/{attempts} 次尝试），将在 {retry_delay} 秒后重试。', flush=True)
        time.sleep(retry_delay)


def legacy_backends():
    if Path(sys.prefix).resolve() != (ROOT / '.venv').resolve():
        return []
    installed = {dist.name.lower() for dist in metadata.distributions() if dist.name}
    return sorted(installed.intersection(BACKEND_REPLACEMENTS))


def main():
    expected_python = (ROOT / '.python-version').read_text(encoding='utf-8').strip()
    if '.'.join(map(str, sys.version_info[:3])) != expected_python:
        print(f'依赖安装需要 Python {expected_python}。')
        return 1
    project = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']
    uv_requirement = next(value for value in project['optional-dependencies']['dev'] if value.startswith('uv=='))
    try:
        current_uv = metadata.version('uv')
    except metadata.PackageNotFoundError:
        current_uv = None
    if current_uv != uv_requirement.split('==')[1]:
        result = pip_install([uv_requirement])
        if result:
            return result
    uv = [sys.executable, '-m', 'uv', 'pip']
    environment = ['--python', sys.executable, '--cache-dir', str(ROOT / 'cache/uv')]
    legacy = legacy_backends()
    reinstall = []
    if legacy:
        result = subprocess.run([*uv, 'uninstall', *environment, *legacy])
        if result.returncode:
            return result.returncode
        # Repair a partially upgraded environment where both distributions were installed.
        for package in legacy:
            reinstall.extend(['--reinstall-package', BACKEND_REPLACEMENTS[package]])
    returncode = run_with_retry([
        *uv, 'install', *environment, *reinstall,
        '--overrides', str(ROOT / 'dependency-overrides.txt'),
        '-r', str(ROOT / 'requirements-dev.txt'),
    ])
    if returncode:
        return returncode
    return subprocess.run([sys.executable, str(ROOT / 'scripts/check_dependencies.py')]).returncode


if __name__ == '__main__':
    sys.exit(main())
