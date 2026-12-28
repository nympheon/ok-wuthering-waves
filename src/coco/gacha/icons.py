"""武器图标: 项目里没有, 从 ww.nanoka.cc(鸣潮数据站, 游戏里的原图)按中文名找, 用到哪把下哪把, 存 cache/gacha/weapons。

    index.json      {中文名: [武器编号, 图标地址]}, 照它现在的版本号取武器表建的
    <武器编号>.webp
"""
import json
import os
from functools import lru_cache
from pathlib import Path
from urllib.request import Request

from ok import Logger
from src.coco.gacha.net_ssl import open_url

logger = Logger.get_logger(__name__)

SITE = 'https://static.nanoka.cc'
MANIFEST_URL = f'{SITE}/manifest.json'
GAME_UI = '/Game/Aki/UI/'  # 武器表里写的是游戏里的路径, 换成 SITE/assets/ww 就是图
CACHE_DIR = Path('cache') / 'gacha' / 'weapons'
TIMEOUT = 15
IMAGE_HEADS = (b'RIFF', b'\x89PNG')


@lru_cache(maxsize=1)
def _character_classes():
    from src.coco.endgame.characters import all_characters
    return {info.zh_name: name for name, info in all_characters().items()}


def character_class(zh_name):
    """唤取记录里的角色名 -> 框架类名(头像文件名); 还没登记的新角色返回 None。"""
    return _character_classes().get(zh_name)


def character_names():
    return list(_character_classes())


def five_star_weapons():
    """武器表里的五星(补录时给人挑, 漏了可以手输): 编号 2 开头、个位 5 或 6; 表还没下过是空的。"""
    return [name for name, (number, _url) in _load_index().items() if str(number)[0] == '2' and number % 10 in (5, 6)]


def _load_index():
    try:
        index = json.loads((CACHE_DIR / 'index.json').read_text(encoding='utf-8'))
        return index if isinstance(index, dict) else {}
    except (OSError, ValueError):
        return {}


def _get(url):
    with open_url(Request(url, headers={'User-Agent': 'Mozilla/5.0'}), TIMEOUT) as response:
        return response.read()


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_bytes(data)
    os.replace(temp, path)


def _icon_url(path):
    """/Game/Aki/UI/UIResources/…/T_X_UI.T_X_UI -> https://static.nanoka.cc/assets/ww/UIResources/…/T_X_UI.webp"""
    return f'{SITE}/assets/ww/{path.removeprefix(GAME_UI).partition(".")[0]}.webp'


def _download_index():
    version = json.loads(_get(MANIFEST_URL))['ww']['live']
    weapons = json.loads(_get(f'{SITE}/ww/{version}/weapon.json'))
    index = {weapon['zh']: [int(number), _icon_url(weapon['icon'])] for number, weapon in weapons.items()}
    _write(CACHE_DIR / 'index.json', json.dumps(index, ensure_ascii=False).encode('utf-8'))
    return index


def _icon_file(index, name):
    return CACHE_DIR / f'{int(index[name][0])}.webp' if name in index else None


def weapon_icons(names):
    """{武器名: 图标文件}, 只看已经下好的。"""
    index = _load_index()
    files = {name: _icon_file(index, name) for name in names}
    return {name: path for name, path in files.items() if path is not None and path.is_file()}


def fetch_weapon_icons(names):
    """把还没有的下下来, 返回和 weapon_icons 一样的表; 下不到的不在里面(页面画个字代替)。"""
    names = set(names)
    missing = names - set(weapon_icons(names))
    index = _load_index()
    if missing - set(index):  # 第一次用, 或者出了新武器
        try:
            index = _download_index()
        except (OSError, ValueError, KeyError, TypeError) as e:
            logger.warning(f'weapon icon index: {type(e).__name__}: {e}')
    for name in sorted(missing & set(index)):
        try:
            data = _get(index[name][1])
            if data.startswith(IMAGE_HEADS):
                _write(_icon_file(index, name), data)
        except (OSError, ValueError) as e:
            logger.warning(f'weapon icon {name}: {type(e).__name__}: {e}')
    return weapon_icons(names)
