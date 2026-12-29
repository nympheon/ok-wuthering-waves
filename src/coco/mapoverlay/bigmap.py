"""大地图截图登记进底图: 认出是不是大地图页、比例多少、画面中心在世界哪里, 再贴上去、收标记。

只登记角色所在的那张地图(atlas.map)。切过去看别的地图时, 那上面没有角色箭头, 和这张也对不上, 就不要。

实机量的规律: 世界 1 米 = zoom 像素, zoom 在 0.75~2.5 之间(有几张地图不一样, 见 maps.zoom), 滚轮一格 0.05, 右侧
缩放条上亮星的位置和 zoom 成直线;
地图不旋转; 刚打开时画面正中就是角色。
"""
import time

import cv2
import numpy as np

from . import ASSETS, HEIGHT, WIDTH, maps, marks
from .world import SAME, SCALE, new_mark

CENTER = np.array([WIDTH / 2, HEIGHT / 2])
SLIDER = (2378, 389, 72, 640)  # 右侧缩放条, 判断大地图页只要截这一条
PLUS_Y, MINUS_Y, STAR_TOP, STAR_BOTTOM = 395, 955, 440, 975
SLOPE, OFFSET = -0.003805, 4.29289  # 亮星的 y -> 大世界的 zoom
MARKS_FROM = 1.149  # 比例再小游戏自己不显示标记
MARKS_SURE = 1.17  # 梦枢天罗上正好 1.15 倍也不显示: 比这大还看不见的才算删了
ARROW_TIP = np.array([1.7, 2.8])  # 角色的点和箭头图形中心差多少

# 档: 0 = 游戏按钮, 不要; 1 = 有更好的就换掉; 2 = 边上; 3 = 中间, 最可信
# 最上面一条: 全屏时网络加速器这类状态条压在那里
BUTTONS = ((0, 0, 2560, 40), (0, 0, 360, 200), (0, 560, 660, 1180), (0, 1230, 1070, 1440), (900, 40, 2480, 130),
           (2378, 380, 2460, 1040), (1550, 1290, 2480, 1440), (0, 0, 100, 1440), (2180, 1395, 2560, 1440), (2150, 1050, 2460, 1150))
MORE_BUTTONS = {905: ((1640, 850, 2320, 1300),)}  # 只在这张地图上有的: 隐海试验场的总览


def _tiers(more=()):
    tier = np.full((HEIGHT, WIDTH), 2, np.uint8)
    tier[262:1178, 270:2290] = 3
    for left, top, right, bottom in BUTTONS + tuple(more):
        tier[top:bottom, left:right] = 0
    return tier


def _template(name):
    return cv2.imdecode(np.fromfile(ASSETS / name, np.uint8), cv2.IMREAD_COLOR)


TIER = _tiers()
MORE_TIERS = {map_id: _tiers(more) for map_id, more in MORE_BUTTONS.items()}
PLUS, MINUS, STAR = _template('map_plus.png'), _template('map_minus.png'), _template('map_star.png').min(2)
STAR = STAR.astype(np.float32)


def page_zoom(slider):
    """slider: SLIDER 那一条。是大地图页就返回比例(都按大世界读, 见 maps.zoom), 不是返回 None。"""

    def button(y, template):
        part = slider[y - 6 - SLIDER[1]:y + 66 - SLIDER[1]]
        return cv2.minMaxLoc(cv2.matchTemplate(part, template, cv2.TM_CCOEFF_NORMED))[1]

    low, high = sorted((button(PLUS_Y, PLUS), button(MINUS_Y, MINUS)))
    if low < .55 and not (low > .3 and high > .8):  # 其中一个底下可能垫着地图上的图标
        return None
    track = slider[STAR_TOP - SLIDER[1]:STAR_BOTTOM - SLIDER[1], 6:66].min(2).astype(np.float32)
    _, score, _, at = cv2.minMaxLoc(cv2.matchTemplate(track, STAR, cv2.TM_CCOEFF_NORMED))
    if score < .6:
        return None
    return SLOPE * (at[1] + 20 + STAR_TOP) + OFFSET


def find_arrow(image):
    """黄色角色箭头的中心; 贴在边上的(角色在画面外)不算。"""
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    mask = cv2.morphologyEx(cv2.inRange(hsv, (22, 150, 215), (32, 255, 255)), cv2.MORPH_CLOSE,
                            np.ones((9, 9), np.uint8))
    mask[TIER == 0] = 0
    count, _, boxes, centers = cv2.connectedComponentsWithStats(mask)
    for (_, _, width, height, area), (x, y) in zip(boxes[1:count], centers[1:count]):
        if 800 < area < 1600 and 40 < width < 75 and 40 < height < 75 and 232 < x < 2328 and 228 < y < 1212:
            return np.array([x, y])
    return None


_sift = cv2.SIFT_create(2500, contrastThreshold=.02)
_contrast = cv2.createCLAHE(2.0, (8, 8))


