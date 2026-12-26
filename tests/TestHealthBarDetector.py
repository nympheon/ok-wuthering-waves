import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ok import color_range_to_bound, find_color_rectangles
from ok.device.capture_methods.base import BaseWindowsCaptureMethod
from ok.util.handler import ExitEvent
from src.combat.CombatCheck import CombatCheck, enemy_health_color_red
from src.combat.health_bar import HealthBarDetector, local_health_bars


RED = (60, 70, 205)
BOSS = (55, 90, 250)


class TestHealthBarDetector(unittest.TestCase):
    def setUp(self):
        method = BaseWindowsCaptureMethod(None)
        method._size = (3840, 2160)
        self.frame = np.zeros((2160, 3840, 3), np.uint8)
        self.executor = SimpleNamespace(frame=self.frame, method=method, exit_event=ExitEvent(),
                                        is_executor_thread=lambda: True,
                                        device_manager=SimpleNamespace(supported_ratio=None))
        self.addCleanup(self.executor.exit_event.set)
        self.task = CombatCheck.__new__(CombatCheck)
        self.task._executor = self.executor
        self.task.is_browser = lambda: False
        self.task.draw_boxes = Mock()
        self.task._in_combat = True
        self.task.boss_health_box = None

    def test_boundaries_threshold_and_single_pixel_gaps_match_full_image(self):
        # Cross all three joins. One contour has a hole, another is split in two.
        for join in (540, 1080, 1620):
            self.frame[join - 4:join + 5, :112] = RED
        self.frame[540, 55] = 0
        self.frame[1080, :112] = 0
        self.frame[1616:1625, 55] = 0
        self.frame[-10:, -100:] = RED
        self.frame[-5, -75:-25] = 0  # Exactly 95% fill.
        self.frame[0:10, 0:100] = RED
        self.frame[4, 24:75] = 0  # Just below the threshold.

        detector = HealthBarDetector()
        self.addCleanup(detector.stop)
        raw = cv2.inRange(self.frame, *color_range_to_bound(enemy_health_color_red))
        mask = detector.mask(self.frame, enemy_health_color_red)
        self.assertTrue(np.array_equal(mask, raw))
        for width in (12, 100):
            expected = find_color_rectangles(self.frame, enemy_health_color_red, width, 9, max_height=27)
            self.assertEqual(len(expected), 4 if width == 12 else 2)
            self.assertEqual(detector.find(self.frame, enemy_health_color_red, width, 9, 27), expected)
        self.frame.fill(0)
        self.assertEqual(detector.find(self.frame, enemy_health_color_red, 12, 9, 27), [])
        self.assertIs(detector.mask(self.frame, enemy_health_color_red), mask)

    def test_red_bar_precedes_boss_and_boss_state_updates_only_after_red_disappears(self):
        self.frame[95:111, 1300:1500] = BOSS
        self.frame[536:545, 120:132] = RED  # Valid only once combat has started.
        self.assertTrue(self.task.has_health_bar())
        self.assertEqual(self.task.draw_boxes.call_args.args[0], 'enemy_health_bar_red')
        self.assertIsNone(self.task.boss_health_box)
        self.task._in_combat = False
        self.assertTrue(self.task.has_health_bar())
        self.assertEqual(self.task.boss_health_box.x, 1306)
        self.assertEqual(self.task.boss_health.shape, (16, 10, 3))
        self.frame[95:111, 1700:1900] = BOSS
        self.assertFalse(self.task.has_health_bar())  # Ambiguous boss rectangles.
        self.frame.fill(0)
        self.assertFalse(self.task.has_health_bar())

    def test_worker_failure_keeps_the_same_frame_and_stops_the_pool(self):
        self.frame[535:546, 400:600] = RED
        original = cv2.inRange

        def fail_stripe(frame, *args, **kwargs):
            if len(frame) == 540:
                self.executor.frame = None
                raise RuntimeError('stripe failed')
            return original(frame, *args, **kwargs)

        with patch.object(cv2, 'inRange', side_effect=fail_stripe):
            self.assertTrue(self.task.has_health_bar())
        detector = self.executor._health_bar_detector
        self.assertTrue(detector.stopped)
        self.assertIsNone(detector._mask)
        self.executor.frame = self.frame
        with patch.object(detector, 'find', side_effect=AssertionError('disabled')):
            self.assertTrue(self.task.has_health_bar())

    def test_pool_startup_failure_still_uses_the_original_detector(self):
        self.frame[530:547, 700:860] = RED
        with patch('src.combat.health_bar.ThreadPoolExecutor', side_effect=RuntimeError('startup failed')):
            self.assertTrue(self.task.has_health_bar())
        self.assertFalse(hasattr(self.executor, '_health_bar_detector'))

    def test_unsupported_inputs_and_other_threads_stay_on_framework_path(self):
        def probe(frame, browser=False):
            return local_health_bars(self.executor, frame, enemy_health_color_red, 12, 9, 27, browser)

        self.assertIsNone(probe(self.frame, browser=True))
        self.assertIsNone(probe(self.frame[:1080, :1920]))
        self.assertIsNone(probe(self.frame[:, ::-1]))
        with patch.object(self.executor, 'is_executor_thread', return_value=False):
            self.assertIsNone(probe(self.frame))
        with patch.object(self.executor, 'method', object()):
            self.assertIsNone(probe(self.frame))
        self.assertFalse(hasattr(self.executor, '_health_bar_detector'))
        self.assertEqual(probe(self.frame), [])
        detector = self.executor._health_bar_detector
        self.assertIsNotNone(detector._mask)
        self.assertIsNone(probe(self.frame[:1080, :1920]))
        self.assertIsNone(detector._mask)
        self.assertEqual(probe(self.frame), [])
        self.executor.exit_event.set()
        self.assertTrue(detector.stopped)
        self.assertIsNone(detector._mask)
