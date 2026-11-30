import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from config import config
from ok.test.TaskTestCase import TaskTestCase
from ok.util.config import Config
from src.char.BaseChar import BaseChar
from src.char.CharFactory import apply_team_char_classes, char_dict, get_char_by_pos
from src.char.CustomCharLoader import clear_team_char_cache, create_custom_team, save_team_char_code
from src.coco.recorder import hooks
from src.coco.team_refresh import TeamChangedException, TeamRefresh
from src.combat.CombatCheck import CombatCheck
from src.scene.WWScene import WWScene
from src.task.AutoCombatTask import AutoCombatTask
from src.task.BaseWWTask import BaseWWTask


class TestTeamRefresh(unittest.TestCase):
    def setUp(self):
        scene = WWScene()
        executor = Mock(scene=scene, frame=object(), debug_mode=True, _last_frame_time=1.0)
        self.task = AutoCombatTask(executor, None)
        self.task.scene = scene
        self.task.config = dict(self.task.default_config)
        self.task._in_combat = True
        self.task.in_team = Mock(return_value=(True, 0, 3))
        self.task.in_team_and_world = Mock(return_value=True)
        self.task.warm_up_char_features = Mock()
        self.task.switch_healer = Mock()
        self.task.get_box_by_name = lambda name: int(name[-1]) - 1
        self.names = ['char_mortefi', 'char_chixia', 'char_verina']
        self.task.chars = [self.make_char(i, name) for i, name in enumerate(self.names)]
        self.task.chars[0].is_current_char = True
        self.portraits = [{name: 0.97} for name in self.names]
        self.task.find_one = lambda name, box, threshold: self.match(box, [name], threshold)
        self.task.find_best_match_in_box = self.match
        self.refresh = TeamRefresh()
        self.now = 100.0
        self.enterContext(patch('src.coco.team_refresh.time.monotonic', side_effect=lambda: self.now))

    def make_char(self, index, name):
        return char_dict[name]['cls'](self.task, index, char_name=name, confidence=0.97)

    def match(self, box, names, threshold):
        scores = [(score, name) for name, score in self.portraits[box].items()
                  if name in names and score >= threshold]
        if scores:
            confidence, name = max(scores)
            return SimpleNamespace(name=name, confidence=confidence)

    def advance(self, seconds, *, new_frame=True):
        self.now += seconds
        if new_frame:
            self.task.executor._last_frame_time += 1

    def test_single_swap_needs_two_distinct_matching_frames(self):
        self.portraits[0] = {'char_hsin': 0.95}
        self.refresh.check(self.task)
        self.advance(0.3, new_frame=False)
        self.refresh.check(self.task)
        self.advance(0.3)
        self.portraits[0] = {'char_lily': 0.93}
        self.refresh.check(self.task)
        self.advance(0.3)
        with self.assertRaises(TeamChangedException):
            self.refresh.check(self.task)

    def test_old_portrait_and_missing_hud_do_not_refresh_team(self):
        self.portraits[0] = {'char_mortefi': 0.75, 'char_lily': 0.91}
        for _ in range(2):
            self.refresh.check(self.task)
            self.advance(2)

        self.portraits[0] = {'char_lily': 0.99}
        self.portraits[1] = {'char_hsin': 0.92}
        self.task.in_liberation = True
        self.refresh.check(self.task)
        self.task.in_liberation = False
        self.task.in_team.return_value = False, -1, 0
        self.refresh.check(self.task)
        self.advance(0.3)
        self.task.in_team.return_value = True, 0, 3
        with self.assertRaises(TeamChangedException):
            self.refresh.check(self.task)

    def test_unknown_recovery_on_strong_match_or_repeated_weaker_match(self):
        self.task.chars[0] = BaseChar(self.task, 0, char_name='unknown')
        self.portraits[0] = {'char_lily': 0.82}
        self.refresh.check(self.task)
        self.advance(0.3)
        with self.assertRaises(TeamChangedException):
            self.refresh.check(self.task)
        self.portraits[0] = {'char_lily': 0.94}
        with self.assertRaises(TeamChangedException):
            TeamRefresh().check(self.task)

    def test_weak_cached_portrait_does_not_mask_new_character(self):
        self.portraits[0] = {'char_mortefi': 0.65, 'char_hsin': 0.93}
        char = get_char_by_pos(self.task, 0, 0, self.task.chars[0])
        self.assertEqual(char.char_name, 'char_hsin')

    def test_swap_unwinds_macro_releases_inputs_and_preserves_pending_f(self):
        task = self.task
        watcher = task._f_key_start
        watcher.consumed_until, watcher.last_press = 90.0, 99.0
        watcher.grace_started = 95.0
        char = task.chars[0]
        finished = Mock()

        def rotate():
            task.send_key_down('w')
            task.mouse_down()
            task.skip_combat_check = True
            self.portraits[:2] = [{'char_lily': 0.91}, {'char_hsin': 0.88}]
            self.advance(2)
            try:
                task.next_frame()
            except Exception:
                self.fail('Workshop code swallowed the team change')
            finally:
                finished()
            self.fail('Old team kept performing')

        task.in_combat = Mock(side_effect=[True, False])
        task.executor.next_frame.return_value = object()
        char.do_perform = rotate
        char.on_combat_end = Mock()
        recording = SimpleNamespace(task=task, scheduled_task=task, mode='Automatic')
        recorder = task.executor._axis_recording = Mock(run=recording)
        recorder.stop.side_effect = lambda *_: setattr(recorder, 'run', None)
        with (patch.object(BaseWWTask, 'send_key_down'), patch.object(BaseWWTask, 'mouse_down'),
              patch.object(CombatCheck, 'reset_to_false', hooks._combat_end(CombatCheck.reset_to_false))):
            self.assertTrue(task.run())
        hooks._finish_task(lambda *_: None)(task.executor, task, True)
        recorder.stop.assert_called_once_with('team changed', recording)
        finished.assert_called_once()
        char.on_combat_end.assert_not_called()
        task.executor.interaction.send_key_up.assert_called_once_with('w')
        task.executor.interaction.mouse_up.assert_called_once_with(key='left')
        task.switch_healer.assert_called_once()
        self.assertFalse(task.skip_combat_check)
        self.assertFalse(task._in_combat)
        self.assertEqual(task.chars, [None, None, None])
        self.assertEqual(task.out_of_combat_reason, 'team changed')
        self.assertLess(watcher.consumed_until, watcher.last_press)
        self.assertIsNone(watcher.grace_started)

    def test_missing_current_char_resets_state_before_healer_switch(self):
        self.task.chars[0].is_current_char = False
        self.task.in_combat = Mock(side_effect=[True, False])
        self.assertTrue(self.task.run())
        self.assertFalse(self.task._in_combat)
        self.assertEqual(self.task.chars, [None, None, None])
        self.assertEqual(self.task.out_of_combat_reason, 'current char none')
        self.task.switch_healer.assert_not_called()

    def test_team_reload_with_direct_base_class(self):
        self.check_team_reload('from src.char.BaseChar import BaseChar')

    def test_team_reload_with_coco_character_base(self):
        self.check_team_reload('from src.coco.characters.mortefi import Mortefi as BaseChar')

    def check_team_reload(self, base_import):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(Config, 'config_folder', folder))
        self.addCleanup(clear_team_char_cache)
        task = self.task
        classes = [type(c) for c in task.chars]
        source = f'{base_import}\nclass Mortefi(BaseChar):\n    version = 1\n'
        create_custom_team(classes)
        save_team_char_code(classes, classes[0], source)
        apply_team_char_classes(task, task.chars)
        task.chars[0].macro_step = 3
        save_team_char_code(classes, classes[0], source.replace('= 1', '= 20'))
        task.load_hotkey = Mock()
        task.info_set = Mock()
        task.load_chars()
        self.assertEqual(task.chars[0].version, 20)
        self.assertEqual(task.chars[0].macro_step, 3)

        new_teammate = self.make_char(2, 'char_baizhi')
        other_team = [*classes[:2], type(new_teammate)]
        create_custom_team(other_team)
        save_team_char_code(other_team, classes[0], source)
        self.portraits[2] = {'char_baizhi': 0.94}
        task.load_chars()
        self.assertEqual(task.chars[0].version, 1)
        self.assertFalse(hasattr(task.chars[0], 'macro_step'))
        self.assertTrue(task.chars[0].is_current_char)


class TestTeamRefreshScreenshots(TaskTestCase):
    task_class = AutoCombatTask
    config = {**config, 'template_matching': dict(config['template_matching'])}

    def test_swap_between_hiyuki_and_lily_parties(self):
        fixtures = Path(__file__).resolve().parents[1] / 'ok_templates'
        task = self.task
        self.set_image(str(fixtures / 'hiyuki1.png'))
        visible, _, count = task.in_team()
        self.assertTrue(visible)
        task.chars = [get_char_by_pos(task, task.get_box_by_name(f'box_char_{i + 1}'), i, None)
                      for i in range(count)]
        self.assertEqual(task.chars[0].char_name, 'char_hiyuki')
        task._in_combat = True
        TeamRefresh().check(task)

        self.set_image(str(fixtures / 'lily-start.png'))
        with self.assertRaises(TeamChangedException):
            TeamRefresh().check(task)