def features(image, tier=TIER):
    """(特征点的位置, 特征)。只用中间: 角色箭头、任务图标在画面外时会钉在四边, 每张图上都一样, 拿来比对会把不相干的地方对上。"""
    gray = cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (WIDTH // 2, HEIGHT // 2), interpolation=cv2.INTER_AREA)
    middle = ((tier == 3)[::2, ::2] * 255).astype(np.uint8)
    points, descriptors = _sift.detectAndCompute(_contrast.apply(gray), middle)
    return np.float32([point.pt for point in points]).reshape(-1, 2) * 2 + .5, descriptors


def warp(image, zoom, center, tier=TIER):
    """整屏截图缩放成底图的大小: (图, 档, 左上角 x, y)。"""
    factor = SCALE / zoom
    left, top = np.asarray(center) * SCALE - CENTER * factor
    x, y = int(np.floor(left)), int(np.floor(top))
    size = int(WIDTH * factor) + 2, int(HEIGHT * factor) + 2
    matrix = np.float32([[factor, 0, left - x], [0, factor, top - y]])
    source = image if factor >= .8 else cv2.GaussianBlur(image, (0, 0), .45 / factor)
    return (cv2.warpAffine(source, matrix, size, flags=cv2.INTER_LINEAR if factor >= 1 else cv2.INTER_AREA),
            cv2.warpAffine(tier, matrix, size, flags=cv2.INTER_NEAREST), x, y)


class Shot:
    """登记过的一张大地图。"""

    def __init__(self, points, zoom, center, layer):
        self.points, self.zoom, self.center, self.layer = points, zoom, np.array(center, float), layer
        self.at = time.time()


class Mapper:
    """把一张张大地图截图登记进底图。"""

    KEEP = 60

    def __init__(self, atlas):
        self.atlas = atlas
        self.shots = []
        self.just_opened = True  # 这次开图还没登记过: 角色还在画面正中
        self.note = ''  # 上一张怎么定的位、为什么没要, 排查用

    def _match(self, points, zoom, shot):
        """和以前登记过的一张对: 比例都知道, 只解平移。返回这张图中心的世界坐标。"""
        (here, a), (there, b) = points, shot.points
        if a is None or b is None or len(a) < 8 or len(b) < 8:
            return None
        pairs = [pair[0] for pair in cv2.BFMatcher().knnMatch(a, b, k=2)
                 if len(pair) == 2 and pair[0].distance < .75 * pair[1].distance]
        if len(pairs) < 10:
            return None
        here, there = here[[pair.queryIdx for pair in pairs]], there[[pair.trainIdx for pair in pairs]]
        middle = np.float32(CENTER)
        # 每对点各自给出一个中心, 取最集中的一团
        centers = shot.center + (there - middle) / shot.zoom - (here - middle) / zoom

        def together(index):
            return np.abs(centers - centers[index]).max(1) < 1.5

        best = together(max(range(0, len(centers), max(1, len(centers) // 60)), key=lambda index: together(index).sum()))
        # 吻合点铺开在几个 160 像素的格子里: 挤在一两格 = 只是同一种图标
        spread = len({(int(x) // 160, int(y) // 160) for x, y in here[best]})
        if best.sum() < max(20, .3 * len(pairs)) or spread < 6:
            return None
        return np.median(centers[best], 0)

    def _center(self, image, points, zoom, arrow, player):
        """画面中心的世界坐标, 定不下来是 None。"""
        expected = None
        if arrow is not None and player is not None:
            if self.just_opened and np.abs(arrow - CENTER).max() < 16:
                expected = np.array(player, float)  # 刚打开角色必在正中, 比找箭头准
            else:
                expected = np.array(player) - (arrow + ARROW_TIP - CENTER) / zoom
        shots = [shot for shot in self.shots if self.atlas.worlds[shot.layer].map == self.atlas.map]
        near = expected if expected is not None else shots[-1].center if shots else None
        order = sorted(shots, key=lambda shot: -shot.at if near is None else np.abs(shot.center - near).max())
        for shot in order[:4] + shots[-1:]:
            center = self._match(points, zoom, shot)
            if center is None:
                continue
            if expected is not None and np.abs(center - expected).max() >= 12:
                self.note = '位置和地图对不上'
                return None
            likeness, overlap = self.atlas.similarity(self.atlas.worlds[shot.layer], *warp(image, zoom, center))
            if overlap > .12 and likeness < .4:
                self.note = '和已有底图不像'
                return None
            self.note = '接上已有底图'
            return center
        self.note = '定不了位置' if expected is None else '按角色位置'
        return expected

    def add(self, image, zoom, player, keep=False):
        """image: 1440p 整图; zoom: page_zoom 读的; player: 开图前最后读到的坐标 (x, y), 不可信就给 None。返回登记上没有。

        keep: 游戏里删掉的标记留着。
        """
        zoom, buttons = maps.zoom(self.atlas.map, zoom), MORE_TIERS.get(self.atlas.map, TIER)
        if zoom is None:
            self.note = '不是这张地图'
            return False
        points, arrow = features(image, buttons), find_arrow(image)
        center = self._center(image, points, zoom, arrow, player)
        if center is None:
            return False
        self.just_opened = False
        clean, tier = image, buttons.copy()
        if zoom < MARKS_FROM:
            tier[tier > 0] = 1
        if player is not None and arrow is not None:
            clean = self._without_arrow(image, tier, arrow)
        piece = warp(clean, zoom, center, tier)
        self.atlas.put(*piece)
        if self._see_marks(image, zoom, center, arrow, keep):
            self.atlas.current.write(*piece)
        self.shots = [shot for shot in self.shots
                      if np.abs(shot.center - center).max() * zoom >= 250 or abs(shot.zoom - zoom) >= .03
                      or self.atlas.worlds[shot.layer].map != self.atlas.map]
        self.shots = (self.shots + [Shot(points, zoom, center, self.atlas.index)])[-self.KEEP:]
        return True

    @staticmethod
    def _without_arrow(image, tier, arrow):
        """截图里的角色箭头抠掉补平, 只当最低一档, 以后有别的截图就换掉。"""
        x, y = int(arrow[0]), int(arrow[1])
        left, top = max(0, x - 70), max(0, y - 70)
        image = image.copy()
        area = image[top:top + 140, left:left + 140]
        mask = np.zeros(area.shape[:2], np.uint8)
        cv2.circle(mask, (x - left, y - top), 40, 255, -1)
        image[top:top + 140, left:left + 140] = cv2.inpaint(area, mask, 4, cv2.INPAINT_TELEA)
        cv2.circle(tier, (x, y), 42, 1, -1)
        return image

    def _see_marks(self, image, zoom, center, arrow, keep):
        """这张图里有哪些标记: 新的加进来; 该看得见却连着两次没看到的就是游戏里删了, 跟着删或者留着(kept)。返回有没有这样的。

        套装路线用到的一定留着。认出是原来那个就只更新看到的情况, 玩家标的高低、先后、删掉的都不动。
        """
        if zoom < MARKS_FROM:
            return False
        atlas = self.atlas
        buttons = MORE_TIERS.get(atlas.map, TIER)
        found = marks.find(image, buttons)
        old = [dict(mark) for mark in atlas.marks + atlas.hidden]
        unseen, new = [mark for mark in old if mark['map'] == atlas.map], []
        for x, y, kind, _ in found:
            wx, wy = center[0] + (x - CENTER[0]) / zoom, center[1] + (y - CENTER[1]) / zoom
            near = min(unseen, key=lambda mark: np.hypot(mark['x'] - wx, mark['y'] - wy), default=None)
            if near and np.hypot(near['x'] - wx, near['y'] - wy) < SAME:
                near.update(kind=kind, layer=atlas.index, missed=0, kept=False)
                unseen.remove(near)
            else:
                atlas.last_id += 1
                new.append(new_mark(atlas.last_id, round(float(wx), 2), round(float(wy), 2), kind, atlas.index,
                                    map=atlas.map))
        for mark in unseen if zoom >= MARKS_SURE else ():
            if mark['kept']:
                continue
            x, y = (mark['x'] - center[0]) * zoom + CENTER[0], (mark['y'] - center[1]) * zoom + CENTER[1]
            left, top = int(x), int(y)
            if (mark['layer'] != atlas.index or not (45 <= left < WIDTH - 45 and 45 <= top < HEIGHT - 45)
                    or not buttons[top - 40:top + 41, left - 45:left + 46].all()):
                continue
            if (arrow is not None and np.hypot(arrow[0] - x, arrow[1] - y) < 75
                    or any(np.hypot(other[0] - x, other[1] - y) < 60 for other in found)):
                continue  # 被角色箭头或别的标记压着
            mark['missed'] = mark['missed'] + 1 if marks.score(image, x, y, mark['kind']) < .45 else 0
        gone, used = [mark for mark in old if mark['missed'] >= 2], atlas.used()
        for mark in gone:  # 底图上那块降档, 好让这张新图盖掉旧图标
            atlas.current.fade(mark['x'] * SCALE, mark['y'] * SCALE, 48)
            mark.update(missed=0, kept=(keep or mark['id'] in used) and not mark['hidden'])
        if not keep:
            atlas.disown(mark['id'] for mark in gone if mark['kept'])
        if new or gone:
            dropped = {mark['id'] for mark in gone if not mark['kept']}
            atlas.set_marks([mark for mark in old if mark['id'] not in dropped] + new)
        else:  # 只是计数变了: 列表还用原来那个
            for mark, latest in zip(atlas.marks + atlas.hidden, old):
                mark.update(latest)
        return bool(gone)
