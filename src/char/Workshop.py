"""Shared HTTPS access for the character-code workshop."""

import gzip
import hashlib
import io
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from http.client import HTTPException
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from ok import Logger

from src.char.CustomCharLoader import code_digest, get_english_char_name, inspect_team_archive, normalize_team
from src.char.TeamDetails import read_details
from src.char.WorkshopSource import (
    COCO, WWLIBRARY, WWLIBRARY_BASE_URL, WorkshopRequest, archive_url, index_url, load_settings, workshop_title,
)

WORKSHOP_USER_AGENT = "EchoDesk"
WORKSHOP_HEADERS = {"User-Agent": WORKSHOP_USER_AGENT, "Accept-Encoding": "gzip"}
logger = Logger.get_logger(__name__)


@dataclass(frozen=True)
class WorkshopResult:
    request: WorkshopRequest
    codes: list
    status: str
    cached_at: float | None = None
    error: str = ''


def workshop_sources(team=None):
    """Capture the original workshop and optional party once per dialog."""
    settings = load_settings()
    try:
        team = normalize_team(team) if team and len(team) == 3 and all(team) else None
    except ValueError:
        team = None
    return (
        WorkshopRequest(COCO, settings['base_url'], team, tuple(settings.get('extra_archive_hosts', ()))),
        WorkshopRequest(WWLIBRARY, WWLIBRARY_BASE_URL, team),
    )


def _urlopen_bytes(url, *, max_bytes, timeout, retries=3):
    last_error = None
    for attempt in range(max(1, int(retries))):
        try:
            with urlopen(Request(url, headers=WORKSHOP_HEADERS), timeout=timeout) as response:
                content = response.read(max_bytes + 1)
                headers = getattr(response, "headers", None)
                encoding = headers.get("Content-Encoding", "") if headers is not None else ""
                if isinstance(encoding, str) and "gzip" in encoding.lower():
                    content = gzip.decompress(content)
                return content
        except HTTPError as error:
            if error.code < 500 or attempt + 1 >= retries:
                raise
            last_error = error
        except (URLError, TimeoutError, OSError) as error:
            if attempt + 1 >= retries:
                raise
            last_error = error
        time.sleep(0.35 * (attempt + 1))
    raise last_error


def workshop_team_slug(team):
    names = sorted((
        re.sub(r"[^A-Za-z0-9-]+", "_", get_english_char_name(name)).strip("_")
        for name in normalize_team(team)
    ), key=str.casefold)
    return "_".join(names)


def workshop_team_url(team):
    return index_url(f'teams/{quote(workshop_team_slug(team), safe="_-")}.json')


def fetch_all_workshop_teams(settings=None):
    url = index_url(settings=settings)
    logger.info(f"向角色代码工坊请求所有队伍：{url}")
    # A missing global index is a failure. A valid empty index is {"teams": []}.
    content = _urlopen_bytes(url, max_bytes=5_000_000, timeout=15)
    if len(content) > 5_000_000:
        raise ValueError("Workshop response is too large.")
    try:
        payload = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Workshop returned invalid JSON.") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("teams"), list):
        raise ValueError("Workshop response is invalid.")

    all_codes = []
    for team_entry in payload["teams"]:
        if not isinstance(team_entry, dict):
            raise ValueError("Workshop response is invalid.")
        team_str = team_entry.get("team", "")
        members = team_entry.get("members", [])
        codes = team_entry.get("codes")
        if not isinstance(codes, list):
            raise ValueError("Workshop response is invalid.")
        for code in codes:
            if not isinstance(code, dict):
                raise ValueError("Workshop response is invalid.")
            item = dict(code)
            # The origin is selected by the client, never by an index entry.
            item.pop('_request', None)
            item.pop('source', None)
            if "team" not in item or not item["team"]:
                item["team"] = team_str
            if "members" not in item or not item["members"]:
                item["members"] = members
            all_codes.append(item)

    if (payload.get('totalTeams', len(payload['teams'])) != len(payload['teams'])
            or payload.get('totalCodes', len(all_codes)) != len(all_codes)):
        raise ValueError("Workshop response is invalid.")
    return sorted(all_codes, key=lambda code: int(code.get("timestamp") or 0), reverse=True)


def fetch_workshop_codes(team):
    expected_members = sorted((get_english_char_name(name) for name in normalize_team(team)), key=str.casefold)
    url = workshop_team_url(team)
    logger.info(f"向角色代码工坊请求队伍：{url}")
    try:
        content = _urlopen_bytes(url, max_bytes=2_000_000, timeout=15)
    except HTTPError as error:
        if error.code == 404:
            return []
        raise
    if len(content) > 2_000_000:
        raise ValueError("Workshop response is too large.")
    try:
        payload = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("Workshop returned invalid JSON.") from error
    if not isinstance(payload, dict) or not isinstance(payload.get("codes"), list):
        raise ValueError("Workshop response is invalid.")
    members = payload.get("members")
    if members is not None and sorted(members, key=str.casefold) != expected_members:
        raise ValueError("Workshop returned a different team.")
    codes = [code for code in payload["codes"] if isinstance(code, dict)]
    return sorted(codes, key=lambda code: int(code.get("timestamp") or 0), reverse=True)


def workshop_code_members(code):
    members = code.get("members")
    if not isinstance(members, list) or not members:
        members = str(code.get("team") or "").split(",")
    return [member.strip() for member in members if isinstance(member, str) and member.strip()]


def workshop_team_members(team):
    return sorted(get_english_char_name(name).casefold() for name in normalize_team(team))


def matches_workshop_team(code, members):
    return sorted(name.casefold() for name in workshop_code_members(code)) == members


