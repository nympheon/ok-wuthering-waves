"""只使用仓库已有图片，模拟从客户区截取号位窄条。"""
import unittest
from pathlib import Path

import cv2
import numpy as np

from src.coco.guide.slot_reader import SlotReader


ROOT = Path(__file__).resolve().parents[1]


def image(name):
    return cv2.imdecode(np.fromfile(ROOT / name, dtype=np.uint8), cv2.IMREAD_COLOR)


class GuideSlotReaderTest(unittest.TestCase):
    def setUp(self):
        self.reader = SlotReader()

    def crop(self, frame):
        height, width = frame.shape[:2]
        x, y, w, h = self.reader.region(width, height)
        self.assertLess(w * h, width * height * .005)
        return frame[y:y + h, x:x + w].copy()

    def test_fast_switches_use_current_frame_without_repeating_the_old_slot(self):
        first = self.crop(image('ok_templates/hiyuki-skin.png'))
        second = self.crop(image('tests/images/douling_gua_g.png'))
        third = self.crop(image('ok_templates/hiyuki-skin-inactive.png'))
        for i, expected in enumerate((1, 2, 1, 2, 3, 1)):
            frame = (first, second, third)[expected - 1]
            self.assertEqual(self.reader.read(frame, 10 + i * .016), expected)

    def test_scaled_and_ultrawide_images_use_right_aligned_digits(self):
        original = image('ok_templates/hiyuki-skin-inactive.png')
        for height in (720, 900, 1080, 1440, 2160):
            with self.subTest(height=height):
                scaled = cv2.resize(original, (height * 16 // 9, height), interpolation=cv2.INTER_AREA)
                self.assertEqual(self.reader.read(self.crop(scaled), 1), 3)
        normal = image('tests/images/in_combat.png')
        wide = cv2.copyMakeBorder(normal, 0, 0, 500, 0, cv2.BORDER_CONSTANT)
        self.assertEqual(self.reader.read(self.crop(wide), 2), 1)

    def test_weak_matches_require_consecutive_independent_frames(self):
        weak = self.crop(image('tests/images/absorb.png'))
        self.assertIsNone(self.reader.read(weak, 1))
        self.assertIsNone(self.reader.read(weak, 1))
        self.assertIsNone(self.reader.read(np.zeros_like(weak), 1.02))
        self.assertIsNone(self.reader.read(weak, 1.04))
        self.assertIsNone(self.reader.read(weak, 1.7))
        self.reader.region(1920, 1080)
        self.assertEqual(self.reader.read(weak, 1.72), 2)
        self.reader.region(3840, 2160)
        self.assertIsNone(self.reader.read(weak, 1.74))
        self.reader.region(1920, 1080)
        self.assertIsNone(self.reader.read(weak, 1.76))
        self.assertIsNone(self.reader.region(640, 360))
        self.assertIsNone(self.reader.read(weak, 1.78))

    def test_duo_dimmed_hud_and_partial_or_extra_digits_are_never_enough(self):
        duo = self.crop(image('ok_templates/WindowsGraphicsCaptureMethod_3840x2160_title_None_Client-Win64-Shipping-exe_'
                              '3840x2160_459936_1_False_1727011470332-693_original_png.rf.e04d81f33cb471525371c0aeb7ba202b.jpg'))
        dim = self.crop(image('ok_templates/664081ea-WindowsGraphicsCaptureMethod_3840x2160_title_None_'
                              'Client-Win64-Shippin_HFdZtL0.png'))
        first = self.crop(image('ok_templates/hiyuki-skin.png'))
        third = self.crop(image('ok_templates/hiyuki-skin-inactive.png'))
        # 一号位上场时只显示 2、3，三号位上场时只显示 1、2。交换顶部数字模拟切换过渡。
        top = len(first) // 4
        all_three = np.concatenate((third[:top], first[top:]))
        partial = np.concatenate((first[:top], third[top:]))
        for label, frame in (('二人队', duo), ('暗淡', dim), ('遮挡', partial), ('三个数字', all_three)):
            with self.subTest(label=label):
                self.assertEqual(self.reader.read(first, 2), 1)
                self.assertIsNone(self.reader.read(frame, 2.02))
                self.assertIsNone(self.reader.read(frame, 2.04))
