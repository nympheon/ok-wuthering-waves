"""Controlled frame sequences for switching and same-frame mixed-brightness CD reads."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from ok.feature.Box import Box

from src.coco.team_refresh import resolve_roster
from src.combat.switching import SwitchEvidence
from src.task.BaseCombatTask import BaseCombatTask
from src.task.BaseWWTask import isolate_dim_text_to_black, isolate_white_text_to_black


class SwitchGuardTest(unittest.TestCase):
    def setUp(self):
        self.task = BaseCombatTask.__new__(BaseCombatTask)
        self.task._executor = SimpleNamespace(_last_frame_time=1.)
        self.task.log_debug = Mock()
        self.task.chars = [Mock(index=i, is_current_char=i == 1) for i in range(3)]
        self.evidence = SwitchEvidence()

    def test_full_and_real_two_person_hud_are_immediate(self):
        self.assertTrue(self.evidence.confirmed(self.task, (True, 0, 3), 0))
        self.task.chars.pop()
        self.assertTrue(self.evidence.confirmed(self.task, (True, 0, 2), 0))

    def test_reused_frame_hidden_hud_and_changed_target_cannot_complete_handoff(self):
        def hit(slot=0):
            return self.evidence.confirmed(self.task, (True, slot, 2), slot)
        self.assertFalse(hit())
        self.assertFalse(hit())
        self.assertFalse(self.evidence.confirmed(self.task, (False, -1, 0), 0))
        self.task.executor._last_frame_time = 2.
        self.assertFalse(hit())
        self.task.executor._last_frame_time = 3.
        self.assertFalse(hit(1))
        self.task.executor._last_frame_time = 4.
        self.assertFalse(hit())
        self.task.executor._last_frame_time = 5.
        self.assertTrue(hit())

    def test_obscured_target_must_not_handoff_until_the_next_valid_frame(self):
        task = self.task
        target, current = task.chars[:2]
        current.last_switch_time = 0.
        target.intro_motion_freeze_duration = .5
        target.wait_switch.return_value = False
        task._choose_switch_target = Mock(return_value=target)
        task.check_combat = task.update_lib_portrait_icon = Mock()
        task.send_key = Mock(side_effect=lambda key: setattr(task.executor, '_last_frame_time', 2.))
        task.sleep = Mock()
        task.click = Mock()
        task.add_freeze_duration = Mock()
        task.in_team = Mock(side_effect=[(True, 0, 2), (True, 0, 2), (True, 1, 3), (True, 0, 3)])
        task.next_frame = Mock(side_effect=lambda: current.switch_out.assert_not_called())
        task.switch_next_char(current, free_intro=True)
        task.next_frame.assert_called_once()
        current.switch_out.assert_called_once()
        self.assertEqual(task.in_team.call_count, 4)

    def test_complete_and_established_two_person_rosters_do_not_scan_again(self):
        with patch('src.coco.team_refresh._third_portrait') as third:
            self.assertEqual(resolve_roster(self.task, (True, 1, 3)), (True, 1, 3))
            self.task.chars.pop()
            self.assertEqual(resolve_roster(self.task, (True, 1, 2)), (True, 1, 2))
            third.assert_not_called()

    def test_visible_third_portrait_without_two_numbers_cannot_activate_stale_party(self):
        task = self.task
        old_chars = list(task.chars)
        frame = object()
        task.executor.nullable_frame = lambda: frame
        task.in_team = Mock(return_value=(True, 1, 2))
        task.get_feature_by_name = Mock(return_value=SimpleNamespace(mat=np.zeros((16, 14, 3), np.uint8)))
        task.get_box_by_name = Mock(return_value=Box(0, 0, 14, 16))
        task.find_one = Mock(side_effect=[object(), None, None, object(), object(), object()])
        task.next_frame = task.send_key = Mock()
        with patch('src.coco.team_refresh._third_portrait', return_value='char_verina'), \
                patch('src.task.BaseCombatTask.get_char_by_pos') as load:
            self.assertFalse(task._load_chars())
            self.assertFalse(task._load_chars())
            load.assert_not_called()
        self.assertEqual(task.chars, old_chars)
        task.send_key.assert_not_called()
        for call in task.find_one.call_args_list:
            self.assertEqual(call.kwargs['threshold'], .8)
            self.assertIs(call.kwargs['frame'], frame)

    def test_one_short_hud_does_not_truncate_the_previous_team(self):
        task = self.task
        task.in_team = Mock(return_value=(True, 1, 2))
        task.chars[2].char_name = 'char_verina'
        task.get_box_by_name = Mock(return_value=0)
        task.find_one = Mock(return_value=None)
        task.find_best_match_in_box = Mock(return_value=None)
        third = task.chars[2]
        with patch('src.task.BaseCombatTask.get_char_by_pos') as load, \
                patch('src.task.BaseCombatTask.apply_team_char_classes', return_value=None):
            self.assertFalse(task._load_chars())
            self.assertFalse(task._load_chars())
            load.assert_not_called()
            self.assertIs(task.chars[2], third)
            task.executor._last_frame_time += 1
            task._load_chars()
            self.assertEqual(len(task.chars), 2)


class MixedCooldownTest(unittest.TestCase):
    def setUp(self):
        self.task = task = BaseCombatTask.__new__(BaseCombatTask)
        task.next_frame = Mock()
        task.log_debug = Mock()
        task.scene = SimpleNamespace(cd_refreshed=False)
        task.cds = {}
        self.frame = np.zeros((100, 300, 3), dtype=np.uint8)
        task._executor = SimpleNamespace(frame=self.frame, nullable_frame=lambda: self.frame)
        task._cd_ocr_relative_x = lambda x: x
        task.get_current_char = Mock(return_value=SimpleNamespace(index=0))
        self.boxes = {f'box_{name}': Box(i * 100, 0, 100, 100, name=name)
                      for i, name in enumerate(('resonance', 'echo', 'liberation'))}
        task.get_box_by_name = self.boxes.__getitem__

    def test_only_mixed_slot_rechecked_with_opposite_processor_on_same_frame(self):
        for dim, processor, shade in ((False, isolate_dim_text_to_black, 137),
                                      (True, isolate_white_text_to_black, 255)):
            with self.subTest(dim=dim):
                self.frame[38:65, 117:133] = shade
                self.frame[59:65, 140:146] = shade
                self.frame[38:65, 153:170] = shade
                task = self.task
                task._cd_dim_text = dim
                task.cds.clear()
                task.ocr = Mock(side_effect=[[Box(30, 42, 40, 25, name='2.0')],
                                             [Box(117, 38, 53, 27, name='8.0')]])
                task.refresh_cd()
                self.assertEqual(task.ocr.call_count, 2)
                self.assertIs(task.ocr.call_args.kwargs['frame'], self.frame)
                self.assertIs(task.ocr.call_args.kwargs['box'], self.boxes['box_echo'])
                self.assertIs(task.ocr.call_args.kwargs['frame_processor'], processor)
                self.assertEqual(task.cds[0]['echo'], 8.)
                self.assertEqual(task.cds[0]['liberation'], 0.)
                self.assertEqual(task._cd_dim_text, dim)
                task.next_frame.assert_not_called()

    def test_sudden_drop_tries_one_slot_before_advancing_frame(self):
        task = self.task
        task.cds[0] = dict(time=1., resonance=2.1, echo=8.1, liberation=0.2)
        task.time_elapsed_accounting_for_freeze = lambda start: .1
        task.ocr = Mock(side_effect=[[Box(30, 42, 40, 25, name='2.0')],
                                    [Box(117, 38, 53, 27, name='8.0')]])
        task.refresh_cd()
        self.assertEqual(task.ocr.call_count, 2)
        self.assertIs(task.ocr.call_args.kwargs['frame'], self.frame)
        self.assertIs(task.ocr.call_args.kwargs['box'], self.boxes['box_echo'])
        self.assertEqual(task.cds[0]['echo'], 8.)
        self.assertEqual(task.cds[0]['liberation'], 0.)
        task.next_frame.assert_not_called()

    def test_normal_row_with_empty_slots_stays_single_pass(self):
        self.task.ocr = Mock(return_value=[Box(30, 42, 40, 25, name='2.0')])
        self.task.refresh_cd()
        self.task.ocr.assert_called_once()
        self.task.next_frame.assert_not_called()
