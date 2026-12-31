import ast
import hashlib
import importlib.util
import inspect
import io
import json
import re
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path

from ok import Logger
from ok.util.config import Config
from src.char.WorkshopSource import WWLIBRARY
from src.team_storage import TeamChanged, replace_team_files, team_operation, team_version_lock
from src.coco.macro_export import inline_macrokit
from src.char.TeamDetails import DETAILS_KEY as TEAM_DETAILS_KEY, clean_details as clean_team_details, \
    read_details as read_team_details

logger = Logger.get_logger(__name__)

CUSTOM_CHAR_FOLDER = "custom_chars"
CUSTOM_CHAR_MODES_FILE = "custom_chars.json"
CUSTOM_TEAM_FOLDER = "custom_teams"
TEAM_MANIFEST_FILE = "team.json"
TEAM_CODE_MODE_IMPORT = "import"
TEAM_CODE_MODE_BUILTIN = "builtin"
TEAM_CODE_STATE_NONE = "none"
TEAM_IMPORT_SUFFIX = ".import.py"
TEAM_CODE_OVERRIDE_BUILTIN = "builtin"
# 切到内置代码、新建队伍时往队伍目录写的是那一刻内置源码的副本, team.json 里按 {类名: 摘要} 记下写的是哪份。
# 内置代码之后更新了(改了 src/char 或者发版), 副本还是旧的; 对得上摘要就是没人动过, 照样跑现在的内置代码,
# 对不上才是手改过的(见 _is_builtin_copy)。
TEAM_BUILTIN_COPIES_KEY = "builtin_copies"
WORKSHOP_KEYS = ("workshop_source", "workshop_package_id", "workshop_filename", "workshop_digests")
# 记摘要以前就切到内置的队伍没有摘要, 按内置角色代码以前出过的每一版认。发出去的程序没有 git,
# 所以从 EchoDesk 的 Git 历史生成清单，跟随源码发布。
BUILTIN_CODE_HISTORY_FILE = Path(__file__).resolve().parent / "builtin_code_history.json"

CHARACTER_DISPLAY_NAMES = {
    "Douling": "Buling",
    "Xigelika": "Sigrika",
    "Linnai": "Lynae",
    "Luhesi": "Luuk Herssen",
    "Xiangliyao": "Xiangli Yao",
    "ShoreKeeper": "Shorekeeper",
    "HavocRover": "Rover",
    "YangYangSp": "Yangyang: Xuanling",
}

_custom_class_cache = {}
_team_class_cache = {}
_runs_builtin_cache = {}
# Framework character sources never change at runtime, but the team code checks read
# them once per member per team, which turns a scan over every team into a hundred
# file reads. Cache the result and keep the existing clear hooks pointed at it.
_builtin_code_cache = {}
# BUILTIN_CODE_HISTORY_FILE 读一次就够: 只跟着更新变
_builtin_code_history = None


def get_english_char_name(char_cls_or_name):
    class_name = _get_class_name(char_cls_or_name)
    return CHARACTER_DISPLAY_NAMES.get(class_name, class_name)


def normalize_team(team):
    class_names = sorted({_get_class_name(char) for char in team}, key=str.casefold)
    if len(class_names) != 3:
        raise ValueError("A team must contain 3 different characters")
    return tuple(class_names)


def get_team_key(team):
    return "__".join(normalize_team(team))


def is_team_char_class(cls, team=None):
    prefix = f"ok_ww_team_{get_team_key(team)}_" if team is not None else "ok_ww_team_"
    return cls.__module__.startswith(prefix)


def get_custom_team_root(create=False):
    folder = Path(Config.config_folder) / CUSTOM_TEAM_FOLDER
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def get_custom_team_folder(team, create=False):
    folder = get_custom_team_root(create=create) / get_team_key(team)
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def get_team_char_file(team, char_cls_or_name):
    class_name = _get_class_name(char_cls_or_name)
    if class_name not in normalize_team(team):
        raise ValueError(f"{class_name} is not in this team")
    return get_custom_team_folder(team) / f"{class_name}.py"


def _default_team_manifest(team):
    english_names = sorted((get_english_char_name(name) for name in normalize_team(team)), key=str.casefold)
    return {
        "name": ", ".join(english_names),
        "description": "",
        "author": "",
        "version": "",
        "team": ", ".join(english_names),
    }


@team_operation
def create_custom_team(team):
    class_names = normalize_team(team)
    folder = get_custom_team_folder(class_names)
    if folder.exists():
        raise ValueError("This team already exists")
    classes = _registered_char_classes()
    missing = [name for name in class_names if name not in classes]
    if missing:
        raise ValueError(f"Unknown character: {missing[0]}")
    codes = {name: read_builtin_char_code(classes[name]) for name in class_names}
    manifest = _default_team_manifest(class_names)
    manifest[TEAM_BUILTIN_COPIES_KEY] = {name: code_digest(code) for name, code in codes.items()}
    writes = {folder / f"{name}.py": text.encode("utf-8") for name, text in codes.items()}
    writes[folder / TEAM_MANIFEST_FILE] = _manifest_bytes(manifest)
    with replace_team_files(writes, expected={}):
        pass
    clear_team_char_cache(class_names)
    return folder


@team_operation
def delete_custom_team(team):
    class_names = normalize_team(team)
    folder = get_custom_team_folder(class_names)
    if not folder.is_dir():
        raise ValueError("Team does not exist")
    shutil.rmtree(folder)
    clear_team_char_cache(class_names)
    return folder


def list_custom_teams():
    root = get_custom_team_root()
    try:
        if not root.exists():
            return []
        folders = list(root.iterdir())
    except OSError as e:
        logger.warning(f"无法列出 {root} 下的自定义队伍：{e}")
        return []
    teams = []
    for folder in folders:
        try:
            if not folder.is_dir():
                continue
            class_names = tuple(folder.name.split("__"))
            class_names = normalize_team(class_names)
            if all((folder / f"{name}.py").is_file() for name in class_names):
                teams.append(class_names)
        except ValueError:
            continue
        except OSError as e:
            logger.warning(f"跳过无法读取的自定义队伍目录 {folder}：{e}")
    return sorted(teams, key=lambda team: tuple(name.casefold() for name in team))


