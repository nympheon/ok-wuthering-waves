"""把自定义标记排成一条路线: 从角色现在的位置起、终点不限的较短走法, 只算直线距离, 不看地形高低。

序号排好就不随走动变, 没走过的标记有增减才从当时的位置重排; 走到 REACH 米内算到过, 自动指下一个。
玩家手动排过的(标记的 turn)照他排的走, 没排的接在后面自动排; 套装路线只走排过的(only)。
玩家也能叫它从头规划(restart): 走错了、认错了的时候用, 手动排的先后不变。
"""
import math
import time

import numpy as np

from .world import real

REACH = 15.0  # 到达半径(米)
LINK = 3000.0  # 隔得比这还远的不连在一起
EXACT = 12  # 这么多个以内算最短的, 再多先就近走再改进
IMPROVE_SECONDS = .4


def plan(start, points):
    """points 按走的先后排的下标。"""
    count = len(points)
    if count < 2:
        return list(range(count))
    places = np.vstack([points, [start]]).astype(float)
    distance = np.hypot(*(places[:, None] - places[None]).transpose(2, 0, 1))
    return _shortest(distance, count) if count <= EXACT else _improve(distance.tolist(), count)


def _shortest(distance, count):
    """动态规划: cost[走过哪些][停在哪]。"""
    full = 1 << count
    cost, previous = np.full((full, count), np.inf), np.full((full, count), -1)
    for point in range(count):
        cost[1 << point, point] = distance[count, point]
    for visited in range(1, full):
        for point in range(count):
            if visited >> point & 1:
                continue
            total = cost[visited] + distance[:count, point]
            last, after = int(total.argmin()), visited | 1 << point
            if total[last] < cost[after, point]:
                cost[after, point], previous[after, point] = total[last], last
    visited, point, order = full - 1, int(cost[full - 1].argmin()), []
    while point >= 0:
        order.append(point)
        visited, point = visited ^ 1 << point, int(previous[visited, point])
    return order[::-1]


def _improve(distance, count):
    """先就近走, 再翻转一段、挪动 1~3 个, 直到不能更短或到时间。path[0] 是出发点。"""
    path, left = [count], set(range(count))
    while left:
        nearest = min(left, key=distance[path[-1]].__getitem__)
        path.append(nearest)
        left.remove(nearest)
    deadline, better = time.perf_counter() + IMPROVE_SECONDS, True
    while better and time.perf_counter() < deadline:
        better = _reverse_once(path, distance, count)
        for size in (1, 2, 3):
            for start in range(1, count + 2 - size):
                moved = _move(path, distance, count, start, size)
                if moved:
                    path, better = moved, True
    return path[1:]


def _reverse_once(path, distance, count):
    better = False
    for i in range(1, count + 1):
        for j in range(i + 1, count + 1):
            before, first, last = path[i - 1], path[i], path[j]
            change = distance[before][last] - distance[before][first]
            if j < count:
                change += distance[first][path[j + 1]] - distance[last][path[j + 1]]
            if change < -1e-6:
                path[i:j + 1] = path[i:j + 1][::-1]
                better = True
    return better


def _move(path, distance, count, start, size):
    """path[start:start+size] 挪到最省的地方; 挪了不更短就是 None。"""
    piece, before = path[start:start + size], path[start - 1]
    after = path[start + size] if start + size <= count else None
    saved = distance[before][piece[0]]
    if after is not None:
        saved += distance[piece[-1]][after] - distance[before][after]
    rest = path[:start] + path[start + size:]
    best = 1e-6, None, False
    for at in range(1, len(rest) + 1):
        left, right = rest[at - 1], rest[at] if at < len(rest) else None
        for flipped in (False, True):
            head, tail = (piece[-1], piece[0]) if flipped else (piece[0], piece[-1])
            added = distance[left][head]
            if right is not None:
                added += distance[tail][right] - distance[left][right]
            if saved - added > best[0]:
                best = saved - added, at, flipped
    _, at, flipped = best
    return at and rest[:at] + (piece[::-1] if flipped else piece) + rest[at:]


