"""Export and import EchoDesk user data (task configs, optional cloud login state).

A downloaded green package never contains personal data on purpose. Moving to a
new package otherwise means copying user data over by hand. This module makes
that a single zip export/import, with a safety backup before overwriting.

Scope:

    configs/**               task settings, MultiAccountConfig.json, key calibration
    ok_tasks/**              custom tasks
    cache/keybar/**          key bar history
    cache/endgame/           matrix learning and last runs only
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
from contextlib import contextmanager, nullcontext
from pathlib import Path

from src.team_storage import TeamChanged, file_stamp, replace_team_files, team_version_lock

CONFIG_DIRS = ('configs',)
EXTRA_DATA_DIRS = ('cache/keybar', 'ok_tasks')
EXTRA_DATA_FILES = ('cache/endgame/matrix_learn.json', 'cache/endgame/last_runs.json')
LOGIN_DIRS = ('cache/playwright',)
MANIFEST_NAME = 'userdata-manifest.json'
_SKIP_DIR_NAMES = frozenset(('__pycache__',))
_SKIP_SUFFIXES = ('.pyc', '.pyo', '.tmp', '.okww-tmp', '.part')
_TEAM_ROOTS = (Path('configs/custom_teams'), Path('configs/custom_team_variants'))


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


def _data_files(working: Path, base: Path, skipped, sync_roots):
    # Keep active and saved folders together while exporting or backing up.
    # Browser profiles and caches don't participate in team version changes.
    rel = base.relative_to(working)
    teams = any(root.is_relative_to(rel) or rel.is_relative_to(root) for root in _TEAM_ROOTS)
    with team_version_lock if teams else nullcontext():
        yield from _scan_files(working, base, skipped, sync_roots)


def _scan_files(working, base, skipped, sync_roots):
    """Keep readable siblings but never mirror a partially scanned tree."""
    if base.is_file():
        yield base
        return

    def scan_failed(error):
        relative = Path(error.filename or base).relative_to(working)
        skipped.append(f'{relative.as_posix()} (scan: {error.strerror or error})')
        for root in _TEAM_ROOTS:
            if relative.is_relative_to(root) or root.is_relative_to(relative):
                sync_roots.discard(root)

    for folder, dirs, names in base.walk(on_error=scan_failed):
        for name in dirs:
            _check_local_path(working, (folder / name).relative_to(working))
        for name in sorted(names):
            path = folder / name
            _check_local_path(working, path.relative_to(working))
            yield path


def _team_root(path):
    return next((root for root in _TEAM_ROOTS if path.is_relative_to(root)), None)


def _complete_team_roots(info, members):
    """Only a v3 inventory matching the actual ZIP members permits deletion."""
    inventories = info.get('complete_team_roots') if info.get('version') == 3 else None
    if not isinstance(inventories, dict):
        return set()
    complete = set()
    for root in _TEAM_ROOTS:
        files = sorted(p.as_posix() for p in members if p.is_relative_to(root))
        if files and inventories.get(root.as_posix()) == files:
            complete.add(root)
    return complete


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
    sync_roots = set(_TEAM_ROOTS)
    with _staged_write(archive_path, '.zip.tmp') as dst:
        with zipfile.ZipFile(dst, 'w', compression=zipfile.ZIP_DEFLATED,
                             compresslevel=6) as zf:
            for rel in dirs:
                base = working / rel
                for path in _data_files(working, base, skipped, sync_roots):
                    rel_path = path.relative_to(working)
                    if _should_skip_export_file(rel_path):
                        continue
                    name = rel_path.as_posix()
                    try:
                        zf.write(path, name)
                    except OSError as exc:
                        # A failure mid-stream can leave a truncated but CRC-valid
                        # member. Discard the staged archive in that case.
                        if name in zf.namelist():
                            raise
                        sync_roots.discard(_team_root(rel_path))
                        skipped.append(f'{name} (export: {exc.strerror or exc})')
                        continue
                    files += 1
                    total += zf.getinfo(name).file_size
            inventories = {}
            for root in _TEAM_ROOTS:
                names = sorted(name for name in zf.namelist() if Path(name).is_relative_to(root))
                if names and root in sync_roots:
                    inventories[root.as_posix()] = names
            zf.writestr(MANIFEST_NAME, json.dumps({
                'version': 3, 'complete_team_roots': inventories,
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
        members = {Path(item.filename) for item in zf.infolist() if not item.is_dir()}
        try:
            data = json.loads(zf.read(MANIFEST_NAME).decode('utf-8'))
        except (KeyError, ValueError):
            raise ValueError('not a valid OK-WW config export (missing manifest)')
    if not isinstance(data, dict):
        raise ValueError('export manifest is damaged')
    # Validate against the full allowlist here; import_config re-checks with the
    # manifest's includes_login flag so an old archive cannot smuggle login data.
    _validate_dirs(data.get('dirs'), True)
    if 'complete_team_roots' in data:
        data['complete_team_roots'] = {
            root.as_posix(): data['complete_team_roots'][root.as_posix()]
            for root in _complete_team_roots(data, members)
        }
    return data


def _team_folder(rel):
    root = _team_root(rel)
    if root is None:
        return None
    depth = len(root.parts) + (1 if root == _TEAM_ROOTS[0] else 2)
    return Path(*rel.parts[:depth]) if len(rel.parts) > depth else None


def _validate_team_restore(folder, writes):
    """Validate managed files without executing user code from the archive."""
    from src.char.CustomCharLoader import validate_team_files

    parts = folder.relative_to(_team_root(folder)).parts
    names = parts[0].split('__')
    if len(names) != 3:
        return  # Non-team legacy folder with user files.
    files = {rel.name: data for rel, data in writes.items() if rel.parent == folder}
    if 'team.json' in files or any(name.endswith('.py') for name in files):
        validate_team_files(names, files, pending=folder.name.startswith('pending-'))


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

    archived = {Path(member.filename) for member in members}
    sync_roots = _complete_team_roots(info, archived)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    backup_root = Path(tempfile.mkdtemp(dir=working.parent, prefix=f'_userdata_backup_{stamp}_'))
    # Phase 2: back up existing files one by one. A running browser locks
    # Cookies/Sessions/BrowserMetrics (WinError 32); those files are skipped
    # and recorded. Only originals successfully backed up may be overwritten
    # in phase 3.
    skipped = []
    backed_up = {}
    blocked_teams = set()
    for rel in effective_dirs:
        target = working / rel
        if not target.exists():
            continue
        for path in _data_files(working, target, skipped, sync_roots):
            relative = path.relative_to(working)
            keeper = backup_root / relative
            keeper.parent.mkdir(parents=True, exist_ok=True)
            try:
                stat = path.stat()
                shutil.copy2(path, keeper)
                backed_up[relative] = (stat.st_mtime_ns, stat.st_size)
            except OSError as exc:
                sync_roots.discard(_team_root(relative))
                if group := _team_folder(relative):
                    blocked_teams.add(group)
                skipped.append(f'{relative.as_posix()} (backup: {exc.strerror or exc})')
        if progress:
            progress(f'backed up {rel}')

    # Phase 3: a live team or a saved version is one restore unit. Stage
    # all its members and retain the originals if even one cannot be replaced.
    files = 0
    restored = []
    groups = {}
    with zipfile.ZipFile(archive_path, 'r') as zf:
        for member in members:
            rel = Path(member.filename)
            if group := _team_folder(rel):
                groups.setdefault(group, []).append(member)
                continue
            target = working / rel
            if target.exists() and rel not in backed_up:
                skipped.append(f'{member.filename} (no backup, left unchanged)')
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, _staged_write(target, '.okww-tmp') as dst:
                    shutil.copyfileobj(src, dst)
                    if file_stamp(target) != backed_up.get(rel):
                        raise TeamChanged('changed since backup')
                restored.append(rel.as_posix())
                files += 1
            except (OSError, TeamChanged) as exc:
                skipped.append(f'{member.filename} (restore: {exc})')

        # A v3 complete inventory allows cleanup only for roots restored
        # without errors. Older or incomplete backups always merge.
        extras = {}
        for rel in backed_up.keys() - archived:
            group = _team_folder(rel)
            if group is not None and not _should_skip_export_file(rel):
                if rel.suffix.lower() == '.py' or rel.name.lower() == 'team.json':
                    extras.setdefault(group, []).append(rel)

        expected = {working / rel: stamp for rel, stamp in backed_up.items() if _team_folder(rel)}
        for group, entries in groups.items():
            try:
                if group in blocked_teams:
                    raise TeamChanged('no backup for one or more members')
                incoming = {Path(member.filename): zf.read(member) for member in entries}
                _validate_team_restore(group, incoming)
                # Old imported copies in this team must not survive a failed cleanup
                # alongside new active code. Commit both changes together.
                obsolete = extras.get(group, []) if _team_root(group) in sync_roots else []
                for rel in (*incoming, *obsolete):
                    _check_local_path(working, rel)
                writes = {working / rel: data for rel, data in incoming.items()}
                with replace_team_files(writes, remove=[working / rel for rel in obsolete],
                                        expected=expected, folder=working / group):
                    pass
                if obsolete:
                    extras.pop(group)
                    restored.extend(rel.as_posix() for rel in obsolete)
                files += len(entries)
                restored.extend(member.filename for member in entries)
            except (OSError, ValueError, SyntaxError, RuntimeError) as exc:
                sync_roots.discard(_team_root(group))
                skipped.append(f'{group.as_posix()} (restore: {exc})')

    merged = set()
    for group, paths in extras.items():
        root = _team_root(group)
        if root not in sync_roots:
            merged.add(root.as_posix())
            continue
        try:
            for rel in paths:
                _check_local_path(working, rel)
            with replace_team_files({}, remove=[working / rel for rel in paths],
                                    expected=expected, folder=working / group):
                pass
            restored.extend(rel.as_posix() for rel in paths)
        except (OSError, TeamChanged) as exc:
            skipped.append(f'{group.as_posix()} (cleanup: {exc})')
            continue
        folder = group
        while folder != root:
            try:
                (working / folder).rmdir()
            except OSError:
                break  # Local notes, other variants or transient files stay.
            folder = folder.parent

    _clear_runtime_caches()
    if progress:
        progress(f'imported {files} files')
    return {'files': files, 'backup': str(backup_root), 'dirs': effective_dirs,
            'skipped': skipped, 'merged_team_roots': sorted(merged), 'restored': restored}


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
