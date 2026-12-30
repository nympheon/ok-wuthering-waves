import json
import math
import os
import shutil
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import cv2
import numpy as np
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, Signal
from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent, QPainter, QRegion, QWheelEvent
from PySide6.QtWidgets import QApplication, QWidget

from ok import Config, og
from src.coco.gui import MapPanel as panel_module
from src.coco.gui import MapTrails as trails_module
from src.coco.gui.MapPanel import MapPanel, status_line
from src.coco.mapoverlay import (ABOVE, BAD_SIZE, BELOW, CLEAR, CURSOR, DEFAULTS, DONE, FAILED, FILES_BUSY, KEEP, LEFT, LOCAL_ONLY, NO_GAME, NO_MARKS, NO_POSITION,
                            ON, OPACITY, REPLAN, ROUTE, RUNNING, SCALE, SHOWN, SIZE, SIZE_RANGE, TOP, bigmap, clean_settings, grab, maps, marks,
                            minimap, trails, watermark)
from src.coco.mapoverlay import arrow, base, heights
from src.coco.mapoverlay import editor as editor_module
from src.coco.mapoverlay import window as window_module
from src.coco.mapoverlay import worker as worker_module
from src.coco.mapoverlay.app import Link, Overlay
from src.coco.mapoverlay.camera import MIDDLE
from src.coco.mapoverlay.edits import AUTO, BEGIN, DELETE, DOWN, FLAT, PLACE, TURN, UNDO, UP, Edits
from src.coco.mapoverlay.host import MapOverlay
from src.coco.mapoverlay.picker import BLANK, NEW
from src.coco.mapoverlay.place import NEEDED, drag_corner, frame_box
from src.coco.mapoverlay.route import REACH, Route, plan
from src.coco.mapoverlay.track import Track
from src.coco.mapoverlay.trails import ADD, FILL, IMPORT, PICK, REMOVE, RESET, SETS, USE, read_file, write_file
from src.coco.mapoverlay.trust import TELEPORT, Trust
from src.coco.mapoverlay.watermark import ADVANCE, INK, Reader, load_glyphs, text_width
from src.coco.mapoverlay.whichmap import WhichMap
from src.coco.mapoverlay.world import SCALE as MAP_SCALE
from src.coco.mapoverlay.world import (ALL, KEEP_CURRENT, KEEP_OTHER, MIX, NOWHERE, SAME, TILE, Atlas, World, clear_folder, new_mark,
                                  new_trail, set_aside)
from src.coco.mapoverlay.worker import Worker

DARK, LAHAI = 909, 906  # 黯原、拉海洛
SCREENS = (1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)
NOW = time.mktime((2026, 12, 27, 22, 29, 39, 0, 0, -1))


NO_BASE = mock.patch.object(base, 'of', lambda map_id: None)  # 只有 BaseTest 用自带的底图


NO_BUILTIN = mock.patch.object(trails, 'builtin', lambda: {})  # 预装的路线也是, 用到的测试自己打开


def setUpModule():
    NO_BASE.start()
    NO_BUILTIN.start()


def tearDownModule():
    NO_BUILTIN.stop()
    NO_BASE.stop()


def glare(seed):
    """信标的底座那样的背景: 浅蓝底上一道道白光。"""
    rng, image = np.random.default_rng(seed), np.full((44, 700, 3), (205, 175, 140), np.uint8)
    for _ in range(26):
        x, lean = int(rng.integers(-60, 700)), int(rng.integers(30, 160))
        color = tuple(int(value) for value in rng.integers((150, 120, 60), (256, 250, 235)))
        cv2.line(image, (x, 44), (x + lean, 0), color, int(rng.integers(3, 16)), cv2.LINE_AA)
    return cv2.GaussianBlur(image, (0, 0), 1.6).astype(np.float32)


def watermark_image(position, now, name='glyphs.npz', rough=3, behind=None):
    """照游戏的样子写一条水印。behind: 背景, 不给就是差不多一片灰。"""
    noise = np.random.default_rng(int(now * 10) % 1000).normal(60, rough, (44, 700, 3))
    image = cv2.GaussianBlur(noise.astype(np.float32), (0, 0), 2) if behind is None else behind.copy()
    glyphs, x = load_glyphs(name), watermark.TEXT_X
    for text in ('%d,%d,%d' % position, time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now))):
        for char in text:
            if char != ' ':
                alpha = glyphs[char][..., None]
                area = image[watermark.TEXT_TOP:watermark.TEXT_BOTTOM, x:x + alpha.shape[1]]
                area[:] = area * (1 - alpha) + INK * alpha
            x += ADVANCE[char]
        x += watermark.DATE_GAP
    return image.clip(0, 255).astype(np.uint8)


class TempFolder(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix='悬浮地图'))  # 路径带中文也要能存能读
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)


class SettingsTest(unittest.TestCase):
    def test_bad_values_fall_back(self):
        settings = clean_settings({SCALE: 99, OPACITY: 'x', ROUTE: 0, 'other': 1})
        self.assertEqual(settings, {**DEFAULTS, SCALE: 3.0, ROUTE: False})

    def test_place_from_any_file_is_on_the_screen(self):
        for left, top in ((-3, 9), (float('nan'), 1), ('x', None), (.623, .423)):
            for times in (-1, 0, .5, 1, 1.6, 99, float('nan'), float('inf'), 'x', None):
                settings = clean_settings({LEFT: left, TOP: top, SIZE: times})
                for size in SCREENS:
                    x, y, wide, tall = frame_box(settings, *size)
                    self.assertTrue(0 <= x <= size[0] - wide and 0 <= y <= size[1] - tall)
                    self.assertGreater(wide, size[0] * .18)
                    self.assertGreater(tall, size[1] * .28)

    def test_dragging_a_corner(self):
        """对角一个像素都不动, 宽高比不变, 不出画面, 太大太小都停住。"""
        for size in SCREENS:
            for corner in ((False, False), (True, False), (False, True), (True, True)):
                for left, top in ((.073, .276), (0, 0), (.623, .423), (.3, .2)):
                    start = frame_box(clean_settings({LEFT: left, TOP: top}), *size, avoid=False)
                    x, y, wide, tall = start
                    fixed = x + wide * (not corner[0]), y + tall * (not corner[1])
                    for pull in (-1, -.3, -.1, 0, .05, .2, 1):  # 往外是正的
                        way = [1 if far else -1 for far in corner]
                        target = [at + length * far + side * pull * edge for at, length, far, side, edge
                                  in zip(start, start[2:], corner, way, size)]
                        found = clean_settings(dict(zip((LEFT, TOP, SIZE), drag_corner(start, corner, target, *size))))
                        a, b, across, down = frame_box(found, *size, avoid=False)
                        self.assertTrue(SIZE_RANGE[0] <= found[SIZE] <= SIZE_RANGE[1])
                        self.assertTrue(0 <= a <= size[0] - across and 0 <= b <= size[1] - down)
                        self.assertEqual((a + across * (not corner[0]), b + down * (not corner[1])), fixed)
                        self.assertAlmostEqual(across / down, wide / tall, delta=.01)
                        self.assertTrue(pull or max(abs(np.subtract((a, b, across, down), start))) <= 1)  # 取整
                        self.assertTrue(pull > -1 or found[SIZE] == SIZE_RANGE[0])

    def test_keeps_clear_of_what_is_read(self):
        """截屏会截到这个框: 拖到哪都不盖住定位要看的几处; 本来没盖住的不动。"""
        for size, times in ((size, times) for size in SCREENS for times in (.5, 1, 1.3, 1.6)):
            scale = size[1] / 1440
            for left in np.linspace(0, .81, 9):
                for top in np.linspace(0, .71, 9):
                    settings = clean_settings({LEFT: left, TOP: top, SIZE: times})
                    x, y, wide, tall = frame_box(settings, *size)
                    self.assertTrue(0 <= x <= size[0] - wide and 0 <= y <= size[1] - tall)
                    for a, b, across, down in NEEDED:
                        self.assertTrue(x + wide <= a * scale or x >= (a + across) * scale
                                        or y + tall <= b * scale or y >= (b + down) * scale)
            self.assertEqual(frame_box(DEFAULTS, *size), frame_box(DEFAULTS, *size, avoid=False))

    def test_only_16_9(self):
        for size in ((2560, 1440), (1920, 1080), (3840, 2160), (1280, 720), (1918, 1080)):
            self.assertTrue(grab.supported(*size), size)
        for size in ((3440, 1440), (2560, 1600), (640, 360), (0, 0)):
            self.assertFalse(grab.supported(*size), size)


class WatermarkTest(unittest.TestCase):
    def test_reads_walking_and_teleport(self):
        reader, x = Reader(), 11225
        self.assertIsNone(reader.read(watermark_image((x, -4532, 173), NOW), NOW))  # 第一次要再确认
        for step in range(1, 12):
            now = NOW + step * .1
            self.assertEqual(reader.read(watermark_image((x + step, -4532, 173), now), now), (x + step, -4532, 173))
        far = [reader.read(watermark_image((-1060, 552, 8), NOW + 2 + step * .1), NOW + 2 + step * .1)
               for step in range(5)]
        self.assertEqual(far[-1], (-1060, 552, 8))

    def test_thin_letters(self):
        for name in ('glyphs.npz', 'glyphs_thin.npz'):
            reader = Reader()
            for step in range(3):
                now = NOW + step * .1
                found = reader.read(watermark_image((11889, -3697, 26), now, name), now)
            self.assertEqual((found, reader.glyphs is reader._sets['thin' in name]), ((11889, -3697, 26), True))

    def test_one_digit_mixed_up(self):
        reader = Reader()
        for step in range(3):
            found = reader.read(watermark_image((11383, -3827, 30), NOW + step * .1, rough=60), NOW + step * .1)
        self.assertEqual(found, (11383, -3827, 30))
        self.assertIn((11383, -3827), reader.others((11383, -8827, 30)))

    def test_glare(self):
        """背景太花、数字分不清: 宁可说没读清, 也不能认成别的地方; 真的在哪多半在可能的读法里。"""
        there, clear, among = (12229, -3908, 275), 0, 0
        for seed in range(12):
            reader, behind = Reader(), glare(seed)
            for step in range(3):
                found = reader.read(watermark_image(there, NOW + step * .1, behind=behind), NOW + step * .1)
            if found is None:
                self.assertIsNotNone(reader.unclear, seed)
                among += (12250, -3950) in [cell for _, cell in reader.guesses(NOW + .2)]
            else:
                self.assertEqual(found[:2], there[:2], seed)
                clear += 1
        self.assertLess(clear, 6)  # 背景够花, 不然这个测试没意思
        self.assertGreater(among, 6)

    def test_nothing_there(self):
        reader = Reader()
        blank = np.full((44, 700, 3), 60, np.uint8)
        self.assertEqual([reader.read(blank, NOW + step * .1) for step in range(4)], [None] * 4)


class TrustTest(unittest.TestCase):
    def test_needs_different_backgrounds(self):
        trust = Trust()
        for step in range(6):
            trust.feed((0, 0), step, np.full((44, 700, 3), 60, np.uint8), True)
        self.assertFalse(trust.sure)
        for step in range(2):
            trust.feed((0, 0), 6 + step, np.full((44, 700, 3), 90 + 30 * step, np.uint8), True)
        self.assertTrue(trust.sure)

    def test_jump(self):
        image = np.zeros((44, 700, 3), np.uint8)
        trust = Trust()
        trust.feed((0, 0), 0, image, False)
        self.assertEqual(trust.feed((500, 0), .1, image, False), (500, 0))  # 一眨眼就跳开: 是之前读错
        self.assertEqual(trust.feed((9000, 0), 9, image, False), TELEPORT)


class WorldTest(TempFolder):
    @staticmethod
    def paint(world, x, y, value, tier=3, size=TILE):
        world.write(np.full((size, size, 3), value, np.uint8), np.full((size, size), tier, np.uint8), x, y)

    def test_better_tier_wins(self):
        world = World()
        self.paint(world, -100, -100, 50, tier=3, size=200)
        self.paint(world, -100, -100, 90, tier=2, size=200)
        self.assertEqual(world.read(-10, -10, 4, 4)[0].max(), 50)
        world.fade(0, 0, 20)
        self.paint(world, -100, -100, 90, tier=2, size=200)
        self.assertEqual(world.read(-10, -10, 4, 4)[0].max(), 90)
        self.assertEqual(world.read(-60, -60, 4, 4)[0].max(), 50)

    def test_save_and_lazy_load(self):
        atlas = Atlas()
        for number in range(3):
            self.paint(atlas.current, number * TILE, 0, 40 + number)
        atlas.marks = [mark(6, 1.5, 2, kept=True, level=ABOVE), mark(7, 1.5, 2, level=BELOW, turn=3)]
        atlas.hidden = [mark(9, 50, 2, hidden=True)]
        atlas.save(self.folder / 'map')
        again = Atlas(self.folder / 'map')
        self.assertEqual((again.tiles, len(again.current._tiles), again.last_id), (3, 0, 9))
        self.assertEqual(again.current.read(TILE, 5, 2, 2)[0].max(), 41)
        self.assertEqual(len(again.current._tiles), 1)
        self.assertEqual((again.marks, again.hidden), (atlas.marks, atlas.hidden))
        old = {key: value for key, value in mark(7, 1.5, 2).items() if key not in ('kept', 'level', 'turn', 'hidden')}
        (self.folder / 'map' / 'marks.json').write_text(json.dumps([{**old, '以后加的': 1}]), encoding='utf-8')
        self.assertEqual(Atlas(self.folder / 'map').marks, [mark(7, 1.5, 2)])

    def test_only_changed_tiles_are_written(self):
        world = World()
        self.paint(world, 0, 0, 40)
        self.paint(world, TILE, 0, 41)
        world.save(self.folder)
        with mock.patch('src.coco.mapoverlay.world._write') as write:
            world.save(self.folder)
            self.paint(world, 0, 0, 60)
            world.save(self.folder)
        self.assertEqual([call.args[0].name for call in write.call_args_list], ['0_0.png'])

    def test_memory_is_bounded(self):
        world = World()
        for x in range(12):
            self.paint(world, x * TILE, 0, x + 1)
        world.save(self.folder)
        world.keep = 4
        again = World(self.folder)
        again.keep = 4
        for x in range(12):
            for layer in (world, again):
                self.assertEqual(layer.read(x * TILE, 0, 1, 1)[0].max(), x + 1)
        self.assertLessEqual(len(again._tiles), 4)
        self.assertEqual(len(again), 12)

    def test_unsaved_tiles_are_never_dropped(self):
        world = World()
        world.keep = 2
        for x in range(6):
            self.paint(world, x * TILE, 0, x + 1)
        self.assertEqual([int(world.read(x * TILE, 0, 1, 1)[0].max()) for x in range(6)], [1, 2, 3, 4, 5, 6])

    def test_snapshot(self):
        atlas = Atlas()
        self.paint(atlas.current, 0, 0, 40)
        before = atlas.snapshot()
        self.paint(atlas.current, 0, 0, 90)
        self.paint(atlas.current, TILE, 0, 90)
        atlas.worlds.append(World())
        atlas.index = 1
        self.assertEqual([world.keep for world in atlas.worlds], [KEEP_OTHER, KEEP_CURRENT])
        atlas.restore(before)
        self.assertEqual((atlas.index, len(atlas.worlds), atlas.tiles), (0, 1, 1))
        self.assertEqual(atlas.current.read(0, 0, 1, 1)[0].max(), 40)

    def test_broken_files(self):
        folder = self.folder / 'map'
        atlas = Atlas()
        self.paint(atlas.current, 0, 0, 40)
        atlas.save(folder)
        (folder / '0' / '0_0.png').write_bytes(b'half')
        (folder / 'marks.json').write_text('[{', encoding='utf-8')
        again = Atlas(folder)
        self.assertEqual(again.current.read(0, 0, 2, 2)[1].max(), 0)
        self.assertEqual((again.marks, again.tiles), ([], 0))

    def test_set_aside_keeps_last_copy(self):
        folder, backup = self.folder / 'map', self.folder / 'map_清空前'
        set_aside(folder)  # 本来就没有
        atlas = Atlas()
        self.paint(atlas.current, 0, 0, 40)
        atlas.save(folder)
        set_aside(folder)
        self.assertFalse(folder.exists())
        self.assertTrue((backup / '0' / '0_0.png').is_file())
        folder.mkdir()
        set_aside(folder)  # 空的不能把备份冲掉
        self.assertTrue((backup / '0' / '0_0.png').is_file())


    def test_each_map_has_its_own_layers(self):
        """同样的坐标, 两张地图各贴各的, 存了再读也不混。"""
        atlas, folder = Atlas(), self.folder / 'map'
        rng = np.random.default_rng(1)
        pictures = {map_id: rng.integers(0, 255, (300, 400, 3), np.uint8) for map_id in (maps.WORLD, DARK)}
        tier = np.full((300, 400), 3, np.uint8)
        for map_id in (maps.WORLD, DARK, maps.WORLD, DARK):
            atlas.go(map_id)
            atlas.put(pictures[map_id], tier, 0, 0)
        self.assertEqual([world.map for world in atlas.worlds], [maps.WORLD, DARK])
        atlas.marks = [mark(1, 10, 10), mark(2, 10, 10, map=DARK)]
        atlas.save(folder)
        again = Atlas(folder)
        for map_id, number in ((maps.WORLD, 1), (DARK, 2)):
            again.go(map_id)
            np.testing.assert_array_equal(again.current.read(0, 0, 400, 300)[0], pictures[map_id])
            self.assertEqual([row['id'] for row in again.here], [number])
            self.assertIs(again.here, again.here)
        for nowhere in (LAHAI, maps.UNKNOWN):
            again.go(nowhere)
            self.assertEqual((again.index, len(again.current), again.here), (NOWHERE, 0, []))
        # 以前存的没分地图: 底图和标记都算大世界
        (folder / 'layers.json').unlink()
        (folder / 'marks.json').write_text(json.dumps(
            [{key: value for key, value in row.items() if key != 'map'} for row in atlas.marks]))
        old = Atlas(folder)
        self.assertEqual({world.map for world in old.worlds} | {row['map'] for row in old.marks}, {maps.WORLD})
        self.assertEqual(len(old.marks), 2)


