"""读唤取记录: 在游戏日志里找唤取记录页的链接, 拿链接里的参数问官方接口。

游戏里打开过唤取记录页, 日志里才有链接。日志每满 20MB 换一份(半小时不到就可能换), 所以从最新的一份往前找。
本机日志找到的链接限当前日志和登录会话短期缓存。手动粘贴的链接只在内存中使用。
接口只给最近 6 个月的。
"""
import json
import mmap
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

from ok import Logger
from src.coco import gamelog_accel
from src.coco.gacha.records import POOLS, Pull
from src.coco.gacha.net_ssl import open_url
from src.coco.recorder.gamelog import BACKUP_RE, LOG_NAME, _open_shared, game_exe_paths, log_dir_from_exe, log_format

logger = Logger.get_logger(__name__)

RECORD_LINK = re.compile(rb'https://aki-gm-resources[^"\s]*record[^"\s]*')
LINK_NEEDLE = b'https://aki-gm-resources'
LOGIN_NEEDLE = 'SDK登录成功'.encode()
READ_BLOCK = 512 << 10
MAX_LINK = 4096
LINK_CACHE_PATH = os.path.join('cache', 'gacha', 'link_cache.json')
LINK_CACHE_TTL = 24 * 3600  # 本地复用上限，接口仍可能更早失效
_cache_lock = threading.Lock()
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


class _ExpiredLink(GachaError):
    pass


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
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name == LOG_NAME or BACKUP_RE.match(entry.name):
                        try:
                            found.append((entry.stat().st_mtime, entry.path))
                        except OSError:
                            continue  # 列目录时可能正在轮换
        except OSError:
            continue
    return [path for _mtime, path in sorted(found, reverse=True)[:MAX_LOGS]]


def parse_link(url):
    """链接(参数在 # 后面的 ? 里) -> RecordLink; 缺参数返回 None。"""
    if not PASTED_LINK.fullmatch(url):
        return None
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


def _source_key(path):
    """缓存只跟随同一个活动日志。目录或文件身份不明时不猜账号。"""
    if not path or os.path.basename(path) != LOG_NAME:
        return None
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not st.st_ino:
        return None
    return [os.path.normcase(os.path.abspath(path)), st.st_dev, st.st_ino]


def _save_cached_link(link, source_key, cache_path=None):
    path = os.fspath(cache_path or LINK_CACHE_PATH)
    payload = {
        'host_suffix': link.host_suffix,
        'player_id': link.player_id,
        'server_id': link.server_id,
        'record_id': link.record_id,
        'resources_id': link.resources_id,
        'source': source_key,
        'saved_at': time.time(),
    }
    with _cache_lock:
        try:
            os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
            part = path + '.part'
            with open(part, 'w', encoding='utf-8', newline='\n') as f:
                json.dump(payload, f, ensure_ascii=False, separators=(',', ':'))
            os.replace(part, path)
        except OSError:
            pass


def _load_cached_link(source_key, cache_path=None):
    path = cache_path or LINK_CACHE_PATH
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict) or not source_key or data.get('source') != source_key:
            return None
        if not 0 <= time.time() - float(data.get('saved_at')) < LINK_CACHE_TTL:
            return None
        values = [data.get(k) for k in ('host_suffix', 'player_id', 'server_id', 'record_id', 'resources_id')]
        if values[0] not in ('com', 'net') or not all(isinstance(v, str) and v for v in values):
            return None
        return RecordLink(*values)
    except (OSError, ValueError, TypeError, OverflowError):
        return None


def _clear_cached_link(cache_path=None, *, expected=None):
    path = cache_path or LINK_CACHE_PATH
    with _cache_lock:
        try:
            if expected is not None:
                with open(path, encoding='utf-8') as f:
                    data = json.load(f)
                if not isinstance(data, dict) or any(data.get(k) != v for k, v in vars(expected).items()):
                    return
            os.remove(path)
        except (OSError, ValueError):
            pass


