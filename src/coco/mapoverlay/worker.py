"""后台线程: 每 0.1 秒看一次游戏画面。平时读角色位置; 大地图开着时把画面登记进底图。"""
import math
import queue
import threading
import time

import cv2
import numpy as np

from . import (BACKGROUND, BAD_SIZE, CLEAR, DONE, FILES_BUSY, NO_GAME, NO_MARKS, NO_POSITION, REPLAN, RUNNING, grab,
               heights, maps, minimap, trails)
from .area import AreaReader
from .bigmap import SLIDER, Mapper, page_zoom
from .camera import MIDDLE
from .edits import AUTO, BEGIN, Edits
from .route import REACH, Route, by_hand, groups
from .search import Search, agrees, clear
from .track import Track
from .trust import TELEPORT, Trust
from .watermark import BOX as WATERMARK
from .watermark import Reader
from .whichmap import WhichMap
from .world import ALL, SPOT_FAR, Atlas, clear_folder, real

PERIOD = 0.1
GONE_SECONDS = .1  # 自己的窗口收起来以后, 过这么久桌面上才肯定没有了
WATERMARK_SOURCE, MINIMAP_SOURCE = '水印', '小地图'
SAME_ZOOM = .01  # 亮星的位置会认差一两个像素
KEEP_WAITING = 8  # 位置没确认时最多先存几张大地图
ONE_DIGIT = 12  # 水印末位看错最多差 9 米, 再加底图拼歪的
HELD, PAUSE = 2, 1  # 从头读到的一直是它这么多秒(中间最多断这么久), 小地图对不上也信: 可能是没扫过的地下、新出的地方
JUMP = 30  # 比上次的位置远这么多米, 就要看看是不是还在原来那里
RECORD, TAKE_BACK = 'record', 5  # 把站着的地方记成路线点的位置; 这么多秒里再按一次是撤回
CLOSE = 4  # 两个点离得差不到这么多米, 就记还没记过的
LOST = 1.5  # 这么多秒没跟上, 才从没读清的水印里重新找


def _middle(value):
    """水印只显示整数部分, 真的位置在往外半米左右。"""
    return value + .5 * np.sign(value)


def _thumbnail(image, size):
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA).astype(np.int16)