def groups(marks):
    """不在一张地图的、隔得太远的分开。"""
    found, left = [], list(marks)
    while left:
        group = [left.pop()]
        for mark in group:
            near = [other for other in left if other['map'] == mark['map']
                    and math.dist(real(mark), real(other)) <= LINK]
            group += near
            left = [other for other in left if other not in near]
        found.append(group)
    return found


def by_hand(group):
    """玩家排过先后的标记。"""
    return sorted((mark for mark in group if mark['turn']), key=lambda mark: mark['turn'])


class Route:
    """view = ([(序号, x, y, 高低)] 还没走到的按先后, [(x, y)] 到过的); 附近没有标记是 None。

    order: 这条路线上的标记 id 按先后, 连到过的。
    """

    def __init__(self, only=False):
        self._only = only  # 只走玩家排过的
        self.reached = set()  # 到过的标记 id; 不存盘
        self.view, self.order = None, ()
        self._orders = []  # 排好的先后, 一组一条: (手动排的, 全部)
        self._last = None  # 上一次的 (位置, 时刻)
        self._marks, self._groups = None, []  # 照这份标记分的, 一片片要走的标记
        self._from_nearest = False

    @property
    def planned(self):
        """现在排好的先后, 一片接一片的标记 id。"""
        return [mark_id for _, order in self._orders for mark_id in order]

    def number(self, mark_id):
        """这个标记是几号, 到过的也算; 没排上是 None。"""
        return next((order.index(mark_id) + 1 for _, order in self._orders if mark_id in order), None)

    def restart(self):
        """重新规划: 到过的也重新算进来, 下一次排的时候从离角色最近的标记走起(手动排过就从他的第一个)。"""
        self.reached, self._orders, self._last = set(), [], None
        self._from_nearest = True

    def feed(self, marks, position, now):
        here = float(position[0]), float(position[1])
        last, self._last = self._last, (here, now)
        before = last[0] if last and now - last[1] < 1.5 and math.dist(last[0], here) < 60 else here
        if marks is not self._marks:
            pieces = [[mark for mark in piece if mark['turn'] or not self._only] for piece in groups(marks)]
            self._marks, self._groups = marks, [piece for piece in pieces if piece]
        self._reach(before, here)
        distance, index = min(((min(math.dist(here, real(mark)) for mark in group), number)
                               for number, group in enumerate(self._groups)), default=(math.inf, None))
        if distance > LINK:
            self.view, self.order = None, ()
            return
        group = {mark['id']: mark for mark in self._groups[index]}
        left = {mark_id for mark_id in group if mark_id not in self.reached}
        order = self._order(group, left, here) if left else []
        self.view = ([(number, *real(group[mark_id]), group[mark_id]['level'])
                      for number, mark_id in enumerate(order, 1) if mark_id in left],
                     [real(mark) for mark_id, mark in group.items() if mark_id in self.reached])
        self.order = tuple(order)

    def _reach(self, before, here):
        """看这一小段路经过了谁, 跑得快也不会漏。"""
        dx, dy = here[0] - before[0], here[1] - before[1]
        length = dx * dx + dy * dy
        for mark in (mark for group in self._groups for mark in group):
            x, y = real(mark)
            along = ((x - before[0]) * dx + (y - before[1]) * dy) / length if length else 0
            along = min(1, max(0, along))
            if math.hypot(before[0] + dx * along - x, before[1] + dy * along - y) <= REACH:
                self.reached.add(mark['id'])

    def _order(self, group, left, here):
        mine = [mark['id'] for mark in by_hand(group.values())]
        for known, order in self._orders:
            if known == mine and {mark_id for mark_id in order if mark_id not in self.reached} == left:
                return order
        places = {mark_id: real(group[mark_id]) for mark_id in sorted(left)}
        ahead = [places.pop(mark_id) for mark_id in mine if mark_id in left]
        order = list(mine)  # 到过的也占着序号, 后面的才不会重新编号
        from_nearest, self._from_nearest = self._from_nearest, False
        if ahead:
            here = ahead[-1]
        elif from_nearest:
            order.append(min(places, key=lambda mark_id: math.dist(here, places[mark_id])))
            here = places.pop(order[-1])
        waiting = list(places)
        order += [waiting[index] for index in plan(here, list(places.values()))]
        self._orders = [other for other in self._orders if not set(other[1]) & left] + [(mine, order)]
        return order
