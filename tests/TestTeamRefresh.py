import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from unittest.mock import Mock, patch

from tests.offline import config
from ok.test.TaskTestCase import TaskTestCase
from ok.util.config import Config
from src.char import CharFactory
from src.char.BaseChar import BaseChar
from src.char.CharFactory import apply_team_char_classes, char_dict, get_char_by_pos
from src.char.CustomCharLoader import clear_team_char_cache, create_custom_team, save_team_char_code
from src.coco.recorder import hooks
from src.coco.team_refresh import TeamChangedException, TeamRefresh
from src.combat.CombatCheck import CombatCheck
from src.scene.WWScene import WWScene
from src.task.AutoCombatTask import AutoCombatTask
from src.task.BaseWWTask import BaseWWTask


class DoubtedCharTest(unittest.TestCase):
    """刚切下场的人头像发灰, 会被低分认成别人(长离 -> 忌炎): 先留着原来的人, 一直是同一个人才换。"""

    def setUp(self):
        self.now = 100.0
        patcher = mock.patch.object(CharFactory.time, 'monotonic', side_effect=lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.task = mock.MagicMock()
        self.changli = CharFactory.char_dict['chang_changli']['cls'](
            self.task, 0, char_name='chang_changli', confidence=0.96)

    def look(self, old, name, score, at=None):
        """这一刻这格最像 name(score 分)。"""
        if at is not None:
            self.now = 100.0 + at

        def find(names, threshold):
            return SimpleNamespace(name=name, confidence=score) if name in names and score >= threshold else None

        self.task.find_one.side_effect = lambda n, box=None, threshold=0.6: find([n], threshold)
        self.task.find_best_match_in_box.side_effect = lambda box, names, threshold=0.6: find(names, threshold)
        return CharFactory.get_char_by_pos(self.task, box='box_char_1', index=0, old_char=old)

    def test_grey_head_keeps_the_char(self):
        for at, name, score in ((0, 'chang_changli', 0.66), (0.1, 'char_jiyan', 0.64), (0.5, 'char_yuanwu', 0.73),
                                (0.9, 'char_jiyan', 0.754), (1.0, 'chang_changli', 0.96)):
            with self.subTest(at=at):
                self.assertIs(self.look(self.changli, name, score, at), self.changli)
        self.assertEqual(self.changli.confidence, 0.96)  # 看不清的那几下不把原来的高分改低
        self.assertIsNone(self.changli.slot_doubt)

    def test_low_score_newcomer_after_a_while(self):
        for at in (0, 0.5, 1.0, 1.5):
            self.assertIs(self.look(self.changli, 'char_jiyan', 0.64, at), self.changli)
        self.assertEqual(self.look(self.changli, 'char_jiyan', 0.64, 1.6).char_name, 'char_jiyan')

    def test_two_switches_do_not_add_up(self):
        self.look(self.changli, 'char_jiyan', 0.64, 0)
        self.look(self.changli, 'char_jiyan', 0.64, 0.9)
        self.look(self.changli, 'chang_changli', 0.96, 1.0)  # 灰层退了
        self.assertIs(self.look(self.changli, 'char_jiyan', 0.64, 1.6), self.changli)
        self.assertIs(self.look(self.changli, 'char_jiyan', 0.64, 30), self.changli)  # 隔很久没看, 重新算

    def test_real_change_is_immediate(self):
        for name, score in (('char_hsin', 0.95), ('char_cantarella', 0.80)):
            with self.subTest(name=name):
                self.assertEqual(self.look(self.changli, name, score).char_name, name)

    def test_wrong_char_is_corrected_at_once(self):
        jiyan = CharFactory.char_dict['char_jiyan']['cls'](self.task, 0, char_name='char_jiyan', confidence=0.64)
        self.assertEqual(self.look(jiyan, 'chang_changli', 0.66).char_name, 'chang_changli')
        unknown = BaseChar(self.task, 0, char_name='unknown')
        self.assertEqual(self.look(unknown, 'char_jiyan', 0.64).char_name, 'char_jiyan')

    def test_new_team_does_not_keep_the_doubted_one(self):
        def load(seen):
            task = object.__new__(_TestAutoCombatTask)
            task.__dict__.update(chars=[self.changli] + [CharFactory.char_dict[name]['cls'](
                self.task, index, char_name=name, confidence=0.95)
                for index, name in ((1, 'char_linnai'), (2, 'char_moning'))], _app=None)

            def best(box, names, threshold=0.6):
                name, score = seen[int(box[-1]) - 1]
                return SimpleNamespace(name=name, confidence=score) if name in names and score >= threshold else None

            with mock.patch.multiple(_TestAutoCombatTask, load_hotkey=mock.DEFAULT, info_set=mock.DEFAULT,
                                     log_info=mock.DEFAULT, tr=lambda _self, text: text,
                                     in_team=lambda _self: (True, 1, 3),
                                     get_box_by_name=lambda _self, name: name,
                                     find_one=lambda _self, name, box=None, threshold=0.6: best(box, [name], threshold),
                                     find_best_match_in_box=lambda _self, box, names, threshold=0.6: best(
                                         box, names, threshold)), \
                    mock.patch('src.task.BaseCombatTask.apply_team_char_classes'):
                self.assertTrue(task.load_chars())
            return [char.char_name for char in task.chars]

        self.assertEqual(load([('char_jiyan', 0.70), ('char_linnai', 0.95), ('char_moning', 0.95)]),
                         ['chang_changli', 'char_linnai', 'char_moning'])
        self.assertEqual(load([('char_hiyuki', 0.70), ('char_lucilla', 0.95), ('char_moning', 0.95)]),
                         ['char_hiyuki', 'char_lucilla', 'char_moning'])


class _TestAutoCombatTask(AutoCombatTask):
    executor = None
    frame = None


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

    def test_recovered_third_slot_requires_a_portrait_and_two_distinct_frames(self):
        self.task.chars.pop()
        self.portraits[2] = {}
        self.refresh.check(self.task)
        self.portraits[2] = {'char_verina': .95}
        self.advance(.3)
        self.refresh.check(self.task)
        self.advance(.3, new_frame=False)
        self.refresh.check(self.task)
        self.advance(.3)
        with self.assertRaises(TeamChangedException):
            self.refresh.check(self.task)

    def test_single_obscured_number_cannot_remove_a_visible_third_portrait(self):
        self.task.in_team.return_value = True, 0, 2
        for _ in range(3):
            self.refresh.check(self.task)
            self.advance(.3)
        self.portraits[2] = {}
        self.refresh.check(self.task)
        self.advance(.3)
        with self.assertRaises(TeamChangedException):
            self.refresh.check(self.task)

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

    def test_default_changed_during_perform_waits_for_completed_switch(self):
        from src.coco.characters.defaults import COCO, set_source
        from src.coco.characters.mortefi import Mortefi as CocoMortefi
        from src.coco.gui.DefaultCharacterTab import DefaultCharacterTab
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(Config, 'config_folder', folder))
        self.enterContext(patch('src.coco.gui.DefaultCharacterTab.show_toast'))
        task = self.task
        outgoing, incoming = task.chars[:2]
        task.executor.onetime_tasks, task.executor.trigger_tasks = [], [task]
        task.in_combat = Mock(side_effect=[True, True, False])
        task.combat_end = Mock()
        task.update_lib_portrait_icon = Mock()
        task._choose_switch_target = Mock(return_value=incoming)
        task.add_freeze_duration = Mock()

        def first_action():
            set_source('Mortefi', COCO)
            DefaultCharacterTab._reload_live_chars(Mock(executor=task.executor))
            self.assertIs(task.chars[0], outgoing)
            outgoing.last_res = 123.0
            task.in_team.return_value = True, 1, 3
            task.switch_next_char(outgoing, free_intro=True)

        def next_action():
            self.assertIs(type(task.chars[0]), CocoMortefi)
            self.assertEqual(task.chars[0].last_res, 123.0)
            self.assertEqual(task.chars[0].last_switch_time, outgoing.last_switch_time)
            self.assertEqual([c.is_current_char for c in task.chars], [False, True, False])
            self.assertIs(task.get_current_char(), incoming)
            self.assertTrue(incoming.has_intro)

        outgoing.perform = Mock(side_effect=first_action)
        incoming.perform = Mock(side_effect=next_action)
        self.assertTrue(task.run())
        outgoing.perform.assert_called_once()
        incoming.perform.assert_called_once()

    def test_combat_once_applies_saved_team_at_next_action(self):
        from src.gui.CharacterCodeTab import CharacterCodeTab
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(Config, 'config_folder', folder))
        self.addCleanup(clear_team_char_cache)
        task = self.task
        old = task.chars[0]
        task.executor.onetime_tasks, task.executor.trigger_tasks = [task], []
        team = [type(c) for c in task.chars]
        task.in_combat = Mock(side_effect=[True, True, False])
        task.wait_combat = Mock(return_value=True)
        task.switch_healer_enabled = Mock(return_value=False)
        task.find_one = Mock(return_value=None)
        task.combat_end = Mock()
        task.wait_in_team_and_world = Mock()
        task.new_action = Mock()

        def first_action():
            create_custom_team(team)
            save_team_char_code(team, type(old), 'from src.char.Mortefi import Mortefi as Native\n'
                                'class Mortefi(Native):\n    def perform(self): self.task.new_action()\n')
            CharacterCodeTab._reload_live_team_code(SimpleNamespace(executor=task.executor), team)
            self.assertIs(task.chars[0], old)
            old.has_intro = True

        old.perform = Mock(side_effect=first_action)
        self.assertTrue(task.combat_once())
        old.perform.assert_called_once()
        task.new_action.assert_called_once()
        self.assertTrue(task.chars[0].has_intro)
        self.assertTrue(task.chars[0].is_current_char)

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
