"""Export and import OK-WW user data (task configs, optional cloud login state).

A downloaded green package never contains personal data on purpose. Moving to a
new package otherwise means copying user data over by hand. This module makes
that a single zip export/import, with a safety backup before overwriting.

Scope (official OK-WW only):

    configs/**               task settings, MultiAccountConfig.json, key calibration
    cache/playwright/**      CDP browser profile (login cookies) -- OPT-IN ONLY

Privacy: login state is NOT exported by default. Callers must explicitly pass
``include_login=True`` (after informing the user) to include it. Nothing is
uploaded: this module only reads/writes local files.

Security: only the allowlisted directories may be exported or written on import.
Absolute paths, ``..`` traversal and any path outside the allowlist are rejected.
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path

CONFIG_DIRS = ('configs',)
EXTRA_DATA_DIRS = ('cache/keybar', 'ok_tasks')
EXTRA_DATA_FILES = ('cache/endgame/matrix_learn.json', 'cache/endgame/last_runs.json')
LOGIN_DIRS = ('cache/playwright',)
MANIFEST_NAME = 'userdata-manifest.json'
_SKIP_DIR_NAMES = frozenset(('__pycache__',))
_SKIP_SUFFIXES = ('.pyc', '.pyo', '.tmp', '.okww-tmp', '.part')
_SYNC_CLEAN_PREFIXES = ('configs/custom_teams/', 'configs/custom_team_variants/')


@contextmanager
def _staged_write(target: Path, suffix: str):
    """Replace only after the exclusive sibling has been flushed and closed."""
    dst = tempfile.NamedTemporaryFile(dir=target.parent, suffix=suffix, delete=False)
    try:
        with dst:
            yield dst
        os.replace(dst.name, target)
    except BaseException:
        Path(dst.name).unlink(missing_ok=True)
        raise


def _check_local_path(working: Path, rel: Path):
    # Neither a junction nor a symlink under configs may redirect into the
    # browser profile (or outside the application) without consent.
    path = working
    for part in rel.parts:
        path /= part
        if path.is_symlink() or path.is_junction():
            raise ValueError(f'linked user data path: {rel}')


def _allowed(rel: str, dirs) -> bool:
    """True only for paths inside one of the allowlisted directories."""
    path = Path(rel)
    if path.anchor or any(part.endswith((' ', '.')) or ':' in part for part in path.parts):
        return False
    parts = path.parts
    for d in dirs:
        base = Path(d).parts
        if len(parts) >= len(base) and parts[:len(base)] == base:
            return True
    return False


def _config_root_rel() -> str:
    try:
        from ok.util.config import Config
        folder = Path(str(Config.config_folder or 'configs'))
        if not folder.is_absolute() and '..' not in folder.parts and folder.parts:
            return folder.as_posix()
    except Exception:
        pass
    return 'configs'


def _should_skip_export_file(rel: Path) -> bool:
    if any(part in _SKIP_DIR_NAMES for part in rel.parts[:-1]):
        return True
    name = rel.name.casefold()
    return name.endswith(_SKIP_SUFFIXES)


def _all_non_login_entries() -> tuple[str, ...]:
    root = _config_root_rel()
    entries = [root] if root not in CONFIG_DIRS else []
    entries.extend(CONFIG_DIRS)
    entries.extend(EXTRA_DATA_DIRS)
    entries.extend(EXTRA_DATA_FILES)
    return tuple(dict.fromkeys(entries))


def _validate_dirs(dirs, login_allowed):
    if not isinstance(dirs, list) or not dirs:
        raise ValueError('export manifest has no directory list')
    allowed = _all_non_login_entries() + (LOGIN_DIRS if login_allowed else ())
    for rel in dirs:
        if not isinstance(rel, str) or not _allowed(rel, allowed):
            raise ValueError(f'export manifest contains a disallowed path: {rel!r}')


def _is_login_dir(rel: str) -> bool:
    parts = Path(rel).parts
    for login in LOGIN_DIRS:
        base = Path(login).parts
        if len(parts) >= len(base) and parts[:len(base)] == base:
            return True
    return False


def export_config(working: Path, archive_path: Path, *, include_login=False,
                  progress=None) -> dict:
    """Export user data under ``working`` into a zip. Returns stats."""
    working = Path(working)
    archive_path = Path(archive_path)
    if not working.is_dir():
        raise ValueError(f'working directory does not exist: {working}')
    archive_path.parent.mkdir(parents=True, exist_ok=True)

    candidates = list(_all_non_login_entries()) + (list(LOGIN_DIRS) if include_login else [])
    dirs = [rel for rel in candidates if (working / rel).exists()]
    files = 0
    total = 0
    skipped = []
    for rel in dirs:
        _check_local_path(working, Path(rel))
        target = working / rel
        if target.is_dir() and archive_path.resolve().is_relative_to(target.resolve()):
            raise ValueError('choose an export destination outside the data directories')
    with _staged_write(archive_path, '.zip.tmp') as dst:
        with zipfile.ZipFile(dst, 'w', compression=zipfile.ZIP_DEFLATED,
                             compresslevel=6) as zf:
            for rel in dirs:
                base = working / rel
                iter_paths = [base] if base.is_file() else sorted(base.rglob('*'))
                for path in iter_paths:
                    if not path.is_file() or path.is_symlink():
                        continue
                    rel_path = path.relative_to(working)
                    if _should_skip_export_file(rel_path):
                        continue
                    _check_local_path(working, rel_path)
                    try:
                        zf.write(path, rel_path.as_posix())
                        files += 1
                        total += path.stat().st_size
                    except OSError as exc:
                        skipped.append(f'{rel_path.as_posix()} (export: {exc.strerror or exc})')
            zf.writestr(MANIFEST_NAME, json.dumps({
                'version': 2,
                'created_at': datetime.datetime.now().isoformat(timespec='seconds'),
                'dirs': dirs, 'files': files, 'bytes': total,
                'includes_login': bool(include_login),
            }, ensure_ascii=False, indent=2))
    if progress:
        progress(f'exported {files} files')
    return {'files': files, 'bytes': total, 'dirs': dirs, 'skipped': skipped,
            'includes_login': bool(include_login), 'archive': str(archive_path)}


def inspect_archive(archive_path: Path) -> dict:
    """Read the manifest for a pre-import preview. No extraction, no changes."""
    archive_path = Path(archive_path)
    if not archive_path.is_file():
        raise ValueError(f'export file does not exist: {archive_path}')
    with zipfile.ZipFile(archive_path, 'r') as zf:
        try:
            data = json.loads(zf.read(MANIFEST_NAME).decode('utf-8'))
        except (KeyError, ValueError):
            raise ValueError('not a valid OK-WW config export (missing manifest)')
    if not isinstance(data, dict):
        raise ValueError('export manifest is damaged')
    # Validate against the full allowlist here; import_config re-checks with the
    # manifest's includes_login flag so an old archive cannot smuggle login data.
    _validate_dirs(data.get('dirs'), True)
    return data


def import_config(working: Path, archive_path: Path, *, include_login: bool = False,
                  progress=None) -> dict:
    """Restore user data from a zip, backing up current data first.

    :param include_login: Caller independently confirms that login state may be
        imported. The archive's own ``includes_login`` marker alone is not
        enough; an archive carrying login data is refused unless this is True.
    """
    working = Path(working)
    archive_path = Path(archive_path)
    if not working.is_dir():
        raise ValueError(f'working directory does not exist: {working}')
    info = inspect_archive(archive_path)
    dirs = info['dirs']
    archive_has_login = bool(info.get('includes_login'))
    if archive_has_login and not include_login:
        raise ValueError('export archive contains login state; '
                         'enable login import to continue')
    # Login dirs are restored only when the caller confirmed login import.
    effective_dirs = [d for d in dirs if include_login or not _is_login_dir(d)]
    _validate_dirs(effective_dirs, include_login)

    for rel in effective_dirs:
        _check_local_path(working, Path(rel))

    # Phase 1: validate every archive member against the allowlist before any
    # existing file is touched. A bad member later in the archive must not
    # leave earlier configs partially overwritten.
    with zipfile.ZipFile(archive_path, 'r') as zf:
        members = []
        for member in zf.infolist():
            if member.is_dir() or member.filename == MANIFEST_NAME:
                continue
            rel = Path(member.filename)
            if not _allowed(rel.as_posix(), effective_dirs):
                raise ValueError(f'archive member outside allowlist: {member.filename!r}')
            _check_local_path(working, rel)
            members.append(member)
        if zf.testzip() is not None:
            raise zipfile.BadZipFile('damaged export member')

    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    backup_root = Path(tempfile.mkdtemp(dir=working.parent, prefix=f'_userdata_backup_{stamp}_'))
    # Phase 2: back up existing files one by one. A running browser locks
    # Cookies/Sessions/BrowserMetrics (WinError 32); those files are skipped
    # and recorded. Only originals successfully backed up may be overwritten
    # in phase 3.
    skipped = []
    backed_up = set()  # resolved original paths we could back up
    for rel in effective_dirs:
        target = working / rel
        if not target.exists():
            continue
        keeper = backup_root / rel
        keeper.parent.mkdir(parents=True, exist_ok=True)
        if target.is_dir():
            for path in target.rglob('*'):
                if not path.is_file():
                    continue
                _check_local_path(working, path.relative_to(working))
                dst = keeper / path.relative_to(target)
                dst.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copy2(path, dst)
                    backed_up.add(path.resolve())
                except OSError as exc:
                    skipped.append(f'{path.relative_to(working).as_posix()} '
                                   f'(backup: {exc.strerror or exc})')
        else:
            try:
                shutil.copy2(target, keeper)
                backed_up.add(target.resolve())
            except OSError as exc:
                skipped.append(f'{rel} (backup: {exc.strerror or exc})')
        if progress:
            progress(f'backed up {rel}')

    # Phase 3: restore. Existing files without a successful backup are left
    # untouched: no backup means no overwrite. Each file is written to a
    # same-directory temporary file first and moved into place with os.replace
    # only after the write completes, so a mid-write I/O error cannot truncate
    # the original config.
    files = 0
    restored_rel = set()
    with zipfile.ZipFile(archive_path, 'r') as zf:
        for member in members:
            rel = Path(member.filename)
            target = working / rel
            if target.exists() and target.resolve() not in backed_up:
                skipped.append(f'{member.filename} (no backup, left unchanged)')
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, _staged_write(target, '.okww-tmp') as dst:
                    shutil.copyfileobj(src, dst)
                files += 1
                restored_rel.add(rel.as_posix())
            except OSError as exc:
                skipped.append(f'{member.filename} (restore: {exc.strerror or exc})')

    # Clean stale team/variant files that were backed up when the archive
    # explicitly restores those subtrees, so deleted teams don't linger.
    for prefix in _SYNC_CLEAN_PREFIXES:
        if not any(name.startswith(prefix) for name in restored_rel):
            continue
        root = working / prefix.rstrip('/')
        if not root.is_dir():
            continue
        for existing in sorted(root.rglob('*'), reverse=True):
            if existing.is_file():
                rel_posix = existing.relative_to(working).as_posix()
                if rel_posix not in restored_rel and existing.resolve() in backed_up:
                    try:
                        existing.unlink(missing_ok=True)
                    except OSError:
                        pass
            elif existing.is_dir() and existing != root:
                try:
                    existing.rmdir()
                except OSError:
                    pass

    _clear_runtime_caches()
    if progress:
        progress(f'imported {files} files')
    return {'files': files, 'backup': str(backup_root), 'dirs': effective_dirs,
            'skipped': skipped}


def _clear_runtime_caches():
    try:
        from src.coco.characters.defaults import _settings
        _settings.cache_clear()
    except Exception:
        pass
    try:
        from src.char.CustomCharLoader import clear_custom_char_cache, clear_team_char_cache
        clear_custom_char_cache()
        clear_team_char_cache()
    except Exception:
        pass


def default_export_path(working: Path) -> Path:
    """Default export filename on the desktop, with a timestamp."""
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    desktop = Path.home() / 'Desktop'
    if not desktop.is_dir():
        desktop = Path.home()
    return desktop / f'echodesk-config-{stamp}.zip'
