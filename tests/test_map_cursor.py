"""游戏画面里钉在下一个点上的光标: 镜头朝哪、角色在哪、那个点多高, 最后画在画面的哪里。"""
import math
import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import cv2
import numpy as np
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication

from src.coco.mapoverlay import CURSOR, DEFAULTS, HEIGHT, RUNNING, beacon, heights, minimap, trails
from src.coco.mapoverlay.aim import Aim
from src.coco.mapoverlay.camera import (CENTER_X, CENTER_Y, FOCAL, MIDDLE, STEEPEST, TALL, USUAL, WIDE, eye, locate, rays)
from src.coco.mapoverlay.look import MAP_LATE, SURE, VIEW_LATE, Look, shrink, solve
from src.coco.mapoverlay.mouse import Mouse
from src.coco.mapoverlay.roll import Roll
from src.coco.mapoverlay.track import Track


def on_screen(target, yaw, pitch, feet=(0, 0, 0)):
    right, down, front = locate(target, yaw, pitch, feet)
    return CENTER_X + right / front * FOCAL, CENTER_Y + down / front * FOCAL


def _texture(seed=3, size=1024):
    """有粗有细的花纹, 四边能接上。"""
    rng, found = np.random.default_rng(seed), np.zeros((size, size), np.float32)
    for grain in (4, 16, 64):
        rough = rng.normal(0, 1, (size // grain,) * 2).astype(np.float32)
        found += cv2.resize(cv2.copyMakeBorder(rough, 1, 1, 1, 1, cv2.BORDER_WRAP), (size + 2 * grain,) * 2,
                            interpolation=cv2.INTER_CUBIC)[grain:-grain, grain:-grain]
    return cv2.normalize(found, None, 20, 235, cv2.NORM_MINMAX).astype(np.uint8)


class Field:
    """一片平地, 70 米外立着一圈墙: 从镜头看过去是什么样。"""

    def __init__(self):
        self.ground, self.wall = _texture(3), _texture(8)
        across, down = np.meshgrid(np.arange(WIDE), np.arange(TALL))
        self.points = np.stack((across.ravel(), down.ravel()), 1).astype(np.float32)

    def look(self, yaw, pitch, feet):
        at, away = eye(yaw, pitch, feet), rays(self.points, yaw, pitch).astype(np.float32)
        flat = np.hypot(away[:, 0], away[:, 1])
        far = np.where(away[:, 2] < -1e-4, at[2] / np.maximum(-away[:, 2], 1e-4), 1e9)
        wall = far * flat > 70
        spots = at[:2] + away[:, :2] * far[:, None].clip(0, 1e4)
        turn = np.arctan2(away[:, 1], away[:, 0])
        high = at[2] + 70 * away[:, 2] / np.maximum(flat, 1e-4)
        ground = self._sample(self.ground, spots[:, 0] * 25, spots[:, 1] * 25)
        return np.where(wall, self._sample(self.wall, turn * 2048 / math.tau * 2, high * 12), ground).reshape(TALL, WIDE)

    @staticmethod
    def _sample(texture, x, y):
        size = len(texture)
        shape = -1, 960
        return cv2.remap(texture, (x % size).astype(np.float32).reshape(shape),
                         (y % size).astype(np.float32).reshape(shape), cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_WRAP).ravel()


class CameraTest(unittest.TestCase):
    def test_there_and_back(self):
        """画面上的点变成视线, 沿着视线走出去的地方又投回那个点。"""
        points = np.array([(100., 80.), (480., 270.), (900., 500.)])
        for yaw, pitch in ((0, 0), (2.1, -.7), (-1.3, .5)):
            for point, away in zip(points, rays(points, yaw, pitch)):
                self.assertLess(math.dist(on_screen(eye(yaw, pitch) + away * 23, yaw, pitch), point), 1e-6)

    def test_directions(self):
        """朝东看: 南边的在右边, 高的在上面, 身后的不在镜头前面。"""
        x, y = on_screen((20, 5, 1.35), 0, 0)
        self.assertGreater(x, CENTER_X)
        self.assertAlmostEqual(y, CENTER_Y)
        self.assertLess(on_screen((20, 0, 6), 0, 0)[1], CENTER_Y)
        self.assertLess(locate((-20, 0, 0), 0, 0, (0, 0, 0))[2], 0)

    def test_never_under_the_ground(self):
        for degrees in range(-88, 89, 4):
            self.assertGreater(eye(1, math.radians(degrees))[2], .1)


class MinimapCameraTest(unittest.TestCase):
    def setUp(self):
        self.ground = cv2.cvtColor(_texture()[:minimap.SIZE[1], :minimap.SIZE[0]] // 3 + 40, cv2.COLOR_GRAY2BGR)
        across, down = np.meshgrid(np.arange(minimap.SIZE[0]) - minimap.CENTER_X,
                                   np.arange(minimap.SIZE[1]) - minimap.CENTER_Y)
        self.turn, self.far = np.degrees(np.arctan2(down, across)), np.hypot(across, down)

    def view(self, real, light=.25):
        """小地图上盖一层半透明的扇形。"""
        inside = (np.abs((self.turn - real + 180) % 360 - 180) < 32) & (self.far < 112)
        return np.where(inside[..., None], self.ground * (1 - light) + 255 * light, self.ground).astype(np.uint8)

    def test_reads_every_direction(self):
        """扇形朝哪就是哪, 预计的方向不对也不受影响; 没有扇形是 None。"""
        self.assertIsNone(minimap.camera(self.ground))
        for real in range(3, 360, 19):
            for about in None, real + 5, real + 100, real - 170:
                self.assertLess(abs((minimap.camera(self.view(real), about) - real + 180) % 360 - 180), 1, (real, about))

    def test_something_else_looks_like_it(self):
        """别处冒出一样亮的(任务图标往外扩的光): 光看图分不清, 知道大概朝哪就不会认错。"""
        inside = (np.abs((self.turn - 150 + 180) % 360 - 180) < 32) & (self.far < 112)
        image = self.view(20, .2)
        image = np.where(inside[..., None], image * .75 + 255 * .25, image).astype(np.uint8)
        found = minimap.camera(image)
        self.assertTrue(found is None or abs(found - 150) < 2)
        self.assertLess(abs(minimap.camera(image, 23) - 20), 1)


class RollTest(unittest.TestCase):
    def test_adds_up(self):
        """地面往左滚就是在往东走; 小数也要加得准。"""
        ground, roll, total = cv2.cvtColor(_texture(), cv2.COLOR_GRAY2BGR), Roll(), np.zeros(2)
        for number in range(41):
            moved = roll.step(cv2.warpAffine(ground, np.float32([[1, 0, 200 + number * .83], [0, 1, 300 - number * .31]]),
                                             minimap.SIZE, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP))
            self.assertEqual(moved is None, number == 0)
            total += 0 if moved is None else moved
        self.assertLess(math.dist(total, (40 * .83, -40 * .31)), .4)

    def test_another_place(self):
        roll = Roll()
        for seed, known in ((3, False), (3, True), (8, False)):
            view = cv2.cvtColor(_texture(seed)[:minimap.SIZE[1], :minimap.SIZE[0]], cv2.COLOR_GRAY2BGR)
            self.assertEqual(roll.step(view) is not None, known)


class TrackTest(unittest.TestCase):
    def walk(self, track, seconds, start=0., speed=6., at=100.):
        """往东边走边上坡; 返回后一半时间里最多差几米。"""
        worst = 0
        for number in range(round(seconds * 30)):
            now = at + number / 30
            x = start + speed * (now - at)
            real = x, 20.4, 30 + x * .2
            track.roll(now, (speed / 30, 0) if number else None)
            if number % 3 == 0:
                track.add(now, *(math.floor(value) + .5 for value in real))
            if number > seconds * 15:
                found = track.at(now + .02)
                worst = max(worst, abs(found[0] - x - speed * .02), abs(found[2] - real[2]))
        return worst

    def test_between_whole_metres(self):
        self.assertLess(self.walk(Track(), 4), .6)

    def test_standing_still(self):
        track = Track()
        self.walk(track, 2)
        found = []
        for number in range(60):
            track.roll(102 + number / 30, (0, 0))
            if number % 3 == 0:
                track.add(102 + number / 30, 11.5, 20.5, 32.5)
            found.append(track.at(102 + number / 30))
        self.assertLess(np.ptp(found[20:], 0).max(), .1)

    def test_teleport_and_silence(self):
        track = Track()
        self.assertIsNone(track.at(100))
        self.walk(track, 2)
        track.add(102.1, 900.5, -40.5, 7.5)
        self.assertLess(math.dist(track.at(102.1), (900.5, -40.5, 7.5)), .01)
        self.assertIsNone(track.at(104))

    def test_misread_height(self):
        """高度认错一位, 光标不能跳; 一直是这样(坐电梯、掉下去)才信。"""
        track = Track()
        for number in range(10):
            track.add(100 + number / 10, 5.5, 5.5, 40.5)
        track.add(101, 5.5, 5.5, 49.5)
        self.assertLess(abs(track.at(101)[2] - 40.5), .6)
        for number in range(1, 14):
            track.add(101 + number / 10, 5.5, 5.5, 49.5)
        self.assertLess(abs(track.at(102.3)[2] - 49.5), .6)

    def test_misread_place(self):
        """水印认错一位、小地图有一张没看清, 光标都不能跳; 水印一直这么说(小地图滚错了)才信。"""
        track = Track()
        for number in range(150):
            now = 100 + number / 30
            track.roll(now, None if number in (0, 70) else (.2, 0))
            if number % 3 == 0:
                track.add(now, math.floor(number * .2) + .5 + (3 if number in (45, 48, 105) else 0), 20.5, 30.5)
            if number > 40:
                self.assertLess(abs(track.at(now)[0] - number * .2), .7, number)
        for number in range(150, 180):
            now = 100 + number / 30
            track.roll(now, (.2, 0))
            if number % 3 == 0:
                track.add(now, math.floor(number * .2) + 5.5, 20.5, 30.5)
        self.assertLess(abs(track.at(now)[0] - number * .2 - 5), .7)


class HeightsTest(unittest.TestCase):
    def test_unsure_is_none(self):
        """离得远的不算; 上下两层都有怪的分不清; 取最近那群的正中。拖过去的先信原来的高度: 挪几米, 高低最多差几米。"""
        places = {8: np.array([(0., 0., 10.), (4., 0., 11.), (13., 0., 11.), (17., 0., 11.), (100., 0., 5.), (102., 0., 30.)])}
        with mock.patch.object(heights, '_all', lambda: places):
            heights.spot.cache_clear()
            self.addCleanup(heights.spot.cache_clear)
            self.assertEqual(heights.spot(8, 1.5, 1), (2, 0, 10.5))
            self.assertEqual(heights.spot(8, 36, 0), (15, 0, 11))
            self.assertIsNone(heights.spot(8, 38, 0))
            self.assertIsNone(heights.spot(8, 100, 1))
            self.assertIsNone(heights.spot(909, 0, 0))
            self.assertEqual([heights.level(8, *asked) for asked in ((1.5, 1), (101, 0), (101, 0, 28, 6), (101, 0, 15, 6), (60, 0, 7, 9))],
                             [10.5, None, 30, 15, 7])
            self.assertEqual(heights.level(909, 0, 0, 7, 9), 7)

    def test_builtin_routes(self):
        """预装的路线大部分点查得到高度。"""
        heights.spot.cache_clear()
        spots = [(map_id, x, y) for trail in trails.builtin().values() for x, y, _, _, map_id in trail['points']]
        found = [heights.spot(*spot) for spot in spots]
        self.assertGreater(len(spots), 1000)
        self.assertGreater(sum(spot is not None for spot in found) / len(spots), .8)
        for (_, x, y), spot in zip(spots, found):
            self.assertTrue(spot is None or math.dist((x, y), spot[:2]) <= heights.NEAR + heights.CROWD[0])


class MouseTest(unittest.TestCase):
    def test_counts_become_degrees(self):
        mouse, now = Mouse(), math.floor(time.perf_counter() * 60) / 60 - 1
        mouse.turned(now)
        for number in range(30):
            mouse.add(30, 0, now + (number + .5) / 60)
        yaw, pitch = mouse.turned(now + .75)
        self.assertAlmostEqual(math.degrees(yaw), 30 * 30 * (.0624 + 4.16e-4 * 30), 3)
        self.assertEqual(pitch, 0)
        half = mouse.turned(now + .25)[0]
        self.assertAlmostEqual(half / yaw, .5, 1)
        mouse.add(0, -30, now + .8)  # 往上推是抬头
        self.assertGreater(mouse.turned(now + .95)[1], 0)

    def test_a_batch_is_spread_out(self):
        """系统 8 毫秒给一批: 匀着转的, 算出来也是匀的; 停了一阵后的第一条不摊。"""
        mouse, now = Mouse(), time.perf_counter()
        for number in range(40):
            mouse.add(8, 0, now + number * .008)
        found = np.diff([mouse.turned(now + .05 + number * .003)[0] for number in range(60)])
        self.assertLess(np.ptp(found), found.mean() * .02)
        before = mouse.turned(now + .5)[0]
        mouse.add(8, 0, now + 1)
        self.assertEqual(mouse.turned(now + .999)[0], before)
        self.assertGreater(mouse.turned(now + 1)[0], before)


class LookTest(unittest.TestCase):
    """镜头真的几度: 画面是算出来的一片平地, 一开始只当是平视。"""

    @classmethod
    def setUpClass(cls):
        cls.field = Field()

    def test_solve(self):
        """走着、转着, 只看点怎么动就知道几度。"""
        rng = np.random.default_rng(1)
        spots = np.stack((rng.uniform(8, 60, 120), rng.uniform(-20, 20, 120), rng.uniform(0, 12, 120)), 1)
        for degrees, turn, moved in ((-20, .15, (0, 0, 0)), (12, .15, (0, 0, 0)), (-10, 0, (1.5, .6, 0))):
            pitch = math.radians(degrees)
            before = np.array([on_screen(spot, 0, pitch) for spot in spots])
            after = np.array([on_screen(spot, turn, pitch, moved) for spot in spots])
            after[:12] += rng.normal(0, 9, (12, 2))  # 有的点是怪、是草
            values, *_ = solve(before, after, 0, (USUAL, 0, turn, *moved), (.3, .003, .003, 0, 0, 0))
            self.assertLess(abs(math.degrees(values[0]) - degrees), .5)

    def test_a_turn_tells(self):
        """左右一转就知道几度, 没转之前要说不准。"""
        for degrees in (-24, 9):
            mouse, start = Mouse(), time.perf_counter() - 1
            look, pitch, feet = Look(mouse), math.radians(degrees), np.array((3., 4., 0.))
            mouse.turned(start - .1)
            for number in range(30):  # 三张以后开始转
                mouse.add(30, 0, start + .06 + number / 60)
            for number in range(19):
                when = start + number / 30
                view = self.field.look(mouse.turned(when, VIEW_LATE)[0], pitch, feet)
                look.see(mouse.turned(when, MAP_LATE)[0],
                         lambda: shrink(np.repeat(view[..., None], 4, 2).astype(np.uint8)), when, feet)
                if number == 2:
                    self.assertFalse(look.at(when)[2])
            yaw, found, sure = look.at(when)
            self.assertTrue(sure)
            self.assertLess(abs(math.degrees(found) - degrees), 1)
            self.assertLess(abs(yaw - mouse.turned(when, VIEW_LATE)[0]), .01)
            self.assertIsNone(look.at(when + 1))  # 小地图不见了一会儿

    def test_other_pages(self):
        """看别的界面回来, 镜头重新摆过, 又说不准了。"""
        self.now = time.perf_counter() - 3
        look = Look(Mouse())
        look.see(0., lambda: np.zeros((TALL, WIDE), np.uint8), self.now, (0, 0, 0))
        look.pitch, look.doubt = -.5, SURE / 9
        look.see(None, None, self.now + .1, None)
        self.assertEqual(look.pitch, -.5)
        look.see(0., lambda: np.zeros((TALL, WIDE), np.uint8), self.now + 2, (0, 0, 0))
        self.assertAlmostEqual(look.pitch, USUAL, 3)
        self.assertGreater(look.doubt, SURE)


class BeaconTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.worker = SimpleNamespace(state=RUNNING, goal=(5, 30., 0., 4., 0), position=(0, 0), rect=(100, 50, 1920, 1080),
                                      in_map=False, editing=False, game=1, track=mock.Mock(), atlas=None)
        self.worker.track.at.return_value = np.array((0, 0, MIDDLE))
        with mock.patch.object(Aim, 'run'), mock.patch.object(beacon.threading, 'Thread'):
            self.beacon = beacon.Beacon(self.worker, {**DEFAULTS, CURSOR: True})
        self.beacon._timer.stop()
        self.addCleanup(self.beacon.close)
        self.beacon._beating.set()
        self.beacon.aim.look = mock.Mock()
        self.face(0, 0)

    def face(self, yaw, pitch, sure=True):
        self.beacon.aim.look.at.return_value = math.radians(yaw), math.radians(pitch), sure

    def follow(self):
        """(画成什么样, 写的字, 钉的那一点在游戏画面的哪里)。"""
        self.beacon._follow()
        self.assertTrue(self.beacon.isVisible())
        kind, _, text = self.beacon._looks[0][:3]
        corner = self.beacon.pos()
        return kind, text, (corner.x() - 100 + beacon.FOOT.x() * .75, corner.y() - 50 + beacon.FOOT.y() * .75)

    def test_stands_on_the_spot(self):
        kind, text, at = self.follow()
        self.assertEqual((kind, text), (beacon.NAILED, '30米  上4米'))
        self.assertLess(math.dist(at, np.array(on_screen((30, 0, 4), 0, 0)) * 2), 2)
        self.worker.goal = 5, 30., 0., 1., 0  # 差不多一样高就不写
        self.assertEqual(self.follow()[1], '30米')

    def test_only_sideways_when_the_height_is_unknown(self):
        """不知道多高, 或者镜头几度还没量准: 只对准左右, 不画脚下。"""
        self.worker.goal = 5, 30., 3., None, 0
        kind, text, at = self.follow()
        self.assertEqual((kind, text), (beacon.SIDEWAYS, '30米'))
        self.assertLess(abs(at[0] - on_screen((30, 3, 0), 0, 0)[0] * 2), 2)
        self.worker.goal = 5, 30., 3., 4., 0
        self.face(0, 0, False)
        self.assertEqual(self.follow()[0], beacon.SIDEWAYS)

    def test_out_of_the_picture(self):
        """在身后、在两边: 贴着边, 左右不能反。"""
        for yaw, side in ((90, -1), (-90, 1), (170, -1), (-170, 1)):
            self.face(yaw, 0)
            kind, _, at = self.follow()
            self.assertEqual(kind, beacon.OUTSIDE)
            self.assertGreater((at[0] - 960) * side, 600, yaw)
            self.assertTrue(0 < at[0] < 1920 and 0 < at[1] < 1080)

    def test_hides(self):
        self.follow()
        for name, value in (('in_map', True), ('editing', True), ('goal', None)):
            with mock.patch.object(self.worker, name, value):
                self.beacon._follow()
                self.assertFalse(self.beacon.isVisible(), name)
            self.follow()
        self.beacon.aim.look.at.return_value = None  # 小地图不见了: 开着别的界面
        self.beacon._follow()
        self.assertFalse(self.beacon.isVisible())

    def test_switched_off_stops_watching(self):
        with mock.patch.object(self.beacon.aim, 'run') as run:
            self.beacon._tick()
            run.assert_called_with(True)
            for change in ({CURSOR: False}, {'route': False}, {'shown': False}):
                with mock.patch.dict(self.beacon.settings, change):
                    self.beacon._tick()
                    run.assert_called_with(False)

    def test_leaves_what_is_read_alone(self):
        """盖不住小地图、坐标, 那几处要空出来。"""
        self.assertEqual(self.beacon._cut(QPointF(1280, 720)), ())
        left, top, wide, high = minimap.BOX
        at = QPointF(left + wide, top + high)
        (x, y, across, down), *_ = self.beacon._cut(at)
        self.assertAlmostEqual(x + across, beacon.FOOT.x(), delta=1)
        self.assertGreater(across * down, 0)


if __name__ == '__main__':
    unittest.main()
