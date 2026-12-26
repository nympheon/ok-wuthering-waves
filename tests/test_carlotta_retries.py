"""Exercise the native rotation with simulated HUD responses and no game input."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from src.char.Carlotta import Carlotta
from src.coco.combat_timing import RotationPaused


class TestCarlottaRetries(unittest.TestCase):
    def setUp(self):
        self.now = 100.0
        self.frozen = 0.0
        clock = SimpleNamespace(time=lambda: self.now, monotonic=lambda: self.now, perf_counter=lambda: self.now)
        self.enterContext(patch('src.char.Carlotta.time', clock))
        self.enterContext(patch('src.char.BaseChar.time', clock))
        self.task = Mock()
        self.task.get_liberation_key.return_value = 'r'
        self.task.next_frame.side_effect = lambda: self.advance(1 / 60)
        self.task.sleep.side_effect = self.advance
        self.task.time_elapsed_accounting_for_freeze.side_effect = lambda start, _: self.now - start - self.frozen
        self.char = Carlotta(self.task, 0)
        self.char.last_perform = self.now
        self.char.press_w = 0
        self.char.need_fast_perform = lambda: False
        self.char.heavy_click_forte = Mock(return_value=False)
        self.char.get_forte = lambda: 4
        self.char.resonance_available = lambda: False
        self.char.liberation_available = lambda: True
        self.char.echo_available = lambda: False
        self.char.click_echo = Mock(return_value=False)
        self.char.switch_next_char = Mock()

    def advance(self, seconds):
        self.now += seconds
        self.assertLess(self.now, 135, 'unbounded rotation')

    def test_icon_stays_lit_after_failed_cast(self):
        self.char.do_perform()
        self.assertGreaterEqual(self.now - 100, 8)
        self.assertLess(self.now - 100, 8.5)
        self.assertGreater(self.task.send_key.call_count, 1)
        self.char.click_echo.assert_called_once()
        self.char.switch_next_char.assert_called_once()

    def test_zhezhi_interlock_failure_keeps_pending_liberation(self):
        self.char.char_zhezhi = SimpleNamespace()
        self.char.continue_liberation = True
        self.char.do_perform()
        self.assertTrue(self.char.continue_liberation)
        self.assertGreater(self.task.send_key.call_count, 1)
        self.assertLess(self.now - 100, 8.9)
        self.char.switch_next_char.assert_called_once()

    def test_successful_chain_can_exceed_stall_limit_and_keeps_w_and_f_order(self):
        events = []
        animation_until = self.now

        def send(key, **_):
            nonlocal animation_until
            if key == 'r':
                animation_until = self.now + 4.5
            if events[-1] != key:
                events.append(key)

        self.char.press_w = 1
        self.task.send_key_down.side_effect = lambda key: events.append('+' + key)
        self.task.send_key_up.side_effect = lambda key: events.append('-' + key)
        self.task.send_key.side_effect = send
        self.task.wait_until.side_effect = lambda condition, **_: condition()
        self.task.in_team.side_effect = lambda: (self.now >= animation_until, 0, 3)
        self.char.liberation_available = lambda: self.now >= animation_until and events.count('r') < 3
        self.char.do_perform()
        self.assertEqual(events, ['+w', 'r', 'f', '-w'] * 3)
        self.assertEqual(self.task.add_freeze_duration.call_count, 3)
        self.assertGreater(self.now - 100, 13)
        self.assertFalse(self.task.in_liberation)
        self.char.switch_next_char.assert_called_once()

    def test_exception_during_liberation_releases_w(self):
        self.char.press_w = 1
        self.task.next_frame.side_effect = RotationPaused()
        with self.assertRaises(RotationPaused):
            self.char.do_perform()
        self.task.send_key_down.assert_called_once_with(key='w')
        self.task.send_key_up.assert_called_once_with(key='w')

    def prepare_outro(self, elapsed):
        self.char.char_zhezhi = SimpleNamespace()
        self.char.liberation_ready = True
        self.char.last_perform = self.now - elapsed

    def test_outro_limits_repeated_r_including_freeze_and_skips_expired_e(self):
        self.prepare_outro(14.25)
        self.frozen = 0.75
        self.char.click_resonance = Mock()
        self.char.do_perform_outro()
        self.assertGreaterEqual(self.now - 100, 0.5)
        self.assertLess(self.now - 100, 0.52)
        self.assertGreater(self.task.send_key.call_count, 1)
        self.char.click_resonance.assert_not_called()
        self.assertTrue(self.char.continue_liberation)

    def test_outro_does_not_restart_a_stalled_r_between_e_attempts(self):
        self.prepare_outro(0)
        presses = []
        self.task.send_key.side_effect = lambda key, **_: presses.append(self.now - 100)
        self.task.click.side_effect = lambda **_: self.advance(0.1)
        self.char.click_resonance = Mock(return_value=(False, 0, False))
        self.char.do_perform_outro()
        self.assertGreater(self.char.click_resonance.call_count, 1)
        self.assertLess(presses[-1], 8.5)
        self.assertLess(self.now - 100, 14.11)

    def test_outro_limits_e_wait_without_reporting_key_failure(self):
        self.prepare_outro(13.75)
        self.char.liberation_available = lambda: False
        self.char.current_resonance = lambda: 0
        self.char.has_cd = lambda _: False
        self.task.click.side_effect = lambda **_: self.advance(0.02)
        self.char.do_perform_outro()
        self.assertAlmostEqual(self.now - 100, 0.26, places=5)
        self.task.log_error.assert_not_called()
        self.task.screenshot.assert_not_called()
        self.char.click_echo.assert_called_once_with(time_out=2)

    def test_outro_finishes_animation_started_on_last_available_frame(self):
        self.prepare_outro(13.99)
        self.char.liberation_available = lambda: self.now == 100
        self.task.in_team.side_effect = lambda: (self.now >= 100.5, 0, 3)
        self.char.click_resonance = Mock()
        self.char.do_perform_outro()
        self.assertGreaterEqual(self.now, 100.5)
        self.assertFalse(self.task.in_liberation)
        self.task.add_freeze_duration.assert_called_once()
        self.task.wait_until.assert_not_called()
        self.char.click_resonance.assert_not_called()
        self.assertFalse(self.char.liberation_ready)
        self.assertFalse(self.char.continue_liberation)

    def test_outro_limits_followup_attack_without_extending_budget(self):
        self.prepare_outro(13.875)
        self.char.liberation_available = lambda: False
        self.char.click_resonance = Mock(return_value=(True, 0, False))
        self.char.do_perform_outro()
        self.assertAlmostEqual(self.now - 100, 0.125)
        self.assertEqual(self.task.click.call_args_list, [call(), call()])

    def test_disabled_debug_preserves_both_cooldown_observations(self):
        self.char.forte = 1
        self.char.resonance_available = Mock(side_effect=[True, False])
        self.char.logger = Mock()
        self.char.logger.logger.isEnabledFor.return_value = False
        self.assertFalse(self.char.get_ready())
        self.assertEqual(self.char.resonance_available.call_count, 2)
        self.char.logger.debug.assert_not_called()
