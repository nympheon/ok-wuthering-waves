"""Saved versions of a team's code, stored beside the live custom teams."""

import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from ok.util.config import Config
from src.char.CustomCharLoader import (
    TEAM_BUILTIN_COPIES_KEY, TEAM_CODE_MODE_IMPORT, TEAM_IMPORT_SUFFIX, TEAM_MANIFEST_FILE, clear_team_char_cache,
    WORKSHOP_KEYS, get_custom_team_folder, get_team_key, import_custom_team, normalize_team, read_folder_char_code,
    team_version_lock, validate_team_files, check_team_revision,
)
from src.char.WorkshopSource import WWLIBRARY


VARIANT_FOLDER = "custom_team_variants"
_VARIANT_ID = re.compile(r"(?:pending-)?[0-9a-f]{32}")


def is_pending_variant(variant_id):
    return isinstance(variant_id, str) and variant_id.startswith("pending-")


def get_variant_root(team):
    return Path(Config.config_folder) / VARIANT_FOLDER / get_team_key(team)


def get_variant_folder(team, variant_id):
    if not isinstance(variant_id, str) or not _VARIANT_ID.fullmatch(variant_id):
        raise ValueError("Invalid team version")
    return get_variant_root(team) / variant_id


def _read_manifest(folder):
    try:
        manifest = json.loads((folder / TEAM_MANIFEST_FILE).read_text(encoding="utf-8"))
    except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
        return {}
    return manifest if isinstance(manifest, dict) else {}


def list_variant_teams():
    """Include teams saved from the workshop before their first activation."""
    root = Path(Config.config_folder) / VARIANT_FOLDER
    if not root.is_dir():
        return []
    result = []
    for folder in root.iterdir():
        if not folder.is_dir():
            continue
        try:
            team = normalize_team(folder.name.split('__'))
        except ValueError:
            continue
        if list_team_variants(team, include_pending=True):
            result.append(team)
    return sorted(result)


def list_team_variants(team, *, include_pending=False):
    """Only manual browsing, activation and matching pending downloads opt into unactivated packages."""
    team = normalize_team(team)
    root = get_variant_root(team)
    if not root.is_dir():
        return []
    variants = [
        (folder.name, _read_manifest(folder))
        for folder in root.iterdir()
        if _VARIANT_ID.fullmatch(folder.name) and (include_pending or not is_pending_variant(folder.name))
        and folder.is_dir()
        and all((folder / f"{name}.py").is_file() for name in team)
    ]
    return sorted(variants, key=lambda variant: (
        str(variant[1].get("name") or "").casefold(),
        str(variant[1].get("version") or "").casefold(),
        str(variant[1].get("author") or "").casefold(),
        variant[0],
    ))


def _matches_archive(folder, info, require_import_mode=False, match_effective_code=False):
    manifest = _read_manifest(folder)
    incoming = info["manifest"]
    if (manifest.get("workshop_source") == WWLIBRARY) != (incoming.get("workshop_source") == WWLIBRARY):
        return False
    # Unmarked pre-upgrade copies still match the original workshop.
    if (manifest.get("workshop_package_id") and incoming.get("workshop_package_id")
            and manifest["workshop_package_id"] != incoming["workshop_package_id"]):
        return False
    for key in WORKSHOP_KEYS:
        manifest.pop(key, None)
    code_mode = manifest.pop("code_mode", None)
    manifest.pop(TEAM_BUILTIN_COPIES_KEY, None)
    archive_manifest = {key: value for key, value in incoming.items()
                        if key not in ("code_mode", TEAM_BUILTIN_COPIES_KEY, *WORKSHOP_KEYS)}
    if not match_effective_code and manifest != archive_manifest:
        return False
    if require_import_mode and code_mode != TEAM_CODE_MODE_IMPORT:
        return False
    for name, code in info["codes"].items():
        current = folder / f"{name}.py"
        imported = folder / f"{name}{TEAM_IMPORT_SUFFIX}"
        original = imported if not match_effective_code and imported.is_file() else current
        try:
            if match_effective_code:
                if not current.is_file() or read_folder_char_code(folder, info["team"], name) != code:
                    return False
            elif original.read_text(encoding="utf-8") != code:
                return False
            if require_import_mode and (original == current or current.read_text(encoding="utf-8") != code):
                return False
        except (FileNotFoundError, UnicodeError):
            return False
    return True


