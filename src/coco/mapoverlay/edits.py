"""玩家在放大的悬浮图上做的事: 标高低、排先后、挪位置、删标记, 每一步都能撤回; 还有换路线。在后台线程里做, 免得和登记大地图撞上。

高低、位置和「全部标记」的先后记在标记自己身上(见 world.new_mark), 套装路线走哪些、先后记在那条路线里(见 trails)。都跟着存盘,
重新扫描也不会丢。
"""
import math

from . import ABOVE, BELOW, heights, trails
from .world import ALL, MIX, SPOT_FAR, real

UP, DOWN, FLAT, TURN, DELETE = 'up', 'down', 'flat', 'turn', 'delete'  # 点一个标记
PLACE = 'place'  # 拖一个标记
AUTO, UNDO, BEGIN = 'auto', 'undo', 'begin'  # 这几个标记自动排 / 撤回一步 / 刚放大, 以前的不能再撤
LEVELS = {UP: ABOVE, DOWN: BELOW, FLAT: 0}


class Edits:
    def __init__(self, atlas, route, routes=None, place=lambda: None):
        """route: 叫一下就给出正在走的那条(route.Route); routes: 走过的每条, 路线的 id -> Route;
        place: 叫一下就给出角色在哪 (x, y), 不知道是 None。"""
        self._atlas, self._route, self._routes = atlas, route, {} if routes is None else routes
        self._place = place
        self._steps = []  # 每一步之前的样子, 见 _now

    @property
    def can_undo(self):
        return bool(self._steps)

    def _now(self):
        atlas = self._atlas
        return atlas.marks, atlas.hidden, atlas.trails, atlas.trail, atlas.mix, self._route().reached

    def do(self, what, target=None):
        """target: 标记的 id; AUTO 是一串 id; PLACE 是 (id, 拖到的 x, y); 换路线的那几样见 trails.change。返回有没有变。"""
        atlas = self._atlas
        if what == BEGIN:
            self._steps = []
            return False
        if what == UNDO:
            if not self._steps:
                return False
            atlas.marks, atlas.hidden, atlas.trails, atlas.trail, atlas.mix, reached = self._steps.pop()
            self._route().reached = reached
            return True
        if what in trails.CHANGES:
            if what in (trails.IMPORT, trails.REMOVE, trails.RESET):  # 再撤回以前的, 会把这一步也冲掉
                self._steps = []
            before, whole = self._now(), self._routes.get(ALL)
            reached = set(before[-1])
            changed = trails.change(atlas, what, target, whole.planned if whole else (), self._place(), reached)
            if changed and what == trails.PICK and atlas.trail != ALL:  # 多选时换来换去, 到过的还算到过
                route, fresh = self._route(), atlas.trail == MIX and before[3] != MIX
                route.reached = reached if fresh else route.reached | reached
            if changed and what == trails.FILL:  # 整批套用也算一步, 能撤回
                self._steps.append(before)
            return changed
        before, known = self._now(), {mark['id'] for mark in atlas.marks}
        if what == PLACE:
            if target[0] not in known:
                return False
            self._place_mark(*target)
            self._steps.append(before)
            return True
        targets = [number for number in (target if what == AUTO else [target]) if number in known]
        reached = set(before[-1])
        if atlas.walking and what in (TURN, AUTO):
            self._arrange(what, targets, reached)
        else:
            self._mark(what, targets, reached)
        self._route().reached = reached
        if self._now() == before:
            self._route().reached = before[-1]
            return False
        self._steps.append(before)
        return True

    def measure(self, number, spot):
        """标记真的在哪, 见 world.new_mark; None 是去掉。"""
        atlas = self._atlas
        atlas.set_marks([{**{key: value for key, value in mark.items() if key != 'spot'}, **({'spot': spot} if spot else {})}
                         if mark['id'] == number else mark for mark in atlas.marks] + atlas.hidden)

    def _place_mark(self, number, x, y):
        """原来实地记过的也换成拖到的地方; 拖得不远, 高度还照它的。"""
        mark = next(mark for mark in self._atlas.marks if mark['id'] == number)
        moved, tall = math.dist(real(mark), (x, y)), mark.get('spot', (0, 0, None))[2]
        z = heights.level(mark['map'], x, y, tall if moved <= SPOT_FAR else None, moved)
        self.measure(number, [round(x, 1), round(y, 1), z if z is None else round(z, 1)])

    def _arrange(self, what, targets, reached):
        """套装路线: 点一下接在最后, 再点拿掉; 自动排是到过的留在前面, 没到过的从离角色最近的走起(见 trails.shorter)。

        几条一起走时只能自动排: 加的点说不清算哪一套。
        """
        atlas, trail = self._atlas, self._atlas.walking
        if what == TURN and trail is atlas.mix:
            return
        stops = list(trail['stops'])
        if what == AUTO:
            marks = {mark['id']: mark for mark in atlas.marks}
            mine = [stop for stop in stops if stop in targets]
            left = [marks[stop] for stop in mine if stop not in reached]
            sooner = iter([stop for stop in mine if stop in reached]
                          + [mark['id'] for mark in trails.shorter(left, self._place())])
            stops = [next(sooner) if stop in targets else stop for stop in stops]
        for number in targets if what == TURN else ():
            if number not in stops:
                stops.append(number)
            elif number not in reached:  # 到过的再点: 还要再去一次
                stops.remove(number)
            reached.discard(number)
        if stops != trail['stops'] and trail is atlas.mix:
            atlas.mix = {**trail, 'stops': stops}
        elif stops != trail['stops']:
            atlas.trails = [{**trail, 'stops': stops} if other is trail else other for other in atlas.trails]

    def _mark(self, what, targets, reached):
        """改标记自己。没变就还用原来的列表。"""
        atlas = self._atlas
        changed = {mark['id']: self._change(what, mark, reached) for mark in atlas.marks if mark['id'] in targets}
        if all(changed[mark['id']] == mark for mark in atlas.marks if mark['id'] in changed):
            return
        atlas.set_marks([mark for mark in (changed.get(mark['id'], mark) for mark in atlas.marks) if mark]
                        + atlas.hidden)
        if what == DELETE and atlas.used() & set(targets):  # 所有路线里都去掉
            atlas.trails = [{**trail, 'stops': [stop for stop in trail['stops'] if stop not in targets]}
                            for trail in atlas.trails]
            atlas.trails = [trail for trail in atlas.trails if trail['stops'] or trail is atlas.walking]
            trails.settle(atlas)

    def _change(self, what, mark, reached):
        """这个标记改成什么样; None = 整个去掉。"""
        if what in LEVELS:
            return {**mark, 'level': LEVELS[what]}
        if what == DELETE:
            return None if mark['kept'] else {**mark, 'hidden': True, 'level': 0, 'turn': 0}
        if what == AUTO:
            return {**mark, 'turn': 0}
        again = mark['id'] in reached  # 到过的再点: 还要再去一次
        reached.discard(mark['id'])
        if mark['turn']:
            return mark if again else {**mark, 'turn': 0}
        return {**mark, 'turn': 1 + max(other['turn'] for other in self._atlas.marks)}
