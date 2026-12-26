"""Deterministic input timing, without loading workshop or user code."""

import unittest
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.char.BaseChar import BaseChar
from src.coco import macrokit
from src.coco.macro_export import inline_macrokit


class Clock:
    def __init__(self):
        self.now = 0.0
        self.epoch = 1_000_000.0
        self.waits = []

    def time(self):
        return self.epoch + self.now

    def perf_counter(self):
        return self.now

    def sleep(self, seconds):
        if seconds < 0 or len(self.waits) > 200:
            raise AssertionError('Invalid or unbounded wait')
        self.waits.append(seconds)
        self.now += seconds


class TimingTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.enterContext(patch.object(macrokit, 'time', self.clock))
        self.enterContext(patch.object(import_module('src.char.BaseChar'), 'time', self.clock))
        self.presses = []

    def send(self, delay=0.01):
        self.presses.append(round(self.clock.now, 6))
        self.clock.now += delay

    def holder(self, cls=macrokit.MacroKit):
        holder = cls()
        holder.task = Mock()
        holder.logger = Mock()
        holder.macro_mark = Mock()
        holder.precise_wait = self.clock.sleep
        holder.click = self.send
        holder.poking = False
        holder.A_INTERVAL = holder.KEY_INTERVAL = 0.06
        return holder