def _write_archive_variant(team, info):
    # The archive's manifest and source files have been validated by inspect_team_archive.
    root = get_variant_root(team)
    root.mkdir(parents=True, exist_ok=True)
    # Activation renames this directory to the live path. Stashing it later assigns a normal UUID.
    prefix = "pending-" if info["manifest"].get("workshop_source") == WWLIBRARY else ""
    variant_id = prefix + uuid4().hex
    with tempfile.TemporaryDirectory(prefix=".write-", dir=root) as temp:
        folder = Path(temp) / "team"
        folder.mkdir()
        manifest = {**info["manifest"], "code_mode": TEAM_CODE_MODE_IMPORT}
        (folder / TEAM_MANIFEST_FILE).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8",
        )
        for name in team:
            code = info["codes"][name]
            (folder / f"{name}.py").write_text(code, encoding="utf-8")
            (folder / f"{name}{TEAM_IMPORT_SUFFIX}").write_text(code, encoding="utf-8")
        folder.rename(root / variant_id)
    return variant_id


def _store_team_variant(info, require_import_mode=False, match_effective_code=False):
    team = normalize_team(info["team"])
    secondary = info["manifest"].get("workshop_source") == WWLIBRARY
    if secondary and match_effective_code:
        raise ValueError('Activate this workshop version before using it in endgame.')
    with team_version_lock:
        live = get_custom_team_folder(team)
        if _matches_archive(live, info, require_import_mode, match_effective_code):
            return live, False
        for variant_id, _manifest in list_team_variants(team, include_pending=secondary):
            folder = get_variant_folder(team, variant_id)
            if _matches_archive(folder, info, require_import_mode, match_effective_code):
                return folder, False
        return get_variant_folder(team, _write_archive_variant(team, info)), True


def store_team_variant(info):
    """Save an inspected archive for later use. Return whether a copy was added."""
    return _store_team_variant(info)[1]


def prepare_team_variant(info):
    """Return a folder that runs the inspected archive without switching the live team."""
    return _store_team_variant(info, match_effective_code=True)[0]


def activate_team_variant(team, variant_id, *, expected_revision=None, expected_variant=None):
    """Exchange the live directory for a saved version, keeping the previous team."""
    team = normalize_team(team)
    with team_version_lock:
        source = get_variant_folder(team, variant_id)
        if not source.is_dir():
            raise ValueError("Team version no longer exists")
        check_team_revision(team, expected_revision)
        check_team_revision(team, expected_variant, source)
        files = {path.name: path.read_bytes() for path in source.iterdir()
                 if path.name == TEAM_MANIFEST_FILE or path.suffix == ".py"}
        validate_team_files(team, files, pending=is_pending_variant(variant_id))
        live = get_custom_team_folder(team)
        live.parent.mkdir(parents=True, exist_ok=True)
        if not live.exists():
            source.rename(live)
            clear_team_char_cache(team)
            return
        previous = source.with_name(uuid4().hex)
        live.rename(previous)
        try:
            source.rename(live)
        except OSError:
            previous.rename(live)
            raise
        finally:
            clear_team_char_cache(team)


def import_active_team_variant(info, *, expected_revision=None):
    """Import an inspected archive and preserve any version it replaces."""
    team = normalize_team(info["team"])
    with team_version_lock:
        live = get_custom_team_folder(team)
        check_team_revision(team, expected_revision)
        if not live.is_dir() and info["manifest"].get("workshop_source") != WWLIBRARY:
            import_custom_team(info)
            return False
        had_live = live.is_dir()
        folder, added = _store_team_variant(info, require_import_mode=True)
        if folder == live:
            return False
        try:
            activate_team_variant(team, folder.name)
        except OSError:
            if added and folder.is_dir():
                shutil.rmtree(folder, onexc=_retry_pending_directory)
            raise
        return had_live


def _retry_pending_directory(function, path, error):
    # Windows can still see a file just unlinked by rmtree. Retry only rmdir,
    # never rescan the tree and delete files that another writer just created.
    if function is not os.rmdir or getattr(error, 'winerror', None) != 145:
        raise error
    for attempt in range(3):
        time.sleep(.05)
        try:
            return os.rmdir(path)
        except OSError as exc:
            if getattr(exc, 'winerror', None) != 145 or attempt == 2:
                raise


def delete_team_variant(team, variant_id):
    with team_version_lock:
        shutil.rmtree(get_variant_folder(team, variant_id), onexc=_retry_pending_directory)