class Worker(threading.Thread):
    """界面线程只读 state、position 这些属性, 和调最下面几个方法。"""

    def __init__(self, folder):
        super().__init__(name='map-overlay', daemon=True)
        self.folder = folder
        self.state = NO_GAME
        self.game = None  # 游戏窗口
        self.rect = None  # 游戏画面在桌面上的 (x, y, 宽, 高)
        self.position, self.position_at, self.source = None, 0, ''
        self.heading = None
        self.track = Track()  # 位置和高度, 光标用
        self.in_map = False  # 大地图开着
        self.keep = False  # 游戏里删掉的标记也留着
        self.editing = False  # 玩家在放大的图上标东西, 先不看游戏画面
        self.window_shown, self.hid_at = False, 0  # 游戏上的框露着没有; 框、放大的图上次什么时候收起来的
        self._edited_at, self._looking = 0, threading.Lock()  # 上次什么时候标完的; 正在看游戏画面
        self.error = ''
        self.cleared = 0  # 清空过几次
        self.message = 0, ''  # (显示到几时, 框里的大字提示)
        self.on_done = lambda what, result: None  # 清空、重新规划做完了叫一声, 在后台线程里
        self._stopping = self._clear_asked = self._replan_asked = False
        self._edits_asked, self._wake = queue.SimpleQueue(), threading.Event()
        self._recorded = 0, None, None  # 刚记的点: (到几时能撤回, 标记的 id, 原来记着的)
        self._disk = threading.Lock()  # 存盘、清空、试着贴图不能同时
        self._screen, self._reader, self._area = grab.Screen(), Reader(), AreaReader()
        self._found_at = self._checked_at = self._layer_at = 0
        self._page = None  # 上一次看到的大地图: (缩略图, 比例, 登记过没有)
        self._page_at = 0
        self.unnamed = False  # 开了大地图, 左上角的地区名没认出来
        atlas = Atlas(folder)
        trails.add_builtin(atlas)
        atlas.go(maps.UNKNOWN)
        self._start_over(atlas)
        self._trust, self._doubt, self._search = Trust(), Trust(), Search()
        self._held = None  # 小地图对不上、先没信的读数: (坐标, 时刻, 从几时起一直是它)
        self._opened_at = None  # 开大地图时角色在哪
        self._sure_when_opened = False
        self._location_hint = None
        self._last_location = None

    def _start_over(self, atlas):
        self.atlas, self.mapper, self._which = atlas, Mapper(atlas), WhichMap(atlas)
        self._routes = {}  # 每条路线一个, 到过的、排好的先后各记各的
        self._goal = None  # 见 goal: (照这份 view, 照这些标记, 结果)
        self._seen = None  # 见 marks: (照这份标记, 其中玩家自己标的, 照这条路线, 结果)
        self.edits = Edits(atlas, lambda: self.route, self._routes, lambda: self.position[:2] if self.sure and self.position is not None else None)
        self._waiting = []  # 还不知道角色在哪时看到的大地图 [(图, 比例)]
        self._sort_asked = None  # 哪条套装路线等着重新排, 知道角色在哪了就排

    @property
    def sure(self):
        return self._trust.sure

    @property
    def route(self):
        """正在走的那条。"""
        return self._route_of(self.atlas.trail)

    @property
    def showing(self):
        """平时那个框里画的那条: 选中的套装还没有点, 就画玩家自己标的。"""
        trail = self.atlas.walking
        return self.route if trail is None or trail['stops'] else self._route_of(ALL)

    @property
    def goal(self):
        """下一个要去的点 (序号, x, y, 高度, 高低)。玩家实地记过、拖过就是那里, 没有就是那里的怪在的地方; 不知道多高, 高度是 None。
        没有要去的是 None。"""
        view, here, seen = self.showing.view, self.atlas.here, self._goal
        if not view or not view[0] or not self.sure:
            return None
        if seen is None or seen[0] is not view or seen[1] is not here:
            number, x, y, level = view[0][0]
            measured = next((mark.get('spot') for mark in here if real(mark) == (x, y)), None)
            place = measured or heights.spot(self.atlas.map, x, y) or (x, y, None)
            seen = self._goal = view, here, (number, *place, level)
        return seen[2]

    def _route_of(self, number):
        return self._routes.get(number) or self._routes.setdefault(number, Route(only=number != ALL))

    @property
    def marks(self):
        """角色所在这张地图的标记, 照正在走的那条看: 玩家自己标的, 走套装路线时加上它走的, turn 是在这条里排第几。"""
        marks, mine, trail, seen = self.atlas.here, self.atlas.mine, self.atlas.walking, self._seen
        if trail is None:
            return mine
        if seen is None or seen[0] is not marks or seen[1] is not mine or seen[2] is not trail:
            turns, own = {stop: turn for turn, stop in enumerate(trail['stops'], 1)}, {mark['id'] for mark in mine}
            seen = self._seen = marks, mine, trail, [{**mark, 'turn': turns.get(mark['id'], 0)} for mark in marks
                                                     if mark['id'] in turns or mark['id'] in own]
        return seen[3]

    # --- 主循环 -----------------------------------------------------------------------

    def run(self):
        while not self._stopping:
            began = time.time()
            self._wake.clear()
            try:
                if self._clear_asked:
                    self._clear_asked = False
                    self.on_done(CLEAR, self._clear())
                if self._replan_asked:
                    self._replan_asked = False
                    self.on_done(REPLAN, self._replan())
                self._take_edits()
                with self._looking:
                    pause = self._step()
                self.error = ''
            except Exception as error:  # 这一次没看成, 下一次接着来
                self.error = repr(error)
                pause = .3
            self._wake.wait(pause if pause else max(.01, PERIOD - (time.time() - began)))
        self._take_edits()

    def location_hint(self, location, expires):
        self._location_hint = (tuple(location), expires) if location else None
        self._wake.set()

    def _check_location(self):
        hint = self._location_hint
        if hint is None or time.monotonic() >= hint[1]:
            return
        location = hint[0]
        if location != self._last_location:
            self._last_location = location
            # A transition can advance the next layer check but never block visual tracking.
            if not location[2]:
                self._layer_at = 0

    def _step(self):
        """看一次。返回接下来等几秒, None 就按平常的节奏。"""
        if self.editing:
            return .3
        if time.time() - self._edited_at < GONE_SECONDS:
            return GONE_SECONDS
        if not self._find_game():
            return 1 if self.state == NO_GAME else .3
        self._check_location()
        if not self.in_map and self._read_position():
            self._page = None
        else:
            zoom = page_zoom(self._screen.take(SLIDER))
            if zoom:
                self._look_at_page(zoom)
                return .08
            if self.in_map:
                self.in_map = False
                self.save()
                self._reader.resume(time.time())
            if self.position is not None and time.time() - self.position_at > .25:
                self._locate_on_minimap()
        if time.time() - self._layer_at > .7:
            self._layer_at = time.time()
            self._pick_layer()
        turned = minimap.heading(self._screen.take(minimap.BOX))
        self.heading = self.heading if turned is None else turned
        return None

    def _find_game(self):
        """游戏在前台而且尺寸能用才往下看: 截的是桌面, 被别的窗口盖住时看到的不是游戏。"""
        if not self.game or not grab.user32.IsWindow(self.game) or (
                self.state != RUNNING and time.time() - self._found_at > 2):
            self._found_at = time.time()
            self.game = self._screen.hwnd = grab.find_game()
        if not self.game:
            self.state, self.rect = NO_GAME, None
            return False
        if grab.user32.IsIconic(self.game):
            self.state, self.rect = BACKGROUND, None
            return False
        rect = self._screen.update()
        if not grab.supported(*rect[2:]):  # 在后台也要看: 玩家看设置页的时候游戏多半在后台
            self.state, self.rect = BAD_SIZE, None
            return False
        if grab.user32.GetForegroundWindow() != self.game:
            self.state, self.rect = BACKGROUND, None
            return False
        self.state, self.rect = RUNNING, rect
        return True

    # --- 角色在哪 ---------------------------------------------------------------------

    def _minimap(self):
        return self._screen.take(minimap.BOX)

    def _read_position(self):
        """读水印; 读到了(或者小地图说读错了、已经改正)是 True。"""
        taken = time.perf_counter()
        image, now = self._screen.take(WATERMARK), time.time()
        position = self._reader.read(image, now)
        if position is not None and self._unlikely(position, now):
            self._reader.forget(position)
            position = None
        if position is None:
            if self.position is not None and now - self.position_at < LOST:
                return False
            if self._search_around(now):
                return True
            position = self._reader.unclear
            if position is None:
                return False
            self._doubt.feed(position[:2], now, image, True)
            if not self._doubt.sure or agrees(self._minimap(), self.atlas, position[:2]) is False:
                return False  # 没有底图可对的地方, 换过几次背景都读成这样才算
            self._reader.move_to(*position[:2], now)
        self._search.stop()
        self._doubt = Trust()
        world, info, seen = self.atlas.current, self._reader.info, None
        shaky = info.get('fit', 1) < .72 or info.get('mode') != 'near'
        if not world.empty and (shaky or now - self._checked_at > (2 if self._trust.sure else .5)):
            self._checked_at = now  # 让小地图当裁判
            view = self._minimap()
            seen = minimap.locate(view, world, position, ONE_DIGIT)
            if clear(seen) and np.hypot(seen[0] - position[0], seen[1] - position[1]) > 6:
                return self._correct(seen)  # 末位看错了, 比如 9 看成 0
            if self.position is not None and (seen[2] < .3 if seen else np.hypot(
                    position[0] - self.position[0], position[1] - self.position[1]) > JUMP):
                actual = minimap.locate(view, world, self.position, 30)
                if actual and actual[2] > .4 and actual[2] - actual[3] > .2:  # 水印说的地方对不上(或者没有底图), 原来那附近却对得上
                    return self._correct(actual)
            if not self._trust.sure and not clear(seen):
                for other in self._reader.others(position):
                    actual = minimap.locate(view, world, other, ONE_DIGIT)
                    if clear(actual):  # 前面几位看混了一位, 站着不动会一直错下去
                        return self._correct(actual)
        jump = self._trust.feed(position[:2], now, image, self._reader.info.get('agree'), self._page_at)
        self._which.moved(position[:2], now, self._page_at)
        if jump == TELEPORT:
            self._waiting = []  # 之前存的图没法定位了
        elif jump and self._opened_at is not None:
            # 之前读错, 现在纠正过来: 开图时的位置跟着改
            self._opened_at = self._opened_at[0] + jump[0], self._opened_at[1] + jump[1]
        if clear(seen) and world is self.atlas.current:
            self._trust.sure = True  # 和已有底图对得上, 不用再等
        if self._waiting and self._trust.sure and self.atlas.map != maps.UNKNOWN:
            self._settle(position)
        self._set_position((_middle(position[0]), _middle(position[1])), WATERMARK_SOURCE)
        self.track.add(taken, *map(_middle, position))
        return True

    def _unlikely(self, position, now):
        """刚从头读到的, 小地图对不上, 或者那里没有底图可对: 先别信。读错的时候也能比第二像的多一百多分。"""
        if self._reader.info.get('mode') == 'near' or agrees(self._minimap(), self.atlas, position[:2]):
            return False
        last, since = self._held, now
        if last and now - last[1] < PAUSE and np.hypot(
                position[0] - last[0][0], position[1] - last[0][1]) < 15 + 60 * (now - last[1]):
            since = last[2]
        self._held = position, now, since
        return now - since < HELD

    def _search_around(self, now):
        """数字没读清: 哪种读法和小地图对得上就在哪; 完全看不出来就全找一遍。找到了是 True。"""
        view, unclear = self._minimap(), self._reader.unclear
        if unclear:
            found = self._search.step(view, self.atlas, unclear[:2], lambda: self._reader.guesses(now), now)
        else:  # 小地图也不在: 在看别的界面
            found = minimap.heading(view) is not None and self._search.sweep(view, self.atlas, now)
        if not found:
            return False
        layer, place = found
        if unclear or self._reader.last:
            self._reader.move_to(int(place[0]), int(place[1]), now)
        self._which.moved(place, now, self._page_at)
        self._which.arrive(self.atlas.worlds[layer].map)
        self.atlas.index = layer
        if self._trust.feed(place, now, self._screen.take(WATERMARK), False, self._page_at) == TELEPORT:
            self._waiting = []
        self._trust.sure = True
        self._set_position(place, MINIMAP_SOURCE)
        self._search.stop()
        return True

    def _correct(self, place):
        """水印读错了, 小地图说在这里: 从这里接着读。"""
        self._reader.move_to(int(place[0]), int(place[1]), time.time())
        self._set_position(place[:2], MINIMAP_SOURCE)
        return True

    def _set_position(self, position, source):
        self.position, self.position_at, self.source = position, time.time(), source
        if self._trust.sure:
            self._walk(self.position_at)

    def _locate_on_minimap(self):
        """水印读不出(背景太亮): 用小地图在底图上找。"""
        radius = min(60, 12 + 25 * (time.time() - self.position_at))
        found = minimap.locate(self._minimap(), self.atlas.current, self.position, radius)
        if found and found[2] > .33 and found[2] - found[3] > .14:
            self._set_position(found[:2], MINIMAP_SOURCE)
            self._which.tracked(self.position, self.position_at)

    def _pick_layer(self):
        """跑进、跑出地下, 或者不知道在哪张地图: 哪一层和小地图对得上就用哪一层。"""
        layers = self._which.layers(self.position) if self.position is not None else []
        if layers:
            view = self._minimap()
            found = {number: minimap.locate(view, self.atlas.worlds[number], self.position, 8) for number in layers}
            self._which.compare({number: place[2:] if place else (0.0, 0.0) for number, place in found.items()})

    # --- 大地图 -----------------------------------------------------------------------

    def _look_at_page(self, zoom):
        """大地图开着: 画面停住了就登记。"""
        now = time.time()
        if not self.in_map:
            # 传送完马上开图时手上还是传送前的坐标, 不能拿来贴图, 先存着等关图后确认
            self._sure_when_opened = self._trust.sure and now - self.position_at < 3
            self.mapper.just_opened = True
            self._page, self._waiting = None, []
            self._opened_at = self._trust.position or self._opened_at
            self.in_map = True
        image = None if self._in_the_way() else self._screen.take()
        if image is None or self._in_the_way():  # 别把自己的框拼进底图
            self._page = None
            return
        small, last = _thumbnail(image, (320, 180)), self._page
        if last is None or np.abs(small - last[0]).mean() >= 1.2 or abs(zoom - last[1]) > SAME_ZOOM:
            self._page = small, zoom, False
        elif not last[2]:
            if not self._which.settled:
                self._read_area(image)
            added = self.atlas.map != maps.UNKNOWN and self.mapper.add(
                image, zoom, self.position if self._sure_when_opened else None, self.keep)
            if not added:
                self._wait(image, zoom)
            self._page, self._page_at = (small, zoom, added), time.time()
        elif now - self._page_at > 1.2:
            self._page = small, zoom, False  # 停着不动也隔一会儿再登记一次: 新打的标记要进来

    def _in_the_way(self):
        """截整个画面会不会截到自己的框。"""
        return self.window_shown or time.time() - self.hid_at < GONE_SECONDS

    def _read_area(self, image):
        found = self._area.read(image)
        self.unnamed = found == maps.UNKNOWN
        if not self.unnamed:
            self._which.arrive(found)

    def _wait(self, image, zoom):
        """定不了位的先存着, 同一个画面只留最新一张。"""
        small = _thumbnail(image, (160, 90))
        others = [(other, other_zoom) for other, other_zoom in self._waiting
                  if abs(other_zoom - zoom) > SAME_ZOOM or np.abs(_thumbnail(other, (160, 90)) - small).mean() > 2]
        self._waiting = others[1 - KEEP_WAITING:] + [(image, zoom)]

    def _settle(self, position):
        """现在知道角色在哪了: 把先存着的贴进底图, 用小地图核对, 偏了就挪, 对不上就撤回。"""
        waiting, self._waiting = self._waiting, []
        here = _middle(position[0]), _middle(position[1])
        opened_at = tuple(map(_middle, self._opened_at or position[:2]))
        view, settled = self._minimap(), False
        with self._disk:
            before, shots = self.atlas.snapshot(), self.mapper.shots
            for _ in range(3):
                self.mapper.shots, self.mapper.just_opened = [], True
                for image, zoom in waiting:
                    self.mapper.add(image, zoom, opened_at, self.keep)
                found = minimap.locate(view, self.atlas.current, here, 30)
                if found is None or found[2] < .38 or found[2] - found[3] < .14:
                    break
                off = found[0] - here[0], found[1] - here[1]
                settled = max(map(abs, off)) < 2.5
                if settled:
                    break
                self.atlas.restore(before)
                opened_at = opened_at[0] - off[0], opened_at[1] - off[1]
            if not settled:
                self.atlas.restore(before)
                self.mapper.shots = shots
        if settled:
            self.save()

    # --- 存盘和清空 -------------------------------------------------------------------

    def save(self, wait=False):
        """存改过的底图和标记, 另开线程免得卡住定位。"""

        def write(atlas):
            with self._disk:
                if atlas is self.atlas:  # 排队时已经清空了就别再把旧图写回去
                    try:
                        atlas.save(self.folder)
                    except OSError:
                        self.message = time.time() + 5, '底图没存上, 看看磁盘是不是满了'

        saving = threading.Thread(target=write, args=(self.atlas,), daemon=True)
        saving.start()
        if wait:
            saving.join()

    def _clear(self):
        """清空底图、标记、到过记录, 套装路线和它们用到的标记留着。返回结果。"""
        with self._disk:
            try:
                left = clear_folder(self.folder, self.atlas)
            except OSError:
                self.message = time.time() + 5, '没清成: 文件被占用, 请再试一次'
                return FILES_BUSY
            left.go(self.atlas.map)
            self._start_over(left)
            self.mapper.just_opened = not self.in_map
            self._page = None
            self.cleared += 1
        self.message = time.time() + 5, ('已清空, 地图停住就重新识别' if self.in_map else '已清空, 开一次大地图重新识别')
        return DONE

    def _replan(self):
        """路线从头规划, 不动标记和底图。套装路线的先后也重新排, 从离角色最近的走起。位置还没确定就等读到了再排。返回结果。"""
        self.showing.restart()
        self._sort_asked = self.atlas.trail if self.showing is self.route and self.atlas.walking else None
        if not self._feed_route():
            return NO_POSITION
        return DONE if self.showing.view else NO_MARKS

    def _feed_route(self):
        """站着没动也重算一次路线。还不知道角色在哪就算不了, 是 False。"""
        if self.position is None or not self._trust.sure:
            return False
        self._walk(time.time())
        return True

    def _walk(self, now):
        asked, self._sort_asked = self._sort_asked, None
        if asked is not None and asked == self.atlas.trail:
            self._sort()
        self.route.feed(self.marks, self.position, now)
        if self.showing is not self.route:
            self.showing.feed(self.atlas.mine, self.position, now)
        goal = self.goal
        if goal and math.dist(goal[1:3], self.position) <= REACH:  # 光标钉的那群怪可能离标的点不止这么远
            self.showing.reached.add(self.showing.order[goal[0] - 1])

    def _sort(self):
        """正在走的套装路线, 离角色最近的那一片重新排。"""
        x, y = self.position[:2]
        pieces = [piece for piece in map(by_hand, groups(self.marks)) if piece]
        nearest = min(pieces, key=lambda piece: min(math.dist((x, y), real(mark)) for mark in piece), default=[])
        if self.edits.do(AUTO, [mark['id'] for mark in nearest]):
            self.save()

    def _take_edits(self):
        """把玩家点的几步一起做了, 再排路线、存盘。"""
        changed = False
        while not self._edits_asked.empty():
            what, target = self._edits_asked.get()
            if what == BEGIN:
                self._recorded = 0, None, None  # 放大以后可能又拖过, 再按就不是撤回了
            changed |= self._record(target) if what == RECORD else self.edits.do(what, target)
        if changed:
            self._feed_route()
            self.save()

    def _record(self, when):
        """玩家站在路线点上按了键: 把脚下记成离他最近的那个点的位置, 以后光标钉在这里。返回变没变。

        走到 15 米内就算到过、指下一个了, 所以不看现在指着谁, 只看离谁近, 到过的也算。
        """
        now, (until, number, before) = time.time(), self._recorded
        self._recorded = 0, None, None
        if now < until and any(mark['id'] == number for mark in self.atlas.marks):
            self.edits.measure(number, before)
            self.message = now + 3, '已撤回'
            return True
        fresh = self.state == RUNNING and self.sure and not self.in_map and now - self.position_at < 1
        place = self.track.at(when) if fresh and self.source == WATERMARK_SOURCE else None
        if place is None:
            self.message = now + 3, '没读到左下角的坐标, 再按一次'
            return False
        x, y, z = float(place[0]), float(place[1]), float(place[2]) - MIDDLE
        only = self.atlas.walking and self.atlas.walking['stops']
        away = {mark['id']: (math.dist((x, y), real(mark)), mark) for mark in
                ([mark for mark in self.marks if mark['turn']] if only else self.atlas.mine)}
        nearest = min((distance for distance, _ in away.values()), default=math.inf)
        if nearest > SPOT_FAR:
            self.message = now + 3, f'{SPOT_FAR} 米内没有路线上的点'
            return False
        mark = min((pair for pair in away.values() if pair[0] <= min(nearest + CLOSE, SPOT_FAR)),
                   key=lambda pair: ('spot' in pair[1], pair[0]))[1]
        self.edits.measure(mark['id'], [round(x, 1), round(y, 1), round(z, 1)])
        self._recorded = now + TAKE_BACK, mark['id'], mark.get('spot')
        turn = self.showing.number(mark['id'])
        self.message = now + TAKE_BACK, ('记下了' + (f' {turn} 号点' if turn else '这个点')
                                         + f': {x:.0f}, {y:.0f}, 高 {z:.0f}\n再按一次撤回')
        return True

    # --- 界面线程用的 -----------------------------------------------------------------

    def clear(self):
        self.message = time.time() + 10, '正在清空'
        self._clear_asked = True

    def replan(self):
        self._replan_asked = True

    def start_edit(self):
        self.editing = True
        if self._looking.acquire(timeout=.3):  # 等手上这次看完再盖上去, 免得把放大的图当成游戏画面
            self._looking.release()
        self.edit(BEGIN)

    def edit(self, what, target=None):
        """玩家点了一下, 或者在主程序的页面上换路线, 见 Edits.do。"""
        self._edits_asked.put((what, target))
        self._wake.set()

    def record(self):
        """见 _record。"""
        self.edit(RECORD, time.perf_counter())

    def finish_edit(self):
        self.rect = None  # 不知道现在前台是不是游戏, 看过一次才显示
        self._edited_at = self.hid_at = time.time()
        self.editing = False
        self._wake.set()

    def stop(self):
        self._stopping = True
        self._wake.set()
        self.join(2)
        self.save(wait=True)