class TestMacroSchedule(TimingTest):
    def test_legacy_gaps_and_optional_fixed_rate(self):
        holder = self.holder()
        self.assertEqual(holder.macro_spam(0.255), 4)
        self.assertEqual(self.presses, [0, 0.07, 0.14, 0.21])
        self.assertAlmostEqual(self.clock.now, 0.255)
        self.clock.now = 0
        self.presses.clear()
        self.assertEqual(holder.macro_spam(0.255, fixed_rate=True), 5)
        self.assertEqual(self.presses, [0, 0.06, 0.12, 0.18, 0.24])
        self.assertAlmostEqual(self.clock.now, 0.255)

    def test_pressed_count_takes_priority_over_window(self):
        holder = self.holder()
        self.assertEqual(holder.spam_key(self.send, 0, interval=0, presses=2), 2)
        self.assertEqual(self.presses, [0, 0.01])
        self.clock.now = 0
        self.presses.clear()
        self.assertEqual(holder.spam_key(self.send, 0.3, presses=3), 3)
        self.assertEqual(self.presses, [0, 0.11, 0.22])
        self.clock.now = 0
        self.presses.clear()
        self.assertEqual(holder.spam_key(self.send, 0.3, presses=3, fixed_rate=True), 3)
        self.assertEqual(self.presses, [0, 0.1, 0.2])

    def test_fixed_rate_skips_missed_beats_and_still_honors_stop_when(self):
        def delayed_send():
            self.send(0.145 if not self.presses else 0.01)
            self.clock.epoch -= 500

        holder = self.holder()
        n = holder.spam_key(delayed_send, 0.12, presses=4, fixed_rate=True,
                            stop_when=lambda: len(self.presses) == 3)
        self.assertEqual(n, 3)
        self.assertEqual(self.presses, [0, 0.18, 0.24])
        self.clock.now = 0
        self.presses.clear()
        holder.click = delayed_send
        self.assertEqual(holder.macro_spam(0.4, max_clicks=3, fixed_rate=True), 3)
        self.assertEqual(self.presses, [0, 0.18, 0.24])

    def test_timed_key_window_keeps_legacy_final_press(self):
        holder = self.holder()
        holder.spam_key(self.send, 0.16)
        self.assertEqual(self.presses, [0, 0.07, 0.14, 0.16])
        self.clock.now = 0
        self.presses.clear()
        holder.spam_key(self.send, 0.16, fixed_rate=True)
        self.assertEqual(self.presses, [0, 0.06, 0.12])
        self.assertAlmostEqual(self.clock.now, 0.16)

    def test_cd_retry_includes_poke_and_clips_last_wait(self):
        holder = self.holder()
        holder.E_RESEND_STEP = 0.02
        holder.click = lambda: self.clock.sleep(0.012)
        holder.hud_ok = lambda: True
        self.assertFalse(holder.press_key_until_cd(lambda: self.send(0.005), lambda: True,
                                                   0.035, 'E', poke=True))
        self.assertEqual(self.presses, [0, 0.025])
        self.assertAlmostEqual(self.clock.now, 0.035)

    def test_liberation_clips_retry_gap_and_checks_final_frame(self):
        holder = self.holder()
        holder.LIB_KEY_INTERVAL = 0.03
        holder.LIB_READ_EVERY = 2
        holder.hud_ok = Mock(side_effect=[True, False])
        char = Mock()
        char.send_liberation_key.side_effect = self.send
        self.assertTrue(holder.fire_lib(char, window=0.055))
        self.assertEqual(self.presses, [0, 0.04])
        self.assertAlmostEqual(self.clock.now, 0.055)
        self.assertEqual(holder.lib_press_at, self.clock.epoch)
        char.record_liberation_use.assert_called_once()
        self.assertEqual(holder.task.next_frame.call_count, 2)

    def test_slow_concerto_read_checks_arrival_before_retry(self):
        holder = self.holder()
        holder.SWITCH_TIME_OUT = 0.04
        holder.SWITCH_KEY_INTERVAL = 0.03
        holder.SWITCH_KEY_DOWN_TIME = 0.01
        holder.SWITCH_SETTLE = 0
        holder.UNTRUSTED_CONFIRM = 2
        holder.TRACE_SWITCH = False
        source = holder.cur = Mock(is_sub_dps=True)
        source.name = 'from'
        target = SimpleNamespace(index=1, name='to', intro_motion_freeze_duration=0.4)
        holder.task.chars = [source, target, object()]
        holder.task.send_key.side_effect = lambda slot, down_time: self.send(down_time)
        holder.task.next_frame.side_effect = lambda: self.clock.sleep(0.01)
        holder._read_team_hud = Mock(return_value=(True, 1, 3))
        source.is_con_full.side_effect = lambda: self.clock.sleep(0.12) or True
        self.assertTrue(holder.quick_switch(target, click_first=2, read_con=True, click_during=True))
        self.assertEqual(self.presses, [0, 0.07, 0.08])
        self.assertEqual(holder.switch_press_at, self.clock.epoch)
        self.assertAlmostEqual(holder.switch_key_sent_at, self.clock.epoch + 0.08)
        self.assertIs(holder.cur, target)
        source.switch_out.assert_called_once_with(con_full=True)
        self.assertTrue(target.has_intro and target.has_sub_dps_intro)
        holder.task.add_freeze_duration.assert_called_once_with(self.clock.time(), 0.4, -100)

    def test_liberation_wait_preserves_hud_and_wall_clock_freeze(self):
        holder = self.holder()
        holder.HUD_NO_ANIM_GRACE = 1.0
        holder.hud_ok = Mock(side_effect=[True, False, True, True])
        holder.add_freeze_duration = Mock()
        self.assertTrue(holder.spam_key_through_lib(self.send, time_out=1, tail=0.05))
        self.assertEqual(self.presses, [0, 0.07, 0.14, 0.21])
        holder.add_freeze_duration.assert_called_once_with(self.clock.epoch, self.clock.now)

    def test_hold_released_when_hud_watchdog_interrupts_mark(self):
        for method in ('macro_hold_attack', 'hold_into_switch'):
            holder = self.holder()
            holder.macro_mark.side_effect = macrokit.MacroBroken()
            with self.assertRaises(macrokit.MacroBroken):
                getattr(holder, method)(0.1, 0.1)
            holder.task.mouse_up.assert_called_once()
            self.assertFalse(holder.holding_attack)

    def test_inline_export_accepts_legacy_positional_arguments_and_fixed_rate(self):
        source = inline_macrokit('from src.combat.MacroKit import MacroKit as Kit\n')
        namespace = {}
        exec(source, namespace)
        holder = self.holder(namespace['Kit'])
        with patch('time.perf_counter', self.clock.perf_counter):
            holder.macro_spam(0.15, 0.06, 'A', None, 2, 2)
            self.assertEqual(self.presses, [0, 0.07])
            self.clock.now = 0
            self.presses.clear()
            holder.spam_key(self.send, 0.15, 0.06, 'E', False, None, None, None, fixed_rate=True)
            self.assertEqual(self.presses, [0, 0.06, 0.12])


