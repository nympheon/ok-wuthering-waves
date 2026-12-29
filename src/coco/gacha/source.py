"""读唤取记录: 在游戏日志里找唤取记录页的链接, 拿链接里的参数问官方接口。

游戏里打开过唤取记录页, 日志里才有链接。日志每满 20MB 换一份(半小时不到就可能换), 所以从最新的一份往前找。
日志里找不到的(手机、云游戏、别的电脑)可以自己粘贴链接, 同样只在内存里用。
接口只给最近 6 个月的。
"""
import json
import mmap
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

from ok import Logger
from src.coco import gamelog_accel
from src.coco.gacha.records import POOLS, Pull
from src.coco.gacha.net_ssl import open_url
from src.coco.recorder.gamelog import _XOR, BACKUP_RE, LOG_NAME, _open_shared, game_exe_paths, log_dir_from_exe, log_format

logger = Logger.get_logger(__name__)

RECORD_LINK = re.compile(rb'https://aki-gm-resources[^"\s]*record[^"\s]*')
LINK_NEEDLE = b'https://aki-gm-resources'
LINK_CACHE_PATH = os.path.join('cache', 'gacha', 'link_cache.json')
PASTED_LINK = re.compile(r'https://aki-gm-resources[a-z-]*\.aki-game\.(?:com|net)/[^"\'\s]*')
API_URL = 'https://gmserver-api.aki-game2.{}/gacha/record/query'
MAX_LOGS = 20
TIMEOUT = 10
TRIES = 3  # 接口偶尔断一下
WORKERS = 4  # 每次握手要一两秒, 13 个池一个个问太慢
NO_LOG = '没找到游戏日志, 先打开游戏再读'
NO_LINK = '没找到唤取记录, 先在游戏里打开一次唤取记录页'
EXPIRED = '唤取记录链接过期了, 在游戏里重新打开一次唤取记录页'


class GachaError(Exception):
    """读不到的原因, 给人看的; 里面不能有链接和它的参数。"""


@dataclass(frozen=True)
class RecordLink:
    """链接里的参数。repr 里不带, 免得随手一打就进了日志。"""
    host_suffix: str  # com 国服 / net 国际服
    player_id: str = field(repr=False)
    server_id: str = field(repr=False)
    record_id: str = field(repr=False)
    resources_id: str = field(repr=False)


def log_folders():
    """装过的游戏的日志文件夹: 连着的游戏窗口、设置里的游戏路径、注册表里最近玩的。"""
    paths = game_exe_paths()
    try:
        from config import calculate_pc_exe_path
        paths.append(calculate_pc_exe_path(None))
    except Exception as e:  # noqa: BLE001 少一条线索而已
        logger.warning(f'find game path failed: {type(e).__name__}')
    folders = {}
    for path in paths:
        folder = log_dir_from_exe(path)
        if folder:
            folders[os.path.normcase(folder)] = folder
    return list(folders.values())


def log_files(folders):
    """这些文件夹里的游戏日志, 新的在前。"""
    found = []
    for folder in folders:
        for entry in os.scandir(folder):
            if entry.name == LOG_NAME or BACKUP_RE.match(entry.name):
                found.append((entry.stat().st_mtime, entry.path))
    return [path for _mtime, path in sorted(found, reverse=True)[:MAX_LOGS]]


def parse_link(url):
    """链接(参数在 # 后面的 ? 里) -> RecordLink; 缺参数返回 None。"""
    parts = urlsplit(url)
    query = parse_qs(parts.fragment.partition('?')[2] or parts.query)
    values = [query.get(key, [''])[0] for key in ('player_id', 'svr_id', 'record_id', 'resources_id')]
    if not all(values):
        return None
    return RecordLink('net' if (parts.hostname or '').endswith('.net') else 'com', *values)


def pasted_link(text):
    """粘贴的内容里的链接 -> RecordLink; 不是官方的唤取记录链接返回 None。从日志里抄的 & 可能是转义过的。"""
    match = PASTED_LINK.search(text.replace('\\u0026', '&'))
    return parse_link(match.group()) if match else None


