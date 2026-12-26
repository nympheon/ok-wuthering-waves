import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.Labels import Labels
from src.combat.frame_vote import can_sample_next_frame, confirm_state
from src.task.AutoCombatTask import AutoCombatTask


class _FrameDriver:
    def __init__(self, frames):
        self._frames = list(frames)
        self.index = 0
        self.next_calls = 0

    def current(self):
        return self._frames[min(self.index, len(self._frames) - 1)]

    def next_frame(self):
        self.next_calls += 1
        if self.index + 1 < len(self._frames):
            self.index += 1
        return self.current()


class TestFrameVote(unittest.TestCase):
    def test_confirm_state_steady_state_skips_extra_frames(self):
        driver = _FrameDriver([False, True, True])
        task = SimpleNamespace(next_frame=driver.next_frame)
        self.assertFalse(confirm_state(task, driver.current, target=True, frames=2))
        self.assertEqual(driver.next_calls, 0)

    def test_confirm_state_rejects_single_frame_spike(self):
        driver = _FrameDriver([True, False])
        task = SimpleNamespace(next_frame=driver.next_frame)
        self.assertFalse(confirm_state(task, driver.current, target=True, frames=2))
        self.assertEqual(driver.next_calls, 1)

    def test_confirm_state_accepts_two_consecutive_frames(self):
        driver = _FrameDriver([True, True])
        task = SimpleNamespace(next_frame=driver.next_frame)
        self.assertTrue(confirm_state(task, driver.current, target=True, frames=2))
        self.assertEqual(driver.next_calls, 1)

    def test_confirm_state_two_of_three_vote_and_early_exit(self):
        # Confirmed on frame 2 -> early exit without reading frame 3
        fast = _FrameDriver([False, False, True])
        task_fast = SimpleNamespace(next_frame=fast.next_frame)
        self.assertFalse(confirm_state(task_fast, fast.current, target=False, frames=3, min_votes=2))
        self.assertEqual(fast.next_calls, 1)

        # Single-frame drop recovered on frames 2 & 3
        glitch = _FrameDriver([False, True, True])
        task_glitch = SimpleNamespace(next_frame=glitch.next_frame)
        self.assertTrue(confirm_state(task_glitch, glitch.current, target=False, frames=3, min_votes=2))
        self.assertEqual(glitch.next_calls, 2)

        # True loss with a 1-frame flicker in the middle -> 2 of 3 False confirms False
        real_loss = _FrameDriver([False, True, False])
        task_loss = SimpleNamespace(next_frame=real_loss.next_frame)
        self.assertFalse(confirm_state(task_loss, real_loss.current, target=False, frames=3, min_votes=2))
        self.assertEqual(real_loss.next_calls, 2)

    def test_can_sample_next_frame_guards_uninitialized_mock_tasks(self):
        bare = AutoCombatTask.__new__(AutoCombatTask)
        self.assertFalse(can_sample_next_frame(bare))
        bare.next_frame = lambda: None
        self.assertTrue(can_sample_next_frame(bare))

    def _make_f_break_task(self, full_frames, prompt_frames):
        full_driver = _FrameDriver(full_frames)
        prompt_driver = _FrameDriver(prompt_frames)
        task = AutoCombatTask.__new__(AutoCombatTask)
        task.can_break = False
        task._in_liberation = False
        task.last_break_check_time = 0
        task.logger = SimpleNamespace(debug=lambda *a, **k: None)
        task.is_pick_f = lambda: False
        task.box_of_screen = lambda *a, **k: None

        def next_frame():
            full_driver.next_frame()
            prompt_driver.next_frame()

        def find_one(name, **kwargs):
            if name == Labels.f_break_full:
                return full_driver.current()
            if name == 'f_break':
                return prompt_driver.current()
            return False

        task.next_frame = next_frame
        task.find_one = find_one
        return task, full_driver, prompt_driver

    def test_check_f_break_rejects_single_frame_flash(self):
        task, _, prompt_driver = self._make_f_break_task([False, False], [True, False])
        self.assertFalse(task.check_f_break())
        self.assertFalse(task.can_break)
        self.assertEqual(prompt_driver.next_calls, 1)

    def test_check_f_break_accepts_two_consecutive_frames(self):
        task, _, prompt_driver = self._make_f_break_task([False, False], [True, True])
        self.assertTrue(task.check_f_break())
        self.assertTrue(task.can_break)
        self.assertEqual(prompt_driver.next_calls, 1)

    def test_check_f_break_full_accepts_single_frame(self):
        task, full_driver, _ = self._make_f_break_task([True, False], [False, False])
        self.assertTrue(task.check_f_break())
        self.assertTrue(task.can_break)
        self.assertEqual(full_driver.next_calls, 0)

    def _make_combat_check_task(self, target_frames, health_frames):
        target_driver = _FrameDriver(target_frames)
        health_driver = _FrameDriver(health_frames)
        task = AutoCombatTask.__new__(AutoCombatTask)
        task._abyss_force_combat_until = 0
        task._in_combat = True
        task.in_liberation = False
        task.last_in_realm_not_combat = 0
        task.scene = SimpleNamespace(
            in_combat=lambda: None,
            set_in_combat=lambda: True,
        )
        task.check_f_break = lambda: None
        task.get_current_char = lambda: None
        task.on_combat_check = lambda: True
        task.combat_end_condition = None
        task.target_enemy_time_out = 3
        task.is_browser = lambda: False
        task.should_check_monthly_card = lambda: False
        task.reset_to_false = lambda reason='': False

        def next_frame():
            target_driver.next_frame()
            health_driver.next_frame()

        task.next_frame = next_frame
        task.has_target = target_driver.current
        task.check_health_bar = health_driver.current
        return task, target_driver, health_driver

    def test_in_combat_single_frame_target_loss_recovers_without_retarget(self):
        task, target_driver, _ = self._make_combat_check_task([False, True], [True, True])
        task.target_enemy = lambda **kwargs: self.fail('single-frame lock loss must not trigger retarget')

        self.assertTrue(task.do_check_in_combat(False))
        self.assertEqual(target_driver.next_calls, 1)

    def test_in_combat_single_frame_health_bar_loss_recovers_long_retarget_timeout(self):
        task, target, _ = self._make_combat_check_task([False] * 3, [True, False, True])
        task.target_enemy = Mock(return_value=True)
        with patch('time.monotonic', side_effect=lambda: 10 + target.next_calls * 0.25):
            self.assertTrue(task.do_check_in_combat(False))
        self.assertEqual(2, target.next_calls)
        task.target_enemy.assert_called_once_with(wait=True, time_out=29.5, check_health=True)

    def test_missing_target_and_health_share_second_frame_and_retarget_budget(self):
        task, target, _ = self._make_combat_check_task([False, False], [False, False])
        task.target_enemy_time_out = 1.2
        task.target_enemy = Mock(return_value=True)
        with patch('time.monotonic', side_effect=lambda: 10 + target.next_calls * 0.25):
            self.assertTrue(task.do_check_in_combat(False))
        self.assertEqual(1, target.next_calls)
        task.target_enemy.assert_called_once_with(wait=True, time_out=0.95, check_health=False)

    def test_target_recovers_while_resolving_a_split_health_vote(self):
        task, target, _ = self._make_combat_check_task([False, False, True], [True, False, False])
        task.target_enemy = Mock()
        self.assertTrue(task.do_check_in_combat(False))
        self.assertEqual(2, target.next_calls)
        task.target_enemy.assert_not_called()

    def test_steady_lock_does_not_check_health_or_advance(self):
        task, target, _ = self._make_combat_check_task([True], [False])
        task.check_health_bar = Mock()
        self.assertTrue(task.do_check_in_combat(False))
        self.assertEqual(0, target.next_calls)
        task.check_health_bar.assert_not_called()

    def test_is_con_full_uses_single_frame_read(self):
        full = _FrameDriver([1.0, 0.92])
        task = AutoCombatTask.__new__(AutoCombatTask)
        task.next_frame = full.next_frame
        task.get_current_con = full.current
        self.assertTrue(task.is_con_full())
        self.assertEqual(full.next_calls, 0)

        low = _FrameDriver([0.85, 1.0])
        task.next_frame = low.next_frame
        task.get_current_con = low.current
        self.assertFalse(task.is_con_full())
        self.assertEqual(low.next_calls, 0)

    def _make_cd_task(self, prev_cds, row_texts, recheck_map):
        task = AutoCombatTask.__new__(AutoCombatTask)
        frame = object()
        task._executor = SimpleNamespace(nullable_frame=lambda: frame)
        task.scene = SimpleNamespace(cd_refreshed=False)
        task.chars = [SimpleNamespace(index=0, is_current_char=True)]
        task.cds = {0: dict(prev_cds)} if prev_cds is not None else {}
        task.get_current_char = lambda: task.chars[0]
        task.time_elapsed_accounting_for_freeze = lambda t: time.time() - t
        task._cd_ocr_relative_x = lambda x: x
        task._cd_ocr_text = lambda *a, **k: row_texts
        task.get_box_by_name = lambda name: SimpleNamespace(x=0, width=10)
        task.log_debug = lambda *a, **k: None
        next_calls = []

        def next_frame():
            nonlocal frame
            frame = object()
            next_calls.append(1)
            task.scene.cd_refreshed = False

        rechecked = []

        def read_skill_cd(name):
            rechecked.append(name)
            return recheck_map.get(name, 0.0)

        task.next_frame = next_frame
        task.read_skill_cd = read_skill_cd
        return task, next_calls, rechecked

    def test_refresh_cd_restores_single_frame_sudden_drop(self):
        prev = {'time': time.time() - 0.1, 'resonance': 0.0, 'echo': 0.0, 'liberation': 12.0}
        task, next_calls, rechecked = self._make_cd_task(prev, [], {'liberation': 11.8})
        task.refresh_cd()
        self.assertEqual(len(next_calls), 1)
        self.assertEqual(rechecked, ['liberation'])
        self.assertEqual(task.cds[0]['liberation'], 11.8)
        self.assertTrue(task.scene.cd_refreshed)

    def test_refresh_cd_ages_unchanged_slots_and_rechecks_only_missing_ones(self):
        prev = {'time': 99.9, 'resonance': 0.4, 'echo': 8.0, 'liberation': 12.0}
        row = [SimpleNamespace(name='0.3', x=1, width=5)]
        task, next_calls, rechecked = self._make_cd_task(prev, row, {'echo': 7.7, 'liberation': 11.7})
        task.get_box_by_name = lambda name: SimpleNamespace(x=0 if name == 'box_resonance' else 10, width=10)
        with patch('time.time', side_effect=lambda: 100.15 if next_calls else 100.0):
            task.refresh_cd()
            self.assertAlmostEqual(0.15, task.get_cd('resonance'))
            self.assertFalse(task.has_cd('resonance'))
            self.assertEqual(7.7, task.get_cd('echo'))
            self.assertEqual(11.7, task.get_cd('liberation'))
        self.assertEqual(1, len(next_calls))
        self.assertCountEqual(['echo', 'liberation'], rechecked)

    def test_refresh_cd_accepts_confirmed_reset_and_skips_normal_expiry(self):
        # Confirmed reset: both frames read 0
        prev = {'time': time.time() - 0.1, 'resonance': 0.0, 'echo': 0.0, 'liberation': 10.0}
        task, next_calls, rechecked = self._make_cd_task(prev, [], {'liberation': 0.0})
        task.refresh_cd()
        self.assertEqual(len(next_calls), 1)
        self.assertEqual(rechecked, ['liberation'])
        self.assertEqual(task.cds[0]['liberation'], 0)

        # Normal countdown near 0 (<= 1.5s remaining): no extra recheck
        prev_near = {'time': time.time() - 0.1, 'resonance': 1.0, 'echo': 0.0, 'liberation': 0.0}
        task2, next_calls2, rechecked2 = self._make_cd_task(prev_near, [], {'resonance': 0.8})
        task2.refresh_cd()
        self.assertEqual(len(next_calls2), 0)
        self.assertEqual(rechecked2, [])
        self.assertEqual(task2.cds[0]['resonance'], 0)


if __name__ == '__main__':
    unittest.main()