class TestBaseCharSchedule(TimingTest):
    def setUp(self):
        super().setUp()
        self.task = Mock()
        self.char = BaseChar(self.task, 0)
        self.char.precise_wait = self.clock.sleep
        self.char.sleep = self.clock.sleep
        self.task.last_click_time = self.clock.time() - 0.075
        self.task.click.side_effect = self.input
        self.task.send_key.side_effect = self.input

    def input(self, key='left', interval=0):
        if self.task.click.call_count + self.task.send_key.call_count > 50:
            self.fail('busy retry')
        if interval > 0:
            if self.clock.time() - self.task.last_click_time < interval:
                return False
            self.task.last_click_time = self.clock.time()
        self.send()
        return True

    def test_cycle_includes_break_check(self):
        self.char.cycle_start()
        self.task.check_f_break.side_effect = lambda: self.clock.sleep(0.035)
        self.char.cycle_sleep()
        self.assertAlmostEqual(self.clock.now, 0.1)
        self.char.cycle_sleep()
        self.assertAlmostEqual(self.clock.now, 0.135)

    def test_running_throttle_is_shared_with_previous_action(self):
        self.char.continues_click('e', 0.15)
        self.assertAlmostEqual(self.presses[0], 0.025, delta=0.001)
        self.assertEqual(len(self.presses), 2)
        self.char.continues_right_click(0.09, direction_key='w')
        self.assertEqual(len(self.presses), 3)
        self.assertAlmostEqual(self.clock.now, 0.24)
        self.task.send_key_up.assert_called_once_with('w')

    def test_switch_lock_keeps_freeze_compensation(self):
        self.char.time_elapsed_accounting_for_freeze = lambda _: max(0.0, self.clock.now - 0.2)
        self.char.normal_attack_until_can_switch()
        self.assertAlmostEqual(self.clock.now, 1.3)
        self.assertTrue(self.clock.waits)

    def test_normal_attack_clips_last_gap_and_keeps_after_sleep(self):
        self.char.continues_normal_attack(0.15, after_sleep=0.05)
        self.assertEqual(self.presses, [0, 0.11])
        self.assertAlmostEqual(self.clock.now, 0.2)

    def test_normal_attack_preserves_click_count_and_early_return(self):
        self.char.continues_normal_attack(1.3)
        self.assertEqual(self.presses, [round(i * 0.11, 6) for i in range(12)])
        self.assertAlmostEqual(self.clock.now, 1.3)
        self.char.is_con_full = lambda: True
        self.char.continues_normal_attack(1, after_sleep=1, until_con_full=True)
        self.assertAlmostEqual(self.clock.now, 1.3)

    def test_direction_and_mouse_released_on_error(self):
        self.task.next_frame.side_effect = RuntimeError()
        with self.assertRaises(RuntimeError):
            self.char.continues_right_click(0.1, direction_key='w')
        self.task.send_key_up.assert_called_once_with('w')
        self.char.sleep = self.task.wait_until = Mock(side_effect=RuntimeError())
        with self.assertRaises(RuntimeError):
            self.char.heavy_attack()
        with self.assertRaises(RuntimeError):
            self.char.heavy_click_forte(lambda: True)
        self.assertEqual(self.task.mouse_up.call_count, 2)

    def test_zani_releases_hold_on_early_forte_or_interruption(self):
        from src.char.Zani import State, Zani

        for result in (State.FORTE_FULL, State.INTERRUPTED, RuntimeError()):
            with self.subTest(result=result):
                task = Mock()
                char = Zani(task, 0)
                char.standard_defense_protocol_combo = Mock(return_value=State.FAILED)
                char.wait_forte_full = Mock(side_effect=[State.DONE, result])
                if isinstance(result, Exception):
                    with self.assertRaises(RuntimeError):
                        char.basic_attack_breakthrough()
                else:
                    self.assertIs(char.basic_attack_breakthrough(), result)
                task.mouse_down.assert_called_once()
                task.mouse_up.assert_called_once()


class TestIunoSchedule(TimingTest):
    def setUp(self):
        super().setUp()
        from src.char.Iuno import Iuno

        self.enterContext(patch.object(import_module('src.char.Iuno'), 'time', self.clock))
        self.task = Mock(char_config={})
        self.task.time_elapsed_accounting_for_freeze.side_effect = (
            lambda start, _: max(0, self.clock.time() - start - 0.25)
        )
        self.task.jump.side_effect = lambda after_sleep: self.clock.sleep(after_sleep)
        self.char = Iuno(self.task, 0)
        self.char.click_echo = Mock()
        self.char.sleep = self.clock.sleep

    def test_permanent_heavy_icon_shares_the_freeze_adjusted_budget(self):
        self.task.find_feature.side_effect = lambda name, **_: name == 'iuno_heavy'
        self.assertTrue(self.char.do_everything(time_out=1.4))
        # Two 710 ms holds exhaust raw time, but 250 ms of freeze still allows one more.
        self.assertEqual(self.task.mouse_down.call_count, 3)
        self.assertEqual(self.task.mouse_up.call_count, 3)
        self.assertEqual(self.char.last_heavy, self.clock.time())

    def test_permanent_jump_icon_extends_the_intro_budget_once(self):
        self.char.has_intro = True
        self.task.find_feature.side_effect = lambda name, **_: name == 'iuno_jump'
        self.char.do_everything()
        # 1.5 s base + 4 s intro + 3 s jump + 250 ms of freeze, rounded to a full tap.
        self.assertEqual(self.task.jump.call_count, 88)
        self.assertAlmostEqual(self.clock.now, 8.8)

    def test_jump_icon_disappears_without_intro_and_switch_is_immediate(self):
        self.task.find_feature.side_effect = [False, True, True, False]
        self.char.wait_down = Mock()
        self.char.switch_next_char = Mock()
        self.char.do_perform()
        self.task.jump.assert_called_once_with(after_sleep=0.1)
        self.char.switch_next_char.assert_called_once()
        self.assertAlmostEqual(self.clock.now, 0.1)