class BaseTest(TempFolder):
    """自带的底图: 垫在玩家自己扫的下面, 从来不写。"""

    def setUp(self):
        super().setUp()
        random = np.random.default_rng(3)
        self.ground = cv2.GaussianBlur(random.integers(0, 255, (512, 512, 3)).astype(np.uint8), (0, 0), 5) * 3
        self.path = self.folder / '8.zip'
        holed = np.dstack([self.ground, np.full((512, 512), 255, np.uint8)])
        holed[:100, :, 3] = 0
        with zipfile.ZipFile(self.path, 'w') as file:
            for name, picture in (('0_0', self.ground), ('1_0', holed)):
                file.writestr(f'{name}.webp', cv2.imencode('.webp', picture, [cv2.IMWRITE_WEBP_QUALITY, 101])[1].tobytes())
        self.under = base.Base(self.path)
        patch = mock.patch.object(base, 'of', lambda map_id: self.under if map_id == maps.WORLD else None)
        patch.start()
        self.addCleanup(patch.stop)

    def test_read(self):
        image, known = self.under.read(100, 200, 120, 80)
        self.assertEqual((image.shape, known.min()), ((80, 120, 3), 1))
        self.assertTrue((image == self.ground[200:280, 100:220]).all())
        across = self.under.read(500, 200, 40, 40)[0]  # 跨两块
        self.assertTrue((across[:, 12:] == self.ground[200:240, :28]).all())
        known = self.under.read(512 + 10, 50, 20, 100)[1]
        self.assertEqual((known[0, 0], known[-1, 0]), (0, 1))
        self.assertEqual(self.under.read(-300, -300, 50, 50)[1].max(), 0)

    def test_small(self):
        """跨两块、还伸到外面: 和原大的缩小了一样, 中间没有缝, 也不占内存里留的那几块。"""
        image, known = self.under.small(112, 112, 4, 260, 120)
        self.assertEqual((image.shape, known.shape, len(self.under._tiles)), ((120, 260, 3), (120, 260), 0))
        self.assertEqual((known[:100, :228].min(), known[100:].max(), known[:, 228:].max()), (1, 0, 0))
        whole = cv2.resize(self.under.read(112, 112, 912, 400)[0], (228, 100), interpolation=cv2.INTER_AREA)
        self.assertLessEqual(np.abs(whole.astype(int) - image[:100, :228]).max(), 1)

    def test_mine_goes_on_top(self):
        world = World()
        world.lay(self.under)
        self.assertFalse(world.empty)
        world.write(np.full((40, 40, 3), 9, np.uint8), np.full((40, 40), 1, np.uint8), 100, 100)
        image, tier = world.read(100, 100, 80, 40)
        self.assertTrue((image[:, :40] == 9).all() and (image[:, 60:] != 9).any())
        self.assertEqual(tier.min(), 1)
        world.save(self.folder / '0')
        self.assertEqual((len(world), len(list((self.folder / '0').iterdir()))), (1, 1))  # 自带的不存进来

    def test_icons_are_covered_with_it(self):
        """截进自己底图里的图标, 盖上自带的底图; 跨块也接得上。"""
        world = World()
        world.lay(self.under)
        world.write(self.ground, np.full((512, 512), 3, np.uint8), 0, 0)
        world.write(np.full((54, 54, 3), 250, np.uint8), np.full((54, 54), 3, np.uint8), 473, 273)
        whole = world.read(400, 200, 200, 200)[0]
        self.assertEqual(whole[100, 100].min(), 250)
        world.cover(whole, 400, 200, [(500 / MAP_SCALE, 300 / MAP_SCALE)])
        self.assertLessEqual(np.abs(whole.astype(int) - self.under.read(400, 200, 200, 200)[0]).max(), 1)
        halves = [world.read(left, 200, 100, 200)[0] for left in (400, 500)]
        for left, half in zip((400, 500), halves):
            world.cover(half, left, 200, [(500 / MAP_SCALE, 300 / MAP_SCALE)])
        self.assertTrue((np.hstack(halves) == whole).all())

    def test_under_the_ground_layer(self):
        """玩家扫过地下和地面: 垫在地面那层下面; 只扫过地下就单独加一层; 都没扫过也有图。"""
        cave = np.random.default_rng(9).integers(0, 255, (512, 512, 3)).astype(np.uint8)
        full = np.full((512, 512), 3, np.uint8)
        atlas = Atlas()
        atlas.worlds = [World(), World()]
        atlas.worlds[0].write(cave, full, 0, 0)
        atlas.worlds[1].write(self.ground, full, 0, 0)
        atlas.go(maps.UNKNOWN)
        atlas.go(maps.WORLD)
        self.assertEqual([world.under is None for world in atlas.worlds], [True, False])
        atlas = Atlas()
        atlas.current.write(cave, full, 0, 0)
        atlas.go(maps.WORLD)
        self.assertEqual([world.under is None for world in atlas.worlds], [True, False])
        atlas = Atlas()
        atlas.go(maps.WORLD)
        self.assertEqual((len(atlas.worlds), atlas.tiles, atlas.current.empty), (1, 0, False))
        atlas.go(DARK)
        self.assertTrue(atlas.current.empty)

    def test_clearing_leaves_it(self):
        atlas = Atlas()
        atlas.go(maps.WORLD)
        atlas.current.write(np.full((40, 40, 3), 9, np.uint8), np.full((40, 40), 3, np.uint8), 0, 0)
        atlas.save(self.folder / 'map')
        left = clear_folder(self.folder / 'map', atlas)
        left.go(maps.WORLD)
        self.assertEqual((left.tiles, left.current.empty), (0, False))
        self.assertTrue(self.path.is_file())


class MapsTest(unittest.TestCase):
    def test_which_maps_share_a_place(self):
        self.assertEqual(maps.only(11268, -3649), maps.WORLD)  # 新联邦: 别的图都没有
        self.assertLess({maps.WORLD, LAHAI}, maps.possible(-1000, -6000))  # 冰原地表和它底下
        self.assertIn(DARK, maps.possible(1500, 600))
        self.assertEqual((maps.only(1500, 600), maps.only(90000, 0)), (maps.UNKNOWN, maps.WORLD))

    def test_area_names(self):
        for text, map_id in (('大盐瑚泉：', maps.WORLD), ('今州城', maps.WORLD), ('干殁沉岛', 905), ('联运椎骨', LAHAI),
                             ('黯原', DARK), ('泰缇斯之底M', 900), ('梦枢天罗', 912), ('时隙废都', 910), ('穗波市', 907),
                             ('', maps.UNKNOWN), ('探索度100%', maps.UNKNOWN), ('没有这个地方', maps.UNKNOWN)):
            self.assertEqual(maps.of_area(text), map_id, text)


class WhichMapTest(unittest.TestCase):
    """坐标 (1500, 600) 大世界和黯原都有。"""

    def setUp(self):
        self.atlas = Atlas()
        self.atlas.worlds += [World(map_id=DARK), World(map_id=DARK)]
        for world in self.atlas.worlds:
            WorldTest.paint(world, 0, 0, 60)
        self.atlas.go(maps.UNKNOWN)
        self.which = WhichMap(self.atlas)

    def test_only_one_map_has_this_place(self):
        self.which.moved((11268, -3649), 0)
        self.assertEqual((self.atlas.map, self.which.settled), (maps.WORLD, True))
        self.which.moved((1500, 600), 9)  # 传送到分不清的地方
        self.assertEqual(self.atlas.map, maps.UNKNOWN)
        self.which.arrive(DARK)
        for second in range(10, 20):
            self.which.moved((1500 + second, 600), second)
        self.assertEqual((self.atlas.map, self.which.settled), (DARK, True))

    def test_a_misread_does_not_lose_the_map(self):
        self.which.arrive(DARK)
        for second, place in enumerate(((1500, 600), (1100, 600), (500, 600), (1510, 600))):
            self.which.moved(place, second / 10)
            self.assertEqual(self.atlas.map, DARK if place[0] >= 1500 else maps.UNKNOWN)

    def test_the_small_map_tells(self):
        self.which.moved((1500, 600), 0)
        self.assertEqual(self.which.layers((1500, 600)), [0, 1, 2])
        for scores in ({0: (.2, .1), 1: (.6, .5), 2: (.1, 0)}, {0: (.55, .1), 1: (.6, .1), 2: (.1, 0)}):  # 不够明显
            for _ in range(3):
                self.which.compare(scores)
            self.assertEqual(self.atlas.map, maps.UNKNOWN)
        for _ in range(2):  # 连着两次才算
            self.assertEqual(self.atlas.map, maps.UNKNOWN)
            self.which.compare({0: (.2, .1), 1: (.1, .1), 2: (.6, .1)})
        self.assertEqual((self.atlas.map, self.atlas.index, self.which.settled), (DARK, 2, True))
        self.assertEqual(self.which.layers((1500, 600)), [1, 2])  # 只在这张图的几层里挑

    def test_a_pause_is_checked_again(self):
        """读条后坐标没变: 可能去了正下方那张图。"""
        self.which.arrive(maps.WORLD)
        self.which.moved((1500, 600), 0)
        self.which.moved((1505, 600), 8, page_at=7.5)  # 只是看了会儿大地图
        self.assertTrue(self.which.settled)
        self.assertEqual(self.which.layers((1505, 600)), [])
        self.which.moved((1505, 600), 16)
        self.assertEqual((self.atlas.map, self.which.settled), (maps.WORLD, False))
        self.which.compare({0: (.6, .1), 1: (.1, .1), 2: (.1, .1)})
        self.assertTrue(self.which.settled)
        self.which.moved((1505, 600), 30)
        for _ in range(2):
            self.which.compare({0: (.1, .1), 1: (.6, .1), 2: (.1, .1)})
        self.assertEqual((self.atlas.map, self.which.settled), (DARK, True))


