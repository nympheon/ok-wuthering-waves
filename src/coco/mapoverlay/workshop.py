"""沿用队伍工坊的 HTTPS 地址和下载逻辑。路线用本地导入规则校验，投稿由玩家在 GitHub 提交。"""
import json
import re
import zlib
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode

from src.char import Workshop
from src.char.WorkshopSource import index_url

from . import maps
from .trails import MOST_AUTHOR, MOST_BYTES, MOST_POINTS, SETS, clean_version, name, one_line, parse

INDEX, MOST_INDEX_BYTES = 'routes.json', 4 << 20
MOST_NOTE = 60
FILE_NAME = re.compile(r'[A-Za-z0-9_-]{1,60}\.json')


def fetch_workshop_file(path, max_bytes):
    try:
        content = Workshop._urlopen_bytes(index_url(path), max_bytes=max_bytes, timeout=8)
    except HTTPError as error:
        error.close()
        if error.code == 404:
            return None
        raise ValueError(f'路线工坊请求失败（HTTP {error.code}）') from error
    except (OSError, HTTPException, EOFError, zlib.error) as error:
        raise ValueError('连接路线工坊失败，请稍后重试') from error
    if len(content) > max_bytes:
        raise ValueError('路线工坊返回的文件过大')
    return content


def fetch_routes():
    """工坊里现在有的, 见 parse_index。连不上、内容不对抛 ValueError(说给玩家听的)。"""
    content = fetch_workshop_file(INDEX, MOST_INDEX_BYTES)
    if content is None:  # 仓库里还没有索引
        return []
    try:
        return parse_index(json.loads(content.decode('utf-8')))
    except (ValueError, RecursionError) as error:
        raise ValueError('工坊的路线列表坏了, 过一会儿再试') from error


def parse_index(data):
    """[{file, set 哪一套, count 几个点, maps 见 trails.spread, author, version 可以是空的, note, time 什么时候收的}], 新的在前。

    这一版还没有的套装和地图、写得不对的都跳过; 整个不对抛 ValueError。
    """
    if not isinstance(data, dict) or not isinstance(data.get('routes'), list):
        raise ValueError('不是路线列表')
    rows = [row for row in map(_row, data['routes']) if row]
    return sorted(rows, key=lambda row: -row['time'])


def _row(row):
    try:
        found = {'file': row['file'], 'set': _SET_IDS[row['set']], 'count': row['count'],
                 'maps': [[map_id, count] for map_id, count in row['maps']],
                 'author': one_line(row.get('author'), MOST_AUTHOR), 'version': clean_version(row.get('version')),
                 'note': one_line(row.get('note'), MOST_NOTE), 'time': row['time']}
        numbers = [found['time'], found['count'], *(value for pair in found['maps'] for value in pair)]
        right = (FILE_NAME.fullmatch(found['file']) and all(type(value) is int for value in numbers)
                 and 0 < found['count'] <= MOST_POINTS and all(map_id in maps.NAMES for map_id, _ in found['maps']))
    except (KeyError, TypeError, ValueError):
        right = False
    return found if right else None


_SET_IDS = {title: set_id for set_id, title in SETS.items()}


def download(row):
    """row: parse_index 的一条。返回和 trails.read_file 一样的, 直接能导入。下不来、内容不对抛 ValueError(说给玩家听的)。"""
    content = fetch_workshop_file(f"routes/{row['file']}", MOST_BYTES)
    if content is None:
        raise ValueError('这条路线刚被删掉了, 重新打开工坊再看')
    data = parse(content)
    if data['set'] != row['set']:  # 作者刚换过, 列表还是旧的
        raise ValueError('这条路线刚改过, 重新打开工坊再下')
    return data


def upload_page(set_id):
    """投稿页的地址: 打开后把导出的文件拖进去就能交, 要登录 GitHub。"""
    return 'https://github.com/wk321425/coco-ww-char-code/issues/new?' + urlencode(
        {'template': 'route.yml', 'title': f'刷声骸路线: {name(set_id)}'})
