"""游戏里有哪几张地图。

瑝珑、黑海岸群岛、黎那汐塔、罗伊冰原、新联邦连成一整张, 界面上叫「大世界」(WORLD)。别的几张各是各的, 坐标都从零附近
重新算, 和大世界、彼此都叠在一起, 光看坐标多半分不出来。编号是游戏里的。

maps.json 照库街区「鸣潮大地图」整理(2026-12-28): 每张图有哪几块([行, 从第几块, 到第几块]), 上面有哪些地区。穗波市那里
没有, 照游戏配置表补的。出了新地图、新地区要跟着补。比例和大世界不一样的写在里面, 也是配置表里的, 实机量过:
zoom 大地图缩放条最底下是几倍, least 缩到比它还小就换成别的图了, minimap 小地图上一米几个像素。
"""
import difflib
import json
import re

from . import ASSETS

WORLD, UNKNOWN = 8, 0
BLOCK = 850.0  # 一块多少米

SMALLEST, LARGEST = .75, 2.5  # 大地图的比例: 1 米几个像素
MINIMAP = 1.5

_ROWS = json.loads((ASSETS / 'maps.json').read_text(encoding='utf-8'))
NAMES = {row['id']: row['name'] for row in _ROWS}
# 差一块也算: 地图边上可能多出来一点
_BLOCKS = {row['id']: {(x + dx, y + dy) for y, first, last in row['tiles'] for x in range(first, last + 1)
                       for dx in (-1, 0, 1) for dy in (-1, 0, 1)} for row in _ROWS}


_ZOOM = {row['id']: (row.get('zoom', SMALLEST), row.get('least', 0)) for row in _ROWS}
_MINIMAP = {row['id']: row.get('minimap', MINIMAP) for row in _ROWS}


def _plain(text):
    return re.sub('[^\u4e00-\u9fff]', '', text)


_AREAS = {_plain(area): row['id'] for row in _ROWS for area in row['areas']}


def name(map_id):
    return NAMES.get(map_id, '没见过的地图')


def rank(map_id):
    """排在第几个。"""
    return list(NAMES).index(map_id) if map_id in NAMES else len(NAMES)


def zoom(map_id, shown):
    """缩放条上亮星的位置按大世界读是 shown 倍, 在这张地图上真的是几倍。这时显示的已经是别的图了就是 None。"""
    smallest, least = _ZOOM.get(map_id, (SMALLEST, 0))
    real = LARGEST - (LARGEST - shown) * (LARGEST - smallest) / (LARGEST - SMALLEST)
    notch = round(real * 20) / 20  # 滚轮一格 0.05
    real = notch if abs(real - notch) < .009 else real
    return real if real >= least else None


def minimap(map_id):
    """小地图上 1 米几个像素。"""
    return _MINIMAP.get(map_id, MINIMAP)


def possible(x, y):
    """这个坐标在哪几张图上有。"""
    block = round(x / BLOCK), round(-y / BLOCK)
    return {map_id for map_id, blocks in _BLOCKS.items() if block in blocks}


def only(x, y):
    """这个坐标只可能在哪张图, 不止一张就是 UNKNOWN。哪张都没有的算大世界: 新版本往外扩的。"""
    found = possible(x, y) or {WORLD}
    return found.pop() if len(found) == 1 else UNKNOWN


def of_area(text):
    """text: 认出来的地区名, 可能错一两个字。是哪张图的, 拿不准就是 UNKNOWN。"""
    text = _plain(text)
    if text in _AREAS:
        return _AREAS[text]
    found = {_AREAS[area] for area in difflib.get_close_matches(text, _AREAS, 3, .6)}
    return found.pop() if len(found) == 1 else UNKNOWN