def _scan_links(buf, is_xor, starts):
    """只认 starts 之前的起点。后面的重叠区用于读完跨块的链接和登录标记。"""
    def last(needle):
        return gamelog_accel.rfind_ciphertext(buf, needle, end=starts + len(needle) - 1, is_xor=is_xor)

    login = last(LOGIN_NEEDLE)
    pos = last(LINK_NEEDLE)
    while pos > login:
        snippet = buf[pos:pos + MAX_LINK]
        if is_xor:
            snippet = gamelog_accel.decrypt_bytes(snippet)
        match = RECORD_LINK.match(snippet)
        if match and match.end() < MAX_LINK:
            link = parse_link(match.group().decode('utf-8', 'replace').replace('\\u0026', '&'))
            if link:
                return link
        pos = gamelog_accel.rfind_ciphertext(buf, LINK_NEEDLE, end=pos, is_xor=is_xor)
    if login >= 0:
        # 这次登录还没打开过记录页。更早的链接、备份和缓存可能属于另一个账号。
        raise GachaError(NO_LINK)
    return None


def _read_backwards(f, size, is_xor):
    tail = b''
    while size:
        start = max(0, size - READ_BLOCK)
        f.seek(start)
        block = f.read(size - start)
        if len(block) != size - start:
            raise OSError('Log truncated during read')
        data = block + tail
        link = _scan_links(data, is_xor, len(block))
        if link:
            return link
        tail = data[:MAX_LINK]
        size = start
    return None


def link_in_log(path):
    """活动文件分块倒读，允许游戏随时截断或改名。只对已轮换的备份使用 mmap。"""
    with _open_shared(path) as f:
        before = os.fstat(f.fileno())
        size = before.st_size
        if size <= 0:
            return None
        head = f.read(64)
        mode = log_format(head)
        is_xor = mode == 'xor' or (mode is None and not head.isascii())
        if BACKUP_RE.match(os.path.basename(path)):
            try:
                with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                    return _scan_links(mm, is_xor, len(mm))
            except (OSError, ValueError, BufferError):
                size = os.fstat(f.fileno()).st_size
        tail_at = max(0, size - 128)
        f.seek(tail_at)
        tail = f.read(size - tail_at)
        link = _read_backwards(f, size, is_xor)
        after = os.stat(path)
        f.seek(tail_at)
        if not os.path.samestat(before, after) or after.st_size < size or f.read(size - tail_at) != tail:
            raise OSError('Log rotated during read')
        return link


def find_link(folders=None, *, use_cache=None, cache_path=None):
    if use_cache is None:
        use_cache = folders is None
    paths = log_files(log_folders() if folders is None else folders)
    active = next((p for p in paths if os.path.basename(p) == LOG_NAME), None)
    source_key = _source_key(active) if use_cache else None
    if active:
        # Windows 可能在写句柄关闭前不更新 mtime，须先检查当前会话的登录标记。
        # 只在同一安装目录向前追溯，不在另一份客户端里猜当前账号。
        folder = os.path.dirname(active)
        paths = [active] + [p for p in paths if p != active and os.path.dirname(p) == folder]
    for path in paths:
        try:
            link = link_in_log(path)
        except OSError as e:
            logger.warning(f'read game log failed: {type(e).__name__}')
            if path != active:
                continue
            # 先重试当前日志，避免轮换时直接跳到上一个账号的备份。
            try:
                link = link_in_log(path)
            except OSError:
                raise GachaError(NO_LINK) from None
        if link:
            if source_key and path == active and _source_key(active) == source_key:
                _save_cached_link(link, source_key, cache_path=cache_path)
            return link
    if source_key and _source_key(active) == source_key:
        cached = _load_cached_link(source_key, cache_path=cache_path)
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
        raise _ExpiredLink(EXPIRED)
    return [Pull(time=row['time'], name=row['name'], quality=int(row['qualityLevel']), kind=row['resourceType'])
            for row in reversed(answer.get('data') or [])]


def read_pools(link=None):
    """{卡池编号: [Pull], 从旧到新}; 没给链接就去日志里找。有一个池没读到就整个算没读到(GachaError)。"""
    automatic = link is None
    link = link or find_link()
    try:
        with ThreadPoolExecutor(WORKERS) as executor:
            pools = dict(zip(POOLS, executor.map(lambda pool: fetch_pool(link, pool), POOLS)))
    except _ExpiredLink:
        if automatic:
            _clear_cached_link(expected=link)
        raise
    logger.info(f'gacha records read: {sum(map(len, pools.values()))}')
    return pools
