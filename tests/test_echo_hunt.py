"""Offline prompt, recovery and accounting sequences. No live input."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, call, patch

import numpy as np
from ok import Box, TaskDisabledException, WaitFailedException

from src.task.FarmEchoTask import FarmEchoTask
from src.task.echo_hunt import prompt


def polling(read, **_):
    for _ in range(4):
        if result := read():
            return result


class EchoHuntTest(unittest.TestCase):
    def setUp(self):
        task = self.task = object.__new__(FarmEchoTask)
        task.info = {}
        task.tr = str
        task.config = {}
        task.aim_boss = None
        task._has_treasure = False
        task.find_f_with_text = Mock(return_value=Box(100, 100, 20, 20))
        task.calculate_color_percentage = Mock(return_value=.8)
        task.has_claim = task.has_claim_stamina = Mock(return_value=False)
        task.in_team = Mock(return_value=(True, 0, 3))
        task.in_combat = Mock(return_value=False)
        task.check_health_bar = Mock(return_value=False)
        task.ocr = Mock(return_value=[])
        task.wait_until = polling
        for name in ('log_info', 'send_key', 'send_key_down', 'send_key_up', 'mouse_down', 'mouse_up',
                     'middle_click', 'sleep', 'scroll_relative', 'ensure_main', 'openF2Book', 'wait_click_travel'):
            setattr(task, name, Mock())

    def test_only_the_selected_absorb_row_counts_after_disappearing(self):
        task = self.task
        absorb = Box(210, 100, 70, 20, name='吸收')
        claim = Box(210, 100, 70, 20, name='领取奖励')
        below = Box(210, 142, 70, 20, name='吸收')
        task.ocr.side_effect = [[claim, below], [claim], [absorb], [claim], [claim]]
        self.assertTrue(task.pick_echo())
        task.scroll_relative.assert_called_once_with(.5, .5, 1)
        task.send_key.assert_called_once_with('f')

    def test_claim_wrong_row_and_blank_ocr_never_send_f(self):
        for label in ('领取奖励', '交谈', '', '重新挑战'):
            self.task.ocr.return_value = [Box(210, 100, 60, 20, name=label)] if label else []
            self.assertFalse(self.task.pick_echo())
        self.task.send_key.assert_not_called()

    def test_delayed_prompt_then_hidden_hud_is_unconfirmed(self):
        task = self.task
        task.in_team.return_value = (False, -1, 1)
        with patch('src.task.echo_hunt.prompt', side_effect=['unknown', 'absorb', 'absorb']):
            self.assertFalse(task.pick_echo())
            self.assertTrue(task._pickup_uncertain)
            self.assertFalse(task.pick_echo())
        task.send_key.assert_called_once_with('f')

    def test_reward_popup_is_closed_without_counting(self):
        self.task.has_claim.return_value = True
        with patch('src.task.echo_hunt.prompt', return_value='absorb'):
            self.assertFalse(self.task.pick_echo())
        self.assertEqual([call('f'), call('esc')], self.task.send_key.call_args_list)
        self.assertTrue(self.task._pickup_uncertain)

    def test_reentered_combat_does_not_trigger_f_or_count_as_a_drop(self):
        task = self.task
        task.walk_until_f = Mock(return_value=True)
        task._collecting_echo = True
        task.check_health_bar.return_value = True
        self.assertFalse(task.walk_find_echo())
        task.send_key.assert_not_called()
        self.assertEqual(1, task.walk_until_f.call_args.kwargs['backward_time'])
        self.assertEqual(3, task.walk_until_f.call_args.kwargs['time_out'])

    def test_reentry_during_confirmation_is_not_absorption(self):
        task = self.task
        task._collecting_echo = True
        task.check_health_bar.side_effect = [False, False, True]
        with patch('src.task.echo_hunt.prompt', side_effect=['absorb', 'absent']):
            self.assertFalse(task.pick_echo())
        self.assertTrue(task._pickup_interrupted)
        self.assertTrue(task._pickup_uncertain)

    def test_conflicting_parts_and_unrelated_prompts_are_not_receipts(self):
        task = self.task
        task.ocr.return_value = [Box(210, 100, 60, 20, name='吸收'), Box(278, 100, 16, 16, name='1')]
        self.assertEqual('unknown', prompt(task))
        with patch('src.task.echo_hunt.prompt', side_effect=['absorb', 'other', 'other', 'unknown', 'other']):
            self.assertFalse(task.pick_echo())
        self.assertTrue(task._pickup_uncertain)

    def test_walk_releases_both_keys_on_cancellation(self):
        task = self.task
        task.wait_until = Mock(return_value=None)
        task.in_combat.side_effect = TaskDisabledException()
        with self.assertRaises(TaskDisabledException):
            task.walk_until_f_or_combat()
        task.send_key_up.assert_called_once_with('w')
        task.mouse_up.assert_called_once_with(key='right')

    def test_restart_checks_selected_label_and_bounds_stuck_f(self):
        task = self.task
        task.handle_claim_button = Mock(return_value=False)
        task.ocr.return_value = [Box(210, 100, 60, 20, name='领取奖励')]
        self.assertEqual('claim', prompt(task))
        self.assertFalse(task.scroll_and_click_buttons())
        task.send_key.assert_not_called()
        task.ocr.return_value = [Box(210, 100, 60, 20, name='重新挑战')]
        self.assertTrue(task.scroll_and_click_buttons())
        self.assertEqual(2, task.send_key.call_count)

    def test_boss_marker_search_includes_last_quarter_turn(self):
        task = self.task
        task.find_best_match_in_box = task.box_of_screen = Mock(return_value=None)
        task.get_feature_by_name = Mock(return_value=SimpleNamespace(mat=np.zeros((16, 16), np.uint8)))
        hit = Box(1, 1)
        task.find_feature = Mock(side_effect=[[], [], [], [hit]])
        self.assertIs(hit, task.find_boss_check_mark())

    def test_book_requires_verified_landing_and_boss_is_not_carried_forward(self):
        task = self.task
        task.aim_boss = '罗蕾莱'
        task.in_world = Mock(return_value=False)
        with patch('src.coco.boss_book.open_category'), patch('src.coco.boss_book.click_boss') as choose, \
                patch('src.coco.boss_entry.wait_after_book_click', return_value=False):
            with self.assertRaises(WaitFailedException):
                task.teleport_to_nearest_boss()
            choose.assert_called_once_with(task, 'qiangdi', '罗蕾莱', 1)
        with patch.object(FarmEchoTask, 'game_lang', new_callable=PropertyMock, return_value='en_US'):
            task.check_boss_name()
        self.assertIsNone(task.aim_boss)

    def test_hud_visibility_required_even_if_world_or_realm_icon_matches(self):
        task = self.task
        task.in_team.return_value = (False, -1, 1)
        for icon, method in [('world_earth_icon', task.in_world), ('illusive_realm_exit', task.in_realm)]:
            task.find_one = lambda name, **kwargs: name == icon
            self.assertFalse(method())

    def test_duration_and_rate_use_only_confirmed_count(self):
        task = self.task
        task._executor = SimpleNamespace(current_task=SimpleNamespace())
        with patch('src.task.echo_hunt.monotonic', side_effect=[1., 6., 16., 21., 31.]):
            task._farm_phase('restart', completed=0)
            task._farm_phase('combat')
            task._farm_phase('recover')
            task._farm_phase('pickup', completed=1)
            task.info = {'Echo Count': 1, 'Unconfirmed pickups': 2}
            task._farm_phase('finished')
        status = task._executor.current_task.farm_status
        self.assertEqual({'restart': 5., 'combat': 10., 'recover': 5., 'pickup': 10.}, status['times'])
        self.assertEqual(120, status['per_hour'])
        self.assertEqual(2, status['uncertain'])
