import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.coco import macrokit
from src.task.BaseWWTask import BaseWWTask


class OutOfCombat(Exception):
    pass


class TaskProbe:
    def __init__(self, visible, shared):
        self.visible = visible
        self.executor = SimpleNamespace(_last_frame_time=0.0)
        if shared:
            self.team_hud = BaseWWTask.team_hud

    def in_team(self):
        visible = self.visible(self.executor._last_frame_time)
        if hasattr(self, 'team_hud'):
            BaseWWTask.note_team_hud(self, visible)
        return visible, 0 if visible else -1, 3 if visible else 1

    def raise_not_in_combat(self, message):
        raise OutOfCombat(message)


class TestMacroHudWatchdog(unittest.TestCase):
    def run_rotation(self, task, *, mark_every=1, read_team=False, frame_at=lambda now: now):
        holder = macrokit.MacroKit()
        holder.name = 'Macro holder'
        holder.task = task
        with patch.object(macrokit.time, 'time') as clock:
            for second in range(50):
                clock.return_value = second
                task.executor._last_frame_time = frame_at(second)
                if second % 6 == 0:
                    holder.macro_start()
                if read_team:
                    task.in_team()
                if second % mark_every == 0:
                    try:
                        holder.macro_mark('rotation')
                    except OutOfCombat as stop:
                        self.assertIn('16.0', str(stop))
                        return second
        return None

    def test_settlement_stops_after_sixteen_seconds_even_with_repeated_macro_start(self):
        for shared in (True, False):
            with self.subTest(shared=shared):
                self.assertEqual(26, self.run_rotation(TaskProbe(lambda now: now < 10, shared)))

    def test_recognized_result_stops_macro_before_the_hud_timeout(self):
        task = TaskProbe(lambda now: now < 10, True)
        task.fight_over = Mock(return_value=True)
        task.stop_at_result = Mock(side_effect=RuntimeError("result"))
        with self.assertRaisesRegex(RuntimeError, "result"):
            self.run_rotation(task, read_team=True)
        self.assertEqual(12, task.executor._last_frame_time)
        task.stop_at_result.assert_called_once()

    def test_team_reads_count_during_long_intervals_between_macro_marks(self):
        task = TaskProbe(lambda now: now < 8, shared=True)
        self.assertEqual(24, self.run_rotation(task, mark_every=8, read_team=True))

    def test_stale_and_briefly_hidden_hud_do_not_end_combat(self):
        def visible(now):
            return not (3 <= now < 7 or 24 <= now < 34)

        def frame_at(now):
            return 4 if 4 <= now < 24 else now

        for shared in (True, False):
            with self.subTest(shared=shared):
                task = TaskProbe(visible, shared)
                self.assertIsNone(self.run_rotation(task, read_team=True, frame_at=frame_at))

    def test_concerto_wait_skips_hudless_frame_and_keeps_confirmed_reads(self):
        holder = macrokit.MacroKit()
        holder.task = SimpleNamespace(next_frame=Mock())
        holder.hud_ok = Mock(side_effect=[True, False, True])
        holder.con_now = Mock(side_effect=[1.0, 1.0])
        holder.macro_mark = Mock()
        holder.CON_SAMPLE_MAX = 5
        holder.CON_ENOUGH = 0.99
        holder.CON_FULL_CONFIRM = 2
        holder.CON_POLL = 1.0

        with patch.object(macrokit.time, 'time', return_value=100.0) as clock:
            def advance(seconds):
                clock.return_value += seconds

            holder.macro_wait = advance
            self.assertTrue(holder.wait_con_full('holder', 4.0, 'con', poke=False))

        self.assertEqual(3, holder.task.next_frame.call_count)
        self.assertEqual(2, holder.con_now.call_count)
