"""镜头朝哪: 朝向从小地图的浅色扇形读, 俯仰没有地方能直接读, 从画面怎么动算。

- 平时全照鼠标动了多少来转(mouse), 光标就不会比画面晚。扇形只有半度一格, 自己还会抖, 只用来慢慢修: 转得多才修得快, 没转就不动。
- 游戏自己也会转镜头(跑起来几秒内转回平视, 按中键, 用手柄): 拿几十毫秒前后两张画面里同一批点来比, 看出转了多少。
- 俯仰到底是几度: 左右转或者跑动时, 画面里的点怎么动和俯仰有关(抬着头左右转, 两边的点一上一下)。隔得远一点的两张画面
  里, 同一个点的两条视线和镜头挪动的方向要在一个平面上, 差得最少的俯仰就是。不用知道点有多远。
2026-12-29 实机: 横转一次能定到 0.3 度以内, 只是直着跑只能定到几度; 一直没转没跑就定不下来, 这时 sure 是 False。
- 不是鼠标转的那部分(重新定过、游戏自己转), 光标都慢慢挪过去, 不突然跳。
"""
import math

import cv2
import numpy as np

from .camera import ARM, CENTER_X, CENTER_Y, EYE, FOCAL, STEEPEST, TALL, USUAL, WIDE, axes, eye, rays
from .track import APART

VIEW_LATE = .025, .031, .036, .041, .048, .062  # 鼠标动一下, 画面过这么多秒才跟着转, 一份一份的
MAP_LATE = tuple(late + .018 for late in VIEW_LATE)  # 小地图再晚一点
LOST = .7  # 这么多秒没看到小地图: 在看别的界面或者传送了, 回来以后镜头是重新摆过的
FADED = .3  # 这么多秒没看到小地图, 光标先收起来
STEP = .2  # 隔这么久把镜头自己转的记下来
TURNED, WALKED, LONGEST = math.radians(7), 1.6, .7  # 转了、走了这么多, 或者隔了这么多秒, 就定一次俯仰、换一批点
MOST, FEWEST = 200, 22  # 跟多少个点
SURE, UNSURE = math.radians(1.5), math.radians(3)  # 差不到前一个就算准了, 差得超过后一个才算又不准了
RISE = .35  # 水印上的高度只有整数, 走一段算出来的升降大约差多少米
EASE, MOST_EASE = .2, math.radians(6)  # 俯仰突然改了, 光标用大约这么多秒挪过去; 差得比这还多就直接跳
READ = math.radians(.35)  # 扇形读出来的大约差多少
DRIFT, CURL = .02, math.radians(30)  # 鼠标换算出来的每转一度大约差多少度; 跑动时游戏自己转镜头, 转得有多猛(每秒每秒)
START_ANEW = tuple(map(math.radians, (-78, -60, -35, -15, 0, 15, 35, 55, 75)))  # 不知道几度时从这些开始找


def _mask():
    """不看界面和角色自己。"""
    mask = np.zeros((TALL, WIDE), np.uint8)
    mask[40:470, 60:900] = 255
    mask[:125, :150] = mask[60:300, 850:] = mask[430:, 300:] = mask[190:430, 395:565] = 0
    return mask


MASK = _mask()
_even = cv2.createCLAHE(3.0, (12, 8))  # 夜里、阴影里也要有点可跟
# ok-opencv-minimal 没有 video 模块。把所有点的局部窗口拼在一起，一次 remap 取样。
_OFFSETS = np.mgrid[-6:7, -6:7][::-1].reshape(2, -1).T.astype(np.float32)


def _pyramid(image):
    half = cv2.pyrDown(image)
    return image, half, cv2.pyrDown(half)


