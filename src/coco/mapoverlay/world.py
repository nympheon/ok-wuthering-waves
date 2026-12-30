"""拼好的底图: 1.5 像素/米, 按 512 像素一块存。x 向右 = 世界 X, y 向下 = 世界 Y(水印里的第二个数)。

存盘: <目录>/<层>/<块x>_<块y>.png, 透明度那一路存的是档(这个像素有多可信, 0 = 没有); 每一层是哪张地图的(见 maps)在
<目录>/layers.json, 标记在 marks.json, 套装路线在 routes.json。以前存的没分地图, 都算大世界。
玩家没扫过的地方看自带的底图(见 base), 那是只读的, 不会存进这里。
一块约 1 MB 内存, 所以用到才读, 附近用不到的放掉; 存盘只存改过的。
"""
import json
import math
import os
import shutil
import threading
from collections import OrderedDict
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np

from . import base
from .maps import WORLD

SCALE, TILE = 1.5, 512
KEEP_CURRENT, KEEP_OTHER = 192, 16  # 内存里最多留几块: 正在看的那层 / 别的层
# 隔这么近(米)算同一个标记: 同一张图里认得出的两个, 放到最大也隔着 marks.APART 像素 = 8.8 米; 每次拼图会差几米
SAME = 8.5
SPOT_FAR = 30  # 离一个点这么多米以内, 才算是在记它
ALL = 0  # 「全部标记」那条路线
MIX = -1  # 几条套装路线一起走
NOWHERE = -1  # 角色所在的地图还没有底图
ICON = 46  # 截进底图的标记图标, 离标记点最远多少像素: 大地图缩到最小时扫的最大, 有 42


def _write(path, data):
    """先写到旁边再换过去, 半路断电也不会留下半个文件。"""
    temp = path.with_name(path.name + '.part')
    temp.write_bytes(data)
    os.replace(temp, path)