def _save_cached_link(link, cache_path=None):
    path = cache_path or LINK_CACHE_PATH
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        part = path + '.part'
        payload = {
            'host_suffix': link.host_suffix,
            'player_id': link.player_id,
            'server_id': link.server_id,
            'record_id': link.record_id,
            'resources_id': link.resources_id,
            'saved_at': time.time(),
        }
        with open(part, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(payload, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(part, path)
    except OSError:
        pass


def _load_cached_link(cache_path=None):
    path = cache_path or LINK_CACHE_PATH
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return None
        values = [data.get(k) for k in ('host_suffix', 'player_id', 'server_id', 'record_id', 'resources_id')]
        if not all(isinstance(v, str) and v for v in values):
            return None
        return RecordLink(*values)
    except (OSError, ValueError, TypeError):
        return None


def _clear_cached_link(cache_path=None):
    path = cache_path or LINK_CACHE_PATH
    try:
        os.remove(path)
    except OSError:
        pass


def link_in_log(path):
    """这份日志里最后一次打开唤取记录页的链接; 没有返回 None。密文空间逆向 rfind, 零全量解密。"""
    with _open_shared(path) as f:
        size = f.seek(0, os.SEEK_END)
        if size <= 0:
            return None
        f.seek(0)
        head = f.read(64)
        is_xor = log_format(head) != 'plain'
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            end = size
            while end > 0:
                pos = gamelog_accel.rfind_ciphertext(mm, LINK_NEEDLE, end=end, is_xor=is_xor)
                if pos < 0:
                    return None
                snippet_raw = mm[pos:min(size, pos + 2048)]
                snippet = gamelog_accel.decrypt_bytes(snippet_raw) if is_xor else snippet_raw
                match = RECORD_LINK.match(snippet)
                if match:
                    link = parse_link(match.group().decode('utf-8', 'ignore'))
                    if link:
                        return link
                end = pos
    return None


def find_link(folders=None, *, use_cache=None, cache_path=None):
    if use_cache is None:
        use_cache = folders is None
    paths = log_files(log_folders() if folders is None else folders)
    if paths:
        for path in paths:
            try:
                link = link_in_log(path)
            except OSError as e:
                logger.warning(f'read game log failed: {type(e).__name__}')
                continue
            if link:
                if use_cache:
                    _save_cached_link(link, cache_path=cache_path)
                return link
    if use_cache:
        cached = _load_cached_link(cache_path=cache_path)
        if cached is not None:
            logger.info('gacha link loaded from local cache')
            return cached
    raise GachaError(NO_LINK if paths else NO_LOG)


def fetch_pool(link, pool):
    """一个卡池的记录, 从旧到新(接口给的是从新到旧)。"""
    body = json.dumps({
        'playerId': link.player_id, 'serverId': link.server_id, 'languageCode': 'zh-Hans', 'cardPoolType': pool,
        'cardPoolId': link.resources_id, 'recordId': link.record_id,
    }).encode()
    request = Request(API_URL.format(link.host_suffix), data=body,
                      headers={'Content-Type': 'application/json', 'User-Agent': 'Mozilla/5.0'})
    for left in reversed(range(TRIES)):
        try:
            with open_url(request, TIMEOUT) as response:
                answer = json.loads(response.read())
            break
        except (OSError, ValueError) as e:
            logger.warning(f'gacha api pool {pool}: {type(e).__name__} {getattr(e, "reason", "")}')
            if not left:
                raise GachaError('连不上唤取记录接口, 过一会再试') from None
            time.sleep(1)
    if answer.get('code') != 0:
        logger.warning(f'gacha api pool {pool}: code {answer.get("code")}')
        _clear_cached_link()
        raise GachaError(EXPIRED)
    return [Pull(time=row['time'], name=row['name'], quality=int(row['qualityLevel']), kind=row['resourceType'])
            for row in reversed(answer.get('data') or [])]


def read_pools(link=None):
    """{卡池编号: [Pull], 从旧到新}; 没给链接就去日志里找。有一个池没读到就整个算没读到(GachaError)。"""
    link = link or find_link()
    with ThreadPoolExecutor(WORKERS) as executor:
        pools = dict(zip(POOLS, executor.map(lambda pool: fetch_pool(link, pool), POOLS)))
    logger.info(f'gacha records read: {sum(map(len, pools.values()))}')
    return pools