def _track(source, target, points, guess):
    """稀疏金字塔 Lucas-Kanade。每层复用参考图的梯度，逐步修正预测位置。"""
    found = guess.copy() / 4
    for level in (2, 1, 0):
        if level < 2:
            found *= 2
        image = source[level]
        grid = (points / (1 << level))[:, None] + _OFFSETS
        patch = cv2.remap(image, grid, None, cv2.INTER_LINEAR).astype(np.float32)
        dx, dy = (cv2.remap(cv2.Sobel(image, cv2.CV_32F, x, y, scale=.125), grid, None, cv2.INTER_LINEAR)
                  for x, y in ((1, 0), (0, 1)))
        xx, xy, yy = ((a * b).sum(1) for a, b in ((dx, dx), (dx, dy), (dy, dy)))
        det = xx * yy - xy * xy
        valid = det > 1e-4 * (xx + yy) ** 2
        inverse = np.divide(1, det, out=np.zeros_like(det), where=valid)
        for _ in range(8):
            view = cv2.remap(target[level], found[:, None] + _OFFSETS, None, cv2.INTER_LINEAR)
            diff = patch - view
            x, y = (diff * dx).sum(1), (diff * dy).sum(1)
            step = np.column_stack((yy * x - xy * y, xx * y - xy * x)) * inverse[:, None]
            found += step.clip(-3, 3)
            if np.max(np.abs(step)) < .02:
                break
    return found, valid & (np.abs(diff).mean(1) < 25)