class World:
    """一层底图。后台线程写、界面线程读, 都要拿锁。map: 是哪张地图的。"""

    def __init__(self, folder=None, map_id=WORLD):
        self.map = map_id
        self.under = None  # 垫在下面的自带底图, 只有地面那层有
        self.version = 0  # 内容变过几次, 界面靠它知道要不要重画
        self.keep = KEEP_CURRENT
        self._folder = folder  # 存着的块在哪
        self._stored = set()
        self._tiles = OrderedDict()  # (块x, 块y) -> (图, 档), 最近用过的在后面
        self._changed, self._shared = set(), set()  # 还没存盘的; 和快照共用、改之前要先复制的
        self._lock = threading.RLock()
        if folder is not None and folder.is_dir():
            for path in folder.glob('*_*.png'):
                try:
                    x, y = map(int, path.stem.split('_'))
                except ValueError:
                    continue
                self._stored.add((x, y))

    def __len__(self):
        return len(self._stored | self._tiles.keys())

    @property
    def empty(self):
        return self.under is None and not len(self)

    def lay(self, under):
        """垫上自带的底图。"""
        with self._lock:
            self.under = under
            self.version += 1

    def sample(self, count=5):
        """扫到的里面挑几块: [(图, 档, 左上角 x, y)]。"""
        with self._lock:
            keys = sorted(self._stored | self._tiles.keys())
            tiles = [(key, self._tile(key)) for key in keys[::max(1, len(keys) // count)][:count]]
        return [(*tile, key[0] * TILE, key[1] * TILE) for key, tile in tiles if tile is not None]

    def _tile(self, key, create=False):
        tile = self._tiles.get(key)
        if tile is not None:
            self._tiles.move_to_end(key)
            return tile
        if key in self._stored:
            try:
                data = np.fromfile(self._folder / f'{key[0]}_{key[1]}.png', np.uint8)
                image = cv2.imdecode(data, cv2.IMREAD_UNCHANGED) if data.size else None
            except OSError:
                image = None
            if image is not None and image.shape == (TILE, TILE, 4):
                tile = image[..., :3].copy(), image[..., 3].copy()
            else:
                self._stored.discard(key)  # 坏的当没有
        if tile is None and create:
            tile = np.zeros((TILE, TILE, 3), np.uint8), np.zeros((TILE, TILE), np.uint8)
        if tile is not None:
            self._tiles[key] = tile
            self._drop_old()
        return tile

    def _drop_old(self):
        extra = len(self._tiles) - self.keep
        if extra > 0:
            for key in [key for key in list(self._tiles)[:-1] if key not in self._changed][:extra]:
                del self._tiles[key]
                self._shared.discard(key)

    def _editable(self, key, create=False):
        tile = self._tile(key, create)
        if tile is not None:
            if key in self._shared:
                self._shared.discard(key)
                tile = self._tiles[key] = tile[0].copy(), tile[1].copy()
            self._changed.add(key)
        return tile

    @staticmethod
    def _pieces(left, top, width, height):
        """这一块矩形落在哪些块上: (块, 在块里的范围, 在矩形里的范围)。"""
        for y in range(top // TILE, (top + height - 1) // TILE + 1):
            for x in range(left // TILE, (left + width - 1) // TILE + 1):
                x0, y0 = max(left, x * TILE), max(top, y * TILE)
                x1, y1 = min(left + width, x * TILE + TILE), min(top + height, y * TILE + TILE)
                yield ((x, y), (slice(y0 - y * TILE, y1 - y * TILE), slice(x0 - x * TILE, x1 - x * TILE)),
                       (slice(y0 - top, y1 - top), slice(x0 - left, x1 - left)))

    def write(self, image, tier, left, top):
        """贴上去; 原来的档更高的地方不盖。"""
        with self._lock:
            for key, inside, outside in self._pieces(left, top, tier.shape[1], tier.shape[0]):
                new_tier = tier[outside]
                if not new_tier.any():
                    continue
                pixels, tiers = self._editable(key, create=True)
                better = (new_tier > 0) & (new_tier >= tiers[inside])
                pixels[inside][better] = image[outside][better]
                tiers[inside][better] = new_tier[better]
            self.version += 1

    def fade(self, x, y, radius):
        """(x, y) 周围降成最低档, 好让下一张图盖掉。"""
        with self._lock:
            left, top, right, bottom = int(x - radius), int(y - radius), int(x + radius), int(y + radius)
            for key, inside, _ in self._pieces(left, top, right - left, bottom - top):
                tile = self._editable(key)
                if tile is not None:
                    area = tile[1][inside]
                    area[area > 1] = 1

    def read(self, left, top, width, height):
        """(图, 档); 没扫过的地方是自带的底图, 也没有的档是 0。"""
        with self._lock:
            tiles = [(self._tile(key), inside, outside) for key, inside, outside in self._pieces(left, top, width, height)]
            tiles = [piece for piece in tiles if piece[0] is not None]
            if self.under is not None and not tiles:
                return self.under.read(left, top, width, height)
            image, tier = np.zeros((height, width, 3), np.uint8), np.zeros((height, width), np.uint8)
            for tile, inside, outside in tiles:
                image[outside], tier[outside] = tile[0][inside], tile[1][inside]
        if self.under is not None and not tier.all():
            picture, known = self.under.read(left, top, width, height)
            rest = (tier == 0).astype(np.uint8)
            cv2.copyTo(picture, rest, image)
            cv2.copyTo(known, rest, tier)
        return image, tier

    def cover(self, image, left, top, spots):
        """image 是从 (left, top) 读出来的底图: 把 spots 上截进来的标记图标盖掉, 底图本身不动。spots: 世界坐标 [(x, y)]。"""
        half = ICON + 6
        for x, y in spots:
            x0, y0 = round(x * SCALE) - half, round(y * SCALE) - half
            a, b = max(left, x0), min(left + image.shape[1], x0 + 2 * half)
            c, d = max(top, y0), min(top + image.shape[0], y0 + 2 * half)
            if a >= b or c >= d:
                continue
            patch, share = self._under_icon(x0, y0, half)
            inside = slice(c - y0, d - y0), slice(a - x0, b - x0)
            area, share = image[c - top:d - top, a - left:b - left], share[inside]
            area[:] = np.rint(area * (1 - share) + patch[inside] * share).astype(np.uint8)

    def _under_icon(self, left, top, half):
        """图标底下本来是什么: (图, 每个像素换掉几成)。有自带的底图就用它, 没有就照周围补。"""
        shape = np.zeros((2 * half, 2 * half), np.uint8)
        cv2.circle(shape, (half, half), ICON, 255, -1)
        share = cv2.GaussianBlur(shape, (0, 0), 2).astype(np.float32)[..., None] / 255
        if self.under is not None:
            patch, known = self.under.read(left, top, 2 * half, 2 * half)
            if known[shape > 0].all():
                return patch, share
        return cv2.inpaint(self.read(left, top, 2 * half, 2 * half)[0], shape, 4, cv2.INPAINT_TELEA), share

    def touches(self, left, top, width, height):
        """这一块矩形碰没碰到有底图的块。"""
        return any(key in self._stored or key in self._tiles or self.under is not None and key in self.under
                   for key, _, _ in self._pieces(left, top, width, height))

    def places(self):
        """有底图的每一块: [(是不是自己扫的, 中间的 (x, y))]。"""
        with self._lock:
            mine = self._stored | self._tiles.keys()
        return [(key in mine, tuple((index + .5) * TILE / SCALE for index in key))
                for key in sorted(mine.union(self.under or ()))]

    def snapshot(self):
        with self._lock:
            self._shared = set(self._tiles)
            return OrderedDict(self._tiles), set(self._changed), set(self._stored)

    def restore(self, snapshot):
        with self._lock:
            tiles, changed, stored = snapshot
            self._tiles, self._changed, self._stored = OrderedDict(tiles), set(changed), set(stored)
            self._shared = set(self._tiles)
            self.version += 1

    def save(self, folder):
        """存改过的块。folder 不是原来那个就全存。"""
        with self._lock:
            if folder != self._folder:
                for key in list(self._stored):
                    self._tile(key)
                    self._changed.add(key)
                self._changed &= self._tiles.keys()
                self._folder, self._stored = folder, set()
            waiting = list(self._changed)
        folder.mkdir(parents=True, exist_ok=True)
        for key in waiting:
            with self._lock:
                if key not in self._changed:
                    continue
                image = np.dstack(self._tiles[key])
                self._changed.discard(key)
            try:
                _write(folder / f'{key[0]}_{key[1]}.png', cv2.imencode('.png', image)[1].tobytes())
            except OSError:
                with self._lock:
                    self._changed.add(key)
                raise
            with self._lock:
                self._stored.add(key)


class Atlas:
    """每张地图的同一个位置可能有几层(地表、地下、别的楼层), 一层一张 World。

    map: 角色在哪张地图, 不知道是 maps.UNKNOWN; 换图用 go。底图、扫描、认标记都只管这一张的。
    marks: 所有地图的自定义标记, 每个的内容见 new_mark; 有增减、玩家改了什么就换成新的列表。
    hidden: 玩家在这里删掉、游戏里还在的。记着才不会一扫描又冒出来, 游戏里也没了就忘掉。
    trails: 套装路线, 每条的内容见 new_trail; 改了就换成新的列表和新的那条。trail: 正在走哪条, 是它的 id、ALL 或 MIX。
    mix: 走 MIX 时合起来的那条, 见 new_mix; 不是 MIX 就是 None。
    gone: 玩家删掉了哪几条预装的路线, 见 trails.add_builtin。
    """

    def __init__(self, folder=None, tiles=True):
        """tiles=False: 只要标记和路线, 不看底图。"""
        self.worlds, self.marks, self.hidden, self.last_id = [World()], [], [], 0
        self.trails, self.trail, self.mix, self.last_trail = [], ALL, None, 0
        self.gone = []
        self.map, self._index, self._blank = WORLD, 0, World()
        self._here = None  # 见 here: (照这份标记, 照这张地图, 结果)
        self._mine = None  # 见 mine: (照 here 的哪一份, 结果)
        self._saved = {}  # 文件 -> 上次存的内容
        if folder is not None:
            self._load(Path(folder), tiles)

    def _load(self, folder, tiles):
        layers = sorted((path for path in folder.iterdir() if path.name.isdigit() and path.is_dir()),
                        key=lambda path: int(path.name)) if tiles and folder.is_dir() else []
        if layers:
            of = read_layers(folder)
            self.worlds = [World(path, map_id) for path, map_id in zip(layers, of + [WORLD] * len(layers))]
        marks = read_marks(folder)
        self.set_marks(marks)
        self.last_id = max((mark['id'] for mark in marks), default=0)
        self.trails, self.trail, self.mix = read_trails(folder, {mark['id'] for mark in self.marks})
        self.last_trail = max((trail['id'] for trail in self.trails), default=0)
        self.gone = read_gone(folder)
        self.index = 0

    def set_marks(self, marks):
        self.marks = [mark for mark in marks if not mark['hidden']]
        self.hidden = [mark for mark in marks if mark['hidden']]

    @property
    def here(self):
        """角色所在这张地图上的标记; 没变就还是同一个列表。"""
        marks, map_id, seen = self.marks, self.map, self._here
        if seen is None or seen[0] is not marks or seen[1] != map_id:
            seen = self._here = marks, map_id, [mark for mark in marks if mark['map'] == map_id]
        return seen[2]

    def own(self, marks):
        """这些里面玩家自己标的: 去掉导入路线时替它补上、游戏里又没有的; 玩家给它排过先后就算他的。"""
        added = {number for trail in self.trails for number in trail['added']}
        return [mark for mark in marks if mark['id'] not in added or not mark['kept'] or mark['turn']] if added else marks

    def disown(self, numbers):
        """玩家在游戏里删掉、只因为预装的和导入的路线要用才留着的: 以后不算他自己标的。"""
        left = set(numbers) - {number for trail in self.trails for number in trail['added' if trail['imported'] else 'stops']}
        trails = []
        for trail in self.trails:
            mine = [number for number in trail['stops'] if number in left] if trail['imported'] else []
            left -= set(mine)
            trails.append({**trail, 'added': trail['added'] + mine} if mine else trail)
        if trails != self.trails:
            self.trails = trails

    @property
    def mine(self):
        """这张地图上玩家自己标的,「全部标记」走的就是这些; 没变就还是同一个列表。"""
        here, seen = self.here, self._mine
        found = self.own(here)
        if seen is None or seen[0] is not here or seen[1] != found:
            seen = self._mine = here, found
        return seen[1]

    def go(self, map_id):
        """角色到了哪张地图; maps.UNKNOWN 是还不知道。"""
        self.unfold(map_id)
        if map_id != self.map or self.index == NOWHERE:
            self.map = map_id
            self.index = next((number for number, world in enumerate(self.worlds) if world.map == map_id), NOWHERE)

    def unfold(self, map_id):
        """这张地图有自带的底图就垫上: 玩家扫过地面的垫在那层下面, 没扫过就单独一层。"""
        under = base.of(map_id)
        mine = [world for world in self.worlds if world.map == map_id]
        if under is None or any(world.under is not None for world in mine):
            return
        for world in mine:
            seen = [self.similarity(under, *piece) for piece in world.sample()]
            seen = [likeness for likeness, overlap in seen if overlap >= .04]
            if not len(world) or seen and np.median(seen) > .5:
                break
        else:
            world = World(map_id=map_id)
            self.worlds.append(world)
        world.lay(under)

    @property
    def walking(self):
        """正在走的套装路线, 几条一起走就是合起来的那条; 走的是「全部标记」就是 None。"""
        if self.trail == MIX:
            return self.mix
        return next((trail for trail in self.trails if trail['id'] == self.trail), None)

    @property
    def shown(self):
        """平时那个框里要显示的标记: 走套装路线时只有它走的那些; 它还没有点, 就是玩家自己标的。"""
        trail = self.walking
        if trail is None or not trail['stops']:
            return self.mine
        stops = set(trail['stops'])
        return [mark for mark in self.here if mark['id'] in stops]

    @property
    def covered(self):
        """图标截进了现在这层底图, 又不显示、或者不在那里显示的标记, 图标在哪, 画的时候要盖掉: ((x, y), ...)。"""
        trail = self.walking
        stops = set(trail['stops']) if trail else ()
        return self._icons(lambda mark: 'spot' in mark or stops and mark['id'] not in stops)

    @property
    def left_behind(self):
        """covered 里, 因为换了位置才要盖掉的那些。"""
        return self._icons(lambda mark: 'spot' in mark)

    def _icons(self, wanted):
        """游戏里还在的才会截进底图; 没有自带底图的层只要在这层看到的, 免得白白补一块。"""
        index, whole = self._index, self.current.under is not None
        return tuple((mark['x'], mark['y']) for mark in self.here
                     if not mark['kept'] and wanted(mark) and (whole or mark['layer'] == index))

    def used(self):
        """套装路线用到的标记的 id。"""
        return {number for trail in self.trails for number in trail['stops']}

    def without_map(self):
        """清空底图和标记以后剩下的: 套装路线和它们用到的标记。标记当成游戏里删了的留着, 再扫到就认回来。"""
        left, used = Atlas(), self.used()
        left.marks = [{**mark, 'layer': 0, 'missed': 0, 'kept': True, 'turn': 0} for mark in self.marks
                      if mark['id'] in used]
        left.trails, left.trail, left.mix = self.trails, self.trail, self.mix
        left.last_id, left.last_trail, left.gone = self.last_id, self.last_trail, self.gone
        return left

    @property
    def index(self):
        """在哪一层, 没有底图是 NOWHERE。"""
        return self._index

    @index.setter
    def index(self, index):
        self._index = index
        for number, world in enumerate(self.worlds):
            world.keep = KEEP_CURRENT if number == index else KEEP_OTHER

    @property
    def current(self):
        index = self._index
        return self.worlds[index] if index != NOWHERE else self._blank

    @property
    def tiles(self):
        return sum(len(world) for world in self.worlds)

    @staticmethod
    def similarity(world, image, tier, left, top):
        """新画面和这层已有的内容: (像不像, 重叠多少)。"""
        old, old_tier = world.read(left, top, image.shape[1], image.shape[0])
        size = image.shape[1] // 8, image.shape[0] // 8

        def small(picture):
            return cv2.resize(cv2.cvtColor(picture, cv2.COLOR_BGR2GRAY), size,
                              interpolation=cv2.INTER_AREA).astype(np.float32)

        both = cv2.resize(((old_tier > 0) & (tier > 0)).astype(np.uint8), size, interpolation=cv2.INTER_NEAREST) > 0
        overlap = float(both.mean())
        if overlap < .04:
            return 0.0, overlap
        new, old = small(image)[both], small(old)[both]
        if not new.std() or not old.std():  # 一片纯色, 比不出来
            return 0.0, overlap
        brightness = min(1.0, max(.2, 1 - abs(np.log((new.mean() + 5) / (old.mean() + 5))) * .5))
        return float(np.corrcoef(new, old)[0, 1]) * brightness, overlap

    def put(self, image, tier, left, top):
        """贴到这张地图里最像的那一层; 和现在这层重叠不少却不像, 就新开一层。"""
        likeness = {number: self.similarity(world, image, tier, left, top)
                    for number, world in enumerate(self.worlds) if world.map == self.map}
        best = max(likeness, key=lambda number: likeness[number][0], default=NOWHERE)
        if best != NOWHERE and likeness[best][0] > .55:
            self.index = best
        elif self.index == NOWHERE or likeness[self.index][1] > .12:
            self.worlds.append(World(map_id=self.map))
            self.index = len(self.worlds) - 1
        self.current.write(image, tier, left, top)

    def snapshot(self):
        return (list(self.worlds), [world.snapshot() for world in self.worlds], self.index, self.marks, self.hidden,
                self.last_id)

    def restore(self, snapshot):
        worlds, contents, index, self.marks, self.hidden, self.last_id = snapshot
        self.worlds = list(worlds)
        for world, content in zip(worlds, contents):
            world.restore(content)
        self.index = index

    def save(self, folder):
        """界面和定位还在用着也能存; 存不下抛 OSError。"""
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        worlds = list(self.worlds)
        self._store(folder / 'layers.json', [world.map for world in worlds])  # 先存: 半路断了也不会当成别的地图的
        for number, world in enumerate(worlds):
            world.save(folder / str(number))
        self.save_marks(folder)

    def save_marks(self, folder):
        """只存标记和套装路线。先存标记: 半路断了, 路线里对不上的标记读的时候会去掉。"""
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        self._store(folder / 'marks.json', self.marks + self.hidden)
        mix = {'mix': {key: self.mix[key] for key in ('of', 'stops')}} if self.mix else {}
        gone = {'gone': self.gone} if self.gone else {}
        self._store(folder / 'routes.json', {'now': self.trail, 'routes': self.trails, **mix, **gone})

    def _store(self, path, content):
        """和上次存的一样就不写。"""
        text = json.dumps(content)
        if text != self._saved.get(path):
            _write(path, text.encode('utf-8'))
            self._saved[path] = text


def read_layers(folder):
    """每一层是哪张地图的; 没有或坏了是 []。"""
    try:
        return [int(map_id) for map_id in json.loads((Path(folder) / 'layers.json').read_text(encoding='utf-8'))]
    except (OSError, ValueError, TypeError):
        return []


def new_mark(number, x, y, kind, layer, missed=0, kept=False, level=0, turn=0, hidden=False, map=WORLD, spot=None):
    """layer 哪层看到的; missed 连着几次没看到; kept 游戏里删了、只有这里留着;
    level 玩家标的高低; turn 玩家排的先后, 只比大小, 0 = 没排; hidden 玩家在这里删掉了; map 在哪张地图(见 maps);
    spot 真的在哪 [x, y, 脚下的高度]: 玩家走到那里实地记的, 或者在放大的图上拖过去的, 只留最后一次的; 高度不知道是 None。
    没记过、没拖过就没有这一项。x、y 一直是标的时候的(游戏里的图标就在那), 靠它认是哪个标记; 要用位置的都用 real。"""
    mark = {'id': int(number), 'x': float(x), 'y': float(y), 'kind': int(kind), 'layer': int(layer),
            'missed': int(missed), 'kept': bool(kept), 'level': int(level), 'turn': int(turn), 'hidden': bool(hidden),
            'map': int(map)}
    spot = clean_spot(spot)
    return {**mark, 'spot': spot} if spot else mark


def real(mark):
    """这个标记真的在哪 (x, y), 见 new_mark 的 spot。"""
    return tuple(mark['spot'][:2]) if 'spot' in mark else (mark['x'], mark['y'])


def clean_spot(spot):
    """存着的、别人文件里写的真位置, 见 new_mark; 写得不对是 None。"""
    right = isinstance(spot, (list, tuple)) and len(spot) == 3 and all(
        type(value) in (int, float) and math.isfinite(value) for value in (spot if spot[2] is not None else spot[:2]))
    return [None if value is None else round(float(value), 1) for value in spot] if right else None


def read_marks(folder):
    """存着的标记, 连玩家删掉的那些; 没有或坏了是 []。以前存的没有后面几项, 没写地图的算大世界。"""
    known = new_mark(0, 0, 0, 0, 0).keys() - {'id'} | {'spot'}
    try:
        return [new_mark(mark['id'], **{key: mark[key] for key in known & mark.keys()})
                for mark in json.loads((Path(folder) / 'marks.json').read_text(encoding='utf-8'))]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []


def new_trail(number, set_id, stops=(), imported=False, added=()):
    """一条套装路线。set 哪一套(见 trails.SETS); stops 走哪些标记, 是它们的 id, 按先后;
    imported 是导入的; added 导入时替它补上的标记。"""
    return {'id': int(number), 'set': int(set_id), 'stops': [int(stop) for stop in stops], 'imported': bool(imported),
            'added': [int(mark) for mark in added]}


def signed(row):
    """导入的路线谁做的、第几版 {author, version}, 是文件里写着的(见 trails.parse); 没写的那项没有。"""
    return {key: row[key] for key in ('author', 'version') if row.get(key) and isinstance(row[key], str)}


def new_mix(trails, of, stops):
    """几条一起走的那条, 比 new_trail 多两样: of 是哪几条, 是它们的 id, 按选的先后; sets 分别是哪一套。"""
    sets = {trail['id']: trail['set'] for trail in trails}
    return {**new_trail(MIX, ALL, stops), 'of': list(of), 'sets': [sets[number] for number in of]}


def _builtin(trail):
    """预装的那一项, 见 trails.add_builtin; 没有或坏了是空的, 就当成导入的。"""
    tag = trail.get('builtin')
    right = isinstance(tag, dict) and isinstance(tag.get('key'), str) and isinstance(tag.get('first'), list)
    return {'builtin': tag} if right else {}


def read_trails(folder, known):
    """存着的 (套装路线, 正在走哪条, 合起来的那条); 没有或坏了是 ([], ALL, None)。

    known: 还在的标记的 id, 别的从路线里去掉。
    """
    try:
        saved = json.loads((Path(folder) / 'routes.json').read_text(encoding='utf-8'))
        trails = [new_trail(trail['id'], trail['set'], [stop for stop in trail['stops'] if stop in known],
                            trail['imported'], [mark for mark in trail['added'] if mark in known]) | signed(trail) | _builtin(trail)
                  for trail in saved['routes']]
        now = saved['now'] if any(trail['id'] == saved['now'] for trail in trails) else ALL
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [], ALL, None
    try:
        stops = {trail['id']: trail['stops'] for trail in trails if trail['stops']}
        of = [number for number in dict.fromkeys(saved['mix']['of']) if number in stops] if saved['now'] == MIX else []
        if len(of) < 2:
            return trails, of[0] if of else now, None
        whole = dict.fromkeys(stop for number in of for stop in stops[number])
        first = dict.fromkeys(stop for stop in saved['mix']['stops'] if stop in whole)  # 缺了的接在后面
        return trails, MIX, new_mix(trails, of, {**first, **whole})
    except (KeyError, TypeError, AttributeError):
        return trails, now, None


def read_gone(folder):
    """见 Atlas.gone; 没有或坏了是 []。"""
    try:
        saved = json.loads((Path(folder) / 'routes.json').read_text(encoding='utf-8'))
        return [key for key in saved.get('gone', []) if isinstance(key, str)]
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def clear_folder(folder, atlas):
    """清空存着的底图和标记, 套装路线和它们用到的标记留着。返回剩下的; 不成抛 OSError, 什么都没清。"""
    folder, left = Path(folder), atlas.without_map()
    if not left.trails and not left.gone:
        set_aside(folder)
        return left
    fresh = folder.with_name(f'{folder.name}_清空中_{uuid4().hex}')
    try:
        left.save_marks(fresh)  # 先存好再清, 磁盘满了也不会丢
        set_aside(folder, fresh)
    finally:
        shutil.rmtree(fresh, ignore_errors=True)
    return left


def set_aside(folder, replacement=None):
    """先移走旧目录，替换失败就还原。有底图时保留最近一份备份。"""
    folder = Path(folder)
    backup = None
    keep_backup = False
    if folder.is_dir():
        keep_backup = any(folder.rglob('*.png'))
        if keep_backup:
            backup = folder.with_name(folder.name + '_清空前')
            if backup.is_dir():
                shutil.rmtree(backup)
        else:
            # Windows 可能还占着刚写完的文件，不能先逐个删除正在使用的路线。
            backup = folder.with_name(f'{folder.name}_待清理_{uuid4().hex}')
        os.rename(folder, backup)
    if replacement is not None:
        try:
            os.rename(replacement, folder)
        except OSError:
            if backup is not None:
                os.rename(backup, folder)
            raise
    if backup is not None and not keep_backup:
        shutil.rmtree(backup, ignore_errors=True)
