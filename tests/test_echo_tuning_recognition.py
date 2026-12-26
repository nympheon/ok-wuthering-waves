import logging
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
from ok.feature.Box import Box
from ok.task.task import OCR

from src.echo_tuning.recognition import read_level, read_preview, read_stats


ROOT = Path(__file__).resolve().parents[1]
PREVIEW = 'ok_templates/cb0618f6-BitBlt_True_3840x2160_1742563473858.5857_original.png'
FIVE = (('暴击伤害', 15.0), ('共鸣解放伤害加成', 10.1), ('共鸣效率', 11.6),
        ('防御百分比', 10.0), ('防御', 50.0))


class EchoImages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Exercise both real ok-script OCR paths, with no runtime or user config.
        from src.ocr import CpuEcoreOCR
        engine = CpuEcoreOCR(logger=logging.getLogger(__name__))
        cls.task = OCR.__new__(OCR)
        cls.task._executor = SimpleNamespace(
            config={'ocr': {'default': {'lib': 'onnxocr'}, 'auto_simplify': True}},
            ocr_lib=lambda name: engine, ocr_po_translation=None, locale='zh_CN', text_fix={},
            blocked_by_pause=lambda: False, check_enabled=lambda: None,
        )
        cls.task.log_debug = False
        cls.task.ocr_default_threshold = .2

    def load(self, path):
        image = cv2.imread(str(ROOT / path))
        self.assertIsNotNone(image, path)
        self.task.executor.frame = image

    def test_stats_from_both_layouts(self):
        for path, target in [('ok_templates/1.png', (('重击伤害加成', 7.1),)),
                             ('ok_templates/8.png', (('重击伤害加成', 7.1),)),
                             ('tests/images/find_add_mat.png', FIVE)]:
            with self.subTest(path=path):
                self.load(path)
                self.assertEqual(read_level(self.task), 5 * len(target))
                self.assertIsNone(read_preview(self.task))
                with patch.object(self.task, 'ocr', wraps=self.task.ocr) as regular:
                    self.assertEqual(read_stats(self.task, len(target)), target)
                    regular.assert_not_called()
                # A partial recognition-only result must fall back on the exact same frame.
                with patch.object(self.task, 'ocr_batch', return_value=[None, None]) as batch, \
                        patch.object(self.task, 'ocr', wraps=self.task.ocr) as regular:
                    self.assertEqual(read_stats(self.task, len(target)), target)
                    self.assertIs(batch.call_args.kwargs['frame'], regular.call_args.kwargs['frame'])
                self.assertIsNone(read_stats(self.task, 2))

    def test_bag_and_preview_are_distinct(self):
        self.load('tests/images/echo_enhance.png')
        self.assertEqual(read_level(self.task, bag=True), 0)
        self.assertIsNone(read_level(self.task))
        self.assertIsNone(read_stats(self.task, 1))
        self.load(PREVIEW)
        self.assertIsNone(read_level(self.task))
        self.assertEqual(read_preview(self.task), 5)
        self.assertEqual(read_preview(self.task, current=0), 5)
        self.assertIsNone(read_preview(self.task, current=5))
        self.assertIsNone(read_stats(self.task, 5))  # All five are unopened placeholders.
        self.task.executor.frame = cv2.resize(self.task.frame, (1920, 1080), interpolation=cv2.INTER_AREA)
        self.assertEqual(read_preview(self.task), 5)

    def test_obscured_and_empty_screens(self):
        self.load('ok_templates/echo_enhance.png')  # Material overflow dialog.
        for image in (self.task.frame, np.zeros((720, 1280, 3), dtype=np.uint8)):
            self.task.executor.frame = image
            self.assertIsNone(read_level(self.task))
            self.assertIsNone(read_level(self.task, bag=True))
            self.assertIsNone(read_preview(self.task))
            self.assertIsNone(read_stats(self.task, 1))


def row(index, label, value):
    y = 345 + 43 * index
    return Box(245, y, 140, 26, name=label), Box(580, y - 2, 69, 30, name=value)