def read_team_char_code(team, char_cls):
    """这队里 char_cls 现在跑的代码, 和 load_team_char_class 加载的是同一份。

    内置模式下队伍目录里放的是切过去那一刻的内置代码副本, 内置代码后来更新了副本就旧了,
    跑的却是现在的内置代码, 所以这时给现在的内置代码; 手改过的照原样给。"""
    path = get_team_char_file(team, char_cls)
    return read_folder_char_code(path.parent, team, char_cls)


def read_folder_char_code(folder, team, char_cls):
    """目录(队伍目录, 或者打本覆盖用的存档目录)里 char_cls 跑起来是哪份代码: 没有文件,
    或者是内置模式下的内置代码副本, 就是现在的内置代码; 否则是文件里写的。"""
    class_names = normalize_team(team)
    if isinstance(char_cls, str):
        char_cls = _registered_char_classes()[char_cls]
    path = Path(folder) / f"{char_cls.__name__}.py"
    if path.is_file():
        code = path.read_text(encoding="utf-8")
        if not _runs_builtin_code(path.parent, class_names, char_cls, code):
            return code
    return read_builtin_char_code(char_cls)


def _normalize_code(code):
    """换行符统一成 \\n, 和 read_text 读出来的一样。"""
    return code.replace("\r\n", "\n").replace("\r", "\n")


def code_digest(code):
    """一份代码的摘要(换行符不算): 内置代码副本记的、builtin_code_history.json 里存的都是它。"""
    return hashlib.sha256(_normalize_code(code).encode("utf-8")).hexdigest()


def builtin_code_history():
    """内置角色代码以前出过的每一版的摘要(BUILTIN_CODE_HISTORY_FILE), 读不了当没有。"""
    global _builtin_code_history
    if _builtin_code_history is None:
        digests = ()
        try:
            data = json.loads(BUILTIN_CODE_HISTORY_FILE.read_text(encoding="utf-8"))
            digests = data.get("sha256", ()) if isinstance(data, dict) else ()
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            logger.warning(f"read builtin code history failed: {e!r}")
        _builtin_code_history = frozenset(digest for digest in digests if isinstance(digest, str))
    return _builtin_code_history


