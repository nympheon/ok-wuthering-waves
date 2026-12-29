"""水印在、上面的数字却没读清(刚启动、传送后, 又正好压在很亮很花的背景上): 照可能的读法, 拿小地图一处一处去底图上对。
连日期都看不出来的时候, 把有底图的地方挨个看一遍。

对的地方小地图吻合 0.5 以上; 不对的比过五千多处, 多半不到 0.2, 最高 0.41, 所以对上一处就能认。没有底图的地方对不了。
"""
import time

from . import maps, minimap
from .world import SCALE, TILE

RADIUS, AROUND = 150, (-100, 0, 100)  # 一次看周围多少米; 可能的读法是 100 米一格, 挨着的几格一次就看完了
ALIKE, NEARBY = .24, 16  # 粗看有这么像(真的最低 0.29), 就在那周围这么多米里仔细比
UNLIKE = .3  # 仔细比也不到这么像, 就不是那里
BUDGET = .15  # 每次最多花几秒; 这时候还什么都没显示, 慢一点看下一眼不要紧
LASTS, REST = 10, 1  # 一轮最多用几秒前的读法; 都对不上, 找了多久就歇多久(至少几秒), 再从头来
WHOLE = TILE / SCALE / 2  # 底图一块的一半是多少米


def clear(found):
    """小地图在底图上对得上, 而且只对得上这一处。"""
    return bool(found and found[2] > .45 and found[2] - found[3] > .2)


def worlds(atlas, map_id):
    """这张地图有底图的几层: [(第几层, 底图)]。"""
    atlas.unfold(map_id)
    return [(number, world) for number, world in enumerate(atlas.worlds) if world.map == map_id and not world.empty]


def agrees(view, atlas, place):
    """小地图和 place 那里的底图对不对得上; 那里没有底图是 None。"""
    scores = [found[2] for map_id in maps.possible(*place) for _, world in worlds(atlas, map_id)
              if (found := minimap.locate(view, world, place, NEARBY))]
    return max(scores) >= UNLIKE if scores else None


class Search:
    def __init__(self):
        self.stop()

    def stop(self):
        self._cells, self._looked, self._began, self._again_at = None, set(), 0, 0
        self._places, self._set_out, self._sweep_at = None, 0, 0

    def step(self, view, atlas, likely, guesses, now):
        """接着找一会儿: (在哪一层, (x, y)), 还没找到是 None。

        likely: 这次最像的 (x, y), 每次都先看它; guesses: 叫一下就给出所有可能的读法, 见 Reader.guesses。
        """
        for map_id in maps.possible(*likely):
            for number, world in worlds(atlas, map_id):
                found = minimap.locate(view, world, likely, NEARBY)
                if clear(found):
                    return number, found[:2]
        if self._cells is None or now - self._began > LASTS:
            if now < self._again_at:
                return self.sweep(view, atlas, now)
            self._cells, self._looked, self._began = iter([cell for _, cell in guesses()]), set(), now
        until = time.perf_counter() + BUDGET
        for cell in self._cells:
            for map_id in maps.possible(*cell):
                found = self._look(view, atlas, map_id, cell)
                if found:
                    return found
            if time.perf_counter() > until:
                return None
        self._cells, self._again_at = None, now + max(REST, now - self._began)
        return None

    def sweep(self, view, atlas, now):
        """水印完全看不出来: 有底图的地方挨个看, 自己扫过的先看。返回的和 step 一样。"""
        if self._places is None:
            if now < self._sweep_at:
                return None
            for map_id in maps.NAMES:
                atlas.unfold(map_id)
            places = [(not mine, number, place) for number, world in enumerate(atlas.worlds) for mine, place in world.places()]
            self._places, self._set_out = iter(sorted(places)), now
        until = time.perf_counter() + BUDGET
        for _, number, place in self._places:
            world = atlas.worlds[number]
            seen = minimap.skim(view, world, place, WHOLE)
            if seen and seen[2] > ALIKE:
                found = minimap.locate(view, world, seen, NEARBY)
                if clear(found):
                    return number, found[:2]
            if time.perf_counter() > until:
                return None
        self._places, self._sweep_at = None, now + max(REST, 2 * (now - self._set_out))
        return None

    def _look(self, view, atlas, map_id, cell):
        if (map_id, cell) in self._looked:
            return None
        self._looked.update((map_id, (cell[0] + x, cell[1] + y)) for x in AROUND for y in AROUND)
        for number, world in worlds(atlas, map_id):
            seen = minimap.skim(view, world, cell, RADIUS)
            if seen and seen[2] > ALIKE:
                found = minimap.locate(view, world, seen, NEARBY)
                if clear(found):
                    return number, found[:2]
        return None