class EchoReadings(unittest.TestCase):
    def setUp(self):
        self.task = SimpleNamespace(frame=np.zeros((1080, 1920, 3), dtype=np.uint8), ocr=Mock())

    def test_unordered_rows_traditional_and_flat_stats(self):
        self.task.ocr.return_value = [
            *row(3, '防禦', '50'), *row(1, '暴擊傷害', '15.0％'),
            *row(2, '防禦', '10.0%'), *row(0, '暴 擊', '６．９％'),
            Box(245, 515, 290, 26, name='強化至+25並激活輔音屬性'),
        ]
        self.assertEqual(read_stats(self.task, 4),
                         (('暴击', 6.9), ('暴击伤害', 15), ('防御百分比', 10), ('防御', 50)))

    def test_all_other_names(self):
        for label, value, expected in [
            ('攻擊', '40', ('攻击', 40)), ('攻击', '7.9%', ('攻击百分比', 7.9)),
            ('生命', '580', ('生命', 580)), ('生命', '11.6%', ('生命百分比', 11.6)),
            ('共鳴技能傷害加成', '10.9%', ('共鸣技能伤害加成', 10.9)),
            ('普攻伤害加成', '7.1%', ('普攻伤害加成', 7.1)),
        ]:
            with self.subTest(label=label, value=value):
                self.task.ocr.return_value = row(0, label, value)
                self.assertEqual(read_stats(self.task, 1), (expected,))

    def test_uncertain_readings_fail_closed(self):
        first, rate = row(0, '暴击', '6.9%')
        second, damage = row(1, '暴击伤害', '13.8%')
        for count, boxes in [
            (1, []), (1, [first]), (1, [first, damage]), (2, [first, second, damage]),
            (2, [first, rate, *row(1, '暴击', '9.3%')]),
            (2, [first, rate, *row(2, '暴击伤害', '13.8%')]),
            (1, row(0, '攻击', '10.1')), (1, row(0, '防御', '5O')),
            (1, row(0, '暴击', '6.8%')), (1, row(0, '暴击伤害', '15')),
            (1, row(0, '不明属性', '7.1%')), (1, row(0, '强化至+10并激活辅', '1')),
        ]:
            with self.subTest(boxes=boxes):
                self.task.ocr.return_value = boxes
                self.assertIsNone(read_stats(self.task, count))
        rate.confidence = .4
        self.task.ocr.return_value = [first, rate]
        self.assertIsNone(read_stats(self.task, 1))

    def test_low_confidence_or_unavailable_batch_uses_regular_ocr(self):
        label, noisy = row(0, '暴击', '9.9%')
        noisy.confidence = .84
        self.task.ocr.return_value = row(0, '暴击', '6.9%')
        self.task.ocr_batch = Mock(side_effect=[[label, noisy], ValueError(), RuntimeError()])
        with patch('src.echo_tuning.recognition._line_boxes', return_value=[label, noisy]):
            for _ in range(3):
                self.assertEqual(read_stats(self.task, 1), (('暴击', 6.9),))
        self.assertEqual(self.task.ocr.call_count, 3)

    def test_level_requires_an_explicit_unambiguous_plus(self):
        for text in ['0', '+O', '+26', '+0 +5', '+5MAX', '+10>>+5', '+5>>+5']:
            self.task.ocr.return_value = [Box(201, 195, 48, 35, name=text)]
            self.assertIsNone(read_level(self.task), text)
            self.assertIsNone(read_preview(self.task), text)
        self.task.ocr.return_value = [Box(201, 195, 48, 35, name='＋２０'),
                                      Box(251, 195, 32, 35, name='》'),
                                      Box(285, 195, 80, 35, name='+25MAX')]
        self.assertIsNone(read_level(self.task))
        self.assertEqual(read_preview(self.task), 25)
        self.task.ocr.return_value = [Box(285, 195, 60, 35, name='+25')]
        self.assertIsNone(read_level(self.task))