def _read_manifest_in(folder):
    """目录里的 team.json, 没有或读不了返回 None。"""
    try:
        manifest = json.loads((Path(folder) / TEAM_MANIFEST_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return manifest if isinstance(manifest, dict) else None


def _builtin_mode_manifest(folder, class_names):
    """目录里放的是内置代码副本时返回它的 team.json(没有或读不了是 {}), 否则 None。两种:

    - 内置模式(和 team_code_state 一个判法: 三个人都有导入副本、team.json 没写导入模式);
    - 新建的队伍(create_custom_team): 一份导入副本都没有, 写进去的副本记了摘要。以前新建的没记,
      三个人的代码都是内置代码出过的版本, 就是没人动过的。代码直接写进队伍目录的不算。"""
    folder = Path(folder)
    manifest = _read_manifest_in(folder) or {}
    if manifest.get("code_mode") == TEAM_CODE_MODE_IMPORT:
        return None
    imported = [name for name in class_names if (folder / f"{name}{TEAM_IMPORT_SUFFIX}").is_file()]
    if len(imported) == len(class_names):
        return manifest
    if not imported and (_recorded_builtin_copies(manifest) or _all_known_builtin_code(folder, class_names)):
        return manifest
    return None


def _all_known_builtin_code(folder, class_names):
    """目录里每个人的代码都是内置代码出过的版本(现在的, 或者 builtin_code_history 里有的)。"""
    for class_name, char_cls in _team_char_classes(class_names).items():
        path = Path(folder) / f"{class_name}.py"
        if path.is_file() and not _is_builtin_copy(path.read_text(encoding="utf-8"), char_cls, {}):
            return False
    return True


def _recorded_builtin_copies(manifest):
    copies = manifest.get(TEAM_BUILTIN_COPIES_KEY)
    if not isinstance(copies, dict):
        return {}
    return {name: digest for name, digest in copies.items() if isinstance(name, str) and isinstance(digest, str)}


def _is_builtin_copy(code, char_cls, manifest):
    """内置模式(或者新建的队伍)的目录里, code 是不是当时写进来、之后没人动过的内置代码副本(可能比现在的内置代码旧)。

    和现在的内置代码一样的当然是; 记了摘要的按摘要认; 没记的(记摘要以前切的)按内置代码出过的版本认,
    认不出来的不敢当副本, 算手改过的(对不上), 照旧从文件加载、切换前提示。"""
    if _normalize_code(code) == _normalize_code(read_builtin_char_code(char_cls)):
        return True
    digest = code_digest(code)
    recorded = _recorded_builtin_copies(manifest).get(char_cls.__name__)
    if recorded is not None:
        return digest == recorded
    return digest in builtin_code_history()


def _runs_builtin_code(folder, class_names, char_cls, code):
    """目录里 char_cls 的这份代码跑起来就是现在的内置代码: 和它一样, 或者目录在内置模式、这份是内置代码副本。"""
    if _normalize_code(code) == _normalize_code(read_builtin_char_code(char_cls)):
        return True
    manifest = _builtin_mode_manifest(folder, class_names)
    return manifest is not None and _is_builtin_copy(code, char_cls, manifest)


def _record_legacy_builtin_copies(class_names):
    """记摘要以前切到内置的队伍: 认得出是内置代码副本的成员把摘要补进 team.json(返回补了的成员)。

    现在认得出, 是因为副本还和现在的内置代码一样, 或者是内置代码出过的版本; 补上摘要以后内置代码再改,
    照样认得出。认不出来的(可能手改过)不补, 照旧算对不上。team.json 读不了的不动, 免得把它盖掉。"""
    folder = get_custom_team_folder(class_names)
    manifest = _builtin_mode_manifest(folder, class_names)
    if not manifest:  # None 不在内置模式; {} team.json 没有或读不了
        return []
    recorded = _recorded_builtin_copies(manifest)
    added = {}
    for class_name, char_cls in _team_char_classes(class_names).items():
        path = folder / f"{class_name}.py"
        if class_name in recorded or not path.is_file():
            continue
        code = path.read_text(encoding="utf-8")
        if _is_builtin_copy(code, char_cls, manifest):
            added[class_name] = code_digest(code)
    if added:
        manifest[TEAM_BUILTIN_COPIES_KEY] = {**recorded, **added}
        write_team_manifest(class_names, manifest)
    return sorted(added, key=class_names.index)


def save_team_char_code(team, char_cls, code):
    path = get_team_char_file(team, char_cls)
    _write_team_code(team, {_get_class_name(char_cls): code})
    return path


def read_team_manifest(team):
    path = get_custom_team_folder(team) / TEAM_MANIFEST_FILE
    manifest = None
    if path.exists():
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            logger.warning(f"无法读取队伍清单 {path}：{e!r}")
    if not isinstance(manifest, dict):
        class_names = normalize_team(team)
        manifest = {
            "name": " ".join(get_english_char_name(name) for name in class_names),
            "team": class_names,
            "description": "",
            "author": "",
            "version": "1.0",
        }
    return manifest


@team_operation
def write_team_manifest(team, manifest):
    path = get_custom_team_folder(team) / TEAM_MANIFEST_FILE
    with replace_team_files({path: _manifest_bytes(manifest)}):
        pass
    return path


def get_team_code_mode(team):
    mode = read_team_manifest(team).get("code_mode")
    return TEAM_CODE_MODE_IMPORT if mode == TEAM_CODE_MODE_IMPORT else TEAM_CODE_MODE_BUILTIN


@team_operation
def set_team_code_mode(team, mode, builtin_copies=None):
    """builtin_copies: 切到内置时写进队伍目录的内置代码副本的摘要 {类名: 摘要}; 别的模式不记。"""
    return write_team_manifest(team, _manifest_with_mode(team, mode, builtin_copies))


def _manifest_bytes(manifest):
    return json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")


def _manifest_with_mode(team, mode, builtin_copies):
    class_names = normalize_team(team)
    path = get_custom_team_folder(class_names) / TEAM_MANIFEST_FILE
    manifest = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else read_team_manifest(class_names)
    if not isinstance(manifest, dict):
        raise ValueError("Invalid team manifest")
    manifest["code_mode"] = TEAM_CODE_MODE_IMPORT if mode == TEAM_CODE_MODE_IMPORT else TEAM_CODE_MODE_BUILTIN
    if manifest["code_mode"] == TEAM_CODE_MODE_BUILTIN and builtin_copies:
        manifest[TEAM_BUILTIN_COPIES_KEY] = dict(builtin_copies)
    else:
        manifest.pop(TEAM_BUILTIN_COPIES_KEY, None)
    return manifest


def get_team_import_file(team, char_cls_or_name):
    return get_custom_team_folder(team) / f"{_get_class_name(char_cls_or_name)}{TEAM_IMPORT_SUFFIX}"


def read_team_import_code(team, char_cls):
    path = get_team_import_file(team, char_cls)
    if not path.is_file():
        raise ValueError(
            f"Missing imported code for {get_english_char_name(char_cls)}, cannot switch back to it"
        )
    return path.read_text(encoding="utf-8")


@team_operation
def save_team_import_code(team, char_cls, code):
    class_names = normalize_team(team)
    class_name = _get_class_name(char_cls)
    if class_name not in class_names:
        raise ValueError(f"{class_name} is not in {class_names}")
    path = get_team_import_file(class_names, class_name)
    _validate_character_code(code, class_name, path)
    with replace_team_files({path: code.encode("utf-8")}):
        pass
    return path


def team_code_state(team):
    """Return the code state of a team: none, builtin or import.

    A team owns imported code once every member has an imported copy, and the
    manifest's code mode then says which side is in effect. A copy that happens
    to equal the built in code is still the imported code of that team.
    """
    class_names = normalize_team(team)
    if not all(get_team_import_file(class_names, name).is_file() for name in class_names):
        return TEAM_CODE_STATE_NONE
    return get_team_code_mode(class_names)


def team_runs_custom_code(team):
    """队伍现在跑的代码是不是自定义的: 任何一个成员的代码和内置的不一样就算。

    直接写进队伍目录、没走过导入的队伍没有导入副本, team_code_state 是 none,
    但跑的照样是自定义代码; 列表前面的圆点按这个画。内置模式下的内置代码副本旧了也跑现在的内置代码,
    不算; 内置模式下手改过的算(见 read_team_char_code)。"""
    class_names = normalize_team(team)
    return any(read_team_char_code(class_names, cls) != read_builtin_char_code(cls)
               for cls in _team_char_classes(class_names).values())


@team_operation
def normalize_team_code(team):
    """Complete the imported copies older versions left behind half written.

    Imported copies are all or nothing, and the import mode needs them. Missing
    copies are filled from the current code; nothing is deleted or overwritten.
    Returns the member names that got a copy.
    """
    class_names = normalize_team(team)
    try:
        recorded = _record_legacy_builtin_copies(class_names)
        if recorded:
            logger.info(f"recorded builtin code copies of {class_names}: {recorded}")
    except Exception as e:
        logger.warning(f"record builtin code copies failed for {class_names}: {e!r}")
    present = [name for name in class_names if get_team_import_file(class_names, name).is_file()]
    if len(present) == len(class_names):
        return []
    if not present and get_team_code_mode(class_names) != TEAM_CODE_MODE_IMPORT:
        # Keep newly created teams without imports separate from directly installed rotations.
        if _recorded_builtin_copies(read_team_manifest(class_names)) or not team_runs_custom_code(class_names):
            return []
        save_team_code_as_import(class_names, {})
        return list(class_names)
    filled = []
    for class_name in class_names:
        if class_name in present:
            continue
        code = get_team_char_file(class_names, class_name).read_text(encoding="utf-8")
        save_team_import_code(class_names, class_name, code)
        filled.append(class_name)
    return filled


def normalize_custom_teams():
    normalized = {}
    for team in list_custom_teams():
        try:
            filled = normalize_team_code(team)
        except Exception as e:
            logger.error(f"整理队伍 {team} 的角色代码失败：{e}")
            continue
        if filled:
            logger.info(f"已为队伍 {team} 补齐缺失的导入代码：{filled}")
            normalized[team] = filled
    return normalized


def drifted_team_members(team):
    """Members whose current code is neither side the team state says is in effect.

    Only data written by older versions gets here, and switching would silently
    drop that code, so callers ask first.

    内置模式下比较的是现在跑的代码(read_team_char_code): 切过去时写的内置代码副本旧了也照样跑现在的内置代码,
    不算对不上; 只有手改过(对不上记下的摘要)的才算。
    """
    class_names = normalize_team(team)
    state = team_code_state(class_names)
    if state == TEAM_CODE_STATE_NONE:
        return []
    drifted = []
    for class_name, char_cls in _team_char_classes(class_names).items():
        if state == TEAM_CODE_MODE_IMPORT:
            expected = read_team_import_code(class_names, class_name)
        else:
            expected = read_builtin_char_code(char_cls)
        if read_team_char_code(class_names, char_cls) != expected:
            drifted.append(class_name)
    return drifted


def team_import_snapshot(team, codes):
    """Return the imported code a save of `codes` gives the team: the given members
    take the new code and the others keep their current code."""
    class_names = normalize_team(team)
    return {
        class_name: codes[class_name] if class_name in codes else read_team_char_code(class_names, char_cls)
        for class_name, char_cls in _team_char_classes(class_names).items()
    }


def changed_import_members(team, codes):
    """Members whose imported code a save of `codes` would replace."""
    class_names = normalize_team(team)
    changed = []
    for class_name, code in team_import_snapshot(class_names, codes).items():
        path = get_team_import_file(class_names, class_name)
        if not path.is_file() or path.read_text(encoding="utf-8") != code:
            changed.append(class_name)
    return changed


@team_operation
def team_revision(team, folder=None):
    """Fingerprint the effective and imported files, including a mode/variant change."""
    names = normalize_team(team)
    folder = folder or get_custom_team_folder(names)
    files = [TEAM_MANIFEST_FILE, *(name + suffix for name in names for suffix in (".py", TEAM_IMPORT_SUFFIX))]
    return tuple(hashlib.sha256((folder / file).read_bytes()).digest() if (folder / file).is_file() else None
                 for file in files)


def check_team_revision(team, expected, folder=None):
    if expected is not None and team_revision(team, folder) != expected:
        raise TeamChanged("Team files changed on disk.")


@team_operation
def save_team_code_as_import(team, codes, *, expected_revision=None):
    """Save `codes` ({class name: code}) and make the whole team's current code its imported code.

    Saving is how a team gets imported code, so the team always ends up in the
    import mode, whatever state it came from.
    """
    class_names = normalize_team(team)
    check_team_revision(class_names, expected_revision)
    snapshot = team_import_snapshot(class_names, codes)
    _write_team_code(class_names, {name: snapshot[name] for name in codes}, snapshot,
                     TEAM_CODE_MODE_IMPORT, expected_revision=expected_revision)


@team_operation
def keep_drifted_code_as_import(team):
    """对不上的成员把队伍目录里现在的代码存成导入代码, 别的成员照旧用自己的导入副本, 整队落到导入模式。
    返回对不上的成员。

    不能用 save_team_code_as_import(team, {}): 它把整队现在的代码都存成导入代码, 内置模式下别的成员
    现在的代码是内置代码, 导入的轴就被内置代码顶掉了。导入模式下别的成员 .py 本来就和导入副本一样, 两种写法没差别。
    """
    class_names = normalize_team(team)
    drifted = drifted_team_members(class_names)
    switch_team_code_mode(class_names, TEAM_CODE_MODE_IMPORT, keep_drifted=True)
    return drifted


@team_operation
def switch_team_code_mode(team, target, *, keep_drifted=False, expected_revision=None):
    """Commit retained edits, all three members and mode together."""
    if target not in (TEAM_CODE_MODE_IMPORT, TEAM_CODE_MODE_BUILTIN):
        raise ValueError(f"Unsupported code mode: {target}")
    class_names = normalize_team(team)
    check_team_revision(class_names, expected_revision)
    if team_code_state(class_names) == TEAM_CODE_STATE_NONE:
        raise ValueError("This team has no imported code to switch")
    drifted = drifted_team_members(class_names) if keep_drifted else ()
    imported = {name: get_team_char_file(class_names, name).read_text(encoding="utf-8")
                if name in drifted else read_team_import_code(class_names, name) for name in class_names}
    codes = imported if target == TEAM_CODE_MODE_IMPORT else {
        name: read_builtin_char_code(char_cls) for name, char_cls in _team_char_classes(class_names).items()
    }
    _write_team_code(class_names, codes, imported if drifted else None, target,
                     expected_revision=expected_revision)


def switch_all_teams_code_mode(target):
    """Switch every team that owns imported code to `target`.

    Teams whose current code neither side keeps are skipped as well, switching
    them would drop that code; they are reported to be switched one by one.
    Returns {"target", "switched", "already", "drifted", "kept", "failed"} for the caller to summarise.

    导入模式下 .py 被直接改过(和导入副本对不上)的队伍, 跑着的就是改过的代码:
    切内置之前先把改过的存成导入代码(kept), 切回来还是它。内置模式下手改过的照旧跳过;
    内置代码副本只是比现在的内置代码旧的不算对不上, 照常切。
    """
    if target not in (TEAM_CODE_MODE_IMPORT, TEAM_CODE_MODE_BUILTIN):
        raise ValueError(f"Unsupported code mode: {target}")
    switched, already, drifted, kept, failed = [], [], [], [], []
    for team in list_custom_teams():
        class_names = normalize_team(team)
        try:
            normalize_team_code(class_names)
            state = team_code_state(class_names)
            if state == TEAM_CODE_STATE_NONE:
                continue
            if state == target:
                already.append(class_names)
                continue
            keep = bool(drifted_team_members(class_names))
            if keep and state != TEAM_CODE_MODE_IMPORT:
                drifted.append(class_names)
                continue
            switch_team_code_mode(class_names, target, keep_drifted=keep)
            if keep:
                kept.append(class_names)
            switched.append(class_names)
        except Exception as e:
            logger.error(f"批量切换队伍 {class_names} 的代码模式失败：{e}")
            failed.append((class_names, e))
    return {"target": target, "switched": switched, "already": already, "drifted": drifted, "kept": kept, "failed": failed}


def _team_char_classes(class_names):
    char_classes = _registered_char_classes()
    missing = [name for name in class_names if name not in char_classes]
    if missing:
        raise ValueError(f"Unknown character: {missing[0]}")
    return {name: char_classes[name] for name in class_names}


@team_operation
def _write_team_code(team, codes, import_codes=None, mode=None, *, expected_revision=None):
    """Write the code of a whole team as one unit.

    Every code is validated and loaded before the team counts as written, and the
    code mode goes last. Any failure restores every touched file, so a team never
    ends up half switched.

    切到内置模式时, 写进去的内置代码副本的摘要和模式一起记进 team.json(见 TEAM_BUILTIN_COPIES_KEY)。
    """
    class_names = normalize_team(team)
    char_classes = _team_char_classes(class_names)
    writes = {}
    for class_name, code in codes.items():
        path = get_team_char_file(class_names, class_name)
        if mode is None:
            _validate_character_code(code, class_name, path)
        writes[path] = code.encode("utf-8")
    for class_name, code in (import_codes or {}).items():
        if class_name not in class_names:
            raise ValueError(f"{class_name} is not in {class_names}")
        path = get_team_import_file(class_names, class_name)
        if mode is None:
            _validate_character_code(code, class_name, path)
        writes[path] = code.encode("utf-8")
    if mode is not None:
        copies = ({name: code_digest(code) for name, code in codes.items()}
                  if mode == TEAM_CODE_MODE_BUILTIN else None)
        manifest = _manifest_with_mode(class_names, mode, copies)
        folder = get_custom_team_folder(class_names)
        writes[folder / TEAM_MANIFEST_FILE] = _manifest_bytes(manifest)
        complete = {name + suffix: (folder / (name + suffix)).read_bytes()
                    for name in class_names for suffix in (".py", TEAM_IMPORT_SUFFIX)
                    if (folder / (name + suffix)) not in writes}
        complete.update({path.name: data for path, data in writes.items()})
        validate_team_files(class_names, complete)
    check_team_revision(class_names, expected_revision)
    try:
        with replace_team_files(writes):
            clear_team_char_cache(class_names)
            for class_name in codes:
                _load_team_char_class_from_file(
                    char_classes[class_name], class_names, get_team_char_file(class_names, class_name))
    except BaseException:
        clear_team_char_cache(class_names)
        raise


def clear_team_char_cache(team=None, char_cls_or_name=None):
    if team is None:
        _team_class_cache.clear()
        _runs_builtin_cache.clear()
        clear_builtin_code_cache()
        return
    team_key = get_team_key(team)
    class_name = _get_class_name(char_cls_or_name) if char_cls_or_name is not None else None
    for key in tuple(_team_class_cache):
        if key[0] == team_key and (class_name is None or key[1] == class_name):
            _team_class_cache.pop(key, None)
    for key in tuple(_runs_builtin_cache):
        if key[1] == team_key and (class_name is None or key[2] == class_name):
            _runs_builtin_cache.pop(key, None)
    clear_builtin_code_cache()


def _cached_runs_builtin_code(base, class_names, char_cls, path):
    py_stat = path.stat()
    manifest_path = Path(base) / TEAM_MANIFEST_FILE
    try:
        manifest_mtime = manifest_path.stat().st_mtime_ns
    except OSError:
        manifest_mtime = None
    builtin_text = read_builtin_char_code(char_cls)
    cache_key = (str(Path(base).resolve()), get_team_key(class_names), char_cls.__name__)
    signature = (py_stat.st_mtime_ns, py_stat.st_size, manifest_mtime, builtin_text)
    cached = _runs_builtin_cache.get(cache_key)
    if cached is not None and cached[0] == signature:
        return cached[1]
    result = _runs_builtin_code(base, class_names, char_cls, path.read_text(encoding="utf-8"))
    _runs_builtin_cache[cache_key] = (signature, result)
    return result


def load_team_char_class(char_cls, team, folder=None):
    """Load the team's active code or a version selected for the current task."""
    class_names = normalize_team(team)
    if char_cls.__name__ not in class_names or folder == TEAM_CODE_OVERRIDE_BUILTIN:
        return char_cls
    base = get_custom_team_folder(class_names) if folder is None else Path(folder)
    path = base / f"{char_cls.__name__}.py"
    if not path.exists():
        return char_cls
    try:
        if _cached_runs_builtin_code(base, class_names, char_cls, path):
            return char_cls
        return _load_team_char_class_from_file(char_cls, class_names, path, from_override=folder is not None)
    except Exception as e:
        logger.error(f"加载队伍角色类 {char_cls.__name__} 失败：{e}")
        clear_team_char_cache(class_names, char_cls)
        return char_cls


def _load_team_char_class_from_file(char_cls, team, path, from_override=False):
    team_key = get_team_key(team)
    cache_key = (team_key, char_cls.__name__)
    module_name = f"ok_ww_team_{team_key}_{char_cls.__name__}"
    if from_override:
        folder = str(path.parent.resolve())
        cache_key += (folder,)
        module_name += "_" + hashlib.sha256(folder.encode("utf-8")).hexdigest()[:12]
    stat = path.stat()
    cached = _team_class_cache.get(cache_key)
    if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]
    custom_cls = _load_team_class(char_cls, path, f"{module_name}_{stat.st_mtime_ns}", from_override)
    _team_class_cache[cache_key] = (stat.st_mtime_ns, stat.st_size, custom_cls)
    return custom_cls


def _load_team_class(char_cls, path, module_name, from_override, source=None):
    custom_cls = _load_class_from_file(char_cls, path, module_name, source)
    custom_cls._echodesk_code_source = "打本变体" if from_override else "队伍代码"
    custom_cls._echodesk_code_folder = str(path.parent)
    return custom_cls


@dataclass(frozen=True)
class TeamCodeSnapshot:
    classes: dict[str, type]
    tag: str
    name: str
    version: str


def saved_axis_sources(team, folder):
    """打本可选内置模式下保留的导入轴。手改过任何成员时仍以当前整队为准。"""
    folder = Path(folder)
    names = normalize_team(team)
    paths = {name: folder / f"{name}{TEAM_IMPORT_SUFFIX}" for name in names}
    if not all(path.is_file() for path in paths.values()):
        return None
    manifest = _builtin_mode_manifest(folder, names)
    if manifest is None:
        return None
    classes = _team_char_classes(names)
    for name, cls in classes.items():
        current = folder / f"{name}.py"
        if current.is_file() and not _is_builtin_copy(current.read_text(encoding="utf-8"), cls, manifest):
            return None
    sources = {name: path.read_text(encoding="utf-8") for name, path in paths.items()}
    if any(not _is_builtin_copy(sources[name], cls, {}) for name, cls in classes.items()):
        return sources
    return None


def team_code_sources(team, folder, *, as_axis=False):
    """Read the effective sources without executing code during endgame planning."""
    classes = _team_char_classes(normalize_team(team))
    if folder == TEAM_CODE_OVERRIDE_BUILTIN:
        return {name: read_builtin_char_code(cls) for name, cls in classes.items()}
    if as_axis and (saved := saved_axis_sources(team, folder)):
        return saved
    return {name: read_folder_char_code(folder, team, cls) for name, cls in classes.items()}


def team_code_tag(sources):
    digest = hashlib.md5()
    for name, text in sorted(sources.items()):
        digest.update(f"{name}\n{_normalize_code(text)}\n".encode("utf-8"))
    return digest.hexdigest()[:10]


def local_workshop_id(manifest, sources):
    """An activated secondary package keeps its identity across live/variant directory exchanges."""
    if manifest.get('workshop_source') != WWLIBRARY:
        return ''
    digest = hashlib.sha256(str(manifest.get('workshop_package_id', '')).encode('utf-8'))
    for name, code in sorted(sources.items()):
        digest.update(f'\0{name}\0{_normalize_code(code)}'.encode('utf-8'))
    return digest.hexdigest()


def selected_team_sources(team, folder, expected_workshop_id, *, as_axis=False):
    """Read the manifest and scripts as a unit, before running any user code."""
    with team_version_lock:
        sources = team_code_sources(team, folder, as_axis=as_axis)
        manifest = {} if folder == TEAM_CODE_OVERRIDE_BUILTIN else (_read_manifest_in(folder) or {})
    if expected_workshop_id is not None and local_workshop_id(manifest, sources) != expected_workshop_id:
        raise ValueError('Team code has changed. Refresh the team selection.')
    return sources, manifest


def snapshot_team_code(team, folder, *, variant, expected_workshop_id=None):
    """Compile the exact text used for this fight's fingerprint, including the second half."""
    sources, manifest = selected_team_sources(team, folder, expected_workshop_id, as_axis=variant)
    classes = _team_char_classes(normalize_team(team))
    name = version = ""
    if folder != TEAM_CODE_OVERRIDE_BUILTIN:
        folder = Path(folder)
        name = manifest.get("name") or folder.name
        version = manifest.get("version") or ""
        for member, code in sources.items():
            cls = classes[member]
            if code != read_builtin_char_code(cls):
                module = f"ok_ww_team_{get_team_key(team)}_{member}_fight"
                classes[member] = _load_team_class(cls, folder / f"{member}.py", module, variant, code.encode("utf-8"))
    return TeamCodeSnapshot(classes, team_code_tag(sources), name, version)


@team_operation
def export_custom_team(team, destination, name, description, author, version, allow_builtin=False, details=None):
    """details: 导出窗口填的配置(见 TeamDetails), 存进 team.json; description 由调用方按它拼好传进来。"""
    class_names = normalize_team(team)
    values = {"name": name, "description": description, "author": author, "version": version}
    for field, value in values.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field.title()} is required")
        values[field] = value.strip()
    folder = get_custom_team_folder(class_names)
    if not folder.is_dir() and not allow_builtin:
        raise ValueError("Team does not exist")
    normalized_name = re.sub(r"\s+", "_", values["name"])
    manifest = dict(values)
    manifest["name"] = normalized_name
    manifest["team"] = ", ".join(sorted(
        (get_english_char_name(class_name) for class_name in class_names), key=str.casefold
    ))
    if details is not None:
        manifest[TEAM_DETAILS_KEY] = clean_team_details(details, class_names)
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r'[<>:"/\\|?*]+', "_", normalized_name).strip(" .") or "team"
    safe_author = re.sub(r'[<>:"/\\|?*\s]+', "_", values["author"]).strip(" .") or "author"
    safe_version = re.sub(r'[<>:"/\\|?*]+', "_", values["version"]).strip(" .") or "version"
    archive_path = destination / f"{safe_name}_{safe_author}_{safe_version}.zip"
    # A team shares its imported code whichever side is in effect right now; a team
    # never imported shares its current code.
    imported = team_code_state(class_names) != TEAM_CODE_STATE_NONE
    codes = {}
    for class_name in class_names:
        if not folder.is_dir():
            codes[class_name] = read_builtin_char_code(_registered_char_classes()[class_name])
            continue
        code_path = get_team_import_file(class_names, class_name) if imported else folder / f"{class_name}.py"
        if not code_path.is_file():
            raise ValueError(f"Missing code for {get_english_char_name(class_name)}")
        code = code_path.read_text(encoding="utf-8") if imported else read_team_char_code(
            class_names, _registered_char_classes()[class_name])
        codes[class_name] = inline_macrokit(code)
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(TEAM_MANIFEST_FILE, json.dumps(manifest, ensure_ascii=False, indent=2))
        for class_name, source in codes.items():
            archive.writestr(f"{class_name}.py", source)
    return archive_path