def shrink(pixels):
    """BGRA 的游戏画面 -> 要看的那张灰图。"""
    while pixels.shape[0] >= TALL * 2:  # 正好缩一半的有快的算法
        pixels = cv2.resize(pixels, (pixels.shape[1] // 2, pixels.shape[0] // 2), interpolation=cv2.INTER_AREA)
    pixels = cv2.resize(pixels, (WIDE, TALL), interpolation=cv2.INTER_LINEAR)
    return _even.apply(cv2.cvtColor(pixels, cv2.COLOR_BGRA2GRAY))


def _corners(picture):
    """好跟的点 (n, 2), 分散开。"""
    found = cv2.goodFeaturesToTrack(picture, MOST * 2, .004, 9, mask=MASK)
    if found is None:
        return np.zeros((0, 2), np.float32)
    kept, crowd = [], {}
    for index, (x, y) in enumerate(found[:, 0]):
        cell = int(x // 80), int(y // 68)
        crowd[cell] = crowd.get(cell, 0) + 1
        if crowd[cell] <= 4:
            kept.append(index)
    return found[kept[:MOST], 0]


def _expected(points, before, after, moved):
    """点大概会跑到哪: 地平线下面的当成在平地上, 上面的当成 60 米外。before、after: (朝向, 俯仰)。"""
    start = eye(*before)
    away = rays(points, *before)
    far = np.where(away[:, 2] < -.02, np.minimum(max(start[2], .5) / np.maximum(-away[:, 2], .02), 60), 60.)
    front, right, up = axes(*after)
    spots = start + away * far[:, None] - eye(*after, moved)
    depth = np.maximum(spots @ front, .1)
    return np.stack((CENTER_X + FOCAL * (spots @ right) / depth, CENTER_Y - FOCAL * (spots @ up) / depth),
                    1).astype(np.float32)


def _follow(before, after, points, expected):
    """(跑到哪, 跟上没有); 倒着能跟回原处才算。"""
    if not len(points):
        return points, np.zeros(0, bool)
    first, second = _pyramid(before), _pyramid(after)
    found, good = _track(first, second, points, expected)
    back, returned = _track(second, first, found, points)
    good &= returned & (np.abs(found - expected).max(1) < 25) & (np.abs(back - points).max(1) < .5)
    at = np.clip(np.nan_to_num(found).round().astype(int), 0, (WIDE - 1, TALL - 1))
    return found, good & (MASK[at[:, 1], at[:, 0]] > 0)


def _apart(before, after, yaw, values):
    """每个点两条视线差多少才和镜头挪动的方向在一个平面上, 像素。values: 俯仰, 俯仰变化, 朝向变化, 走的 (x, y, z)。"""
    pitch, tilt, turn = values[:3]
    first, second = rays(before, yaw, pitch), rays(after, yaw + turn, pitch + tilt)
    moved = eye(yaw + turn, pitch + tilt, values[3:]) - eye(yaw, pitch)
    length = np.linalg.norm(moved)
    if length < 1e-6:
        return np.linalg.norm(first - second, axis=1) * FOCAL
    moved /= length
    middle = (first + second) / 2
    span = np.sqrt(np.maximum((middle * middle).sum(1) - (middle @ moved) ** 2, 1e-12))
    return np.cross(first, second) @ moved / span * FOCAL


def solve(before, after, yaw, guess, spread, rounds=10):
    """找最合得上的 values(见 _apart)。guess、spread: 预先估的和它可能差多少, 0 = 就是它。

    返回 (values, 协方差, 代价, 合得上的占几成); 合不上的点(晃动的草、怪)影响很小。
    """
    guess, spread = np.asarray(guess, float), np.asarray(spread, float)
    free = np.flatnonzero(spread > 0)
    weight = 1 / spread[free] ** 2

    def look(values):
        apart = _apart(before, after, yaw, values) / .4
        off = (values - guess)[free]
        return apart, .5 * np.log1p(apart * apart).sum() + .5 * (off * off * weight).sum()

    values, damping = guess.copy(), 1e-3
    apart, cost = look(values)
    for turn in range(rounds):
        slope = np.empty((len(apart), len(free)))
        for column, index in enumerate(free):
            nudged, by = values.copy(), 1e-4 if index < 3 else 1e-2
            nudged[index] += by
            slope[:, column] = (look(nudged)[0] - apart) / by
        trust = 1 / (1 + apart * apart)
        bend = (slope * trust[:, None]).T @ slope + np.diag(weight)
        pull = slope.T @ (apart * trust) + (values - guess)[free] * weight
        for _ in range(5):
            tried = values.copy()
            tried[free] -= np.linalg.solve(bend + damping * np.diag(np.diag(bend)), pull)
            tried[0] = min(STEEPEST, max(-STEEPEST, tried[0]))
            now, lower = look(tried)
            if lower < cost:
                break
            damping *= 6
        else:
            break
        gained, values, apart, cost, damping = cost - lower, tried, now, lower, max(damping / 6, 1e-7)
        if gained < 1e-3:
            break
    covariance = np.zeros((6, 6))
    covariance[np.ix_(free, free)] = np.linalg.inv(bend)
    return values, covariance, cost, float((np.abs(apart) < 2.5).mean())


def _eased(ease, when):
    """光标这时还比定出来的俯仰高多少。"""
    since, off = ease
    return off * math.exp(-max(0., when - since) / EASE)


class _Mark:
    """某一刻: 时刻、朝向、俯仰(和它差多少)、角色在哪、鼠标的俯仰累计, 和那时候跟着的点在哪。"""

    def __init__(self, when, yaw, pitch, doubt, place, wheel, points):
        self.when, self.yaw, self.pitch, self.doubt = when, yaw, pitch, doubt
        self.place, self.wheel, self.points = place, wheel, points


class Look:
    def __init__(self, mouse):
        self.mouse = mouse
        self.fixes = 0  # 定过几次俯仰
        self._seen_at = None  # 上次看到小地图的时刻
        self._yaw = None  # 展开的朝向 = 鼠标累计 + 这个
        self._yaw_rate = 0.0  # 游戏自己把镜头往旁边转, 每秒多少
        self._blur = None  # 上面两个各差多少(协方差)
        self._pose = None  # 上面这些某一刻的样子, 给别的线程用
        self.forget()

    def forget(self):
        """镜头重新摆过: 大概平视, 不知道准不准。"""
        self.pitch, self.doubt = USUAL, math.radians(12)
        self._wheel = None  # 俯仰是在鼠标累计到多少时的
        self._pitch_rate = 0.0
        self._key = self._mid = self._last = self._place = None
        self._sure = False
        self._moved_at = -math.inf  # 上次在走动的时刻
        self._ease = 0., 0.  # (几时, 那时光标比 pitch 高多少), 慢慢消掉
        self._points = None
        self._missed, self._firm, self._rival = 0, None, None  # _rival: 上一次量出来的差得太多, 没信

    def _publish(self):
        self._sure = self.doubt < (UNSURE if self._sure else SURE)
        self._pose = (self._seen_at, self._yaw, self._yaw_rate, self.pitch, self._wheel, self._pitch_rate, self._sure,
                      self._ease)

    def at(self, when):
        """这一刻画面上的 (朝向, 俯仰, 俯仰准不准); 不知道, 或者有一会儿没看到小地图了是 None。别的线程也能叫, when 可以比上次看的晚一点。"""
        if self._pose is None or when - self._pose[0] > FADED:
            return None
        seen_at, off, yaw_rate, pitch, wheel, pitch_rate, sure, ease = self._pose
        yaw, now = self.mouse.turned(when, VIEW_LATE)
        ahead = min(.15, max(0., when - seen_at))
        pitch += now - wheel + pitch_rate * ahead + _eased(ease, when)
        return yaw + off + yaw_rate * ahead, min(STEEPEST, max(-STEEPEST, pitch)), sure

    def about(self, when):
        """小地图上的镜头朝向这时大概是多少弧度, 不知道是 None。"""
        return None if self._yaw is None else self.mouse.turned(when, MAP_LATE)[0] + self._yaw

    def see(self, cone, picture, when, place):
        """看一张画面。cone: 小地图上的镜头朝向, 看不到(在看别的界面)是 None; picture: 要看俯仰时才叫, 返回 shrink 过的画面;
        place: 角色在哪 (x, y, z), 不知道是 None。"""
        if cone is None:
            return
        if self._seen_at is not None and when - self._seen_at > LOST:
            self.forget()
        elapsed = min(.2, when - self._seen_at) if self._seen_at else 0
        self._seen_at = when
        if place is None or self._place is not None and math.dist(place[:2], self._place[:2]) > .3 * elapsed:
            self._moved_at = when
        yaw = self._read_yaw(cone, when, elapsed, when - self._moved_at < .4)
        wheel = self.mouse.turned(when, VIEW_LATE)[1]
        if place is not None and self._place is not None and math.dist(place[:2], self._place[:2]) > APART:
            self.forget()
        self._place = place
        tilt = 0 if self._wheel is None else wheel - self._wheel
        self._wheel = wheel
        pitch = self.pitch + tilt + self._pitch_rate * elapsed
        self.pitch = foreseen = min(STEEPEST, max(-STEEPEST, pitch))
        if pitch != self.pitch:
            self._firm = None
        self.doubt = math.hypot(self.doubt, .04 * abs(tilt))
        if place is None:
            self._points = None
        else:
            self._watch(picture(), when, yaw, np.asarray(place, float), wheel)
        self._ease = when, max(-MOST_EASE, min(MOST_EASE, foreseen + _eased(self._ease, when) - self.pitch))
        self._publish()

    def _read_yaw(self, cone, when, elapsed, moving):
        """小地图半度一格、还晚一点, 鼠标又准又快但是会漂: 合起来(卡尔曼滤波)。"""
        behind, ahead = self.mouse.turned(when, MAP_LATE)[0], self.mouse.turned(when, VIEW_LATE)[0]
        if self._yaw is None:
            self._yaw, self._blur = cone - behind, np.diag((READ ** 2, 0.))
            self._cone = cone
            self._behind = self._before = behind
            return ahead + self._yaw
        if not moving:  # 站着的时候游戏不会自己转
            self._yaw_rate, self._blur = 0., np.diag((self._blur[0, 0], 0.))
        self._yaw += self._yaw_rate * elapsed
        step = np.array(((1., elapsed), (0., 1.)))
        self._blur = step @ self._blur @ step.T
        self._blur[0, 0] += (DRIFT * (behind - self._before)) ** 2
        self._blur[1, 1] += (CURL * elapsed) ** 2 if moving else 0
        self._before = behind
        off = math.remainder(cone - behind - self._yaw, math.tau)
        if abs(off) > math.radians(4):  # 按了中键之类, 一下子转走了
            self._yaw, self._yaw_rate, self._blur = self._yaw + off * .8, 0., np.diag((math.radians(1) ** 2, 0.))
        else:
            gain = self._blur[:, 0] / (self._blur[0, 0] + READ ** 2)
            self._yaw, self._yaw_rate = self._yaw + gain[0] * off, self._yaw_rate + gain[1] * off
            self._blur = self._blur - np.outer(gain, self._blur[0])
        if abs(behind - self._behind) > math.radians(12):  # 玩家改过灵敏度: 照小地图学
            turned = math.remainder(cone - self._cone, math.tau)
            ratio = turned / (behind - self._behind)
            if .2 < ratio < 4:
                self.mouse.across *= 1 + .15 * (ratio - 1)
            self._cone, self._behind = cone, behind
        elif abs(behind - self._behind) < math.radians(.3):
            self._cone, self._behind = cone, behind
        return ahead + self._yaw

    # --- 俯仰 -------------------------------------------------------------------------

    def _watch(self, picture, when, yaw, place, wheel):
        if self._points is None or self._last is None or when - self._last.when > .25:
            self._start(picture, when, yaw, place, wheel)
            return
        last = self._last
        expected = _expected(self._points, (last.yaw, last.pitch), (yaw, self.pitch), place - last.place)
        found, good = _follow(self._picture, picture, self._points, expected)
        self._points = found[good]
        for mark in (self._key, self._mid):
            mark.points = mark.points[good]
        self._picture = picture
        count, key = len(self._points), self._key
        if count >= FEWEST:
            self._feel(when, yaw, place, wheel)
        walked = math.dist(place[:2], key.place[:2])
        age = when - key.when
        self._last = _Mark(when, yaw, self.pitch, self.doubt, place, wheel, None)
        if abs(yaw - key.yaw) > TURNED or walked > WALKED or age > LONGEST or count < max(30, .35 * self._began) and age > .12:
            if count >= FEWEST and (abs(yaw - key.yaw) > TURNED * .4 or walked > WALKED * .5):
                self._fix(yaw, place)
            elif count < FEWEST:
                self.doubt = math.hypot(self.doubt, math.radians(.4))
                self._pitch_rate = 0.0
            self._start(picture, when, yaw, place, wheel)

    def _start(self, picture, when, yaw, place, wheel):
        self._picture, self._points = picture, _corners(picture)
        self._began = len(self._points)
        self._key = _Mark(when, yaw, self.pitch, self.doubt, place, wheel, self._points)
        self._mid = _Mark(when, yaw, self.pitch, self.doubt, place, wheel, self._points)
        self._last = _Mark(when, yaw, self.pitch, self.doubt, place, wheel, None)

    def _feel(self, when, yaw, place, wheel):
        """这零点几秒里俯仰变了多少: 鼠标没动它也可能在变。"""
        mid = self._mid
        elapsed = when - mid.when
        if elapsed < .06:
            return
        by_mouse = min(STEEPEST, max(-STEEPEST, mid.pitch + wheel - mid.wheel)) - mid.pitch
        moved, turn = place - mid.place, yaw - mid.yaw
        walked = math.hypot(*moved[:2])
        seen = self._rise(mid, turn)
        tilt, off = by_mouse, math.radians(.02) + .02 * abs(by_mouse)
        if walked < .12 and abs(seen - by_mouse) < math.radians(1) + .3 * abs(by_mouse) + .05 * abs(turn):
            pass  # 站着的时候只有鼠标会改
        elif walked > .12 or abs(turn) > math.radians(.8):
            loose = max(1., walked / 2)
            values, covariance, _, share = solve(
                mid.points, self._points, mid.yaw, (mid.pitch, seen, turn, *moved),
                (max(self.doubt, math.radians(.3)), math.radians(2) + .3 * abs(seen), math.radians(.3),
                 *(np.array((.2, .2, .08)) * loose if walked > .12 else (0, 0, 0))), 6)
            precise = math.sqrt(covariance[1, 1])
            if share > .5 and precise < math.radians(.6):
                tilt, off = values[1], precise
            else:
                tilt, off = seen, math.radians(.3) + .1 * abs(seen)
        elif abs(by_mouse) > math.radians(.4):  # 人没动、没左右转, 鼠标上下动了就信鼠标
            off = .04 * abs(by_mouse)
            if abs(seen) < .3 / FOCAL and abs(by_mouse) > math.radians(1.5):
                tilt = 0.  # 画面没动: 在点界面
        elif abs(seen) > .4 / FOCAL:
            tilt, off = seen, math.radians(.2) + .15 * abs(seen)
        self.pitch = min(STEEPEST, max(-STEEPEST, mid.pitch + tilt))
        rate = (tilt - by_mouse) / elapsed  # 不是鼠标转的那部分
        self._pitch_rate = 0. if abs(rate) < math.radians(.6) else max(-1.2, min(1.2, .5 * self._pitch_rate + .5 * rate))
        if elapsed >= STEP:
            self.doubt = math.hypot(self.doubt, off)
            self._mid = _Mark(when, yaw, self.pitch, self.doubt, place, wheel, self._points)

    def _rise(self, mid, turn):
        """粗看: 地平线上面的点上下动了几度, 那里大多很远, 人走动影响不大。"""
        def height(points, yaw, pitch):
            return np.arcsin(np.clip(rays(points, yaw, pitch)[:, 2], -1, 1))
        rise = height(mid.points, 0, mid.pitch) - height(self._points, turn, mid.pitch)
        far = mid.points[:, 1] < CENTER_Y + FOCAL * math.tan(mid.pitch) + 10
        return float(np.median(rise[far] if far.sum() > 12 else rise))

    def _fix(self, yaw, place):
        """俯仰到底几度。"""
        key = self._key
        moved, turn, tilt = place - key.place, yaw - key.yaw, self.pitch - key.pitch
        walked = math.hypot(*moved[:2])
        ways = (0, 0, 0) if walked < .12 else (*[.25 * max(1., walked)] * 2, max(RISE, .1 * walked))
        lost = self._missed > 2 or self.doubt > math.radians(4)
        spread = [max(self.doubt, math.radians(.3)), math.radians(.15) + .03 * abs(tilt), math.radians(.2), *ways]
        best = solve(key.points, self._points, key.yaw, (key.pitch, tilt, turn, *moved), spread)
        if lost:
            spread[0] = math.radians(25)
            for pitch in START_ANEW:
                found = solve(key.points, self._points, key.yaw, (pitch, tilt, turn, *moved), spread, 8)
                if found[2] < best[2] - (0 if self.doubt > math.radians(4) else 6):
                    best = found
        values, covariance, _, share = best
        off = math.sqrt(max(0., covariance[0, 0] + covariance[1, 1] + 2 * covariance[0, 1]) * 1.5 + math.radians(.12) ** 2)
        if share < .42:  # 合得上的点少, 少信一点
            off *= 2
        if share < .25 or share * len(self._points) < 18 or off > math.radians(10):
            if abs(turn) < math.radians(90) * (self._seen_at - key.when):  # 甩得快画面是糊的, 跟丢很平常; 人没动的话俯仰只有鼠标会改
                self._missed += 1
                self.doubt = math.hypot(self.doubt, math.radians(4 if self._missed > 4 else .3 if walked > .12 else .1))
            return
        found = min(STEEPEST, max(-STEEPEST, values[0] + values[1]))
        jump, rival = found - self.pitch, self._rival
        if not lost and abs(jump) > 2.5 * math.hypot(self.doubt, off) and (
                rival is None or abs(jump - rival) > math.radians(2)):
            self._rival = jump  # 突然差这么多: 下一次还这么说才信
            self.doubt = math.hypot(self.doubt, math.radians(.5))
            return
        self._missed, self._rival, self.fixes = 0, None, self.fixes + 1
        self.pitch, self.doubt = found, max(off, math.radians(.3))
        self._learn(walked)

    def _learn(self, walked):
        """上下的灵敏度玩家也能单独改: 站着定准过两次, 中间鼠标上下动得多, 就照着学。"""
        if walked > .12 or self.doubt > math.radians(.6):
            self._firm = None if walked > .12 else self._firm
            return
        firm, self._firm = self._firm, (self.pitch, self._wheel)
        if firm and abs(self._wheel - firm[1]) > math.radians(8):
            ratio = (self.pitch - firm[0]) / (self._wheel - firm[1])
            if .2 < ratio < 4:
                self.mouse.upright *= 1 + .3 * (ratio - 1)
        elif firm and abs(self._wheel - firm[1]) > math.radians(.5):
            self._firm = firm