_SCENES = {'矩阵': 'matrix', '深塔': 'tower', '海墟上半': 'wastes', '海墟下半': 'wastes',
           '刷4c': 'farm4c', '日常': 'general'}


def _package_id(request, code):
    identity = [request.source, request.base_url, code.get('downloadUrl') or code.get('rawUrl'), code.get('filename')]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


def _source_codes(request, codes):
    if not isinstance(codes, list):
        raise ValueError("Workshop response is invalid.")
    result = []
    for code in codes:
        members = workshop_code_members(code) if isinstance(code, dict) else []
        if len(members) != 3 or len({name.casefold() for name in members}) != 3:
            raise ValueError("Workshop response is invalid.")
        timestamp = int(code.get('timestamp') or 0)
        archive_url(code.get('downloadUrl') or code.get('rawUrl'), request.settings)
        details = read_details(code)
        scenes = details['scenes'] if details else []
        if request.source == WWLIBRARY:
            scenes = list(dict.fromkeys(_SCENES[s] for s in code.get('scenes', []) if s in _SCENES))
        title = workshop_title(code.get('description'), code.get('name', ''))
        result.append(dict(code, source=request.source, source_label=request.source, timestamp=timestamp,
                           title=title, scene_ids=scenes,
                           package_id=_package_id(request, code), _request=request))
    return result


_refresh_lock = Lock()
_last_refresh = {}


def _catalog_path(request):
    from src.coco.endgame.axis_catalog import _workshop_cache_path

    path = _workshop_cache_path(request.settings)
    return path.with_name('wwlibrary-' + path.name) if request.source == WWLIBRARY else path


def cached_workshop_source(request):
    """Read only the matching source. An empty online catalogue is a valid cache."""
    path = _catalog_path(request)
    try:
        stamp = path.stat().st_mtime
        cached = _source_codes(request, json.loads(path.read_text(encoding='utf-8')))
        return WorkshopResult(request, cached, 'cached', stamp)
    except (OSError, ValueError, TypeError, OverflowError):
        return None


def fetch_workshop_source(request):
    """Keep previously displayed data usable during a single-source refresh."""
    from src.coco.endgame.axis_catalog import save_workshop_codes

    path = _catalog_path(request)
    token = object()
    with _refresh_lock:
        _last_refresh[path] = token
    try:
        raw = fetch_all_workshop_teams(settings=request.settings)
        codes = _source_codes(request, raw)
    except (OSError, HTTPException, ValueError, TypeError, OverflowError, EOFError) as error:
        message = str(error) or type(error).__name__
        cached = cached_workshop_source(request)
        if cached is not None:
            return WorkshopResult(request, cached.codes, 'cached', cached.cached_at, message)
        return WorkshopResult(request, [], 'error', error=message)
    try:
        # An earlier dialog may have closed with its network request still pending.
        with _refresh_lock:
            if _last_refresh[path] is token:
                save_workshop_codes(raw, path)
    except OSError as error:
        logger.warning(f'Cannot save {request.source} workshop cache: {error}')
    return WorkshopResult(request, codes, 'online')


def workshop_group_key(code):
    members = tuple(sorted(member.casefold() for member in workshop_code_members(code)))
    author = str(code.get('author') or '').strip()
    version = str(code.get('version') or '').strip()
    if len(members) != 3 or not author or not version:
        return 'single', code.get('source'), code.get('package_id') or id(code)
    return members, author, version


def group_workshop_codes(codes):
    """A version group is for display only. Keep every independently downloadable package."""
    groups = {}
    for code in sorted(codes, key=lambda item: (-int(item.get('timestamp') or 0),
                                               item.get('source', ''), str(item.get('filename') or ''))):
        groups.setdefault(workshop_group_key(code), []).append(code)
    return list(groups.values())


class _InMemoryArchive(io.BytesIO):
    """BytesIO archive wrapper exposing `.name` and `.read_bytes()` for zero-disk inspection."""

    def __init__(self, data, name="team.zip"):
        super().__init__(data)
        self.name = name

    def read_bytes(self):
        return self.getvalue()


def download_workshop_archive(code):
    request = code.get('_request')
    if request is None and code.get('source') == WWLIBRARY:
        request = WorkshopRequest(WWLIBRARY, WWLIBRARY_BASE_URL)
    settings = request.settings if isinstance(request, WorkshopRequest) else None
    url = archive_url(code.get("downloadUrl") or code.get("rawUrl"), settings)
    content = _urlopen_bytes(url, max_bytes=20_000_000, timeout=30)
    if len(content) > 20_000_000:
        raise ValueError("Workshop archive is too large.")
    name = str(code.get("filename") or code.get("name") or "team.zip")
    info = inspect_team_archive(_InMemoryArchive(content, name))
    if workshop_code_members(code) and not matches_workshop_team(code, workshop_team_members(info['team'])):
        raise ValueError("The archive is for a different team.")
    for field in ('name', 'author', 'version'):
        expected = str(code.get(field) or '').strip()
        if expected and expected != info['manifest'][field].strip():
            raise ValueError('Workshop archive does not match the index.')
    if settings is not None:
        digests = {member: code_digest(text) for member, text in info['codes'].items()}
        info['manifest'].update(workshop_source=request.source, workshop_package_id=_package_id(request, code),
                                workshop_filename=name, workshop_digests=digests)
    return info


def download_workshop_archives_parallel(codes, max_workers=4):
    """Download multiple workshop archives concurrently while preserving input order."""
    items = list(codes)
    if len(items) <= 1:
        return [download_workshop_archive(code) for code in items]
    workers = max(1, min(int(max_workers), len(items)))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="WorkshopFetch") as pool:
        return list(pool.map(download_workshop_archive, items))
