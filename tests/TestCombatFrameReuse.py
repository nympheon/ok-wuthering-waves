import unittest
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

from ok.task.TaskExecutor import TaskExecutor
from src.coco.endgame.MatrixTask import MatrixTask
from src.coco.endgame.WastesTask import WastesTask
from src.coco.recorder.timing import CombatTiming
from src.coco.team_refresh import TeamChangedException
from src.scene.WWScene import WWScene
from src.task.AutoCombatTask import AutoCombatTask
from src.task.BaseWWTask import BaseWWTask


class TestCombatFrameReuse(unittest.TestCase):
    def setUp(self):
        scene = WWScene()
        executor = self.executor = Mock(scene=scene, debug_mode=False, _frame=None)
        executor.exit_event.is_set.return_value = False
        executor.blocked_by_pause.return_value = False
        executor.is_executor_thread.return_value = True
        executor.nullable_frame.side_effect = lambda: executor._frame
        executor.reset_scene.side_effect = lambda **kw: TaskExecutor.reset_scene(executor, **kw)
        task = self.task = AutoCombatTask(executor, None)
        task.scene = scene
        task._in_combat = True
        executor.current_task = task
        self.timing = CombatTiming()
        executor._axis_recording = SimpleNamespace(run=SimpleNamespace(
            task=task, scheduled_task=task, timing=self.timing, thread_id=get_ident()))
        self.now = 100.0

        def capture():
            executor.reset_scene()
            self.now += 0.01
            executor._frame = executor.frame = object()
            return executor._frame

        executor.next_frame.side_effect = capture
        self.enterContext(patch('time.time', side_effect=lambda: self.now))

    def test_scheduler_shares_one_frame_with_team_refresh_and_combat_check(self):
        seen = []
        self.task._team_refresh = Mock()
        self.task._team_refresh.check.side_effect = lambda task: seen.append(('team', task.frame))
        self.task.in_combat = lambda: seen.append(('combat', self.task.frame)) or True
        TaskExecutor.sleep(self.executor, 0.001)
        self.executor.next_frame.assert_called_once()
        self.assertEqual([('team', self.executor.frame), ('combat', self.executor.frame)], seen)
        self.assertIsNone(self.executor.nullable_frame())
        self.assertFalse(self.task.in_sleep_check)
        self.assertEqual(1, self.timing.summary()['reuse']['frame'])

    def test_refresh_invalidating_frame_forces_new_capture(self):
        self.task._team_refresh = Mock()
        self.task._team_refresh.check.side_effect = lambda task: task.executor.reset_scene()
        self.task.in_combat = Mock(return_value=True)
        TaskExecutor.sleep(self.executor, 0.001)
        self.assertEqual(2, self.executor.next_frame.call_count)
        self.assertEqual(0, self.timing.summary()['reuse']['frame'])

    def test_manual_sleep_check_still_refreshes(self):
        self.executor.next_frame()
        self.task.in_combat = Mock(return_value=True)
        self.task.sleep_check()
        self.assertEqual(2, self.executor.next_frame.call_count)
        self.assertEqual(0, self.timing.summary()['reuse']['frame'])

    def test_another_task_or_thread_cannot_supply_a_sleep_frame(self):
        self.task.in_sleep_check = True
        self.task.in_combat = Mock(return_value=True)
        self.executor.next_frame()
        self.executor.current_task = object()
        self.task.sleep_check()
        self.executor.current_task = self.task
        self.executor.is_executor_thread.return_value = False
        self.task.sleep_check()
        self.assertEqual(3, self.executor.next_frame.call_count)

    def test_wastes_still_runs_its_half_change_check_on_next_frame(self):
        task = WastesTask.__new__(WastesTask)
        task._executor = self.executor
        task._in_combat = task.in_sleep_check = True
        task.skip_combat_check = False
        task._team_refresh, task.in_combat = Mock(), Mock(return_value=True)
        self.executor.current_task = task
        self.executor.next_frame()
        task.sleep_check()
        task._team_refresh.check.assert_called_once_with(task)
        self.assertEqual(2, self.executor.next_frame.call_count)

    def test_skip_combat_check_keeps_team_change_detection(self):
        self.task.skip_combat_check = True
        self.task._team_refresh = Mock()
        self.task._team_refresh.check.side_effect = TeamChangedException()
        self.task.in_combat = Mock()
        with self.assertRaises(TeamChangedException):
            TaskExecutor.sleep(self.executor, 0.001)
        self.task.in_combat.assert_not_called()
        self.assertFalse(self.task.in_sleep_check)

    def test_hud_reuses_only_current_frame_and_repeats_side_effects(self):
        task = self.task
        task.find_one = Mock(side_effect=[None, True, True, True, None, True, None, None, None])
        task.note_team_hud = Mock()
        with patch.object(BaseWWTask, 'logged_in', new_callable=PropertyMock) as logged_in:
            self.executor.next_frame()
            self.assertEqual(task.in_team(), (True, 0, 3))
            self.assertEqual(task.in_team(), (True, 0, 3))
            self.assertEqual(3, task.find_one.call_count)
            self.assertEqual(2, logged_in.call_count)
            self.assertEqual(2, task.note_team_hud.call_count)
            task.scene.reset()
            self.assertEqual(task.in_team(), (True, 1, 3))
            self.executor._frame = self.executor.frame = object()
            self.assertEqual(task.in_team(), (False, -1, 1))
            self.assertEqual(task.in_team(), (False, -1, 1))
            self.assertEqual(9, task.find_one.call_count)
            self.executor._frame = self.executor.frame = None
            self.assertEqual(task.in_team(), (False, -1, 1))
            self.assertEqual(9, task.find_one.call_count)
            self.assertEqual(3, logged_in.call_count)
            self.assertEqual(6, task.note_team_hud.call_count)
            self.assertEqual(2, self.timing.summary()['reuse']['hud'])

    def test_matrix_switch_watcher_still_receives_cached_hud(self):
        task = MatrixTask.__new__(MatrixTask)
        task._executor, task.scene = self.executor, self.executor.scene
        task.switch_watch = True
        task.check_switches = Mock()
        task.find_one = Mock(side_effect=[True, True, None])
        task.note_team_hud = Mock()
        self.executor.next_frame()
        with patch.object(BaseWWTask, 'logged_in', new_callable=PropertyMock):
            task.in_team()
            task.in_team()
        self.assertEqual(3, task.find_one.call_count)
        self.assertEqual(2, task.check_switches.call_count)
        task.check_switches.assert_called_with(2)

    def test_cooldown_reuse_requires_same_character_and_frame(self):
        task = self.task
        task.get_current_char = Mock(return_value=SimpleNamespace(index=0))
        task._cd_ocr_relative_x = lambda x: x
        task._cd_ocr_text = Mock(return_value=[])
        self.executor.next_frame()
        for skill in ('echo', 'resonance', 'liberation'):
            task.get_cd(skill)
        self.assertEqual(1, task._cd_ocr_text.call_count)
        task.get_current_char.return_value = SimpleNamespace(index=0)
        task.refresh_cd()
        self.assertEqual(2, task._cd_ocr_text.call_count)
        self.executor._frame = self.executor.frame = object()
        task.refresh_cd()
        self.assertEqual(3, task._cd_ocr_text.call_count)
        task.scene.reset()
        task.refresh_cd()
        self.assertEqual(4, task._cd_ocr_text.call_count)
        self.assertEqual(2, self.timing.summary()['reuse']['cooldown'])
