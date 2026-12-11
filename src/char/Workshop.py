"""Shared HTTPS access for the character-code workshop."""

import json
import re
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from ok import Logger

from src.char.CustomCharLoader import get_english_char_name, inspect_team_archive, normalize_team
from src.char.WorkshopSource import archive_url, index_url

WORKSHOP_USER_AGENT = "EchoDesk"
logger = Logger.get_logger(__name__)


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
    try:
        with urlopen(Request(url, headers={"User-Agent": WORKSHOP_USER_AGENT}), timeout=15) as response:
            content = response.read(5_000_001)
    except HTTPError as error:
        if error.code == 404:
            return []
        raise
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
            continue
        team_str = team_entry.get("team", "")
        members = team_entry.get("members", [])
        codes = team_entry.get("codes")
        if not isinstance(codes, list):
            continue
        for code in codes:
            if not isinstance(code, dict):
                continue
            item = dict(code)
            if "team" not in item or not item["team"]:
                item["team"] = team_str
            if "members" not in item or not item["members"]:
                item["members"] = members
            all_codes.append(item)

    return sorted(all_codes, key=lambda code: int(code.get("timestamp") or 0), reverse=True)


def fetch_workshop_codes(team):
    expected_members = sorted((get_english_char_name(name) for name in normalize_team(team)), key=str.casefold)
    url = workshop_team_url(team)
    logger.info(f"向角色代码工坊请求队伍：{url}")
    try:
        with urlopen(Request(url, headers={"User-Agent": WORKSHOP_USER_AGENT}), timeout=15) as response:
            content = response.read(2_000_001)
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


def download_workshop_archive(code):
    url = archive_url(code.get("downloadUrl") or code.get("rawUrl"))
    with urlopen(Request(url, headers={"User-Agent": WORKSHOP_USER_AGENT}), timeout=30) as response:
        content = response.read(20_000_001)
    if len(content) > 20_000_000:
        raise ValueError("Workshop archive is too large.")
    with tempfile.TemporaryDirectory() as temp_dir:
        archive_path = Path(temp_dir) / "team.zip"
        archive_path.write_bytes(content)
        return inspect_team_archive(archive_path)
