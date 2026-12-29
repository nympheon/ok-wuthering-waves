"""角色在哪张地图。

几张地图的坐标叠在一起(见 maps), 水印上又不写, 所以按这几样认, 前面的先算数:
- 这个坐标只有一张图上有
- 开着大地图时, 左上角写的角色所在的地区(见 area)
- 小地图和哪张图的底图对得上

一路接着读到坐标, 就一直在原来那张。坐标跳开了是传送, 要重新认; 没跳但断过一阵, 可能是坐电梯去了上下重叠的另一张,
先当没变, 再对一次。
"""
import math

from . import maps

GAP = 2  # 断了这么多秒算断过; 进出别的地图都要读条
NEAR, SPEED, LONGEST = 15, 60, 5  # 没读到的这几秒里最多能跑多远(米, 米/秒, 最多算几秒), 再远就是传送
BACK_SECONDS, BACK = 5, 100  # 跳开后这么快又回到原来附近(米): 是水印读错了, 没有传送
SURE, MARGIN = .45, .12  # 小地图对得多好才算数, 要比别的图好多少


class WhichMap:
    def __init__(self, atlas):
        self._atlas = atlas
        self._loose = False  # 断过, 还没重新对上
        self._last = None  # 上一次读到的 (坐标, 时刻)
        self._left = None  # 跳开之前: (地图, 坐标, 时刻)
        self._votes = 0

    @property
    def settled(self):
        return self._atlas.map != maps.UNKNOWN and not self._loose

    def arrive(self, map_id):
        self._atlas.go(map_id)
        self._loose, self._votes = False, 0

    def tracked(self, position, now):
        """水印看不清, 但小地图在这张图上跟着。"""
        self._last = position, now

    def moved(self, position, now, page_at=0):
        """刚读到坐标。page_at: 最近一次看见大地图的时刻。"""
        last, self._last = self._last, (position, now)
        if last and math.dist(position, last[0]) > NEAR + SPEED * min(now - last[1], LONGEST):
            left = self._left
            if left and now - left[2] < BACK_SECONDS and math.dist(position, left[1]) < BACK:
                self._left = None
                self._atlas.go(left[0])
            else:
                if self._atlas.map != maps.UNKNOWN:
                    self._left = self._atlas.map, *last
                self._atlas.go(maps.UNKNOWN)
        elif last and now - max(last[1], page_at) > GAP:
            self._loose = True
        only = maps.only(*position)
        if only != maps.UNKNOWN:
            self.arrive(only)

    def layers(self, position):
        """小地图要和哪几层比; 只有一层、又不用重新认, 就不用比。"""
        atlas = self._atlas
        allowed = {atlas.map} if self.settled else {atlas.map, *maps.possible(*position)}
        for map_id in allowed:
            atlas.unfold(map_id)
        found = [number for number, world in enumerate(atlas.worlds) if world.map in allowed and not world.empty]
        return found if len(found) > 1 or not self.settled else []

    def compare(self, scores):
        """scores: 层 -> (小地图和它对得多好, 对得第二好的地方多好)。连着两次才换。"""
        atlas = self._atlas
        best = max(scores, key=lambda number: scores[number][0])
        score, second = scores[best]
        map_id = atlas.worlds[best].map
        if map_id == atlas.map:
            if score > SURE:
                self._loose = False
            better = best != atlas.index and score > .38 and score > scores.get(atlas.index, (0, 0))[0] + MARGIN
        else:
            others = max((scores[number][0] for number in scores if atlas.worlds[number].map != map_id), default=0)
            better = score > SURE and score - second > .2 and score > others + MARGIN
        self._votes = self._votes + 1 if better else 0
        if self._votes >= 2:
            self.arrive(map_id)
            atlas.index = best
