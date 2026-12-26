"""Persistent source settings for the built-in character workshop."""

import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlparse, urlunparse

from ok.util.config import Config

logger = logging.getLogger(__name__)
DEFAULT_BASE_URL = 'https://raw.githubusercontent.com/wk321425/coco-ww-char-code/main'
WWLIBRARY_BASE_URL = 'https://raw.githubusercontent.com/EEEEEEEEdison/wwlibrary/main'
COCO = 'coco'
WWLIBRARY = 'wwlibrary'
SETTINGS_FILE = 'code_fetch.json'
DEFAULT_ARCHIVE_HOSTS = {'github.com', 'raw.githubusercontent.com'}
LEGACY_HOSTS = {'okwwcharcode.ok-script.com', 'cfokwwchar.ok-script.com'}
_settings_cache = None


@dataclass(frozen=True)
class WorkshopRequest:
    source: str
    base_url: str
    team: tuple | None = None
    extra_archive_hosts: tuple = ()

    @property
    def settings(self):
        return {'base_url': self.base_url, 'extra_archive_hosts': self.extra_archive_hosts}


def workshop_title(description, name=''):
    """Skip classification lines without changing the original instructions."""
    for line in str(description or '').splitlines():
        line = line.strip()
        if line and not re.match(r'^(?:【(?:场景|难度)】|【(?:使用)?说明】\s*[:：]?$)', line):
            return line
    return name


def normalize_base_url(value):
    if not isinstance(value, str):
        raise ValueError('工坊地址必须是 HTTPS 网址。')
    parsed = urlparse(value.strip())
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment):
        raise ValueError('请输入不带账号、查询参数或片段的 HTTPS 工坊地址。')
    try:
        parsed.port
    except ValueError as error:
        raise ValueError('工坊地址的端口无效。') from error
    return urlunparse(parsed._replace(path=parsed.path.rstrip('/')))


def load_settings():
    global _settings_cache
    path = Path(Config.config_folder) / SETTINGS_FILE
    try:
        st = path.stat()
        cache_key = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        cache_key = (str(path), None, None)
    if _settings_cache is not None and _settings_cache[0] == cache_key:
        cached = _settings_cache[1]
        return {**cached, 'extra_archive_hosts': list(cached.get('extra_archive_hosts', []))}
    try:
        raw = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(raw, dict):
            raise ValueError('工坊设置应为 JSON 对象')
    except FileNotFoundError:
        raw = {}
    except (OSError, UnicodeError, ValueError) as error:
        logger.warning('无法读取角色代码工坊设置 %s：%s', path, error)
        raw = {}
    settings = dict(raw)
    try:
        settings['base_url'] = normalize_base_url(raw.get('base_url', DEFAULT_BASE_URL))
    except ValueError:
        settings['base_url'] = DEFAULT_BASE_URL
    hosts = raw.get('extra_archive_hosts', [])
    settings['extra_archive_hosts'] = [
        host.strip().lower() for host in hosts if isinstance(host, str) and host.strip()
    ] if isinstance(hosts, list) else []
    _settings_cache = (cache_key, {**settings, 'extra_archive_hosts': list(settings['extra_archive_hosts'])})
    return settings


def save_settings(settings):
    global _settings_cache
    payload = dict(settings)
    payload['base_url'] = normalize_base_url(payload.get('base_url'))
    folder = Path(Config.config_folder)
    folder.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder,
                                         prefix='.code_fetch-', suffix='.tmp', delete=False) as output:
            temporary = Path(output.name)
            json.dump(payload, output, ensure_ascii=False, indent=2)
            output.write('\n')
        os.replace(temporary, folder / SETTINGS_FILE)
        _settings_cache = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return payload


def index_url(path='teams.json', settings=None):
    settings = settings if settings is not None else load_settings()
    return urljoin(normalize_base_url(settings['base_url']) + '/', path)


def archive_url(value, settings=None):
    settings = settings if settings is not None else load_settings()
    if not isinstance(value, str) or not value.strip():
        raise ValueError('工坊下载地址为空。')
    base = normalize_base_url(settings['base_url'])
    url = urljoin(base + '/', value.strip())
    parsed = urlparse(url)
    if parsed.hostname in LEGACY_HOSTS:
        url = urljoin(base + '/', parsed.path.lstrip('/'))
        parsed = urlparse(url)
    hosts = {urlparse(base).hostname, *DEFAULT_ARCHIVE_HOSTS,
             *settings.get('extra_archive_hosts', [])}
    if parsed.scheme != 'https' or parsed.hostname not in hosts or parsed.username or parsed.password:
        raise ValueError('工坊下载地址不在允许的 HTTPS 主机内。')
    return url


def repository_url():
    base = load_settings()['base_url']
    parsed = urlparse(base)
    if parsed.hostname == 'raw.githubusercontent.com':
        parts = parsed.path.strip('/').split('/', 2)
        if len(parts) == 3:
            owner, project, _ = parts
            return f'https://github.com/{owner}/{project}'
    if parsed.hostname.endswith('.github.io') and parsed.path.strip('/'):
        owner = parsed.hostname.removesuffix('.github.io')
        project = parsed.path.strip('/').split('/')[0]
        return f'https://github.com/{owner}/{project}'
    return base


def upload_instructions_url():
    url = repository_url()
    if url == 'https://github.com/wk321425/coco-ww-char-code':
        return f'{url}#-如何导出与提交队伍配置-pr-教程'
    return url
