import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
from ok import Box

from src.coco import boss_book as book


W, H = 2560, 1440
PAGES_40 = json.loads((Path(__file__).parent / 'data/boss_book_pages_4.0_2560x1440.json').read_text('utf-8'))


class FakeBookTask:
    """不走 __init__；ocr/find_feature 按录下来的页返回，滚轮翻到下一页。"""
    width = 2560
    height = 1440
    game_lang = 'zh_CN'
    frame = None  # 没有画面认不出滚动条，走滚轮

    @classmethod
    def make(cls, category, pages=PAGES_40):
        task = object.__new__(cls)
        task.pages = pages[category]
        task.page = 0
        task.clicked = None
        task.logs = []
        return task

    def _current(self):
        return self.pages[min(self.page, len(self.pages) - 1)]

    def ocr(self, x, y, to_x, to_y, **kwargs):
        return [Box(int(tx * self.width), int(ty * self.height), 200, 40, name=text)
                for text, tx, ty in self._current()['texts'] if x <= tx <= to_x and y <= ty <= to_y]

    def find_feature(self, *args, **kwargs):
        return [Box(int(bx * self.width), int(by * self.height), 60, 60, name='boss_proceed')
                for bx, by in self._current()['btns']]

    def box_of_screen(self, *args, **kwargs):
        return None

    def scroll_relative(self, x, y, count):
        # 负数往下翻一页（录的就是一次滚 10 格一页）；正数往上，滚到顶不再动
        if count < 0:
            self.page = min(self.page + 1, len(self.pages) - 1)
        else:
            self.page = max(0, self.page - max(1, count // 10))

    def click_box(self, box, *args, **kwargs):
        self.clicked = box

    def next_frame(self):
        return None

    def sleep(self, *args, **kwargs):
        pass

    def draw_boxes(self, *args, **kwargs):
        pass

    def tr(self, message):
        return message

    def log_info(self, message, *args, **kwargs):
        self.logs.append(message)


class GuidebookTest(unittest.TestCase):
    def test_old_position_preserved(self):
        self.assertEqual(book.migrated_option('qiangdi', 1), '天傀劫煞')
        self.assertEqual(book.migrated_option('zhange', 1), '天演溯心（定序诸理之律）')
        self.assertIn('沙多里斯（划定时代之锚）', book.known_options('zhange'))

    def test_recorded_pages(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(book, 'LEARNED_FILE', Path(tmp) / 'names.json'):
            for category, names in book.SEED_NAMES.items():
                for name in names:
                    with self.subTest(category=category, name=name):
                        task = FakeBookTask.make(category)
                        clicked = book.click_boss(task, category, name, 1)
                        self.assertIsNotNone(task.clicked)
                        self.assertLessEqual(book._edit_distance(book.normalize(clicked), book.normalize(name)), 1)

    def test_scrollbar_reaches_later_rows_without_wheel(self):
        task = FakeBookTask.make('qiangdi')
        clicks = []

        def scroll(x, y):
            clicks.append((x, y))
            task.page += 1

        task.click_relative = scroll
        task.scroll_relative = self.fail
        with tempfile.TemporaryDirectory() as tmp, patch.object(book, 'LEARNED_FILE', Path(tmp) / 'names.json'), \
                patch.object(book, '_book_bar', return_value=book.BookBar(.2, .35, .2)):
            self.assertEqual(book.click_boss(task, 'qiangdi', '伪作的神王', 1), '伪作的神王')
        self.assertTrue(clicks)
        self.assertTrue(all(x == book.BAR_X and .35 < y < book.BAR_END for x, y in clicks))

    def test_read_bar_from_picture(self):
        # 2K 实测的位置和灰度：滑块 215，细线比两边暗，两边从上往下越来越亮
        for size in ((2560, 1440), (1920, 1080)):
            for top, bottom, track in ((285, 451, 285), (668, 835, 286), (859, 1141, 364), (1100, 1267, 286)):
                with self.subTest(size=size, top=top):
                    picture = np.repeat(np.linspace(20, 170, H)[:, None], W, axis=1)
                    picture[track:1240, 2490:2494] *= 0.6
                    picture[top:bottom, 2488:2496] = 215
                    picture = np.repeat(picture.astype(np.uint8)[:, :, None], 3, axis=2)
                    task = SimpleNamespace()
                    task.frame = cv2.resize(picture, size, interpolation=cv2.INTER_AREA)
                    bar = book._book_bar(task.frame)
                    for got, want in zip(bar, (top, bottom, track)):
                        self.assertAlmostEqual(got * H, want, delta=4)
                    task.frame = np.zeros((size[1], size[0], 3), np.uint8)
                    self.assertIsNone(book._book_bar(task.frame))
