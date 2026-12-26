"""Frame-local concerto reuse through a native rotation and the macro reader."""

import unittest
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ok import Box
from src.char.BaseChar import Elements
from src.char.Zhezhi import Zhezhi
from src.coco.macrokit import MacroKit
from src.coco.recorder.timing import CombatTiming
from src.scene.WWScene import WWScene
from src.task.BaseCombatTask import BaseCombatTask


class TestConcertoReuse(unittest.TestCase):
    def setUp(self):
        self.frame = cv2.imread('tests/images/con_ring/2k_tint_fire_90.png')
        height, width = self.frame.shape[:2]
        task = self.task = BaseCombatTask.__new__(BaseCombatTask)
        task.scene = WWScene.__new__(WWScene)
        task.scene.reset()
        self.timing = CombatTiming()
        run = SimpleNamespace(task=task, scheduled_task=task, thread_id=get_ident(), timing=self.timing)
        task._executor = SimpleNamespace(frame=self.frame, current_task=task, _axis_recording=SimpleNamespace(run=run))
        task.get_con_box = lambda: Box(0, 0, width, height)
        task.draw_boxes = Mock()
        self.char = Zhezhi(task, 0, ring_index=Elements.FIRE)
        self.char.char_carlotta = SimpleNamespace(get_ready=lambda: False)
        self.char.is_current_char = True
        task.chars = [self.char]

    def test_partial_ring_in_zhezhi_rotation_draws_both_reads_and_measures_once(self):
        self.assertFalse(self.char.con_lock())
        self.assertGreater(self.char.current_con, 0.6)
        self.assertLess(self.char.current_con, 1)
        self.assertEqual(self.task.draw_boxes.call_count, 2)
        for args, _ in self.task.draw_boxes.call_args_list:
            self.assertEqual(args[1].confidence, self.char.current_con)
        summary = self.timing.summary()
        self.assertEqual(summary['ms']['concerto']['count'], 1)
        self.assertEqual(summary['reuse']['concerto'], 1)

    def test_next_frame_input_reload_element_and_box_all_invalidate(self):
        task = self.task
        first = task.get_current_con()
        task.executor.frame = self.frame.copy()
        self.assertEqual(task.get_current_con(), first)
        task.scene.reset()  # Input clears the scene even if the capture buffer is reused.
        self.assertEqual(task.get_current_con(), first)
        replacement = Zhezhi(task, 0, ring_index=Elements.FIRE)
        replacement.is_current_char = True
        task.chars[0] = replacement
        self.assertEqual(task.get_current_con(), first)
        replacement.ring_index = Elements.WIND
        self.assertNotEqual(task.get_current_con(), first)
        task.get_con_box = lambda: Box(1, 1, 30, 30)
        task.get_current_con()
        self.assertEqual(self.timing.summary()['ms']['concerto']['count'], 6)

    def test_hidden_hud_does_not_lock_unknown_element_or_pollute_next_frame(self):
        self.char.ring_index = -1
        self.task.executor.frame = np.zeros_like(self.frame)
        self.assertEqual(self.task.get_current_con(), 0)
        self.assertEqual(self.char.ring_index, -1)
        self.task.executor.frame = self.frame
        self.char.ring_index = Elements.FIRE
        self.assertGreater(self.task.get_current_con(), 0.6)

    def test_direct_macro_press_release_and_pause_clear_only_the_concerto_read(self):
        task = self.task
        task.scene.cd_refreshed = True
        task.get_current_con()
        release = Mock(return_value=True)
        with patch('src.coco.recorder.hooks.note_automation_input'), \
                patch('src.task.BaseCombatTask.set_direct_mouse_release') as track:
            task.track_direct_macro_attack(True, release)
            task.get_current_con()
            track.call_args.args[1]()
            release.assert_called_once_with(True)
            task.get_current_con()
            task.track_direct_macro_attack(False, release)
            task.get_current_con()
        self.assertEqual(self.timing.summary()['ms']['concerto']['count'], 4)
        self.assertTrue(task.scene.cd_refreshed)

    def test_hot_reload_clears_concerto_when_current_character_is_reused(self):
        task = self.task
        task._char_reload_requested = Event()
        task.get_current_con()
        task._reload_before_action()
        task.get_current_con()
        self.assertEqual(self.timing.summary()['ms']['concerto']['count'], 1)
        task._char_reload_requested.set()
        with patch('src.task.BaseCombatTask.apply_team_char_classes', return_value=[self.char]):
            task._reload_before_action()
        task.get_current_con()
        self.assertEqual(self.timing.summary()['ms']['concerto']['count'], 2)

    def test_macro_preserves_near_full_sentinel_and_requires_distinct_frames(self):
        holder = MacroKit()
        holder.task = self.task
        holder.logger = Mock()
        holder.CON_SOFT_RATIO = (0.98, 1.02)
        holder.CON_SOFT_FRAMES = 2
        self.task.executor.method = SimpleNamespace(width=2560, height=1440)
        self.task.con_full_size = {str(Elements.FIRE): 100}
        self.task.count_rings = Mock(return_value=(100, None))
        self.task.measure_con_arc = Mock(side_effect=[0.99, 0.99, 0.80])
        self.assertEqual(holder.con_now(), 0.99)
        self.assertEqual(holder.con_now(), 0.99)
        self.task.executor.frame = self.frame.copy()
        self.assertEqual(holder.con_now(), 1.0)
        self.assertEqual(self.task.get_current_con(), 0.99)
        self.task.executor.frame = self.frame.copy()
        self.assertEqual(holder.con_now(), 0.80)
        self.assertEqual(self.task.measure_con_arc.call_count, 3)


class TestSwitchDebugReads(unittest.TestCase):
    def test_log_level_does_not_change_character_hook_calls(self):
        task = BaseCombatTask.__new__(BaseCombatTask)
        char = Zhezhi(task, 0)
        char.last_switch_time = 1
        char.has_buff = Mock(return_value=True)
        char.time_elapsed_accounting_for_freeze = Mock(return_value=0.1)
        with patch('src.task.BaseCombatTask.logger') as logger:
            for enabled in (False, True):
                char.has_buff.reset_mock()
                char.time_elapsed_accounting_for_freeze.reset_mock()
                logger.logger.isEnabledFor.return_value = enabled
                task._log_switch_candidate(char, 100)
                self.assertEqual(logger.debug.called, enabled)
                self.assertEqual(char.has_buff.call_count, 2)
                self.assertEqual(char.time_elapsed_accounting_for_freeze.call_count, 2)
