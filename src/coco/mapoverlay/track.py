"""角色在哪: 水印 0.1 秒读一次、只有整数, 小地图的滚动(见 roll)又快又细但只有相对的。合起来算任何时刻的 (x, y, 高度)。"""
import math
import threading
from collections import deque

import numpy as np

WINDOW = .9  # 只有水印时看最近这么多秒
GAP = .15  # 小地图这么多秒没看清就接不上了
AHEAD = .12  # 最多往后猜这么多秒
APART = 40  # 一下子差这么多米是传送
DOUBTED = .4  # 水印和小地图对不上, 过了这么多秒还对不上就信水印
FASTEST = 40  # 掉下去一秒最多这么多米


class Track:
    def __init__(self):
        self._lock = threading.Lock()
        self._spots = deque(maxlen=40)  # 水印读到的 (时刻, (x, y, 高度))
        self._path = deque(maxlen=90)  # 小地图滚出来的 (时刻, x, y), 从哪里数起无所谓
        self._off = None  # 真的位置比 _path 多多少
        self._astray = None  # 从几时起水印和 _path 对不上
        self._tall, self._odd = None, None  # 算出来的高度; (从几时起, 是多少) 差得太多先没信的高度

    def roll(self, when, moved):
        """moved: 比上一次往东、往南走了多少米; 没看清是 None。"""
        with self._lock:
            last = self._path[-1] if self._path else None
            if moved is None and last is not None and when - last[0] <= GAP and self._off is not None:
                x, y = self._along(when)  # 有一张没看清: 当成照刚才那样接着走, 别退回只有整数的水印
                self._path.append((when, x, y))
            elif moved is None or last is None or when - last[0] > GAP:
                self._path.clear()
                self._path.append((when, 0., 0.))
                self._off = None
            else:
                self._path.append((when, last[1] + float(moved[0]), last[2] + float(moved[1])))

    def add(self, when, x, y, z=None):
        """when: time.perf_counter 的; x、y、z 是水印那一格的正中, 真的在它左右半米里; z 不知道就当没变。"""
        with self._lock:
            last = self._spots[-1] if self._spots else None
            if last and math.dist(last[1][:2], (x, y)) > APART:
                self._spots.clear()
                last = self._off = self._tall = self._odd = None
            z = self._height(when, z, last)
            if z is None:
                return
            self._spots.append((when, (float(x), float(y), float(z))))
            self._match(when, x, y)
            self._climb(z)

    def _height(self, when, z, last):
        """水印的高度偶尔认错一位, 一下子差很多的先不信, 过一会儿还这么说才算。"""
        if last is None or z is None:
            return z if last is None else last[1][2]
        if abs(z - last[1][2]) < 4 + FASTEST * min(1, when - last[0]):
            self._odd = None
            return z
        if self._odd is None or abs(z - self._odd[1]) > 4:
            self._odd = when, z
        return z if when - self._odd[0] > 1 else last[1][2]

    def _climb(self, z):
        """高度没有别的可看, 走在坡上照水印的走势, 站着就停在上次算的地方, 只要没出水印那一格。"""
        near = [(moment - self._spots[-1][0], spot) for moment, spot in self._spots
                if moment > self._spots[-1][0] - WINDOW]
        heights = [spot[2] for _, spot in near]
        moving = max(heights) - min(heights) > 1.5 or math.dist(near[0][1][:2], near[-1][1][:2]) > 1.5
        if self._tall is None or abs(self._tall - z) > 3:
            self._tall = z
        if moving:
            self._tall += (_line(near)[2] - self._tall) * .35
        self._tall = min(z + .5, max(z - .5, self._tall))

    def _match(self, when, x, y):
        """路过整数的那一下最准: 算出来的不在水印那一格里, 就挪到格子边上。"""
        there = self._along(when)
        if there is None:
            return
        off = np.array((x - there[0], y - there[1]))
        astray = self._off is not None and np.abs(off - self._off).max() > 1.2
        if not astray:
            self._astray = None
        elif self._astray is None:
            self._astray = when
        if astray and when - self._astray < DOUBTED:  # 水印偶尔认错一位, 连着几次都这么说才信
            return
        if self._off is None or astray:
            self._off = off
        else:
            beyond = off - self._off
            self._off = self._off + np.sign(beyond) * np.maximum(np.abs(beyond) - .5, 0) + .01 * beyond

    def _along(self, when):
        """_path 在这一刻的 (x, y), 接不上是 None。"""
        path = self._path
        if len(path) < 3 or not path[0][0] <= when <= path[-1][0] + GAP + .05:
            return None
        if when <= path[-1][0]:
            times = [spot[0] for spot in path]
            return tuple(float(np.interp(when, times, [spot[axis] for spot in path])) for axis in (1, 2))
        end, before = path[-1], path[max(-4, -len(path))]
        share = min(AHEAD, when - end[0]) / max(1e-3, end[0] - before[0])
        return tuple(end[axis] + (end[axis] - before[axis]) * share for axis in (1, 2))

    def at(self, when):
        """(x, y, z), 不知道是 None。"""
        with self._lock:
            near = [(moment - when, spot) for moment, spot in self._spots if -WINDOW < moment - when <= .001]
            along = self._along(when) if self._off is not None else None
            off = self._off
        if not near:
            return None
        place = _line(near)
        if abs(place[2] - self._tall) < 1:
            place[2] = self._tall
        if along is not None:
            place[:2] = along + off
        return place


def _line(near):
    """最近读到的几次连成直线, 现在在哪。"""
    ages, spots = np.array([age for age, _ in near]), np.array([spot for _, spot in near])
    if len(near) < 4:
        return spots[-1].copy()
    if np.ptp(spots, 0).max() < 1.5:  # 站着: 数字来回跳一下不是在走
        return spots.mean(0)
    weight = np.exp(ages / .5)[:, None]
    line = np.stack((np.ones(len(ages)), ages), 1)
    return np.linalg.lstsq(line * weight, spots * weight, rcond=None)[0][0]
