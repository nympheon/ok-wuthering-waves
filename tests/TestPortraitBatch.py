import inspect
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ok import Box, FeatureSet, TaskDisabledException
from ok.task.task import FindFeature
from src.char.CharFactory import char_names, find_best_portrait
from src.coco.recorder import hooks


ROOT = Path(__file__).resolve().parents[1]


class TestPortraitBatch(unittest.TestCase):
    def setUp(self):
        features = FeatureSet(False, None, .002, .002, template_folder=str(ROOT / 'assets/templates'))
        self.executor = SimpleNamespace(feature_set=features, scene=None, frame=np.zeros((64, 64, 3), np.uint8),
                                        is_executor_thread=lambda: True)
        self.task = FindFeature(self.executor, None)
        self.box = Box(0, 0, 64, 64)

    def test_registration_order_breaks_exact_ties_only(self):
        first, second = list(char_names)[:2]
        a = Box(30, 30, 8, 8, .91, first)
        b = Box(0, 0, 8, 8, .91, second)
        with patch.object(self.task, 'find_feature', return_value=[b, a]) as batch:
            self.assertIs(find_best_portrait(self.task, self.box, .8), a)
            batch.assert_called_once_with(list(char_names), box=self.box, threshold=.8,
                                          frame=self.executor.frame, limit=1)
            b.confidence += .000001
            self.assertIs(find_best_portrait(self.task, self.box, .8), b)
            batch.return_value = []
            self.assertIsNone(find_best_portrait(self.task, self.box, .6))

    def test_failure_uses_the_original_frame_and_never_swallows_cancellation(self):
        original = self.executor.frame
        first = next(iter(char_names))

        def fail(*args, **kwargs):
            self.executor.frame = None
            raise RuntimeError('worker failed')

        def match(name, *, box, frame, threshold):
            self.assertIs(frame, original)
            self.assertEqual(threshold, .6)
            return Box(0, 0, 8, 8, .9, name)

        with patch.object(self.task, 'find_feature', side_effect=fail), \
                patch.object(self.task, 'find_one', side_effect=match) as reads:
            self.assertEqual(find_best_portrait(self.task, self.box, .6).name, first)
            self.assertEqual(reads.call_count, len(char_names))
        self.executor.frame = original
        with patch.object(self.task, 'find_feature', side_effect=TaskDisabledException), \
                self.assertRaises(TaskDisabledException):
            find_best_portrait(self.task, self.box, .6)

    def test_registered_images_match_serial_search_at_both_thresholds(self):
        for image in ('hiyuki-skin-inactive.png', 'lily-start.png'):
            self.executor.frame = cv2.imread(str(ROOT / 'ok_templates' / image))
            self.assertIsNotNone(self.executor.frame)
            for slot in (1, 2, 3):
                box = self.task.get_box_by_name(f'box_char_{slot}')
                for threshold in (.6, .8):
                    with self.subTest(image=image, slot=slot, threshold=threshold):
                        expected = self.task.find_best_match_in_box(box, char_names, threshold)
                        with patch.object(self.task, 'find_one', side_effect=AssertionError('unexpected fallback')):
                            self.assertEqual(find_best_portrait(self.task, box, threshold), expected)

    def test_detailed_recording_keeps_each_read_and_the_final_winner(self):
        self.executor.frame = cv2.imread(str(ROOT / 'ok_templates/hiyuki-skin.png'))
        box = self.task.get_box_by_name('box_char_1')
        run = SimpleNamespace(task=self.task, settings={'reads': True})
        read = Mock()
        self.executor._axis_recording = SimpleNamespace(run=run, owner=SimpleNamespace(enabled=True), read=read)
        for method in ('find_feature', 'find_best_match_in_box'):
            wrapper = hooks._read_call('Template', inspect.unwrap(getattr(FindFeature, method)))
            self.enterContext(patch.object(FindFeature, method, wrapper))
        winner = find_best_portrait(self.task, box, .6)
        self.assertIsNotNone(winner)
        self.assertEqual(read.call_count, len(char_names) + 1)
        self.assertEqual(read.call_args.args[1]['value'], str(winner.name))
        run.settings['reads'] = False
        with patch.object(self.task, 'find_one', side_effect=AssertionError('expected batch')):
            self.assertEqual(find_best_portrait(self.task, box, .6), winner)