def ground(size=(3000, 4600)):
    """有纹理的假地图, 1 像素 = 1/1.5 米。"""
    rng = np.random.default_rng(5)
    image = np.zeros((*size, 3), np.float32)
    for step, strength in ((8, 25), (30, 40), (120, 40)):
        noise = rng.normal(0, 1, (size[0] // step + 2, size[1] // step + 2, 3)).astype(np.float32)
        image += strength * cv2.resize(noise, (size[1], size[0]), interpolation=cv2.INTER_CUBIC)
    return (image + 90).clip(0, 170).astype(np.uint8)


class BigMapTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ground = ground()

    def page(self, x, y, places=()):
        """画面中心在世界 (x, y) 的大地图, 比例 1.5; places: 打了标记的地方 [(x, y, 种类)]。"""
        left, top = int(x * 1.5) - 1280, int(y * 1.5) - 720
        image = self.ground[top:top + 1440, left:left + 2560].copy()
        for mark_x, mark_y, kind in places:
            full, _, (dx, dy) = marks.TEMPLATES[kind]
            at_x, at_y = round((mark_x - x) * 1.5 + 1280 - dx), round((mark_y - y) * 1.5 + 720 - dy)
            image[at_y:at_y + full.shape[0], at_x:at_x + full.shape[1]] = full.clip(0, 255)[..., None]
        return image

    def test_zoom_from_slider(self):
        slider = np.full((bigmap.SLIDER[3], bigmap.SLIDER[2], 3), 40, np.uint8)
        self.assertIsNone(bigmap.page_zoom(slider))
        for y, template in ((bigmap.PLUS_Y, bigmap.PLUS), (bigmap.MINUS_Y, bigmap.MINUS)):
            slider[y - bigmap.SLIDER[1]:][:template.shape[0], :template.shape[1]] = template
        star = bigmap.STAR.astype(np.uint8)[..., None]
        for zoom in (.75, 1.5, 2.5):
            shown = slider.copy()
            y = round((zoom - bigmap.OFFSET) / bigmap.SLOPE) - 20 - bigmap.SLIDER[1]
            shown[y:y + star.shape[0], 8:8 + star.shape[1]] = star
            read = bigmap.page_zoom(shown)
            self.assertEqual(maps.zoom(maps.WORLD, read), zoom)
            self.assertEqual(maps.zoom(910, read), {.75: 1.5, 2.5: 2.5}.get(zoom, maps.zoom(910, read)))
            self.assertEqual(maps.zoom(906, read), {.75: .5, 2.5: 2.5}.get(zoom, maps.zoom(906, read)))
        # 梦枢天罗实机量的: 滚轮 20 格是 1.55 倍, 缩到底就换成万相空间了
        self.assertAlmostEqual(maps.zoom(912, 1.7093), 1.55, 2)
        self.assertIsNone(maps.zoom(912, .75))

    def test_half_sized_minimap(self):
        """拉海洛的小地图 1 米只有 0.75 像素。"""
        full = np.full(self.ground.shape[:2], 3, np.uint8)
        wide, tall = minimap.SIZE
        left, top = int(700 * 1.5 - 2 * minimap.CENTER_X), int(600 * 1.5 - 2 * minimap.CENTER_Y)
        view = cv2.resize(self.ground[top:top + 2 * tall, left:left + 2 * wide], (wide, tall), interpolation=cv2.INTER_AREA)
        for map_id, right in ((906, True), (maps.WORLD, False)):
            world = World(map_id=map_id)
            world.write(self.ground, full, 0, 0)
            x, y, score, second = minimap.locate(view, world, (695, 604), 12)
            self.assertEqual(score > .45 and score - second > .2, right)
            if right:
                self.assertLess(np.hypot(x - 700, y - 600), 2)

    def test_overview_is_not_map(self):
        """隐海试验场右下角的总览不拼进底图。"""
        atlas = Atlas()
        atlas.go(905)
        with mock.patch.object(bigmap, 'find_arrow', return_value=np.array([1280.0, 720.0])):
            self.assertTrue(bigmap.Mapper(atlas).add(self.page(1000, 700), 1.5, (1000, 700)))
        x, y = int(1000 * 1.5) + 700, int(700 * 1.5) + 350  # 总览正中
        self.assertEqual(atlas.current.read(x, y, 40, 40)[1].max(), 0)
        self.assertEqual(atlas.current.read(x - 1200, y, 40, 40)[1].min(), 3)

    def test_stitch_and_marks(self):
        mapper = bigmap.Mapper(Atlas())
        places = [(1300 + 90 * kind, 1050, kind) for kind in marks.KINDS]
        # 第一张没有箭头又没有位置: 定不了
        self.assertFalse(mapper.add(self.page(1500, 1000), 1.5, None))
        with mock.patch.object(bigmap, 'find_arrow', return_value=np.array([1280.0, 720.0])):
            self.assertTrue(mapper.add(self.page(1500, 1000, places), 1.5, (1500, 1000)))
        self.assertTrue(mapper.add(self.page(1700, 1040, places), 1.5, None))  # 拖开了: 靠画面接上
        np.testing.assert_allclose(mapper.shots[-1].center, (1700, 1040), atol=.7)
        found = sorted(mapper.atlas.marks, key=lambda mark: mark['x'])
        self.assertEqual([mark['kind'] for mark in found], list(marks.KINDS))
        for mark, (x, y, _) in zip(found, places):
            self.assertLess(math.hypot(mark['x'] - x, mark['y'] - y), 1.5)
        same = mapper.atlas.marks
        self.assertTrue(mapper.add(self.page(1700, 1040, places), 1.5, None))
        self.assertIs(mapper.atlas.marks, same)
        for _ in range(2):  # 少了一个: 连着两次没看到才删
            self.assertEqual(len(mapper.atlas.marks), 6)
            self.assertTrue(mapper.add(self.page(1700, 1040, places[1:]), 1.5, None))
        self.assertEqual(len(mapper.atlas.marks), 5)

    def test_marks_deleted_in_the_game_are_kept(self):
        mapper = bigmap.Mapper(Atlas())
        blank = self.page(1500, 1000)  # 假地图上碰巧像标记的地方不用
        spots = [(x, y, 1) for y in range(700, 1300, 80) for x in range(1180, 2000, 90)
                 if marks.score(blank, (x - 1500) * 1.5 + 1280, (y - 1000) * 1.5 + 720, 1) < .35]
        first, second = spots[::2], spots[1::2]

        def look(places, keep, times=2):
            for _ in range(times):
                with mock.patch.object(bigmap, 'find_arrow', return_value=np.array([2180.0, 1170.0])):  # 离标记远点
                    self.assertTrue(mapper.add(self.page(1500, 1000, places), 1.5, (2100, 1300), keep))
            return {mark['id']: mark['kept'] for mark in mapper.atlas.marks}

        seen = look(first, True)
        self.assertGreater(len(seen), 25)
        self.assertFalse(any(seen.values()))
        both = look(second, True)  # 游戏里全删了, 换成另一批
        self.assertEqual({number: kept for number, kept in both.items() if kept}, dict.fromkeys(seen, True))
        self.assertGreater(len(both), 1.8 * len(seen))
        route = Route()
        route.feed(mapper.atlas.marks, (3000, 1000), 0)
        self.assertEqual(len(route.view[0]), len(both))
        old = [mark for mark in mapper.atlas.marks if mark['kept']]
        self.assertLess(max(marks.score(mapper.atlas.current.read(int(mark['x'] * 1.5) - 60, int(mark['y'] * 1.5) - 60,
                                                                  120, 120)[0], 60, 60, 1) for mark in old), .6)
        again = look(first + second, True)  # 又打回来: 就是原来那些
        self.assertEqual((set(again), any(again.values())), (set(both), False))
        look(second, True)
        # 关掉开关: 已经留着的不动, 之后删的跟着删, 套装路线用到的除外
        picked = (both.keys() - seen.keys()).pop()
        mapper.atlas.trails = [new_trail(1, 1, [picked])]
        self.assertEqual(look([], False), dict.fromkeys({*seen, picked}, True))

    def test_rescan_keeps_what_the_player_set(self):
        mapper = bigmap.Mapper(Atlas())
        atlas, places = mapper.atlas, [(1350, 900, 1), (1500, 900, 2), (1650, 900, 3)]

        def look(shown, at=(1500, 1000), keep=False, times=2):
            for _ in range(times):
                with mock.patch.object(bigmap, 'find_arrow', return_value=np.array([2180.0, 1170.0])):
                    self.assertTrue(mapper.add(self.page(1500, 1000, shown), 1.5, (at[0] + 600, at[1] + 300), keep))
            return [(mark['kind'], mark['level'], mark['turn'], mark['kept']) for mark in atlas.marks]

        look(places)
        route = Route()
        edits = Edits(atlas, lambda: route)
        first, second, third = (mark['id'] for mark in atlas.marks)
        for step in ((UP, first), (DOWN, second), (TURN, second), (TURN, first), (DELETE, third), (PLACE, (first, 1350, 960))):
            self.assertTrue(edits.do(*step))  # 拖走的, 游戏里的图标还在老地方, 不会当成又打了一个
        mine = [(1, ABOVE, 2, False), (2, BELOW, 1, False)]
        self.assertEqual(look(places), mine)  # 删掉的游戏里还在, 不会又冒出来
        mapper.shots = []  # 重新拼图, 位置差了 7 米
        with mock.patch.object(mapper.atlas, 'similarity', return_value=(1, 1)):
            self.assertEqual(look(places, at=(1507, 1000)), mine)
        mapper.shots = []
        self.assertEqual(look(places[1:], keep=True), [(1, ABOVE, 2, True), mine[1]])  # 游戏里删了、留着的也不丢
        self.assertEqual(look(places), mine)
        self.assertEqual(look(places[:2], keep=True), mine)  # 游戏里也删了: 忘掉, 再打一个就是新的
        self.assertEqual(atlas.hidden, [])
        self.assertEqual(look(places), [*mine, (3, 0, 0, False)])
        self.assertEqual([row.get('spot', [])[:2] for row in atlas.marks], [[1350, 960], [], []])

    def test_maps_with_the_same_coordinates_stay_apart(self):
        atlas = Atlas()
        mapper = bigmap.Mapper(atlas)

        def look(places, times=2):
            for _ in range(times):
                with mock.patch.object(bigmap, 'find_arrow', return_value=np.array([2180.0, 1170.0])):
                    self.assertTrue(mapper.add(self.page(1500, 1000, places), 1.5, (2100, 1300)))

        look([(1350, 900, 1)])
        world = [dict(mark) for mark in atlas.marks]
        atlas.go(DARK)
        self.assertFalse(mapper.add(self.page(1500, 1000), 1.5, None))  # 和大世界登记过的一模一样也不拿来接
        look([(1352, 900, 1), (1600, 900, 2)])  # 差 2 米, 不是大世界那个
        look([(1600, 900, 2)])  # 黯原这个删了, 大世界的不受影响
        self.assertEqual([(mark['map'], mark['kind']) for mark in atlas.marks], [(maps.WORLD, 1), (DARK, 2)])
        self.assertEqual(atlas.marks[:1], world)
        self.assertEqual([world.map for world in atlas.worlds], [maps.WORLD, DARK])

    def test_unrelated_page_is_refused(self):
        mapper = bigmap.Mapper(Atlas())
        with mock.patch.object(bigmap, 'find_arrow', return_value=np.array([1280.0, 720.0])):
            mapper.add(self.page(1100, 700), 1.5, (1100, 700))
        self.assertFalse(mapper.add(self.page(1100, 700)[::-1], 1.5, None))
        self.assertEqual(len(mapper.shots), 1)


def mark(number, x, y, kept=False, **more):
    return new_mark(number, x, y, 1, 0, kept=kept, **more)


class StartTest(TempFolder):
    """刚启动, 水印压在很花的背景上, 数字分不清。"""

    def begin(self):
        worker = Worker(self.folder)
        worker._find_game = lambda: True
        worker._screen = mock.Mock(take=lambda box: self.pictures.get(box, np.zeros((box[3], box[2], 3), np.uint8)))
        return worker

    def watch(self, worker, seeds):
        """看几眼, 一眼一种背景。"""
        for seed in seeds:
            self.now += .1
            self.pictures[watermark.BOX] = watermark_image((12229, -3908, 275), self.now, behind=glare(seed))
            worker._step()
            if worker.position is not None:
                break
        return worker.position

    def setUp(self):
        super().setUp()
        self.now = NOW
        clock = mock.patch.object(worker_module, 'time', mock.Mock(time=lambda: self.now, perf_counter=lambda: self.now))
        clock.start()
        self.addCleanup(clock.stop)
        rng = np.random.default_rng(5)
        self.ground = cv2.GaussianBlur(rng.integers(0, 256, (1200, 1200, 3), np.uint8), (0, 0), 3)
        self.ground = cv2.normalize(self.ground, None, 0, 255, cv2.NORM_MINMAX)
        self.left, self.top = int(12229.5 * MAP_SCALE) - 600, int(-3908.5 * MAP_SCALE) - 600
        x, y = round(600 - minimap.CENTER_X), round(600 - minimap.CENTER_Y)
        self.pictures = {minimap.BOX: self.ground[y:y + minimap.SIZE[1], x:x + minimap.SIZE[0]]}

    def test_minimap_tells(self):
        for seed in (1, 3):  # 站着不动: 从头读会一直是 -3813、17229,-7508
            worker = self.begin()
            worker.atlas.worlds[0].write(self.ground, np.full((1200, 1200), 2, np.uint8), self.left, self.top)
            x, y = self.watch(worker, [seed] * 40)
            self.assertLess(math.hypot(x - 12229.5, y + 3908.5), 3, seed)
            self.assertEqual((worker.sure, worker.atlas.map, worker.source), (True, 8, worker_module.MINIMAP_SOURCE))

    def test_watermark_washed_out(self):
        """白得连日期都看不出来: 小地图在, 就把有底图的地方找一遍; 小地图不在(别的界面)就不找。"""
        for arrow, found in ((None, False), (90, True)):
            worker = self.begin()
            worker.atlas.worlds[0].write(self.ground, np.full((1200, 1200), 2, np.uint8), self.left, self.top)
            self.pictures[watermark.BOX] = np.full((44, 700, 3), 250, np.uint8)
            with mock.patch.object(minimap, 'heading', return_value=arrow):
                for _ in range(300 if found else 20):
                    self.now += .1
                    worker._step()
                    if worker.position is not None:
                        break
            self.assertEqual(worker.position is not None, found)
        self.assertLess(math.hypot(worker.position[0] - 12229.5, worker.position[1] + 3908.5), 3)
        self.assertEqual((worker.sure, worker.atlas.map, worker.source), (True, 8, worker_module.MINIMAP_SOURCE))

    def test_no_ground_to_compare(self):
        """没有底图可对: 不动就先不认; 换几次背景都读成一样才认。"""
        worker = self.begin()
        self.assertIsNone(self.watch(worker, [1] * 12))
        self.assertIsNone(self.watch(worker, [3, 6, 11, 2, 17]))
        for level in (60, 110, 160):
            self.assertIsNone(worker.position)
            self.now += .1
            self.pictures[watermark.BOX] = np.full((44, 700, 3), level, np.uint8)
            with mock.patch.object(worker._reader, 'read', return_value=None):
                worker._reader.unclear = 12229, -3908, 275
                worker._step()
        self.assertEqual(worker.position, (12229.5, -3908.5))

    def test_misread_where_nothing_is(self):
        """少读一位, 成了哪张地图都没有的地方: 小地图对得上哪里就在哪里, 之后也不会跳过去; 没有底图可对时, 一直读成这样才信。"""

        def read(position, seconds):
            for _ in range(round(seconds * 10)):
                self.now += .1
                self.pictures[watermark.BOX] = watermark_image(position, self.now)
                worker._step()
            return worker.position

        real, wrong = (12229, -3908, 275), (12229, -390, 2275)
        self.assertFalse(maps.possible(*wrong[:2]))
        worker = self.begin()
        worker.atlas.worlds[0].write(self.ground, np.full((1200, 1200), 2, np.uint8), self.left, self.top)
        for position, seconds in ((wrong, 1.5), (real, .5), (wrong, 5), (real, .5)):
            x, y = read(position, seconds)
            self.assertLess(math.hypot(x - 12229.5, y + 3908.5), 3, position)
        self.pictures[minimap.BOX] = np.full_like(self.pictures[minimap.BOX], 90)
        worker = self.begin()
        self.assertIsNone(read(wrong, 1.5))
        self.assertEqual(read(wrong, 1.5), (12229.5, -390.5))


class HeadingTest(unittest.TestCase):
    def test_reads_every_direction(self):
        """小地图的箭头转到不在整档上的角度也读得准, 1080p 放大来的(糊)也是; 没有箭头是 None。"""
        shape = cv2.imdecode(np.fromfile(minimap.ASSETS / 'arrow.png', np.uint8), cv2.IMREAD_COLOR)
        for turn in range(0, 360, 7):
            view = np.full((*minimap.SIZE[::-1], 3), 60, np.uint8)
            view[minimap.ARROW_Y:minimap.ARROW_Y + 75, minimap.ARROW_X:minimap.ARROW_X + 75] = cv2.warpAffine(
                shape, cv2.getRotationMatrix2D(minimap.PIVOT, -turn, 1), (75, 75), borderMode=cv2.BORDER_REPLICATE)
            small = cv2.resize(view, None, fx=.75, fy=.75, interpolation=cv2.INTER_AREA)
            for picture in (view, cv2.resize(small, minimap.SIZE, interpolation=cv2.INTER_CUBIC)):
                self.assertLess(abs((minimap.heading(picture) - turn + 180) % 360 - 180), 1.5, turn)
        self.assertIsNone(minimap.heading(np.full((*minimap.SIZE[::-1], 3), 60, np.uint8)))


class RouteTest(unittest.TestCase):
    def test_plan_visits_everything_once(self):
        rng = np.random.default_rng(1)
        for count in (0, 1, 5, 12, 20):
            points = [tuple(point) for point in rng.uniform(0, 1000, (count, 2))]
            self.assertEqual(sorted(plan((0, 0), points)), list(range(count)))
        self.assertEqual(plan((0, 0), [(300, 0), (100, 0), (200, 0)]), [1, 2, 0])

    def test_numbers_stay_until_marks_change(self):
        route, places = Route(), [mark(1, 100, 0), mark(2, 200, 0), mark(3, 300, 0)]
        route.feed(places, (0, 0), 0)
        self.assertEqual(route.view, ([(1, 100, 0, 0), (2, 200, 0, 0), (3, 300, 0, 0)], []))
        route.feed(places, (100 - REACH, 0), 1)
        self.assertEqual(route.view, ([(2, 200, 0, 0), (3, 300, 0, 0)], [(100, 0)]))
        self.assertEqual([route.number(mark_id) for mark_id in (1, 2, 9)], [1, 2, None])
        route.feed(places + [mark(4, 90, 60)], (90, 0), 2)
        self.assertEqual([spot[0] for spot in route.view[0]], [1, 2, 3])

    def test_fast_pass_counts_and_far_marks_do_not(self):
        route, places = Route(), [mark(1, 25, 5), mark(2, 9000, 0)]
        route.feed(places, (0, 0), 0)
        self.assertEqual(route.view[0], [(1, 25, 5, 0)])
        route.feed(places, (55, 0), .5)
        self.assertEqual(route.reached, {1})
        route.feed(places, (4500, 4000), 9)
        self.assertIsNone(route.view)

    def test_restart_from_the_nearest(self):
        # 从 (0, 0) 走最短是先去左边再一路向右; 重新规划要从最近的 (100, 0) 走起
        route, places = Route(), [mark(1, 100, 0), mark(2, -120, 0), mark(3, 500, 0)]
        route.feed(places, (0, 0), 0)
        self.assertEqual([spot[1] for spot in route.view[0]], [-120, 100, 500])
        route.feed(places, (-120, 0), 9)
        route.feed(places, (0, 0), 19)
        self.assertEqual(route.view[1], [(-120, 0)])
        route.restart()
        route.feed(places, (0, 0), 20)
        self.assertEqual((route.view[0][0], len(route.view[0]), route.view[1]), ((1, 100, 0, 0), 3, []))
        order = route.view[0]
        route.feed(places, (-60, 0), 30)  # 走动不会再换先后
        self.assertEqual(route.view[0], order)
        route.feed(places, (100, 0), 40)
        self.assertEqual(route.view, (order[1:], [(100, 0)]))


    def test_the_players_order(self):
        def numbers():
            return {x: number for number, x, _, _ in route.view[0]}

        places = [mark(n, 100 * n, 0) for n in range(1, 6)]
        route, edits_atlas = Route(), Atlas()
        edits_atlas.marks = places
        edits = Edits(edits_atlas, lambda: route)
        for number in (4, 2):
            edits.do(TURN, number)
        route.feed(edits_atlas.marks, (0, 0), 0)
        self.assertEqual(numbers(), {400: 1, 200: 2, 100: 3, 300: 4, 500: 5})  # 没排的从 200 那里接着走
        route.feed(edits_atlas.marks, (400, 0), 9)
        self.assertEqual(numbers(), {200: 2, 100: 3, 300: 4, 500: 5})
        edits_atlas.marks = edits_atlas.marks + [mark(6, 250, 0)]  # 又打了一个: 手动排的序号不变
        route.feed(edits_atlas.marks, (400, 0), 9.1)
        self.assertEqual((numbers()[200], len(numbers())), (2, 5))
        route.restart()  # 重新规划: 从 1 号重来, 先后还是他排的
        route.feed(edits_atlas.marks, (0, 100), 20)
        self.assertEqual([numbers()[x] for x in (400, 200)], [1, 2])
        self.assertTrue(edits.do(AUTO, [mark['id'] for mark in edits_atlas.marks]))
        route.feed(edits_atlas.marks, (0, 100), 21)
        self.assertEqual(numbers(), {100: 1, 200: 2, 250: 3, 300: 4, 400: 5, 500: 6})


class EditsTest(unittest.TestCase):
    def setUp(self):
        self.atlas, self.route = Atlas(), Route()
        self.atlas.marks = [mark(1, 0, 0), mark(2, 100, 0), mark(3, 200, 0, kept=True)]
        self.edits = Edits(self.atlas, lambda: self.route)

    def shown(self):
        return [(mark['id'], mark['level'], mark['turn']) for mark in self.atlas.marks]

    def test_each_step_can_be_undone(self):
        seen, steps = [self.shown()], ((UP, 1), (DOWN, 1), (FLAT, 1), (TURN, 2), (TURN, 1), (TURN, 2), (DELETE, 1),
                                       (DELETE, 3), (TURN, 2), (AUTO, [2]))
        for step in steps:
            self.assertTrue(self.edits.do(*step), step)
            seen.append(self.shown())
        self.assertEqual(seen[1:], [
            [(1, ABOVE, 0), (2, 0, 0), (3, 0, 0)], [(1, BELOW, 0), (2, 0, 0), (3, 0, 0)],
            [(1, 0, 0), (2, 0, 0), (3, 0, 0)], [(1, 0, 0), (2, 0, 1), (3, 0, 0)], [(1, 0, 2), (2, 0, 1), (3, 0, 0)],
            [(1, 0, 2), (2, 0, 0), (3, 0, 0)],  # 再点一下就不排了
            [(2, 0, 0), (3, 0, 0)], [(2, 0, 0)], [(2, 0, 1)], [(2, 0, 0)]])
        self.assertEqual([mark['id'] for mark in self.atlas.hidden], [1])  # 游戏里早没了的不用记
        for before in seen[-2::-1]:
            self.assertTrue(self.edits.do(UNDO))
            self.assertEqual(self.shown(), before)
        self.assertEqual((self.atlas.hidden, self.edits.can_undo, self.edits.do(UNDO)), ([], False, False))

    def test_nothing_to_do(self):
        for step in ((FLAT, 1), (AUTO, [1, 2]), (AUTO, []), (UP, 99)):
            self.assertFalse(self.edits.do(*step), step)
        self.assertFalse(self.edits.can_undo)
        self.edits.do(UP, 1)
        self.edits.do(BEGIN)
        self.assertFalse(self.edits.can_undo)

    def test_reached_marks_can_be_visited_again(self):
        self.edits.do(TURN, 2)
        self.route.reached = {1, 2}
        self.edits.do(TURN, 2)
        self.edits.do(TURN, 1)
        self.assertEqual((self.shown()[:2], self.route.reached), ([(1, 0, 2), (2, 0, 1)], set()))
        self.edits.do(UNDO)
        self.edits.do(UNDO)
        self.assertEqual(self.route.reached, {1, 2})


class TrailTest(TempFolder):
    """按套装分的路线: 标记共用一份, 每条只记走哪些、先后。"""

    def setUp(self):
        super().setUp()
        self.atlas, self.routes = Atlas(), {}
        self.atlas.marks = [mark(n, 100 * n, 0, level=BELOW if n == 2 else 0, turn=1 if n == 4 else 0) for n in range(1, 6)]
        self.atlas.last_id = 5
        self.edits = Edits(self.atlas, lambda: self.routes.setdefault(self.atlas.trail, Route()))

    def stops(self):
        return {(trail['set'], trail['imported']): trail['stops'] for trail in self.atlas.trails}

    def make(self, set_id, *stops):
        self.edits.do(ADD, set_id)
        for stop in stops:
            self.edits.do(TURN, stop)
        return self.atlas.trail

    def test_the_catalogue(self):
        self.assertEqual((len(SETS), SETS[1], SETS[40]), (39, '凝夜白霜', '心怀明日之誓'))
        for set_id in SETS:
            icon = QImage(str(bigmap.ASSETS / 'sets' / f'{set_id}.png'))
            self.assertEqual((icon.width(), icon.height(), icon.hasAlphaChannel()), (76, 76, True), set_id)

    def test_one_route_on_several_maps(self):
        dark = [mark(6, 200, 3, map=DARK, level=ABOVE), mark(7, 900, 0, map=DARK)]
        self.atlas.marks, self.atlas.last_id = [dark[0], *self.atlas.marks, dark[1]], 7
        number, path = self.make(1, 7, 2, 6), self.folder / '路线.json'
        row, = trails.listing(self.atlas)
        self.assertEqual((row['count'], row['maps']), (3, [[maps.WORLD, 1], [DARK, 2]]))
        self.assertEqual([trails.where(places) for places in ([], [[8, 3]], [[DARK, 2]], row['maps'])],
                         ['', '', '都在黯原', '大世界 1, 黯原 2'])
        write_file(self.atlas, number, path)
        data = read_file(path)
        self.assertEqual([(point[0], point[4]) for point in data['points']], [(900, DARK), (200, 8), (200, DARK)])
        other = Atlas()  # 对方只有大世界那个: 黯原同一个坐标的不能当成它
        other.marks, other.last_id = [mark(3, 201, 0)], 3
        trails.change(other, IMPORT, data)
        self.assertEqual((other.walking['stops'], [(row['id'], row['map']) for row in other.marks]),
                         ([4, 3, 5], [(3, 8), (4, DARK), (5, DARK)]))
        # 整批套用: 一张地图接一张
        trails.change(self.atlas, FILL, [2, False])
        of = {row['id']: row['map'] for row in self.atlas.marks}
        self.assertEqual([of[stop] for stop in self.atlas.walking['stops']], [8] * 5 + [DARK] * 2)
        # 以前导出的没写地图
        content = json.loads(path.read_text(encoding='utf-8'))
        for point in content['points']:
            del point['map']
        path.write_text(json.dumps(content), encoding='utf-8')
        self.assertEqual({point[4] for point in read_file(path)['points']}, {maps.WORLD})
        content['points'][0]['map'] = 99999
        path.write_text(json.dumps(content), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '还没有的地图'):
            read_file(path)

    def test_only_picked_marks_in_the_order_picked(self):
        marks_before = self.atlas.marks
        frost = self.make(1, 3, 1, 5)
        fire = self.make(2, 5, 2)
        self.assertEqual(self.stops(), {(1, False): [3, 1, 5], (2, False): [5, 2]})
        self.assertIs(self.atlas.marks, marks_before)  # 标记和「全部标记」的先后都没动
        self.edits.do(TURN, 5)
        self.assertEqual(self.stops()[2, False], [2])
        self.edits.do(USE, frost)
        self.edits.do(UNDO)  # 撤回的是上一步标的, 换路线不算一步
        self.assertEqual((self.atlas.trail, self.stops()[2, False]), (fire, [5, 2]))
        self.edits.do(USE, frost)
        self.edits.do(DELETE, 5)  # 删标记: 所有路线里都没了
        self.assertEqual(self.stops(), {(1, False): [3, 1], (2, False): [2]})
        self.edits.do(UNDO)
        self.assertEqual((self.stops()[1, False], len(self.atlas.marks)), ([3, 1, 5], 5))
        self.edits.do(USE, ALL)
        self.assertIsNone(self.atlas.walking)

    def test_empty_ones_go_away(self):
        self.make(1)
        self.assertEqual(self.stops(), {(1, False): []})
        self.make(2, 1)
        self.edits.do(TURN, 1)
        self.edits.do(USE, 99)  # 没有这条
        self.assertEqual(self.stops(), {(2, False): []})
        self.edits.do(USE, ALL)
        self.assertEqual(self.stops(), {})

    def test_sort_by_distance(self):
        self.make(1, 1, 3, 5, 2, 4)
        self.assertTrue(self.edits.do(AUTO, [1, 3, 5, 2, 4]))
        self.assertEqual(self.stops()[1, False], [1, 2, 3, 4, 5])
        self.assertFalse(self.edits.do(AUTO, self.stops()[1, False]))
        self.assertEqual([mark['turn'] for mark in self.atlas.marks], [0, 0, 0, 1, 0])

    def test_sort_starts_from_the_nearest_to_the_player(self):
        """自动排: 到过的留在前面, 没到过的从离角色最近的走起; 不知道角色在哪就第一个不动。"""
        self.make(1, 1, 3, 5, 2, 4)
        place = [430, 0]
        self.edits = Edits(self.atlas, lambda: self.routes.setdefault(self.atlas.trail, Route()), None, lambda: place)
        self.assertTrue(self.edits.do(AUTO, [1, 3, 5, 2, 4]))
        self.assertEqual(self.stops()[1, False], [4, 5, 3, 2, 1])
        self.edits.do(UNDO)
        self.assertEqual(self.stops()[1, False], [1, 3, 5, 2, 4])
        self.routes[self.atlas.trail].reached = {1, 3}
        self.edits.do(AUTO, [1, 3, 5, 2, 4])
        self.assertEqual(self.stops()[1, False], [1, 3, 4, 5, 2])
        self.edits.do(UNDO)
        self.edits.do(AUTO, [5, 2, 4])  # 只排这一片, 别处的位置不动
        self.assertEqual(self.stops()[1, False], [1, 3, 4, 5, 2])
        self.edits.do(UNDO)
        place = None
        self.edits.do(AUTO, [1, 3, 5, 2, 4])
        self.assertEqual(self.stops()[1, False], [1, 3, 5, 4, 2])

    def test_give_all_marks_to_a_set(self):
        marks_before = self.atlas.marks
        self.routes[ALL] = Route()
        self.routes[ALL].feed(self.atlas.marks, (0, 0), 0)
        shown = [number for number in self.routes[ALL].order]
        self.edits = Edits(self.atlas, lambda: self.routes.setdefault(self.atlas.trail, Route(only=True)), self.routes)
        self.edits.do(ADD, 39)
        self.assertTrue(self.edits.do(FILL, [39, False]))
        self.assertEqual(self.stops(), {(39, False): shown})  # 先后照「全部标记」现在的
        self.assertEqual((shown[0], sorted(shown)), (4, [1, 2, 3, 4, 5]))
        self.assertIs(self.atlas.marks, marks_before)  # 高低、「全部标记」都没动
        self.edits.do(UNDO)
        self.assertEqual(self.stops(), {(39, False): []})
        self.edits.do(TURN, 3)
        self.assertFalse(self.edits.do(FILL, [39, False]))  # 已经有点了, 没说换就不换
        self.assertEqual(self.stops(), {(39, False): [3]})
        old = self.atlas.trail
        self.assertTrue(self.edits.do(FILL, [39, True]))
        self.assertEqual((self.stops(), self.atlas.trail != old), ({(39, False): shown}, True))
        self.edits.do(USE, ALL)
        self.assertIs(self.atlas.marks, marks_before)
        trails.change(self.atlas, IMPORT, {'set': 6, 'points': [[100, 0, 1, 0, 8]]})
        self.assertTrue(self.edits.do(FILL, [6, False]))  # 导入的留着, 另外一条
        self.assertEqual((self.stops()[6, True], self.stops()[6, False]), ([1], shown))
        for bad in ([ALL, True], [99, True]):
            self.assertFalse(self.edits.do(FILL, bad))
        self.assertFalse(trails.change(Atlas(), FILL, [1, False]))  # 一个标记都没有

    def test_several_sets_walked_together(self):
        """多选: 点合在一起, 从离角色最近的走起, 各条自己的先后不动; 去掉到只剩一条就是它自己。"""
        frost, fire, gale = self.make(1, 5, 2), self.make(2, 3, 2), self.make(3)
        self.edits = Edits(self.atlas, lambda: self.routes.setdefault(self.atlas.trail, Route(only=True)), None, lambda: (320, 0))
        before = self.stops()
        self.assertFalse(self.edits.do(PICK, gale))  # 还没有点的不能一起走
        self.edits.do(USE, frost)
        self.assertTrue(self.edits.do(PICK, fire))
        self.assertEqual((self.atlas.trail, trails.picked(self.atlas), self.atlas.walking['stops']), (MIX, [frost, fire], [3, 2, 5]))
        self.assertEqual(trails.mixed(self.atlas), {'of': [frost, fire], 'count': 3, 'maps': [[8, 3]]})
        self.assertEqual({key: self.stops()[key] for key in ((1, False), (2, False))},
                         {key: before[key] for key in ((1, False), (2, False))})
        self.assertFalse(self.edits.do(TURN, 1))  # 说不清算哪一套
        self.atlas.save(self.folder / 'map')
        again = Atlas(self.folder / 'map')
        self.assertEqual((again.trail, again.mix, again.trails), (MIX, self.atlas.mix, self.atlas.trails))
        self.routes[MIX].reached = {3}
        third = self.make(4, 4, 1)
        self.edits.do(USE, frost)
        for number in (fire, third):
            self.edits.do(PICK, number)
        self.assertEqual((self.routes[MIX].reached, self.atlas.mix['stops'][0], sorted(self.atlas.mix['stops'])), (set(), 3, [1, 2, 3, 4, 5]))  # 上回一起走时到过的不算
        self.routes[MIX].reached = {3, 5}
        self.assertTrue(self.edits.do(AUTO, self.atlas.mix['stops']))
        self.assertEqual(self.atlas.mix['stops'], [3, 5, 4, 2, 1])
        self.edits.do(PICK, frost)
        self.assertEqual((self.atlas.mix['of'], sorted(self.atlas.mix['stops']), self.routes[MIX].reached), ([fire, third], [1, 2, 3, 4], {3, 5}))
        self.edits.do(DELETE, 4)  # 删标记: 合起来的里面也没了
        self.assertEqual((sorted(self.atlas.mix['stops']), self.stops()[4, False]), ([1, 2, 3], [1]))
        self.edits.do(DELETE, 1)  # 第三条空了, 只剩一条
        self.assertEqual((self.atlas.trail, self.atlas.mix), (fire, None))
        self.edits.do(UNDO)
        self.assertEqual((self.atlas.trail, self.atlas.mix['of']), (MIX, [fire, third]))
        self.edits.do(PICK, third)
        self.assertEqual((self.atlas.trail, self.atlas.mix, self.stops()[2, False]), (fire, None, [3, 2]))
        self.assertIn(3, self.routes[fire].reached)  # 一起走时到过的还算
        self.edits.do(PICK, fire)
        self.assertEqual((self.atlas.trail, self.atlas.walking), (ALL, None))

    def test_a_broken_mix_falls_back(self):
        one, two = self.make(1, 5, 1), self.make(2, 3, 1)
        self.edits.do(PICK, one)
        folder = self.folder / 'map'
        self.atlas.save(folder)
        saved = json.loads((folder / 'routes.json').read_text(encoding='utf-8'))
        for mix, trail, stops in (({'of': [two, one], 'stops': [1]}, MIX, [1, 3, 5]), ({'of': [two, 99], 'stops': [1]}, two, [3, 1]),
                                  ({'of': 7}, ALL, None), (None, ALL, None)):
            (folder / 'routes.json').write_text(json.dumps({**saved, 'mix': mix}), encoding='utf-8')
            again = Atlas(folder)
            self.assertEqual((again.trail, again.walking and again.walking['stops'], len(again.trails)), (trail, stops, 2))

    def test_builtin_files(self):
        NO_BUILTIN.stop()
        self.addCleanup(NO_BUILTIN.start)
        found = trails.builtin()
        self.assertEqual({key: (SETS[data['set']], len(data['points'])) for key, data in found.items()}, {
            '27': ('长路启航之星', 56), '27_28': ('长路启航之星', 112), '28': ('斑驳粉饰之沫', 220), '30': ('雪落无声之愿', 300),
            '34': ('清邪荡煞之心', 90), '36': ('衔梦照世之心', 69), '38': ('茜染怀想之花', 55), '39': ('血棘权欲之路', 170)})
        self.assertTrue(all(key.split('_')[0] == str(data['set']) for key, data in found.items()))
        atlas = Atlas()
        self.assertTrue(trails.add_builtin(atlas))
        self.assertEqual((len(atlas.trails), atlas.trail, atlas.mine), (8, ALL, []))  # 新玩家: 都有, 「全部标记」还是空的
        self.assertFalse(trails.add_builtin(atlas))

    def test_builtin_routes(self):
        def data(*xs, edition=1, note=''):
            return {'set': 6, 'points': [[x, 0, 1, 0, 8] for x in xs], 'edition': edition, 'note': note}

        def carry(**found):
            patch = mock.patch.object(trails, 'builtin', lambda: found)
            patch.start()
            self.addCleanup(patch.stop)

        def places():
            marks = {row['id']: row['x'] for row in self.atlas.marks}
            return {trail.get('builtin', {}).get('key'): [marks[stop] for stop in trail['stops']] for trail in self.atlas.trails}

        carry(a=data(103, 900, 1000, note='早上刷'), b=data(1000, 2000))
        imported = {'set': 6, 'points': [[1000, 0, 1, 0, 8], [103, 0, 1, 0, 8], [900, 0, 1, 0, 8]]}
        trails.change(self.atlas, IMPORT, imported)  # 以前自己导入过、还重新排过的
        one = self.atlas.trail
        self.assertTrue(trails.add_builtin(self.atlas))
        self.assertEqual((self.atlas.trail, places()), (one, {'a': [1000, 100, 900], 'b': [1000, 2000]}))
        first, second = trails.listing(self.atlas)
        self.assertEqual((first['builtin'], first['edited'], second['edited'], trails.source(first)), ('早上刷', True, False, '预装'))
        self.assertEqual([row['id'] for row in self.atlas.mine], [1, 2, 3, 4, 5])
        self.assertTrue(self.edits.do(RESET, one))
        self.assertFalse(self.edits.do(RESET, one))
        self.assertEqual(places()['a'], [100, 900, 1000])
        two = second['id']
        self.edits.do(PICK, two)
        self.edits.do(DELETE, next(row['id'] for row in self.atlas.marks if row['x'] == 2000))
        self.assertEqual(len(self.atlas.mix['stops']), 3)
        self.atlas.save(self.folder / 'map')
        self.atlas = Atlas(self.folder / 'map')
        self.assertFalse(trails.add_builtin(self.atlas))
        self.assertTrue(trails.change(self.atlas, RESET, two))  # 删掉的标记也回来, 一起走的那条跟着变
        self.assertEqual((places()['b'], len(self.atlas.mix['stops']), self.atlas.mix['of']), ([1000, 2000], 4, [one, two]))
        trails.change(self.atlas, USE, two)
        self.edits = Edits(self.atlas, lambda: self.routes.setdefault(self.atlas.trail, Route()))
        self.edits.do(TURN, 5)
        carry(a=data(103, 950, edition=2), b=data(7000, edition=2))  # 新版换了内容: 没改过的跟着换, 改过的留着
        self.assertTrue(trails.add_builtin(self.atlas))
        self.assertEqual((places(), {trail['id'] for trail in self.atlas.trails}), ({'a': [100, 950], 'b': [1000, 2000, 500]}, {one, two}))
        self.assertFalse(any(row['x'] == 900 for row in self.atlas.marks))  # 用不到的不留
        self.edits.do(RESET, two)
        self.assertEqual(places()['b'], [7000])
        carry(a=data(103, 950, edition=2))  # 以后不带了: 当成导入的
        trails.add_builtin(self.atlas)
        self.assertEqual([trails.source(row) for row in trails.listing(self.atlas)], ['预装', '导入'])

    def test_a_deleted_builtin_route_stays_deleted(self):
        found = {key: {'set': 6, 'points': [[x, 0, 1, 0, 8] for x in xs], 'edition': 1, 'note': ''}
                 for key, xs in {'a': (7000, 7100), 'b': (8000,)}.items()}
        patch = mock.patch.object(trails, 'builtin', lambda: found)
        patch.start()
        self.addCleanup(patch.stop)

        def restart():
            self.atlas.save(self.folder / 'map')
            self.atlas = Atlas(self.folder / 'map')
            changed = trails.add_builtin(self.atlas)
            return changed, [trail.get('builtin', {}).get('key') for trail in self.atlas.trails]

        trails.add_builtin(self.atlas)
        one, two = (trail['id'] for trail in self.atlas.trails)
        trails.change(self.atlas, IMPORT, {'set': 6, 'points': [[9000, 0, 1, 0, 8]]})
        trails.change(self.atlas, REMOVE, self.atlas.trail)
        self.assertEqual(self.atlas.gone, [])  # 不是预装的不用记
        self.assertTrue(self.edits.do(REMOVE, one))
        self.assertEqual(len(self.atlas.marks), 6)  # 替它补的标记也去掉
        found['a'] = {**found['a'], 'edition': 2}  # 新版换了内容也不再装
        self.assertEqual(restart(), (False, ['b']))
        trails.change(self.atlas, IMPORT, found['a'])  # 自己导入回来
        self.assertEqual(restart(), (True, ['b', 'a']))
        self.assertEqual(self.atlas.gone, [])
        for trail in self.atlas.trails:
            trails.change(self.atlas, REMOVE, trail['id'])
        self.assertEqual(restart(), (False, []))
        self.atlas = clear_folder(self.folder / 'map', self.atlas)  # 清空底图和标记, 也还记得删过
        self.assertEqual((sorted(self.atlas.gone), sorted(Atlas(self.folder / 'map').gone)), (['a', 'b'], ['a', 'b']))

    def test_a_mark_deleted_in_the_game_is_no_longer_his(self):
        """自带、导入的路线要用, 所以留着, 但「全部标记」里不该还有它; 自己的路线用着的还是他的。"""
        trails.change(self.atlas, IMPORT, {'set': 6, 'points': [[100, 0, 1, 0, 8], [200, 0, 1, 0, 8], [500, 0, 1, 0, 8]]})
        self.make(1, 2)
        for row in self.atlas.marks:
            row['kept'] = row['id'] in (1, 2)
        self.atlas.disown([1, 2])
        self.assertEqual([row['id'] for row in self.atlas.mine], [2, 3, 4, 5])
        self.assertEqual(self.stops()[6, True], [1, 2, 5])

    def test_all_marks_leaves_out_what_an_import_added(self):
        """「全部标记」只算玩家自己标的; 导入时补上的, 在游戏里也标了、或者他给排了先后, 才算他的。"""
        data = {'set': 6, 'points': [[100, 0, 1, 0, 8], [5000, 0, 1, 0, 8], [6000, 0, 1, 0, 8], [7000, 0, 1, 0, DARK]]}
        trails.change(self.atlas, IMPORT, data)
        self.assertEqual((self.stops()[6, True], len(self.atlas.marks)), ([1, 6, 7, 8], 8))
        self.assertEqual([row['id'] for row in self.atlas.shown], [1, 6, 7])
        own = [1, 2, 3, 4, 5]
        self.assertEqual([row['id'] for row in self.atlas.mine], own)
        self.assertIs(self.atlas.mine, self.atlas.mine)
        trails.change(self.atlas, FILL, [7, False])  # 整批套用的也只有自己的
        self.assertEqual(sorted(self.stops()[7, False]), own)
        trails.change(self.atlas, USE, ALL)
        self.assertEqual([row['id'] for row in self.atlas.shown], own)
        write_file(self.atlas, ALL, self.folder / '全部.json')
        self.assertEqual(len(read_file(self.folder / '全部.json')['points']), 5)
        self.atlas.marks[5]['kept'] = False  # 他在游戏里同一个地方也标了
        self.edits.do(TURN, 7)
        self.assertEqual([row['id'] for row in self.atlas.mine], own + [6, 7])

    def test_give_all_marks_without_a_known_order(self):
        self.atlas.marks = [*self.atlas.marks, mark(6, 9000, 0), mark(7, 9100, 0)]  # 另一片
        trails.change(self.atlas, FILL, [1, False], [5, 1])
        stops = self.stops()[1, False]
        self.assertEqual((sorted(stops), [n for n in stops if n < 6]), ([1, 2, 3, 4, 5, 6, 7], [4, 5, 1, 2, 3]))

    def test_remembered_after_a_restart(self):
        self.make(1, 3, 1)
        fire = self.make(2, 5, 2)
        self.atlas.save(self.folder)
        again = Atlas(self.folder)
        self.assertEqual((again.trails, again.trail, again.marks), (self.atlas.trails, fire, self.atlas.marks))
        (self.folder / 'marks.json').write_text(json.dumps([row for row in self.atlas.marks if row['id'] != 5]))
        self.assertEqual(Atlas(self.folder).trails[1]['stops'], [2])  # 标记没了的去掉
        (self.folder / 'routes.json').write_text('[]')
        self.assertEqual((Atlas(self.folder).trails, Atlas(self.folder).trail), ([], ALL))

    def test_old_files_become_all_marks(self):
        self.atlas.save(self.folder)
        (self.folder / 'routes.json').unlink()
        again = Atlas(self.folder)
        self.assertEqual((again.marks, again.trails, again.trail), (self.atlas.marks, [], ALL))

    def test_clear_leaves_trails_and_their_marks(self):
        folder = self.folder / 'map'
        self.make(1, 4, 2)
        WorldTest.paint(self.atlas.current, 0, 0, 40)
        self.atlas.save(folder)
        self.assertEqual(clear_folder(folder, self.atlas).tiles, 0)
        again = Atlas(folder)
        self.assertEqual((again.tiles, again.trails, again.trail), (0, self.atlas.trails, self.atlas.trail))
        self.assertEqual([(row['id'], row['level'], row['turn'], row['kept']) for row in again.marks],
                         [(2, BELOW, 0, True), (4, 0, 0, True)])
        self.assertEqual(len(Atlas(self.folder / 'map_清空前').marks), 5)
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ['map', 'map_清空前'])
        with mock.patch('src.coco.mapoverlay.world.set_aside', side_effect=PermissionError):
            self.assertRaises(OSError, clear_folder, folder, again)
        self.assertEqual((len(Atlas(folder).marks), len(list(self.folder.iterdir()))), (2, 2))

    def test_clear_rolls_back_if_windows_blocks_replacement(self):
        folder = self.folder / 'map'
        self.make(1, 4, 2)
        self.atlas.save(folder)
        rename = os.rename

        def lock_new_folder(source, dest):
            if Path(source).name.startswith('map_清空中_'):
                raise PermissionError('locked')
            rename(source, dest)

        with mock.patch('src.coco.mapoverlay.world.os.rename', side_effect=lock_new_folder):
            self.assertRaises(PermissionError, clear_folder, folder, self.atlas)
        restored = Atlas(folder)
        self.assertEqual((restored.trails, restored.marks), (self.atlas.trails, self.atlas.marks))
        self.assertEqual(list(self.folder.iterdir()), [folder])

    def test_export_and_import(self):
        frost, path = self.make(1, 3, 2, 5), self.folder / '路线.json'
        write_file(self.atlas, frost, path)
        content = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual((content.keys(), content['set']), ({'coco_map_route', 'set', 'points'}, '凝夜白霜'))
        self.assertEqual(content['points'][1], {'x': 200.0, 'y': 0.0, 'kind': 1, 'level': BELOW, 'map': maps.WORLD})
        self.assertTrue(all(point.keys() == {'x', 'y', 'kind', 'level', 'map'} for point in content['points']))
        # 对方有一个位置差几米的(标了地上)、有自己的同一套路线; 另外两个没有
        other = Atlas()
        other.marks, other.last_id = [mark(7, 203, 4, level=ABOVE), mark(8, 900, 0)], 8
        mine = Edits(other, lambda: self.routes.setdefault(other.trail, Route()))
        mine.do(ADD, 1)
        mine.do(TURN, 8)
        before = other.marks, dict(other.walking)
        self.assertTrue(trails.change(other, IMPORT, read_file(path)))
        self.assertEqual(other.marks[:2], before[0])  # 对方的标记原样
        self.assertEqual(other.trails[0], before[1])  # 对方的路线原样
        self.assertEqual((other.walking['stops'], other.walking['imported']), ([9, 7, 10], True))
        self.assertEqual([(row['x'], row['kept'], row['level']) for row in other.marks[2:]], [(300, True, 0), (500, True, 0)])
        trails.change(other, IMPORT, read_file(path))  # 又导入一次: 多一条, 标记不重复
        self.assertEqual((len(other.trails), len(other.marks)), (3, 4))
        first, second = (trail['id'] for trail in other.trails[1:])
        trails.change(other, REMOVE, first)
        self.assertEqual(len(other.marks), 4)  # 补上的那条还在用
        trails.change(other, REMOVE, second)
        self.assertEqual((other.marks, other.trails, other.trail), (before[0], [before[1]], ALL))

    def test_author_and_version(self):
        frost, path = self.make(1, 3, 2), self.folder / '路线.json'
        write_file(self.atlas, frost, path, ' 楽山\n', 'v1.0')
        content = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual((content['author'], content['version']), ('楽山', '1.0'))
        other = Atlas()
        self.assertFalse(trails.have(other, read_file(path)))
        trails.change(other, IMPORT, read_file(path))
        self.assertTrue(trails.have(other, read_file(path)))
        other.save(self.folder / 'map')  # 重启后还记得
        other = Atlas(self.folder / 'map')
        self.assertEqual([(row['author'], row['version']) for row in trails.listing(other)], [('楽山', '1.0')])
        write_file(other, other.trail, path)  # 不改就照原来的
        self.assertEqual((read_file(path)['author'], read_file(path)['version']), ('楽山', '1.0'))
        write_file(other, other.trail, path, '', '')
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')).keys(), {'coco_map_route', 'set', 'points'})
        trails.change(other, IMPORT, read_file(path))  # 以前导出的没有这两项
        self.assertNotIn('author', other.walking)

    def test_remember_author_and_version(self):
        frost, path = self.make(1, 3, 2), self.folder / '路线.json'
        self.assertTrue(self.edits.do(trails.SIGN, [frost, '楽山', '1.1']))
        self.assertFalse(self.edits.do(trails.SIGN, [frost, '楽山', '1.1']))
        self.assertFalse(self.edits.do(trails.SIGN, [99, '楽山', '1.1']))
        self.assertEqual((self.atlas.trail, self.atlas.walking['stops']), (frost, [3, 2]))
        self.atlas.save(self.folder / 'map')
        write_file(Atlas(self.folder / 'map'), frost, path)
        self.assertEqual((read_file(path)['author'], read_file(path)['version']), ('楽山', '1.1'))
        self.assertEqual(trails.points(self.atlas, frost), read_file(path)['points'])
        with self.assertRaisesRegex(ValueError, '删掉'):  # 开着窗口的时候在游戏里删了, 别导出成全部标记
            trails.write_file(self.atlas, 99, path)

    def test_odd_author_and_version(self):
        for text, version in (('1.0', '1.0'), ('V1.2.3', '1.2.3'), ('1', ''), ('1.0.0.0', ''), ('1.0\n', '1.0'), ('最新', ''), ('１.０', ''),
                              ('1.1234', ''), (1.0, ''), (None, '')):
            self.assertEqual(trails.clean_version(text), version, text)
        self.assertEqual(trails.one_line('<img src=x>\u202e甲' + '长' * 30, 20), 'img src=x 甲' + '长' * 9)
        path = self.folder / '怪.json'
        for odd in (5, ['x'], None, {}):
            path.write_text(json.dumps({'coco_map_route': 1, 'set': '凝夜白霜', 'author': odd, 'version': odd,
                                        'points': [{'x': 1, 'y': 2, 'kind': 1, 'level': 0}]}), encoding='utf-8')
            self.assertEqual((read_file(path)['author'], read_file(path)['version']), ('', ''))

    def test_measured_spots_travel_along(self):
        """实地记过的跟着导出、导入; 没记过的文件和以前一模一样, 以前的文件照读; 写得不对的只丢这一项。"""
        frost, path = self.make(1, 3, 2), self.folder / '路线.json'
        write_file(self.atlas, frost, path)
        self.assertNotIn('spot', path.read_text(encoding='utf-8'))
        self.assertNotIn('spots', read_file(path))
        self.edits.measure(2, [203.4, -1.2, 45.6])
        write_file(self.atlas, frost, path)
        data = read_file(path)
        self.assertEqual((data['points'], data['spots']), ([[300, 0, 1, 0, 8], [200, 0, 1, BELOW, 8]], [None, [203.4, -1.2, 45.6]]))
        other = Atlas()
        other.marks, other.last_id = [mark(1, 301, 0, spot=[305, 5, 6]), mark(2, 199, 0)], 2
        trails.change(other, IMPORT, {**data, 'spots': [[1., 2., 3.], data['spots'][1]]})
        self.assertEqual([row['spot'] for row in other.marks], [[305, 5, 6], [203.4, -1.2, 45.6]])  # 自己记过的不动
        other.save(self.folder / 'map')
        self.assertEqual([row['spot'] for row in Atlas(self.folder / 'map').marks], [[305, 5, 6], [203.4, -1.2, 45.6]])
        content = json.loads(path.read_text(encoding='utf-8'))
        for bad in ('203,1,45', [203, 1], [203, None, 1], [203, 1, float('nan')], [203, 1, True], [900, 0, 45], None):
            content['points'][1]['spot'] = bad
            path.write_text(json.dumps(content), encoding='utf-8')
            self.assertNotIn('spots', read_file(path), bad)

    def test_dragged_marks_travel_along(self):
        """拖过的也跟着导出, 不知道多高也行; 拖得很远, 文件里就当点本来标在那里。"""
        frost, path = self.make(1, 3, 2), self.folder / '路线.json'
        with mock.patch.object(heights, 'level', lambda *_: None):
            for step in ((3, 310, 8), (2, 200, 500)):
                self.assertTrue(self.edits.do(PLACE, step))
        write_file(self.atlas, frost, path)
        data = read_file(path)
        self.assertEqual((data['points'], data['spots']), ([[300, 0, 1, 0, 8], [200, 500, 1, BELOW, 8]], [[310, 8, None], [200, 500, None]]))
        self.assertEqual(trails.points(self.atlas, frost)[1][:2], [200, 0])  # 自己这里还认得出是哪个标记
        self.atlas.save(self.folder / 'map')
        self.assertEqual(Atlas(self.folder / 'map').marks, self.atlas.marks)

    def test_measured_spots_in_a_builtin_route(self):
        """预装的路线上实地记过: 算玩家改过的(能传到工坊), 换新版、恢复原样都留着。"""
        found = {'a': {'set': 6, 'points': [[x, 0, 1, 0, 8] for x in (7000, 7100)], 'edition': 1, 'note': ''}}
        with mock.patch.object(trails, 'builtin', lambda: found):
            trails.add_builtin(self.atlas)
            number = self.atlas.trails[0]['id']
            stops = self.atlas.trails[0]['stops']
            self.assertTrue(trails.untouched(self.atlas, number))
            self.edits.measure(stops[1], [7103, 2, 9])
            self.assertFalse(trails.untouched(self.atlas, number))
            found['a'] = {**found['a'], 'points': [[x, 0, 1, 0, 8] for x in (7300, 7102)], 'edition': 2}
            self.assertTrue(trails.add_builtin(self.atlas))
            marks = {row['id']: row for row in self.atlas.marks}
            self.assertEqual([marks[stop].get('spot') for stop in self.atlas.trails[0]['stops']], [None, [7103, 2, 9]])

    def test_export_everything(self):
        path = self.folder / '全部.json'
        write_file(self.atlas, ALL, path)
        data = read_file(path)
        self.assertEqual((data['set'], [point[0] for point in data['points']]), (ALL, [400, 500, 300, 200, 100]))

    def test_bad_files(self):
        path, good = self.folder / '坏.json', {'x': 1, 'y': 2, 'kind': 1, 'level': 0}
        whole = {'coco_map_route': 1, 'set': '凝夜白霜', 'points': [good]}
        for bad in ('', '[]', '{}', 'null', *(json.dumps(content) for content in (
                {**whole, 'points': []}, {**whole, 'set': ['凝夜白霜']}, {**whole, 'coco_map_route': 2},
                {**whole, 'points': [{**good, 'x': float('nan')}]}, {**whole, 'points': [{**good, 'y': '2'}]},
                {**whole, 'points': [{**good, 'kind': 9}]}, {**whole, 'points': [{**good, 'level': 5}]},
                {**whole, 'points': [{**good, 'map': '8'}]}, {**whole, 'points': ['8']},
                {**whole, 'points': [good] * 1001}))):
            path.write_text(bad, encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '不是导出的路线'):
                read_file(path)
        path.write_text(json.dumps({**whole, 'set': '以后的新套装'}), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '以后的新套装'):
            read_file(path)

    def test_route_walks_only_the_picked(self):
        route = Route(only=True)
        places = [mark(1, 100, 0, turn=2), mark(2, 200, 0), mark(3, 300, 0, turn=1), mark(4, 9000, 0, turn=3)]
        route.feed(places, (195, 0), 0)
        self.assertEqual((route.view, route.reached), (([(1, 300, 0, 0), (2, 100, 0, 0)], []), set()))
        route.feed([mark(2, 200, 0)], (195, 0), 1)
        self.assertIsNone(route.view)


GAME, OTHER = 10 ** 6, 10 ** 6 + 1  # 假的窗口号, 要大: 不显示时 Qt 从 1 开始给自己的窗口编号


class FakeUser32:
    """前台是谁、哪些键按着, 由测试说了算。"""

    def __init__(self):
        self.front, self.alive, self.held, self.refuse = GAME, True, set(), False

    def IsWindow(self, _hwnd):
        return self.alive

    def IsIconic(self, _hwnd):
        return False

    def GetForegroundWindow(self):
        return self.front

    def SetForegroundWindow(self, hwnd):
        if not self.refuse:
            self.front = hwnd

    def GetAsyncKeyState(self, key):
        return -0x8000 if key in self.held else 0

    def ClipCursor(self, rect):
        self.clip = rect


class OverlayCase(TempFolder):
    """窗口、热键和后台线程连在一起, 游戏画面是假的。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        self.screen = np.full((1080, 1920, 3), 60, np.uint8)
        self.size = 1920, 1080
        self.windows = FakeUser32()
        for patch in (mock.patch.object(grab, 'user32', self.windows),
                      mock.patch.object(editor_module, 'user32', self.windows),
                      mock.patch.object(grab, 'find_game', lambda: GAME),
                      mock.patch.object(grab, 'client_rect', lambda hwnd: (100, 50, *self.size)),
                      mock.patch.object(grab.Screen, '_copy', lambda screen, x, y, width, height:
                                        self.screen[y:y + height, x:x + width].copy())):
            patch.start()
            self.addCleanup(patch.stop)
        self.worker = Worker(self.folder / 'map')
        self.worker.atlas.go(maps.WORLD)
        self.window = window_module.MapWindow(self.worker, dict(DEFAULTS))
        self.window._timer.stop()
        self.addCleanup(self.window.close)
        self.editor = editor_module.Editor(self.worker, self.window.settings)
        self.addCleanup(self.editor.deleteLater)
        self.hotkeys = self.take_hotkeys(lambda number, key: number != window_module.HIDE)

    def take_hotkeys(self, free):
        """free(热键号, 键): 占不占得到。"""
        with mock.patch.object(window_module, 'user32') as user32, mock.patch.object(grab, 'OFFSCREEN', False):
            user32.RegisterHotKey.side_effect = lambda _, number, __, key: free(number, key)
            return window_module.Hotkeys(self.window, self.worker, self.editor)

    def step(self):
        self.worker._edited_at = self.worker.hid_at = 0  # 收起来的窗口早就不在桌面上了
        self.worker._step()
        self.window._tick()


class OverlayTest(OverlayCase):
    def test_only_over_the_game(self):
        self.worker._set_position((10, 20), '水印')
        self.step()
        self.assertTrue(self.window.isVisible())
        self.assertEqual(self.window.geometry().getRect(), (240, 348, 724, 623))
        self.windows.front = OTHER
        self.step()
        self.assertFalse(self.window.isVisible())
        self.assertEqual(self.worker.state, worker_module.BACKGROUND)
        self.windows.front, self.size = GAME, (2560, 1080)
        self.step()
        self.assertEqual(self.worker.state, BAD_SIZE)
        self.assertFalse(self.window.isVisible())
        self.windows.front = OTHER  # 人在看设置页, 也要说清楚尺寸不对
        self.step()
        self.assertEqual(self.worker.state, BAD_SIZE)

    def test_status_text(self):
        self.worker._set_position((10, 20), '水印')
        text = self.window._status(time.time())
        self.assertIn('正在确认位置', text)
        self.assertIn('热键被占用: Ctrl+Alt+H', text)
        self.worker._trust.sure = True
        self.assertIn('10, 20  水印   在游戏里打开一次大地图就有底图了', self.window._status(time.time()))
        self.assertIn('位置暂时读不到', self.window._status(time.time() + 9))

    def test_a_wrong_last_digit(self):
        """水印末位一直看错, 小地图说得清在哪: 从那里重新读, 不会卡在「正在确认位置」。"""
        worker, random = self.worker, np.random.default_rng(1)
        ground = cv2.GaussianBlur(random.integers(0, 255, (900, 900, 3)).astype(np.uint8), (0, 0), 4) * 3
        worker.atlas.current.write(ground, np.full((900, 900), 3, np.uint8), 0, 0)
        self.size, self.screen = (2560, 1440), np.full((1440, 2560, 3), 60, np.uint8)
        x, y, wide, tall = minimap.BOX
        left, top = round(300 * MAP_SCALE - minimap.CENTER_X), round(309 * MAP_SCALE - minimap.CENTER_Y)
        self.screen[y:y + tall, x:x + wide] = ground[top:top + tall, left:left + wide]

        class Misread:  # 真的是 309
            last, info = (300, 300, 0), {'mode': 'near', 'fit': .6, 'agree': False}

            def read(self, image, now):
                return self.last

            def move_to(self, x, y, now):
                self.last = 300, 309 if abs(y - 309) < 3 else y, 0

        worker._reader = Misread()
        for _ in range(3):
            self.step()
        self.assertEqual((worker.position, worker.sure), ((300.5, 309.5), True))
        worker._reader.last = 300, 300, 0  # 又看错
        self.step()
        self.assertLess(abs(worker.position[1] - 309), 1.5)

    def test_only_the_marks_of_this_map(self):
        worker, atlas = self.worker, self.worker.atlas
        WorldTest.paint(atlas.current, 0, 0, 60)
        atlas.marks, atlas.last_id = [mark(1, 60, 0), mark(2, 60, 0, map=DARK), mark(3, 90, 0, map=DARK)], 3
        worker._trust.sure = True

        def look(x=0):
            worker._set_position((x, 0), '水印')
            return worker.route.view and [number for number in worker.route.order], self.window._status(time.time())

        self.assertEqual(look()[0], [1])
        atlas.go(maps.UNKNOWN)
        shown, text = look()
        self.assertIsNone(shown)
        self.assertIn('还不知道在哪张地图, 打开一次大地图就知道了', text)
        worker.unnamed = True
        self.assertIn('左上角的地区名没认出来', look()[1])
        atlas.go(DARK)
        self.assertEqual(look()[0], [2, 3])
        self.assertIn('在游戏里打开一次大地图就有底图了', look()[1])
        atlas.worlds.append(World(map_id=DARK))
        atlas.go(maps.WORLD)
        atlas.go(DARK)
        WorldTest.paint(atlas.current, 0, 0, 60)
        for step in ((ADD, 1), (TURN, 3), (TURN, 1)):  # 一条路线, 黯原一个、大世界一个
            worker.edit(*step)
        worker._take_edits()
        self.assertEqual((look()[0], '个' in look()[1]), ([3], False))
        self.assertIn('这里走完了, 还有 大世界 1 个', look(90)[1])
        atlas.go(maps.WORLD)
        self.assertEqual(look()[0], [1])
        self.assertNotIn('还有', look(60)[1])  # 黯原那个到过了
        for step in ((TURN, 1), (TURN, 1)):
            worker.edit(*step)
        worker._take_edits()
        self.assertEqual(atlas.walking['stops'], [3])
        worker.route.reached = set()
        self.assertIn('这张地图没有这条路线的点, 在黯原 1 个', look()[1])

    def test_the_big_map_tells_which_map(self):
        """左上角的地区名认出来了才登记; 认出来以后就不用再读。"""
        worker = self.worker
        worker.atlas.go(maps.UNKNOWN)
        worker._area.read = mock.Mock(return_value=maps.UNKNOWN)
        worker.mapper.add = mock.Mock(return_value=True)
        worker._find_game()
        worker._look_at_page(1.5)
        worker._look_at_page(1.5)
        self.assertEqual((worker._area.read.call_count, worker.mapper.add.call_count, worker.unnamed), (1, 0, True))
        worker._area.read.return_value = DARK
        for _ in range(3):
            worker._page = (*worker._page[:2], False)
            worker._look_at_page(1.5)
        self.assertEqual((worker._area.read.call_count, worker.mapper.add.call_count, worker.unnamed), (2, 3, False))
        self.assertEqual(worker.atlas.map, DARK)

    def test_its_own_window_is_not_put_on_the_map(self):
        """截桌面会截到自己的框: 开了大地图, 等它收起来、桌面上也没有了, 才登记。"""
        worker = self.worker
        worker.mapper.add = mock.Mock(return_value=True)
        worker._set_position((10, 20), '水印')
        self.step()
        self.assertTrue(self.window.isVisible() and worker.window_shown)
        for _ in range(3):
            worker._look_at_page(1.5)
        self.window._tick()
        self.assertFalse(self.window.isVisible() or worker.window_shown)
        for _ in range(3):  # 刚收起来, 桌面上可能还有
            worker._look_at_page(1.5)
        self.assertEqual((worker.mapper.add.call_count, worker._page), (0, None))
        worker.hid_at -= 1
        for _ in range(2):
            worker._look_at_page(1.5)
        self.assertEqual(worker.mapper.add.call_count, 1)
        worker._page = (*worker._page[:2], False)
        worker.message = time.time() + 5, '已清空'  # 大地图上也会露一下的大字
        self.window._tick()
        worker._look_at_page(1.5)
        self.assertEqual((worker.mapper.add.call_count, worker._page), (1, None))

    def test_zoomed_map_waits_for_the_last_look(self):
        """放大的图盖上去之前, 等手上这次看完; 刚收起来也不马上看。"""
        worker, order = self.worker, []

        def look():
            with worker._looking:
                began.set()
                time.sleep(.05)
                order.append('看完')

        began = threading.Event()
        thread = threading.Thread(target=look)
        thread.start()
        began.wait()
        worker.start_edit()
        order.append('盖上')
        thread.join()
        self.assertEqual(order, ['看完', '盖上'])
        worker.finish_edit()
        worker._find_game = mock.Mock(return_value=False)
        worker._step()
        self.assertFalse(worker._find_game.called)
        worker._edited_at -= 1
        worker._step()
        self.assertTrue(worker._find_game.called)

    def test_paints_map_and_route(self):
        WorldTest.paint(self.worker.atlas.current, -1024, -1024, 200, size=2048)
        self.worker.atlas.marks = [mark(1, 60, 0), mark(2, 90, 90), mark(3, 2000, 0)]
        self.worker._trust.sure = True
        self.worker._set_position((0, 0), '水印')
        self.step()

        def gold():
            picture = self.window.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)
            return picture.pixelColor(self.window.width() // 2 + 54, self.window.height() // 2 - 15).name()

        with_route = gold()
        self.hotkeys.press(window_module.TOGGLE_ROUTE)
        self.assertEqual(with_route, '#ffd24a')
        self.assertNotEqual(gold(), with_route)

    def test_the_cursor_goes_to_the_monster(self):
        """光标去标的点边上的怪那里, 悬浮图写的距离和它一样; 不知道有没有怪就是标的点。"""
        self.worker.atlas.marks = [mark(1, 60, 0), mark(2, 90, 90)]
        self.worker._set_position((0, 0), '水印')
        self.step()
        self.assertIsNone(self.worker.goal)  # 位置还拿不准
        self.worker._trust.sure = True
        self.worker._set_position((0, 0), '水印')
        self.worker._goal = None
        with mock.patch.object(heights, 'spot', lambda *_: (63., 4., 12.)):
            self.assertEqual(self.worker.goal, (1, 63, 4, 12, 0))
            self.assertIsNone(self.window._goal())
            self.window.settings[CURSOR] = True
            self.assertEqual(self.window._goal(), (63, 4))
        self.worker._goal = None
        with mock.patch.object(heights, 'spot', lambda *_: None):
            self.assertEqual(self.worker.goal, (1, 60, 0, None, 0))

    def test_the_monster_counts_as_there(self):
        """光标钉的怪离标的点比 REACH 还远: 走到怪那里也算到过, 不会一直指着它。"""
        self.worker.atlas.marks = [mark(1, 60, 0), mark(2, 300, 0)]
        self.worker._trust.sure = True
        with mock.patch.object(heights, 'spot', lambda _, x, y: (x + 22., y, 12.)):
            for x, reached in ((0, set()), (62, {1})):
                self.worker.atlas.marks = [mark(1, 60, 0), mark(2, 300, 0)]
                self.worker._routes.clear()
                self.worker._set_position((x, 0), '水印')
                self.assertEqual(self.worker.route.reached, reached)
            self.worker._routes.clear()
            self.worker._set_position((90, 0), '水印')
            self.assertEqual(self.worker.route.reached, {1})
            self.worker._feed_route()
            self.assertEqual(self.worker.goal[0], 2)

    def test_records_where_the_player_stands(self):
        """记到离脚下最近的点, 哪怕已经指着下一个了; 再按一次撤回; 太远、没读到坐标的不记。"""
        self.worker.atlas.marks = [mark(1, 60, 0), mark(2, 90, 0), mark(3, 400, 0)]

        def press(x, y, z):
            self.worker._trust.sure, self.worker.state = True, RUNNING
            self.worker._set_position((x, y), '水印')
            self.worker._feed_route()
            self.worker.track = Track()
            if z is not None:
                self.worker.track.add(time.perf_counter() - .01, x, y, z)
            self.hotkeys.press(window_module.RECORD)
            self.worker._take_edits()
            return [row.get('spot') for row in self.worker.atlas.marks], self.worker.message[1]

        press(0, 0, None)
        spots, said = press(63, 4, 30.9)
        self.assertEqual((spots, said), ([[63, 4, 30], None, None], '记下了 1 号点: 63, 4, 高 30\n再按一次撤回'))
        self.assertEqual(self.worker.showing.view[0][0][0], 2)  # 早就指着 2 号了
        self.worker.save(wait=True)
        self.assertEqual([row.get('spot') for row in Atlas(self.folder / 'map').marks], spots)
        self.assertEqual(press(63, 4, 30.9), ([None] * 3, '已撤回'))
        press(63, 4, 30.9)
        self.worker._recorded = 0, None, None  # 过了一会儿
        self.assertEqual(press(74.5, 0, 9.9)[0], [[63, 4, 30], [74.5, 0, 9], None])  # 两个差不多近, 记没记过的
        self.worker._recorded = 0, None, None
        self.assertEqual(press(80, 0, 9.9)[0], [[63, 4, 30], [80, 0, 9], None])  # 重新记
        self.worker._recorded = 0, None, None
        spots = press(0, 0, None)[0]
        for place, why in (((200, 0, 5), '30 米内没有路线上的点'), ((60, 0, None), '没读到左下角的坐标, 再按一次')):
            self.assertEqual(press(*place), (spots, why))

    def test_the_cursor_prefers_what_was_measured(self):
        self.worker.atlas.marks = [mark(1, 60, 0, spot=[64, 5, 21])]
        self.worker._trust.sure = True
        self.worker._set_position((0, 0), '水印')
        self.worker._feed_route()
        with mock.patch.object(heights, 'spot', lambda *_: (63., 4., 12.)):
            self.assertEqual(self.worker.goal, (1, 64, 5, 21, 0))
            self.worker.edits.measure(1, None)
            self.assertEqual(self.worker.goal, (1, 63, 4, 12, 0))

    def test_arrow_points_where_the_player_looks(self):
        """尖朝着角色看的方向, 站的地方在箭头身上; 位置读不到了变灰。"""
        for size in SCREENS:
            scale = size[1] / 1440
            for heading in (0, 100, 225, 330):
                looks = []
                for stale in (False, True):
                    picture = QImage(240, 240, QImage.Format.Format_RGB32)
                    picture.fill(0)
                    painter = QPainter(picture)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                    arrow.draw_player(painter, QPointF(120, 120), scale, heading, stale)
                    painter.end()
                    looks.append(picture)

                def color(picture, away, turn=0):
                    angle = math.radians(heading + turn)
                    return picture.pixelColor(round(120 + away * scale * math.cos(angle)),
                                              round(120 + away * scale * math.sin(angle)))

                for picture in looks:
                    self.assertGreater(color(picture, 28).lightness(), 140)  # 尖
                    self.assertGreater(color(picture, 0).lightness(), 200)  # 芯
                    self.assertLess(color(picture, 34, 90).lightness(), 60)  # 两边、后面没有东西
                    self.assertLess(color(picture, 31, 180).lightness(), 80)
                self.assertGreater(color(looks[0], 22).saturation(), 150)
                self.assertLess(color(looks[1], 22).saturation(), 30)

    def test_kept_marks_are_drawn(self):
        WorldTest.paint(self.worker.atlas.current, -1024, -1024, 60, size=2048)
        self.window.settings[ROUTE] = False
        self.worker._trust.sure = True
        self.worker._set_position((0, 0), '水印')

        def brightest(kept):
            self.worker.atlas.marks = [mark(1, 100, 0, kept)]
            self.step()
            picture = self.window.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)
            x, y = self.window.width() // 2 + 90, self.window.height() // 2
            return max(picture.pixelColor(x + dx, y + dy).lightness() for dx in range(-15, 16) for dy in range(-15, 16))

        self.assertLess(brightest(False), 120)  # 还在游戏里的, 底图上自己就有图标
        self.assertGreater(brightest(True), 220)

    def test_only_the_marks_of_the_walked_set(self):
        """走套装路线: 别的标记不画, 截进底图的图标盖掉; 底图本身不动, 换回「全部标记」又都在。"""
        atlas, world = self.worker.atlas, self.worker.atlas.current
        WorldTest.paint(world, -1024, -1024, 60, size=2048)
        for x in (-100, 100):  # 游戏里还在的两个, 图标在底图上
            WorldTest.paint(world, x * 3 // 2 - 20, -20, 250, size=40)
        atlas.marks, atlas.last_id = [mark(1, -100, 0), mark(2, 100, 0), mark(3, 0, -100, True), mark(4, 0, 100, True)], 4
        self.window.settings[ROUTE] = False
        self.worker._trust.sure = True
        self.worker._set_position((0, 0), '水印')

        def seen():
            self.step()
            picture = self.window.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)
            x, y = self.window.width() // 2, self.window.height() // 2
            return [number for number, (ax, ay) in enumerate(((-90, 0), (90, 0), (0, -90), (0, 90)), 1)
                    if max(picture.pixelColor(x + ax + dx, y + ay + dy).lightness()
                           for dx in range(-15, 16) for dy in range(-15, 16)) > 140]

        self.assertEqual(seen(), [1, 2, 3, 4])
        for step in ((ADD, 1), (TURN, 1), (TURN, 3)):
            self.worker.edit(*step)
        self.worker._take_edits()
        self.assertEqual(([row['id'] for row in atlas.shown], atlas.covered), ([1, 3], ((100, 0),)))
        self.assertEqual(seen(), [1, 3])
        self.assertEqual(world.read(150, 0, 1, 1)[0].max(), 250)
        self.worker.edit(USE, ALL)
        self.worker._take_edits()
        self.assertEqual((seen(), atlas.covered), ([1, 2, 3, 4], ()))
        with mock.patch.object(heights, 'level', lambda *_: None):  # 拖走的: 底图里的图标盖掉, 在新地方画
            self.worker.edit(PLACE, (2, 100, 300))
            self.worker._take_edits()
        self.assertEqual((seen(), atlas.covered, atlas.left_behind), ([1, 3, 4], ((100, 0),), ((100, 0),)))

    def test_a_set_without_marks_shows_the_players_own(self):
        """选中的套装还没有点: 先画玩家自己标的那条, 不带别的套装导入的; 点上第一个就只剩它自己的。"""
        atlas, worker = self.worker.atlas, self.worker
        WorldTest.paint(atlas.current, -1024, -1024, 60, size=2048)
        atlas.marks, atlas.last_id = [mark(1, 60, 0), mark(2, 90, 90)], 2
        trails.change(atlas, IMPORT, {'set': 6, 'points': [[0, -90, 1, 0, 8], [-90, -90, 1, 0, 8]]})
        worker._trust.sure = True
        worker.edit(ADD, 1)
        worker._take_edits()
        worker._set_position((0, 0), '水印')

        def shown():
            return [row['id'] for row in atlas.shown], [spot[1:3] for spot in worker.showing.view[0]]

        self.assertEqual(shown(), ([1, 2], [(60, 0), (90, 90)]))
        self.assertIn('这条路线还没有点, 先走你自己标的, 按 Ctrl+Alt+E 去点', self.window._status(time.time()))
        self.assertEqual(worker._replan(), DONE)
        worker._set_position((60, 0), '水印')  # 走到第一个
        worker.edit(TURN, 1)
        worker._take_edits()
        self.assertEqual((atlas.walking['stops'], [row['id'] for row in atlas.shown], worker.showing), ([1], [1], worker.route))
        self.assertEqual({row['id'] for row in worker.marks}, {1, 2})  # 放大的图上: 能点的只有自己标的
        worker.edit(USE, 1)
        worker._take_edits()
        self.assertEqual({row['id'] for row in worker.marks}, {1, 2, 3, 4})
        self.assertEqual(shown(), ([3, 4], [(0, -90), (-90, -90)]))

    def test_replan_sorts_the_walked_set(self):
        """重新规划: 套装路线从离角色最近的重新排, 到过的也重新算; 位置没确定就等读到了再排。"""
        worker, atlas = self.worker, self.worker.atlas
        atlas.marks, atlas.last_id = [mark(n, 100 * n, 0) for n in range(1, 6)] + [mark(6, 9000, 0), mark(7, 0, 0, map=DARK)], 7
        for step in ((ADD, 1), *((TURN, number) for number in (1, 7, 5, 6, 2, 4, 3))):
            worker.edit(*step)
        worker._take_edits()
        self.assertEqual(worker._replan(), NO_POSITION)
        worker._trust.sure = True
        worker._set_position((420, 0), '水印')
        self.assertEqual(atlas.walking['stops'], [4, 7, 5, 6, 3, 2, 1])  # 远处的、别的地图的位置不动
        worker._set_position((420, 90), '水印')
        worker.route.reached = {4, 5}
        worker._set_position((130, 90), '水印')
        self.assertEqual(worker._replan(), DONE)
        self.assertEqual((atlas.walking['stops'], worker.route.reached, worker.route.view[0][0][:2]),
                         ([1, 7, 2, 6, 3, 4, 5], set(), (1, 100)))
        worker.edit(ADD, 2)
        worker.edit(TURN, 5)
        worker.edit(PICK, atlas.trail)
        worker._take_edits()
        self.assertEqual((atlas.trail, worker.route.view[0][0][1], len(worker.route.view[0])), (MIX, 100, 5))
        self.step()
        self.window.grab()
        worker._set_position((520, 90), '水印')
        self.assertEqual((worker._replan(), worker.route.view[0][0][1]), (DONE, 500))

    def test_keep_switch_reaches_the_worker(self):
        with mock.patch.object(window_module, 'user32'), mock.patch.object(Worker, 'start'):
            overlay = Overlay({KEEP: True}, self.folder / 'map', Link())
            self.addCleanup(overlay.window.close)
            self.addCleanup(overlay.beacon.close)
            overlay._timer.stop()
            self.assertTrue(overlay.worker.keep)
            overlay._hear({'set': {KEEP: False}})
            self.assertFalse(overlay.worker.keep)
            overlay.hotkeys.release()

    def test_settings_keys(self):
        changed = mock.Mock()
        self.hotkeys.changed.connect(changed)
        for number in (window_module.ZOOM_IN, window_module.FAINTER, window_module.HIDE):
            self.hotkeys.press(number)
        settings = self.window.settings
        self.assertEqual((settings[SCALE], settings[OPACITY], settings[SHOWN]), (1.38, .54, False))
        self.assertEqual(changed.call_count, 3)

    def test_edit_hotkey_moves_when_taken(self):
        self.assertEqual(self.hotkeys.edit_key, 'E')
        self.window.busy_keys.clear()
        other = self.take_hotkeys(lambda number, key: key != 0x45)
        self.assertEqual((other.edit_key, self.window.busy_keys), ('P', []))
        self.worker._trust.sure = True
        self.worker._set_position((10, 20), '水印')
        self.assertIn('Ctrl+Alt+E 被占用, 标标记和挪位置改按 Ctrl+Alt+P', self.window._status(time.time()))
        none = self.take_hotkeys(lambda number, key: number != window_module.EDIT)
        self.assertEqual((none.edit_key, self.window.busy_keys), ('', ['E']))
        self.window.busy_keys.clear()
        self.take_hotkeys(lambda number, key: number not in (window_module.HIDE, window_module.RECORD))
        self.assertEqual(self.window.busy_keys, ['H', 'Alt+J'])
        self.worker._set_position((0, 0), '水印')
        self.assertIn('热键被占用: Ctrl+Alt+H Alt+J', self.window._status(0))

    def test_clear_needs_two_presses(self):
        self.worker.atlas.marks = [mark(1, 60, 0, level=ABOVE), mark(2, 90, 0, kept=True)]
        WorldTest.paint(self.worker.atlas.current, 0, 0, 200)
        self.worker.save(wait=True)
        self.hotkeys.press(window_module.CLEAR)
        self.assertIn('再按一次', self.worker.message[1])
        self.assertIn('1 个游戏里已经删了, 标的高低和路线也会没', self.worker.message[1])
        self.assertFalse(self.worker._clear_asked)
        self.hotkeys._clear_until = 0  # 隔太久了, 重新算第一次
        self.hotkeys.press(window_module.CLEAR)
        self.assertFalse(self.worker._clear_asked)
        self.hotkeys.press(window_module.CLEAR)
        self.assertTrue(self.worker._clear_asked)
        self.worker._clear()
        self.assertEqual((self.worker.atlas.tiles, self.worker.atlas.marks, self.worker.route.view), (0, [], None))
        self.assertTrue((self.folder / 'map_清空前' / 'marks.json').is_file())

    def test_clear_fails_when_files_are_busy(self):
        self.worker.atlas.marks = [mark(1, 60, 0)]
        with mock.patch.object(worker_module, 'clear_folder', side_effect=PermissionError):
            self.assertEqual(self.worker._clear(), FILES_BUSY)
        self.assertEqual(len(self.worker.atlas.marks), 1)
        self.assertIn('没清成', self.worker.message[1])

    def test_replan_leaves_marks_and_map_alone(self):
        worker = self.worker
        WorldTest.paint(worker.atlas.current, 0, 0, 200)
        worker.atlas.marks = places = [mark(1, 100, 0), mark(2, 300, 0)]
        tiles = worker.atlas.tiles
        self.assertEqual(worker._replan(), NO_POSITION)
        worker._trust.sure = True
        worker._set_position((100, 0), '水印')
        worker._set_position((200, 10), '水印')
        self.assertEqual(worker.route.reached, {1})
        self.assertEqual(worker._replan(), DONE)
        self.assertEqual((len(worker.route.view[0]), worker.route.reached), (2, set()))
        self.assertIs(worker.atlas.marks, places)
        self.assertEqual((worker.atlas.tiles, worker.cleared), (tiles, 0))
        worker._set_position((9000, 9000), '水印')
        self.assertEqual(worker._replan(), NO_MARKS)


class EditorTest(OverlayCase):
    """按热键放大来标: 真窗口(不显示), 假游戏、假前台。"""

    def setUp(self):
        super().setUp()
        WorldTest.paint(self.worker.atlas.current, -1024, -1024, 90, size=2048)
        self.worker.atlas.marks = [mark(1, 100, 0), mark(2, 250, 80), mark(3, -200, 120)]
        self.worker._trust.sure = True
        self.worker._set_position((0, 0), '水印')
        self.step()

    def open(self):
        self.hotkeys.press(window_module.EDIT)
        self.editor._timer.stop()
        self.tick()

    def tick(self):
        self.worker._take_edits()
        self.worker._edited_at = 0  # 早就收起来了
        self.worker._step()
        self.window._tick()
        self.editor._tick()

    def mouse(self, kind, at, button=Qt.MouseButton.LeftButton):
        event = QMouseEvent(kind, QPointF(at), QPointF(at), button, button, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(self.editor, event)

    def click(self, at):
        self.mouse(QEvent.Type.MouseMove, at, Qt.MouseButton.NoButton)
        self.mouse(QEvent.Type.MouseButtonPress, at)
        self.mouse(QEvent.Type.MouseButtonRelease, at)
        self.tick()

    def press_button(self, what):
        self.click(editor_module.BUTTONS[what].center() * self.editor._scale)

    def place(self, x, y):
        return self.editor._frame().topLeft() + self.editor._to_frame(x, y)

    def key(self, key):
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            QApplication.sendEvent(self.editor, QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier))

    def test_open_mark_and_go_back(self):
        self.assertTrue(self.window.isVisible())
        self.open()
        self.assertEqual((self.editor.isVisible(), self.window.isVisible()), (True, False))
        self.assertEqual(self.editor.geometry().getRect(), (100, 50, 1920, 1080))  # 盖满游戏画面
        self.assertEqual((self.windows.front, self.windows.clip), (int(self.editor.winId()), None))
        flags = self.editor.windowFlags()
        self.assertFalse(flags & (Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
                         & ~Qt.WindowType.Tool)
        self.click(self.place(100, 0))
        self.press_button(DOWN)
        self.click(self.place(250, 80))
        self.press_button(TURN)
        for x, y in ((-200, 120), (100, 0)):
            self.click(self.place(x, y))
        self.assertEqual([(mark['level'], mark['turn']) for mark in self.worker.atlas.marks],
                         [(ABOVE, 2), (BELOW, 0), (0, 1)])
        self.assertEqual([spot[1:] for spot in self.worker.route.view[0]],
                         [(-200, 120, 0), (100, 0, ABOVE), (250, 80, BELOW)])
        self.press_button(UNDO)
        self.assertEqual([mark['turn'] for mark in self.worker.atlas.marks], [0, 0, 1])
        self.press_button(AUTO)
        self.assertEqual([spot[1] for spot in self.worker.route.view[0]], [100, 250, -200])
        self.press_button(DELETE)
        self.click(self.place(250, 80))
        self.assertEqual([mark['id'] for mark in self.worker.atlas.marks], [1, 3])
        self.windows.held = {0x1B}
        self.key(Qt.Key.Key_Escape)
        self.tick()
        self.assertTrue(self.editor.isVisible())  # Esc 还按着, 先不还给游戏
        self.windows.held = set()
        self.tick()
        self.assertEqual((self.editor.isVisible(), self.windows.front), (False, GAME))
        self.step()
        self.assertTrue(self.window.isVisible())
        self.worker.save(wait=True)
        again = Worker(self.folder / 'map')  # 重启
        self.assertEqual((again.atlas.marks, again.atlas.hidden), (self.worker.atlas.marks, self.worker.atlas.hidden))
        self.assertEqual(len(again.atlas.hidden), 1)

    def test_nothing_shows_through(self):
        """透明的像素点得穿, 所以整个窗口都不能有。"""
        self.open()
        picture = QImage(self.editor.size(), QImage.Format.Format_ARGB32_Premultiplied)
        picture.fill(0)
        self.editor.render(picture, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
        alpha = np.frombuffer(picture.constBits(), np.uint8).reshape(picture.height(), picture.bytesPerLine())[:, 3::4]
        self.assertGreaterEqual(alpha.min(), 100)

    def test_other_ways_out(self):
        self.open()
        self.hotkeys.press(window_module.EDIT)  # 再按一次热键
        self.windows.held = {0x11, 0x12}
        self.tick()
        self.assertTrue(self.editor.isVisible())
        self.windows.held = set()
        self.tick()
        self.assertEqual((self.editor.isVisible(), self.windows.front), (False, GAME))
        self.step()
        self.open()
        self.windows.front = OTHER  # 切到别的窗口: 收起来, 不抢回来, 悬浮图也不能盖在人家上面
        self.tick()
        self.window._tick()
        self.assertEqual((self.editor.isVisible(), self.window.isVisible(), self.windows.front), (False, False, OTHER))
        self.windows.front = GAME
        self.step()
        self.open()
        self.press_button(editor_module.LEAVE)
        self.assertFalse(self.editor.isVisible())
        self.step()
        self.open()
        self.editor.close()  # Alt+F4
        self.tick()
        self.assertEqual((self.editor.isVisible(), self.windows.front), (False, GAME))

    def test_gives_up_without_focus(self):
        self.windows.refuse = True
        self.open()
        self.assertTrue(self.editor.isVisible())
        self.editor._opened_at -= 1
        self.tick()
        self.assertFalse(self.editor.isVisible())
        self.assertIn('没放出来', self.worker.message[1])

    def test_when_it_cannot_open(self):
        self.windows.front = OTHER
        self.step()
        self.hotkeys.press(window_module.EDIT)
        self.assertFalse(self.worker.editing)
        self.windows.front, self.worker.atlas.marks = GAME, []
        self.step()
        self.open()
        self.assertTrue(self.editor.placing)  # 没有标记也能挪位置
        self.press_button(editor_module.MARK)
        self.assertTrue(self.editor.placing)

    def test_other_hotkeys_wait(self):
        self.open()
        before = dict(self.window.settings)
        for number in (window_module.HIDE, window_module.ZOOM_IN, window_module.CLEAR, window_module.CLEAR):
            self.hotkeys.press(number)
        self.assertEqual((self.window.settings, self.worker._clear_asked), (before, False))

    def test_drag_and_wheel(self):
        self.open()
        before = self.worker.atlas.marks
        for button, at in ((Qt.MouseButton.LeftButton, (100, 60)), (Qt.MouseButton.RightButton, (100, 0))):  # 空地; 右键按在标记上也一样
            start = self.place(*at)
            for kind, away in ((QEvent.Type.MouseButtonPress, 0), (QEvent.Type.MouseMove, 1), (QEvent.Type.MouseButtonRelease, 1)):
                self.mouse(kind, start + QPointF(90, 45) * away, button)
            self.tick()
            self.assertIs(self.worker.atlas.marks, before)  # 拖动不算点
            np.testing.assert_allclose(self.place(*at).toTuple(), (start + QPointF(90, 45)).toTuple(), atol=.01)
        at = self.place(250, 80)
        zoom = self.editor._zoom
        QApplication.sendEvent(self.editor, QWheelEvent(at, at, QPoint(), QPoint(0, 240), Qt.MouseButton.NoButton,
                                                        Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
        self.assertGreater(self.editor._zoom, zoom)
        np.testing.assert_allclose(self.place(250, 80).toTuple(), at.toTuple(), atol=.01)

    def test_drag_a_mark(self):
        """拖一个标记: 地图不动, 小地图和光标跟着去新位置, 能撤回, 重启还在; 点一下照旧, Esc 不挪。"""
        self.open()
        center, spots = self.editor._center.copy(), lambda: [row.get('spot') for row in self.worker.atlas.marks]
        grip = QPointF(9, -7)  # 没抓在正中
        with mock.patch.object(heights, 'level', lambda *_: 12.34):
            self.drag(self.place(100, 0) + grip, self.place(130, -40) + grip)
        np.testing.assert_allclose(spots()[0], (130, -40, 12.3), atol=.06)
        self.assertEqual(spots()[1:], [None, None])
        self.assertEqual([(row['x'], row['y'], row['level']) for row in self.worker.atlas.marks], [(100, 0, 0), (250, 80, 0), (-200, 120, 0)])
        np.testing.assert_array_equal(self.editor._center, center)
        x, y, z = spots()[0]
        self.assertEqual((self.worker.route.view[0][0][1:3], self.worker.goal[1:4]), ((x, y), (x, y, z)))
        self.assertEqual(self.editor._mark_at(self.place(x, y))['id'], 1)
        self.assertIsNone(self.editor._mark_at(self.place(100, 0)))
        self.press_button(DOWN)
        self.mouse(QEvent.Type.MouseButtonPress, self.place(x, y))
        self.mouse(QEvent.Type.MouseMove, self.place(x, y) + QPointF(5, 3))  # 手抖不算拖
        self.mouse(QEvent.Type.MouseButtonRelease, self.place(x, y) + QPointF(5, 3))
        self.tick()
        self.assertEqual((spots()[0], self.worker.atlas.marks[0]['level']), ([x, y, z], BELOW))
        with mock.patch.object(heights, 'level', lambda *_: None):
            self.drag(self.place(x, y), self.place(180, 10))
        self.assertEqual((spots()[0][2], self.worker.goal[3]), (None, None))
        self.worker.save(wait=True)
        self.assertEqual(Worker(self.folder / 'map').atlas.marks, self.worker.atlas.marks)
        self.press_button(UNDO)
        self.assertEqual(spots()[0], [x, y, z])
        self.mouse(QEvent.Type.MouseButtonPress, self.place(250, 80))
        self.mouse(QEvent.Type.MouseMove, self.place(300, 80))
        self.editor.grab()
        self.assertIn('50 米', self.editor._map_hint())
        self.key(Qt.Key.Key_Escape)
        self.mouse(QEvent.Type.MouseButtonRelease, self.place(300, 80))
        self.tick()
        self.assertEqual((spots()[1], self.worker.atlas.marks[1]['level'], self.editor.isVisible()), (None, 0, True))
        self.press_button(UNDO)
        self.press_button(UNDO)
        self.assertEqual(spots(), [None] * 3)

    def test_last_one_wins(self):
        """实地记过的又拖了, 或者拖过的又去记, 都照最后一次的; 拖得不远, 高度还照记过的。"""
        self.worker.atlas.marks = [mark(1, 100, 0, spot=[110, 5, 40]), *self.worker.atlas.marks[1:]]
        self.worker._recorded = time.time() + 5, 1, None  # 刚记的
        self.tick()
        self.open()
        with mock.patch.object(heights, '_all', lambda: {8: np.array([(118., 9., 43.), (118., 9., 80.)])}):
            self.drag(self.place(110, 5), self.place(120, 5))
            np.testing.assert_allclose(self.worker.atlas.marks[0]['spot'], (120, 5, 43), atol=.06)
        self.press_button(editor_module.LEAVE)
        self.step()
        self.worker.position, self.worker.position_at, self.worker.source = (112., 3.), time.time(), '水印'
        with mock.patch.object(self.worker.track, 'at', lambda _: (112., 3., 41 + MIDDLE)):
            self.worker.record()
            self.worker._take_edits()
        self.assertEqual(self.worker.atlas.marks[0]['spot'], [112, 3, 41])

    def drag(self, start, end):
        self.mouse(QEvent.Type.MouseButtonPress, start)
        self.mouse(QEvent.Type.MouseMove, end)
        self.mouse(QEvent.Type.MouseButtonRelease, end)
        self.tick()

    def test_move_the_overlay(self):
        told, settings = mock.Mock(), self.window.settings
        self.editor.moved.connect(told)
        self.open()
        before = self.editor._box()
        self.assertEqual(before.getRect(), (140, 298, 724, 623))
        self.press_button(editor_module.MOVE)
        self.drag(before.center(), before.center() + QPointF(700, -120))
        self.assertEqual(self.editor._box().getRect(), (840, 178, 724, 623))
        self.assertEqual(told.call_count, 1)
        self.assertEqual([mark['level'] for mark in self.worker.atlas.marks], [0, 0, 0])  # 挪的时候不会标到标记
        self.assertEqual(self.editor.tool, UP)  # 松手不算点了哪个按钮
        self.editor.grab()
        self.press_button(editor_module.LEAVE)
        self.step()
        self.assertEqual(self.window.geometry().getRect(), (940, 228, 724, 623))
        again = clean_settings(json.loads(json.dumps(settings)))  # 存盘再读回来
        self.assertEqual((again[LEFT], again[TOP]), (settings[LEFT], settings[TOP]))
        self.assertTrue(self.window.windowFlags() & Qt.WindowType.WindowTransparentForInput)

    def test_the_overlay_stays_on_the_screen(self):
        self.open()
        self.press_button(editor_module.MOVE)
        for away in (QPointF(-5000, -5000), QPointF(5000, 5000)):
            self.drag(self.editor._box().center(), self.editor._box().center() + away)
            x, y, wide, tall = self.editor._box().getRect()
            self.assertTrue(0 <= x <= 1920 - wide and 0 <= y <= 1080 - tall, (x, y))
            self.assertTrue(all(x + wide <= a * .75 or x >= (a + across) * .75 or y + tall <= b * .75 or y >= (b + down) * .75
                                for a, b, across, down in NEEDED), (x, y))
        self.press_button(editor_module.HOME)
        self.assertEqual(self.editor._box().getRect(), (140, 298, 724, 623))
        self.assertEqual(self.worker.atlas.marks[0]['level'], 0)

    def test_drag_corners_to_resize(self):
        told, settings, editor = mock.Mock(), self.window.settings, self.editor
        editor.moved.connect(told)
        self.open()
        self.press_button(editor_module.MOVE)
        self.assertEqual(editor._box().getRect(), (140, 298, 724, 623))
        self.drag(QPointF(140 + 724, 298 + 623), QPointF(140 + 850, 298 + 731))  # 右下角往外: 左上角不动
        x, y, wide, tall = editor._box().getRect()
        self.assertEqual((x, y, told.call_count), (140, 298, 1))
        self.assertTrue(abs(wide - 850) < 2 and abs(tall - 731) < 2, (wide, tall))
        self.drag(QPointF(x, y), QPointF(x + 300, y + 258))  # 左上角往里: 右下角不动
        inner = editor._box()
        self.assertEqual((inner.right(), inner.bottom()), (x + wide, y + tall))
        self.assertLess(inner.width(), wide - 290)
        self.drag(inner.center(), inner.center() + QPointF(60, -40))  # 挪位置不改大小
        self.assertEqual(editor._box(), inner.translated(60, -40))
        self.assertEqual(settings[SCALE], DEFAULTS[SCALE])  # 图上东西的比例是另一回事
        editor.grab()
        shown = editor._box().getRect()
        self.press_button(editor_module.LEAVE)
        self.step()
        self.assertEqual(self.window.geometry().getRect(), (shown[0] + 100, shown[1] + 50, *shown[2:]))
        again = clean_settings(json.loads(json.dumps(settings)))  # 存盘再读回来
        self.assertEqual(frame_box(again, 1920, 1080), shown)

    def test_every_corner_can_always_be_reached(self):
        """框贴着画面边、最大最小的时候, 手柄也整个在画面里; 至少有两个没被上面那条按钮盖住。"""
        self.open()
        self.press_button(editor_module.MOVE)
        editor, size = self.editor, (1920, 1080)
        for times in SIZE_RANGE:
            for left, top in ((0, 0), (1, 1), (.073, .276), (.3, .03)):
                editor._move_box(left, top, times)
                handles = dict(editor._handles())
                self.assertTrue(all(18 < at.x() < size[0] - 18 and 18 < at.y() < size[1] - 18 for at in handles.values()))
                free = [what for what, at in handles.items() if editor._target_at(at) == what]
                self.assertGreaterEqual(len(free), 2)
        corner = editor._handles()[3][1]
        self.mouse(QEvent.Type.MouseMove, corner, Qt.MouseButton.NoButton)
        self.assertEqual(editor.cursor().shape(), Qt.CursorShape.SizeFDiagCursor)
        self.mouse(QEvent.Type.MouseButtonPress, corner)
        self.mouse(QEvent.Type.MouseMove, QPointF(5, 5))  # 缩到头了, 鼠标跑到外面去也还是拖着
        self.assertEqual((editor.cursor().shape(), self.window.settings[SIZE]),
                         (Qt.CursorShape.SizeFDiagCursor, SIZE_RANGE[0]))
        self.mouse(QEvent.Type.MouseButtonRelease, QPointF(5, 5))
        self.assertEqual([mark['level'] for mark in self.worker.atlas.marks], [0, 0, 0])

    def test_leaving_while_dragging_still_remembers(self):
        told = mock.Mock()
        self.editor.moved.connect(told)
        self.open()
        self.press_button(editor_module.MOVE)
        self.mouse(QEvent.Type.MouseButtonPress, self.editor._box().center())
        self.mouse(QEvent.Type.MouseMove, self.editor._box().center() + QPointF(50, 50))
        self.windows.front = OTHER  # 拖到一半切走了
        self.tick()
        self.assertFalse(self.editor.isVisible())
        self.assertEqual(told.call_count, 1)

    def pick(self, target):
        """点单子上的一条、墙上的一格。"""
        picker = self.editor._picker
        places = picker._list()[1] + picker._wall()[1] * picker.adding
        self.click(next(rect for what, rect, _ in places if what == target).center() * self.editor._scale)

    def test_sets_on_the_left(self):
        worker, picker = self.worker, self.editor._picker
        self.open()
        self.assertEqual([target for target, _, _ in picker._list()[1]], [(USE, ALL), NEW])
        self.pick(NEW)
        self.assertTrue(picker.adding)
        self.pick((ADD, 6))
        self.assertEqual((picker.adding, worker.atlas.walking['set'], self.editor.tool), (False, 6, TURN))
        for x, y in ((250, 80), (100, 0)):
            self.click(self.place(x, y))
        self.assertEqual([spot[:2] for spot in worker.route.view[0]], [(1, 250), (2, 100)])
        sun = worker.atlas.trail
        self.pick((USE, ALL))
        self.assertEqual((worker.atlas.trail, len(worker.route.view[0])), (ALL, 3))
        self.pick((USE, sun))
        self.assertEqual((worker.atlas.trail, len(worker.route.view[0])), (sun, 2))
        self.pick(NEW)
        self.editor._center = np.array([0., -100.])  # 让这个标记露在墙外面
        self.click(self.place(-200, 120))  # 点到外面: 只是不加了
        self.assertEqual((picker.adding, len(worker.atlas.walking['stops'])), (False, 2))
        self.assertEqual(picker.target_at(picker._list()[0].topLeft() + QPointF(3, 3)), BLANK)
        worker.save(wait=True)
        again = Worker(self.folder / 'map')  # 重启
        self.assertEqual((again.atlas.trail, again.atlas.trails), (sun, worker.atlas.trails))

    def test_ticking_several_sets(self):
        worker, picker = self.worker, self.editor._picker
        for step in ((ADD, 6), (TURN, 1), (ADD, 7), (TURN, 2), (TURN, 3), (ADD, 8)):
            worker.edit(*step)
        self.open()
        ticks = dict(picker._ticks())
        self.assertEqual(len(ticks), 2)  # 「全部标记」、还没有点的没有方框
        one, two = (number for _, number in ticks)

        def tick(number):
            self.click(dict(picker._ticks())[PICK, number].center() * self.editor._scale)

        tick(one)
        tick(two)
        self.assertEqual((worker.atlas.trail, worker.atlas.mix['of'], len(worker.route.view[0])), (MIX, [one, two], 3))
        self.press_button(TURN)
        before = worker.atlas.mix
        self.click(self.place(-200, 120))
        self.assertIs(worker.atlas.mix, before)
        self.editor.grab()
        tick(one)
        self.assertEqual(worker.atlas.trail, two)
        self.pick((USE, ALL))
        self.assertEqual(worker.atlas.trail, ALL)

    def test_give_all_marks_in_the_game(self):
        worker = self.worker
        before, shown = worker.atlas.marks, worker.route.view[0]
        self.open()
        self.pick(NEW)
        self.pick((ADD, 39))
        self.press_button(AUTO)
        self.assertEqual((worker.atlas.walking['set'], worker.route.view[0]), (39, shown))
        self.assertIs(worker.atlas.marks, before)
        self.press_button(AUTO)  # 有点了就是「自动排」, 不会再套一遍
        self.assertEqual(sorted(worker.atlas.walking['stops']), [1, 2, 3])
        self.press_button(UNDO)
        while worker.edits.can_undo:
            self.press_button(UNDO)
        self.assertEqual(worker.atlas.walking['stops'], [])
        self.editor.grab()

    def test_the_list_scrolls(self):
        for set_id in range(1, 15):
            self.worker.edit(ADD, set_id)
            self.worker.edit(TURN, 1)
        self.worker._take_edits()
        self.open()
        picker = self.editor._picker
        self.assertEqual([row[1] for _, _, row in picker._list()[1][:-1]], list(range(4, 15)))  # 正在走的露着
        at, zoom = picker._list()[0].center() * self.editor._scale, self.editor._zoom
        for _ in range(9):
            QApplication.sendEvent(self.editor, QWheelEvent(at, at, QPoint(), QPoint(0, 120), Qt.MouseButton.NoButton,
                                                            Qt.KeyboardModifier.NoModifier,
                                                            Qt.ScrollPhase.NoScrollPhase, False))
        self.assertEqual((picker._list()[1][0][0], self.editor._zoom), ((USE, ALL), zoom))
        self.editor.grab()

    def test_far_set_comes_into_view(self):
        self.worker.atlas.marks = [*self.worker.atlas.marks, mark(4, 9000, 0)]
        self.worker.edit(ADD, 3)
        self.worker.edit(TURN, 4)
        self.worker.edit(USE, ALL)
        self.open()
        self.pick((USE, 1))
        self.assertEqual(tuple(self.editor._center), (9000, 0))
        self.assertIsNone(self.worker.route.view)
        self.assertIn('附近没有这条路线的点', self.window._status(time.time()))

    def test_each_route_has_its_own_reached(self):
        worker = self.worker
        for set_id in (1, 2):
            worker.edit(ADD, set_id)
            for number in (1, 2):
                worker.edit(TURN, number)
        worker._take_edits()
        worker._set_position((100, 0), '水印')
        self.assertEqual(worker.route.reached, {1})
        worker.edit(USE, 1)
        worker._take_edits()
        self.assertEqual((worker.route.reached, len(worker.route.view[0])), ({1}, 1))  # 人还站在那儿
        worker._set_position((250, 80), '水印')
        worker.edit(USE, 2)
        worker._set_position((0, 0), '水印')
        worker._take_edits()
        self.assertEqual(worker.route.reached, {1})

    def test_marks_of_other_maps_cannot_be_clicked(self):
        atlas = self.worker.atlas
        atlas.marks = [mark(9, 0, 0, map=DARK), *atlas.marks]
        self.open()
        picker = self.editor._picker
        self.assertEqual(picker._rows()[0][3:], (4, 3))
        self.assertNotEqual((self.editor._mark_at(self.place(0, 0)) or {}).get('id'), 9)
        self.editor.finish()
        atlas.go(DARK)
        self.open()
        self.assertEqual(self.editor._mark_at(self.place(0, 0))['id'], 9)
        self.editor.finish()
        atlas.go(maps.UNKNOWN)  # 不知道在哪张: 只能挪位置
        self.open()
        self.assertTrue(self.editor.placing)

    def test_far_marks_are_their_own_route(self):
        self.worker.atlas.marks = [*self.worker.atlas.marks, mark(4, 9000, 0, turn=1), mark(5, 9100, 0)]
        self.worker._feed_route()
        found = editor_module.chains(self.editor._groups(), self.worker.route.order, self.worker.route.reached)
        by_place = {here: [(spot.mark['id'], spot.number) for spot in spots] for spots, here in found}
        self.assertEqual((by_place[False], len(by_place[True])), ([(4, 1), (5, None)], 3))
        self.assertEqual(self.editor._arranged_here(), [])  # 改回自动只管眼前这片


class HostTest(TempFolder):
    """真的起那个进程。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(Config, 'config_folder', str(self.folder))
        patch.start()
        self.addCleanup(patch.stop)
        self.host = MapOverlay()
        self.addCleanup(self.host.dispose)

    def wait(self, done, seconds=20):
        deadline = time.time() + seconds
        while not done() and time.time() < deadline:
            self.app.processEvents()
            time.sleep(.01)
        self.assertTrue(done())

    def test_on_change_off(self):
        self.assertFalse(self.host.running)
        self.host.set(ON, True)
        self.wait(lambda: 'state' in self.host.status)
        self.host.set(SCALE, 2)
        self.host.set(ON, False)
        self.wait(lambda: not self.host.running)
        saved = json.loads((self.folder / 'MapOverlay.json').read_text(encoding='utf-8'))
        self.assertEqual((saved[ON], saved[SCALE]), (False, 2.0))

    def test_queued_import_is_saved_when_app_quits_during_shutdown(self):
        self.host.set(ON, True)
        self.wait(lambda: 'state' in self.host.status)
        self.host.set(ON, False)
        data = {'set': 1, 'points': [[60, 3, 1, 0, 8], [500, 0, 2, ABOVE, DARK]]}
        self.host.change_trail(IMPORT, data)
        self.host.dispose()
        self.assertFalse(self.host.running)
        self.assertTrue(self.host.have(data))

    def test_only_native_client_starts_overlay_and_keeps_route_changes(self):
        from ok.core.events import communicate

        manager = mock.Mock()
        manager.get_preferred_device.return_value = {'device': 'browser'}
        manager.uses_child_session.return_value = False
        host = MapOverlay(device_manager=manager)
        self.addCleanup(host.dispose)
        host.set(ON, True)
        self.assertFalse(host.running)
        self.assertEqual(host.status['state'], LOCAL_ONLY)
        host.change_trail(ADD, 1)
        manager.get_preferred_device.return_value = {'device': 'windows'}
        communicate.adb_devices.emit(True)
        self.wait(lambda: 'trails' in host.status)
        self.assertTrue(any(row['set'] == 1 for row in host.trails()[0]))
        manager.uses_child_session.return_value = True
        communicate.overlay_source_changed.emit()
        self.wait(lambda: not host.running)
        self.assertEqual(host.status['state'], LOCAL_ONLY)
        self.assertTrue(host.settings[ON])
        self.assertTrue(any(row['set'] == 1 for row in host.trails()[0]))

    def test_restarts_then_gives_up(self):
        with mock.patch('src.coco.mapoverlay.host._python', return_value='没有这个程序.exe'):
            self.host._retry.setInterval(1)
            self.host.set(ON, True)
            self.wait(lambda: self.host.status.get('state') == FAILED)
        self.assertFalse(self.host.running)

    def test_messages_from_the_overlay(self):
        process = mock.Mock()
        self.host._process = process
        process.readAllStandardOutput.return_value = b'{"settings": {"scale": 2.5, "on": false}}\n{"status": {"sta'
        self.host._config[ON] = True
        self.host._read(process)
        self.assertEqual((self.host.settings[SCALE], self.host.settings[ON]), (2.5, True))
        process.readAllStandardOutput.return_value = b'te": "running"}}\n{"off": true}\n'
        self.host._read(process)
        self.assertEqual((self.host.status, self.host.settings[ON]), ({'state': 'running'}, False))
        self.host._process = None

    def test_the_moved_place_survives_a_restart(self):
        process = mock.Mock()
        self.host._process = process
        process.readAllStandardOutput.return_value = b'{"settings": {"left": 0.0, "top": 0.4, "size": 1.35}}\n'
        self.host._read(process)
        self.host._process = None
        again = MapOverlay()  # 重新打开
        self.addCleanup(again.dispose)
        self.assertEqual((again.settings[LEFT], again.settings[TOP], again.settings[SIZE]), (0, .4, 1.35))

    def test_clear_while_off(self):
        atlas = Atlas()
        WorldTest.paint(atlas.current, 0, 0, 40)
        atlas.marks = [mark(1, 60, 0), mark(2, 90, 0, kept=True)]
        folder = self.folder / 'map_overlay' / 'map'
        atlas.save(folder)
        self.assertEqual(self.host.lost(), 1)
        done = mock.Mock()
        self.host.done.connect(done)
        self.host.clear()
        self.assertFalse(folder.exists())
        with mock.patch('src.coco.mapoverlay.host.clear_folder', side_effect=PermissionError):
            self.host.clear()
        self.assertEqual([call.args for call in done.call_args_list], [(CLEAR, DONE), (CLEAR, FILES_BUSY)])

    def test_routes_with_and_without_the_overlay(self):
        NO_BUILTIN.stop()  # 那个进程里是真的, 这边也用真的
        self.addCleanup(NO_BUILTIN.start)

        def mine():
            return [row for row in self.host.trails()[0] if 'builtin' not in row]

        atlas = Atlas()
        atlas.marks = [mark(1, 60, 0), mark(2, 90, 0)]
        atlas.save(self.folder / 'map_overlay' / 'map')
        self.assertEqual((len(self.host.trails()[0]), mine()), (8, []))
        data = {'set': 1, 'points': [[60, 3, 1, 0, 8], [500, 0, 2, ABOVE, DARK]]}
        self.assertTrue(self.host.change_trail(IMPORT, data))  # 没开着: 直接改存着的
        rows, now, places = self.host.trails()
        self.assertEqual((mine(), places), ([{'id': now, 'set': 1, 'imported': True, 'count': 2,
                                            'maps': [[8, 1], [DARK, 1]]}], [[8, 2]]))  # 「全部标记」不算导入时补的
        self.host.set(ON, True)
        self.wait(lambda: 'trails' in self.host.status)
        self.assertEqual(self.host.trails(), (rows, now, places))
        self.host.change_trail(IMPORT, {**data, 'set': 2})
        self.wait(lambda: len(mine()) == 2)
        self.host.change_trail(USE, now)
        self.wait(lambda: self.host.trails()[1] == now)
        self.host.change_trail(FILL, [39, False])
        self.wait(lambda: len(mine()) == 3)
        self.assertEqual(mine()[-1]['count'], 2)
        self.host.export_trail(now, self.folder / '导出.json')
        self.assertEqual(read_file(self.folder / '导出.json')['points'], [[60, 0, 1, 0, 8], [500, 0, 2, ABOVE, DARK]])
        self.host.set(ON, False)
        self.host.change_trail(REMOVE, now)  # 正在退: 等它退完再改
        self.wait(lambda: not self.host.running)
        self.assertEqual([row['set'] for row in mine()], [2, 39])
        self.assertTrue(self.host.change_trail(FILL, [5, False]))  # 没开着也能套用
        self.assertEqual([(row['set'], row['count']) for row in mine()], [(2, 2), (5, 2), (39, 2)])

    def test_buttons_reach_the_overlay(self):
        done, atlas = [], Atlas()
        atlas.marks = [mark(1, 60, 0), mark(2, 90, 0, kept=True)]
        atlas.save(self.folder / 'map_overlay' / 'map')
        self.host.done.connect(lambda *result: done.append(result))
        self.host.set(ON, True)
        self.wait(lambda: 'state' in self.host.status)
        self.assertEqual((self.host.status['marks'], self.host.lost()), (2, 1))
        self.assertIn('edit_key', self.host.status)
        self.host.replan()
        self.wait(lambda: done)
        self.host.clear()
        self.wait(lambda: len(done) == 2)
        self.assertEqual((done[0][0], done[1]), (REPLAN, (CLEAR, DONE)))


class FakeHost(QObject):
    changed = Signal()
    done = Signal(str, str)

    def __init__(self, **settings):
        super().__init__()
        self._settings, self.status = {**DEFAULTS, **settings}, {'state': 'background', 'tiles': 9, 'marks': 28}
        self.clear, self.replan, self.lost = mock.Mock(), mock.Mock(), mock.Mock(return_value=0)
        self.atlas, self.changes = Atlas(), []

    settings = property(lambda self: dict(self._settings))

    def set(self, key, value):
        self._settings[key] = value
        self.changed.emit()

    def trails(self):
        return trails.listing(self.atlas), self.atlas.trail, trails.spread(self.atlas.marks)

    def mix(self):
        return trails.mixed(self.atlas)

    def change_trail(self, what, target):
        self.changes.append((what, target))
        trails.change(self.atlas, what, target)
        self.changed.emit()
        return True

    def points(self, number):
        return trails.points(self.atlas, number)

    def export_trail(self, number, path, author=None, version=None):
        write_file(self.atlas, number, path, author, version)

    def have(self, data):
        return trails.have(self.atlas, data)


class MapPanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.host = FakeHost(**{ON: True})
        patch = mock.patch.object(og, 'my_app', mock.Mock(map_overlay=self.host), create=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.panel = MapPanel()
        self.addCleanup(self.panel.deleteLater)
        self.panel.show()
        self.app.processEvents()

    def test_status_line(self):
        on, ready = {**DEFAULTS, ON: True, SHOWN: True}, {'state': 'running', 'tiles': 9, 'marks': 28}
        for settings, status, text in ((DEFAULTS, {}, '没打开'), (on, {}, '正在启动'), (on, {'state': FAILED}, '没起来'),
                                       (on, {'state': NO_GAME}, '没找到游戏'), (on, {'state': BAD_SIZE}, '16:9'),
                                       ({**on, SHOWN: False}, ready, '已隐藏'), (on, {**ready, 'tiles': 0}, '开一次大地图'),
                                       (on, {**ready, 'found': True, 'map': 0}, '开一次大地图'),
                                       (on, {**ready, 'found': True, 'map': 8}, '标记 28 个'),
                                       (on, ready, '已打开 · 标记 28 个'),
                                       (on, {**ready, 'kept': 5}, '标记 28 个, 5 个游戏里已删')):
            self.assertIn(text, status_line(settings, status)[1])

    def test_switches_and_sliders(self):
        self.assertIn('前台', self.panel.status_label.text())
        self.assertIn('标记 28 个', self.panel.status_label.text())
        self.panel.cursor_switch.setChecked(True)
        self.assertTrue(self.host.settings[CURSOR])
        self.panel.route_switch.setChecked(False)
        self.assertFalse(self.host.settings[ROUTE])
        self.assertFalse(self.panel.cursor_switch.isEnabled())  # 没有路线就没有下一个点
        self.panel.keep_switch.setChecked(True)
        self.assertTrue(self.host.settings[KEEP])
        self.panel.scale_slider.setValue(200)
        self.panel.opacity_slider.setValue(90)
        self.assertEqual(self.panel.preview.settings[SCALE], 2)  # 预览马上变
        self.assertNotEqual(self.host.settings[SCALE], 2)  # 存盘攒一会儿
        self.host.changed.emit()  # 这时来了状态, 滑条不能跳回去
        self.assertEqual(self.panel.scale_slider.value(), 200)
        self.panel._save()
        self.assertEqual((self.host.settings[SCALE], self.host.settings[OPACITY]), (2, .9))
        self.host.set(SCALE, 1.5)  # 在游戏里按热键改的
        self.assertEqual((self.panel.scale_slider.value(), self.panel.scale_label.text()), (150, '1.5 倍'))
        self.panel.on_switch.setChecked(False)
        self.assertFalse(self.host.settings[ON])

    def test_preview_follows_the_settings(self):
        preview = self.panel.preview
        pictures = [preview.grab().toImage()]
        for change in ({SCALE: 2.5}, {OPACITY: .2}, {ROUTE: False}):
            preview.show_settings({**DEFAULTS, **change})
            pictures.append(preview.grab().toImage())
        for number, picture in enumerate(pictures):
            self.assertFalse(any(picture == other for other in pictures[:number]))

    def test_replan_button(self):
        button = self.panel.replan_button
        self.assertTrue(button.isEnabled())
        with mock.patch.object(panel_module, 'show_toast') as toast:
            button.click()
            self.host.done.emit(REPLAN, DONE)
            self.host.done.emit(CLEAR, DONE)  # 热键清空的, 这里不说
        self.host.replan.assert_called_once_with()
        self.host.clear.assert_not_called()
        self.assertEqual([call.args[1] for call in toast.call_args_list], ['路线已重新规划'])
        self.host.set(ROUTE, False)
        self.assertFalse(button.isEnabled())
        self.host.set(ROUTE, True)
        self.host.status = {**self.host.status, 'marks': 0}
        self.host.changed.emit()
        self.assertFalse(button.isEnabled())

    def test_clear_asks_first(self):
        with mock.patch.object(panel_module, 'Dialog') as dialog, mock.patch.object(panel_module, 'show_toast') as toast:
            dialog.return_value.exec.return_value = False
            self.panel.clear_button.click()
            self.host.clear.assert_not_called()
            self.assertNotIn('游戏里已经删了', dialog.call_args.args[2])
            self.host.lost.return_value = 7
            dialog.return_value.exec.return_value = True
            self.panel.clear_button.click()
            self.host.clear.assert_called_once_with()
            self.assertIn('有 7 个标记游戏里已经删了', dialog.call_args.args[2])
            self.host.done.emit(CLEAR, FILES_BUSY)
        self.assertIn('没清成', toast.call_args.args[1])
        self.host.replan.assert_not_called()

    def cell(self, set_id, imported=False):
        return next(cell for cell in self.panel.trail_card.wall.cells if cell.entry[1:3] == (set_id, '导入' if imported else ''))

    def test_wall_of_sets(self):
        card, atlas = self.panel.trail_card, self.host.atlas
        self.assertEqual((len(card.wall.cells), card.title.text()), (40, '全部标记'))
        self.assertFalse(card.export_button.isEnabled() or card.remove_button.isVisible())
        atlas.marks, atlas.last_id = [mark(1, 0, 0), mark(2, 50, 0)], 2
        self.cell(6).click()
        self.assertEqual((self.host.changes, card.title.text()), ([(ADD, 6)], '沉日劫明'))
        self.assertIn('Ctrl+Alt+E', card.detail.text())
        self.assertTrue(self.cell(6).isChecked())
        atlas.trails = [new_trail(1, 6, [2, 1])]
        self.host.changed.emit()
        self.assertEqual((card.detail.text(), card.remove_button.isVisible()), ('2 个点', True))
        atlas.marks = [mark(1, 0, 0), mark(2, 50, 0, map=DARK)]
        self.host.changed.emit()
        self.assertEqual(card.detail.text(), '2 个点 · 大世界 1, 黯原 1')
        atlas.marks = [mark(1, 0, 0), mark(2, 50, 0)]
        self.host.changed.emit()
        path = Path(tempfile.mkdtemp()) / '路线.json'
        self.addCleanup(shutil.rmtree, path.parent, ignore_errors=True)
        with mock.patch.object(trails_module, 'QFileDialog') as files, \
                mock.patch.object(trails_module, 'show_toast') as toast, \
                mock.patch.object(trails_module, 'Dialog') as dialog:
            files.getOpenFileName.return_value = str(path), ''
            with mock.patch.object(trails_module, 'RouteExport') as export:
                card.export_button.click()
            self.assertEqual((export.call_args.args, export.return_value.exec.call_count), ((card, self.host, 1, 6), 1))
            self.host.export_trail(1, path)
            card.import_button.click()
            self.assertEqual((card.detail.text(), len(card.wall.cells)), ('2 个点 · 导入', 41))
            self.assertEqual((self.cell(6).isChecked(), self.cell(6, True).isChecked()), (False, True))
            path.write_text('不是')
            card.import_button.click()
            self.assertEqual([call.kwargs['title'] for call in toast.call_args_list], ['已导入', '没导入'])
            dialog.return_value.exec.return_value = False
            card.remove_button.click()
            self.assertEqual(len(atlas.trails), 2)
            dialog.return_value.exec.return_value = True
            card.remove_button.click()
        self.assertEqual((len(atlas.trails), atlas.trail, card.title.text()), (1, ALL, '全部标记'))

    def test_builtin_route_can_be_put_back(self):
        card, atlas = self.panel.trail_card, self.host.atlas
        points = [[x, 0, 1, 0, 8] for x in (0, 100, 200)]
        with mock.patch.object(trails, 'builtin', lambda: {'a': {'set': 6, 'points': points, 'edition': 1, 'note': '早上刷'}}):
            trails.add_builtin(atlas)
            self.host.changed.emit()
            cell = next(cell for cell in card.wall.cells if cell.entry[1] == 6)
            cell.click()
            self.assertEqual((card.detail.text(), cell.text()), ('3 个点 · 预装 · 早上刷', '沉日劫明 3 个点 · 预装'))
            self.assertEqual((card.remove_button.isVisible(), card.reset_button.isVisible(), card.reset_button.isEnabled()),
                             (True, True, False))
            atlas.trails = [{**atlas.walking, 'stops': atlas.walking['stops'][::-1]}]
            self.host.changed.emit()
            with mock.patch.object(trails_module, 'Dialog') as dialog:
                dialog.return_value.exec.return_value = False
                card.reset_button.click()
                self.assertEqual(atlas.walking['stops'], [3, 2, 1])
                dialog.return_value.exec.return_value = True
                card.reset_button.click()
            self.assertEqual((atlas.walking['stops'], card.reset_button.isEnabled()), ([1, 2, 3], False))
            self.cell(ALL).click()
            self.assertFalse(card.reset_button.isVisible())

    def test_several_sets_at_once(self):
        card, atlas = self.panel.trail_card, self.host.atlas
        atlas.marks, atlas.last_id = [mark(1, 0, 0), mark(2, 50, 0), mark(3, 90, 0, map=DARK)], 3
        atlas.trails, atlas.last_trail = [new_trail(1, 6, [2, 1]), new_trail(2, 7, [2, 3])], 2
        self.host.changed.emit()
        self.cell(6).click()
        card.many_switch.click()
        self.cell(7).click()
        self.assertEqual((atlas.trail, self.cell(6).isChecked(), self.cell(7).isChecked(), self.cell(ALL).isChecked()),
                         (MIX, True, True, False))
        self.assertEqual((card.title.text(), card.detail.text()), ('2 条一起走', '3 个点 · 大世界 2, 黯原 1 · 沉日劫明、隐世回光'))
        self.assertFalse(any(button.isVisible() for button in (card.export_button, card.remove_button, card.fill_button)))
        with mock.patch.object(trails_module, 'show_toast') as toast:
            self.cell(9).click()  # 还没有路线
        self.assertEqual((toast.call_count, atlas.trail), (1, MIX))
        card.many_switch.click()  # 关了: 只留先选的
        self.assertEqual((atlas.trail, card.title.text(), card.export_button.isVisible()), (1, '沉日劫明', True))
        trails.change(atlas, PICK, 2)  # 在游戏里选的, 开关跟着开
        self.host.changed.emit()
        self.assertTrue(card.many_switch.isChecked())
        self.cell(ALL).click()
        self.assertEqual((atlas.trail, card.title.text()), (ALL, '全部标记'))

    def test_give_all_marks_to_the_chosen_set(self):
        card, atlas = self.panel.trail_card, self.host.atlas
        self.assertFalse(card.fill_button.isVisible())  # 选着「全部标记」用不上
        self.cell(39).click()
        self.assertEqual((card.fill_button.isVisible(), card.fill_button.isEnabled()), (True, False))  # 还没有标记
        atlas.marks, atlas.last_id = [mark(1, 0, 0), mark(2, 50, 0)], 2
        self.host.changed.emit()
        with mock.patch.object(trails_module, 'Dialog') as dialog:
            card.fill_button.click()
            dialog.assert_not_called()
            self.assertEqual(card.detail.text(), '2 个点')
            atlas.trails = [{**atlas.walking, 'stops': [2]}]
            self.host.changed.emit()
            dialog.return_value.exec.return_value = False
            card.fill_button.click()
            self.assertEqual(atlas.walking['stops'], [2])  # 没答应就不动
            self.assertIn('现在的 1 个点会换成全部标记的 2 个', dialog.call_args.args[2])
            dialog.return_value.exec.return_value = True
            card.fill_button.click()
            self.assertEqual(sorted(atlas.walking['stops']), [1, 2])
            trails.change(atlas, IMPORT, {'set': 6, 'points': [[0, 0, 1, 0, 8]]})
            self.host.changed.emit()
            card.fill_button.click()
            self.assertIn('导入的那条留着', dialog.call_args.args[2])
        self.assertEqual([(row['set'], row['imported'], row['count']) for row in trails.listing(atlas)],
                         [(6, False, 2), (6, True, 1), (39, False, 2)])

    def test_wall_fits_any_width(self):
        wall = self.panel.trail_card.wall
        for width in (330, 1094, 1700):
            wall.resize(width, 10)
            places = [cell.geometry() for cell in wall.cells]
            self.assertTrue(all(wall.rect().contains(place) for place in places), width)
            self.assertFalse(any(a.intersects(b) for i, a in enumerate(places) for b in places[:i]), width)

    def test_busy_hotkeys(self):
        self.host.status = {**self.host.status, 'busy_keys': ['H', '↓']}
        self.host.changed.emit()
        self.assertEqual([label.text() == '被别的软件占用' for _, _, label, _ in self.panel.hotkeys],
                         [True, False, False, False, True, False, False, False])
        cap, label = self.panel.hotkeys[1][1:3]
        self.assertEqual((cap.text, label.text()), ('E', '标标记, 挪位置'))
        self.host.status = {**self.host.status, 'edit_key': 'P'}
        self.host.changed.emit()
        self.assertEqual(cap.text, 'P')


if __name__ == '__main__':
    unittest.main()