def inspect_team_archive(archive_path, *, archive_name=None):
    if isinstance(archive_path, (bytes, bytearray, memoryview)):
        source = io.BytesIO(archive_path)
        label = archive_name or "team.zip"
    elif hasattr(archive_path, "read"):
        source = archive_path
        label = archive_name or getattr(archive_path, "name", "team.zip")
    else:
        archive_path = Path(archive_path)
        if not archive_path.is_file() or not zipfile.is_zipfile(archive_path):
            raise ValueError("Please select a valid zip file")
        source = archive_path
        label = archive_path.name
    if not isinstance(source, Path) and not zipfile.is_zipfile(source):
        raise ValueError("Please select a valid zip file")
    if hasattr(source, "seek"):
        source.seek(0)
    with zipfile.ZipFile(source) as archive:
        names = archive.namelist()
        if any(Path(name).name != name or name.startswith(("/", "\\")) for name in names):
            raise ValueError("Archive contains invalid paths")
        if TEAM_MANIFEST_FILE not in names:
            raise ValueError("Archive is missing team.json")
        if any(info.file_size > 2_000_000 for info in archive.infolist()):
            raise ValueError("Archive contains an oversized file")
        try:
            manifest = json.loads(archive.read(TEAM_MANIFEST_FILE).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ValueError("team.json is not valid JSON") from e
        if not isinstance(manifest, dict):
            raise ValueError("Invalid Team Archive")
        for key in (*WORKSHOP_KEYS, 'code_mode', TEAM_BUILTIN_COPIES_KEY):
            manifest.pop(key, None)
        for field in ("name", "description", "author", "version", "team"):
            if not isinstance(manifest.get(field), str) or not manifest[field].strip():
                raise ValueError(f"team.json requires a non-empty {field}")
        english_names = [name.strip() for name in manifest["team"].split(",") if name.strip()]
        if english_names != sorted(english_names, key=str.casefold):
            raise ValueError("Team names must be ordered alphabetically")
        classes_by_english = {
            get_english_char_name(char_cls): char_cls for char_cls in _registered_char_classes().values()
        }
        try:
            char_classes = [classes_by_english[name] for name in english_names]
        except KeyError as e:
            raise ValueError(f"Unknown character: {e.args[0]}") from e
        class_names = normalize_team(char_classes)
        if TEAM_DETAILS_KEY in manifest:
            # 新版导出窗口填的配置; 不对就丢掉(说明里拼的那份文字还在), 不拦导入
            details = read_team_details(manifest, class_names)
            if details is None:
                logger.warning(f"inspect_team_archive drop bad details in {label}")
                manifest.pop(TEAM_DETAILS_KEY, None)
            else:
                manifest[TEAM_DETAILS_KEY] = details
        codes = {}
        expected = {TEAM_MANIFEST_FILE, *(f"{name}.py" for name in class_names)}
        if len(names) != len(expected) or set(names) != expected:
            raise ValueError("Archive must contain team.json and exactly the team's 3 Python files")
        for class_name in class_names:
            try:
                code = archive.read(f"{class_name}.py").decode("utf-8")
            except UnicodeDecodeError as e:
                raise ValueError(f"{class_name}.py must be UTF-8") from e
            # Zip entries commonly use CRLF. Normalize before write_text() performs
            # the platform's newline conversion, otherwise Windows creates CRCRLF.
            code = code.replace("\r\n", "\n").replace("\r", "\n")
            _validate_character_code(code, class_name, f"{class_name}.py")
            codes[class_name] = code
    return {"manifest": manifest, "team": class_names, "codes": codes}


@team_operation
def import_custom_team(archive_info):
    class_names = normalize_team(archive_info["team"])
    codes = archive_info["codes"]
    folder = get_custom_team_folder(class_names)
    manifest = dict(archive_info["manifest"], code_mode=TEAM_CODE_MODE_IMPORT)
    files = {name + suffix: codes[name].encode("utf-8")
             for name in class_names for suffix in (".py", TEAM_IMPORT_SUFFIX)}
    files[TEAM_MANIFEST_FILE] = _manifest_bytes(manifest)
    validate_team_files(class_names, files)
    with replace_team_files({folder / name: data for name, data in files.items()}):
        pass
    clear_team_char_cache(class_names)
    return folder


def _registered_char_classes():
    from src.char.CharFactory import char_dict
    return {info["cls"].__name__: info["cls"] for info in char_dict.values()}


def validate_team_files(team, files, *, pending=False):
    """Inspect a complete saved team without importing or executing it."""
    names = normalize_team(team)
    manifest = json.loads(files[TEAM_MANIFEST_FILE].decode("utf-8-sig")) if TEAM_MANIFEST_FILE in files else {}
    if not isinstance(manifest, dict):
        raise ValueError("Invalid team manifest")
    if manifest.get("code_mode") not in (None, TEAM_CODE_MODE_IMPORT, TEAM_CODE_MODE_BUILTIN):
        raise ValueError("Invalid team code mode")
    if pending and manifest.get("workshop_source") != WWLIBRARY:
        raise ValueError("Invalid pending team")
    imports = any(name + TEAM_IMPORT_SUFFIX in files for name in names)
    suffixes = [".py"]
    if pending or imports or manifest.get("code_mode") == TEAM_CODE_MODE_IMPORT:
        suffixes.append(TEAM_IMPORT_SUFFIX)
    for name in names:
        for suffix in suffixes:
            filename = name + suffix
            if filename not in files:
                raise ValueError(f"Missing team member file: {filename}")
            _validate_character_code(files[filename].decode("utf-8-sig"), name, filename)


def _validate_character_code(code, class_name, path):
    if not isinstance(code, str):
        raise ValueError("Character code must be text")
    tree = ast.parse(code, filename=str(path))
    if not any(isinstance(node, ast.ClassDef) and node.name == class_name for node in tree.body):
        raise RuntimeError(f"Custom code must define class {class_name}")
    compile(tree, str(path), "exec")


def get_custom_char_folder(create=False):
    folder = Path(Config.config_folder) / CUSTOM_CHAR_FOLDER
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def get_custom_char_modes_file():
    return get_custom_char_folder(create=True) / CUSTOM_CHAR_MODES_FILE


def get_custom_char_file(char_cls_or_name):
    class_name = _get_class_name(char_cls_or_name)
    return get_custom_char_folder(create=True) / f"{class_name}.py"


def _get_class_name(char_cls_or_name):
    if isinstance(char_cls_or_name, str):
        return char_cls_or_name
    return char_cls_or_name.__name__


def load_custom_char_modes():
    path = get_custom_char_modes_file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        logger.error(f"加载自定义角色代码模式失败：{e}")
        return {}
    return data if isinstance(data, dict) else {}


def save_custom_char_modes(modes):
    path = get_custom_char_modes_file()
    path.write_text(json.dumps(modes, ensure_ascii=False, indent=2), encoding="utf-8")


def is_custom_char_enabled(char_cls_or_name):
    class_name = _get_class_name(char_cls_or_name)
    return bool(load_custom_char_modes().get(class_name, {}).get("use_custom"))


def set_custom_char_enabled(char_cls_or_name, enabled):
    class_name = _get_class_name(char_cls_or_name)
    modes = load_custom_char_modes()
    modes.setdefault(class_name, {})["use_custom"] = bool(enabled)
    save_custom_char_modes(modes)
    clear_custom_char_cache(class_name)


def has_custom_char_code(char_cls_or_name):
    return get_custom_char_file(char_cls_or_name).exists()


def remove_custom_char_code(char_cls_or_name):
    path = get_custom_char_file(char_cls_or_name)
    path.unlink(missing_ok=True)
    set_custom_char_enabled(char_cls_or_name, False)
    return path


def clear_builtin_code_cache():
    _builtin_code_cache.clear()


def read_builtin_char_code(char_cls):
    cached = _builtin_code_cache.get(char_cls)
    if cached is not None:
        return cached
    path = inspect.getsourcefile(char_cls)
    if not path:
        raise RuntimeError(f"Cannot find source file for {char_cls.__name__}")
    code = Path(path).read_text(encoding="utf-8")
    _builtin_code_cache[char_cls] = code
    return code


def read_custom_or_builtin_char_code(char_cls):
    path = get_custom_char_file(char_cls)
    if path.exists():
        return path.read_text(encoding="utf-8")
    return read_builtin_char_code(char_cls)


def save_custom_char_code(char_cls, code, use_custom=True):
    path = get_custom_char_file(char_cls)
    old_code = path.read_text(encoding="utf-8") if path.exists() else None
    old_enabled = is_custom_char_enabled(char_cls)
    compile(code, str(path), "exec")
    try:
        path.write_text(code, encoding="utf-8")
        clear_custom_char_cache(char_cls)
        if use_custom:
            _load_custom_char_class_from_file(char_cls, path)
        set_custom_char_enabled(char_cls, use_custom)
    except Exception:
        if old_code is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(old_code, encoding="utf-8")
        set_custom_char_enabled(char_cls, old_enabled)
        raise
    return path


def clear_custom_char_cache(char_cls_or_name=None):
    if char_cls_or_name is None:
        _custom_class_cache.clear()
    else:
        _custom_class_cache.pop(_get_class_name(char_cls_or_name), None)
    clear_builtin_code_cache()


def load_custom_char_class(char_cls):
    if not is_custom_char_enabled(char_cls):
        return char_cls

    path = get_custom_char_file(char_cls)
    if not path.exists():
        return char_cls

    try:
        return _load_custom_char_class_from_file(char_cls, path)
    except Exception as e:
        logger.error(f"加载自定义角色类 {char_cls.__name__} 失败：{e}")
        clear_custom_char_cache(char_cls)
        return char_cls


def _load_custom_char_class_from_file(char_cls, path):
    cache_key = char_cls.__name__
    stat = path.stat()
    cached = _custom_class_cache.get(cache_key)
    if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]

    module_name = f"ok_ww_custom_char_{char_cls.__name__}_{stat.st_mtime_ns}"
    custom_cls = _load_class_from_file(char_cls, path, module_name)

    _custom_class_cache[cache_key] = (stat.st_mtime_ns, stat.st_size, custom_cls)
    return custom_cls


def _load_class_from_file(char_cls, path, module_name, source=None):
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load custom char module: {path}")

    module = importlib.util.module_from_spec(spec)
    # Different snapshots can replace the same path within a single timestamp second.
    if source is None:
        source = path.read_bytes()
    exec(compile(source, str(path), "exec", dont_inherit=True), module.__dict__)
    custom_cls = getattr(module, char_cls.__name__, None)
    if custom_cls is None:
        raise RuntimeError(f"Custom code must define class {char_cls.__name__}")

    from src.char.BaseChar import BaseChar
    if not isinstance(custom_cls, type) or not issubclass(custom_cls, BaseChar):
        raise RuntimeError(f"{char_cls.__name__} must inherit BaseChar")

    return custom_cls
