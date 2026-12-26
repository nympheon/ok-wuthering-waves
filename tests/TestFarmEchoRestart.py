import unittest
from unittest.mock import Mock, patch

from ok import Box, WaitFailedException
from src.task.FarmEchoTask import FarmEchoTask, RealmRestartError
from src.task.WWOneTimeTask import WWOneTimeTask


class RestartFixture(unittest.TestCase):
    def setUp(self):
        task = self.task = object.__new__(FarmEchoTask)
        task.tr = str
        task.send_key = Mock()
        task.click = Mock()
        task.wait_in_team_and_world = Mock()
        task.in_world = lambda: self.screen == 'world'
        task.in_realm = lambda: self.screen in ('realm', 'reconnect')
        task.in_team = lambda: (True, 0, 3)
        task.find_one = lambda name: self.screen in ('prompt', 'other_dialog')
        task.ocr = self.ocr
        task.wait_until = self.wait_until
        self.button = Box(580, 650, 130, 45, name='重新挑战')

    def ocr(self, *args, match):
        text = {'reconnect': '网络异常，正在重新连接中', 'prompt': '重新挑战',
                'other_dialog': '取消'}.get(self.screen, '')
        return [self.button] if match.search(text) else []

    def wait_until(self, condition, **kwargs):
        for _ in range(2):
            self.screen = next(self.frames)
            if state := condition():
                return state


class TestFarmEchoRestart(RestartFixture):
    def test_reconnect_and_delayed_prompt(self):
        self.frames = iter(['reconnect', 'realm', 'reconnect', 'prompt'])
        self.task.restart_in_realm()
        self.task.send_key.assert_called_once()
        self.task.click.assert_called_once_with(self.button, after_sleep=1)
        self.task.wait_in_team_and_world.assert_called_once()

    def test_escape_retried_once_only_after_reconfirming_realm(self):
        self.frames = iter(['realm', 'unknown', 'unknown', 'reconnect', 'realm', 'prompt'])
        self.task.restart_in_realm()
        self.assertEqual(2, self.task.send_key.call_count)
        self.task.click.assert_called_once()

    def test_exhausted_retry_does_not_confirm(self):
        self.frames = iter(['realm'] * 9)
        with self.assertRaises(WaitFailedException):
            self.task.restart_in_realm()
        self.assertEqual(2, self.task.send_key.call_count)
        self.task.click.assert_not_called()

    def test_lost_realm_never_retries_escape(self):
        for screen in ('world', 'reconnect', 'unknown', 'other_dialog'):
            with self.subTest(screen=screen):
                self.frames = iter(['realm'] + [screen] * 5)
                self.task.send_key.reset_mock()
                with self.assertRaises(WaitFailedException):
                    self.task.restart_in_realm()
                self.task.send_key.assert_called_once()
                self.task.click.assert_not_called()

    def test_post_click_timeout_never_repeats_rechallenge(self):
        self.frames = iter(['prompt'])
        self.task.wait_in_team_and_world.side_effect = WaitFailedException()
        with self.assertRaises(RealmRestartError):
            self.task.restart_in_realm()
        self.task.send_key.assert_not_called()
        self.task.click.assert_called_once()

    def test_unknown_dialog_bypasses_generic_retry(self):
        self.task.config = {}
        self.task.info = {}
        self.task.handle_claim_button = Mock()
        self.task.do_run = Mock(side_effect=RealmRestartError())
        with patch.object(WWOneTimeTask, 'run'), self.assertRaises(RealmRestartError):
            self.task.run()
        self.task.handle_claim_button.assert_not_called()
        self.task.do_run.assert_called_once()


class TestExplorerRestart(RestartFixture):
    def setUp(self):
        super().setUp()
        task = self.task
        task._has_treasure = True
        task._in_realm = True
        task.in_combat = lambda: self.screen == 'combat'
        task.is_boss = lambda: False
        task.find_treasure_icon = lambda: self.screen == 'reward'
        task.find_f_with_text = lambda: self.screen == 'reward'
        task.run_until = Mock(return_value=True)
        task.go_to_boss_minimap = Mock()
        task.teleport_to_nearest_boss = Mock()
        task.walk_to_treasure_and_restart = Mock(return_value=True)
        task.scroll_and_click_buttons = Mock()
        task.sleep = Mock()
        self.screen = 'reward'

    def ocr(self, *args, match):
        if args[0] == 0.28:
            text = {'spawn': 'Lv.90 无铭探索者·失轨囚影', 'wrong': 'Lv.90 罗蕾莱'}.get(self.screen, '')
            return [text] if match.search(text) else []
        return super().ocr(*args, match=match)

    def test_empty_arena_after_click_never_runs_or_opens_map(self):
        for screen in ('reward', 'unknown', 'wrong', 'reconnect'):
            with self.subTest(screen=screen):
                self.screen = 'reward'
                self.frames = iter(['realm', 'prompt', screen, screen])
                with self.assertRaises(RealmRestartError):
                    self.task._handle_unnamed_explorer()
                self.task.run_until.assert_not_called()
                self.task.go_to_boss_minimap.assert_not_called()
                self.task.teleport_to_nearest_boss.assert_not_called()
                self.task.scroll_and_click_buttons.assert_not_called()

    def test_delayed_spawn_after_verified_rechallenge(self):
        self.frames = iter(['realm', 'prompt', 'unknown', 'spawn'])
        self.task._handle_unnamed_explorer()
        self.task.click.assert_called_once_with(self.button, after_sleep=1)
        self.task.run_until.assert_called_once()
        self.assertEqual('spawn', self.screen)

    def test_already_fighting_after_restart(self):
        self.frames = iter(['realm', 'prompt', 'combat'])
        self.task._handle_unnamed_explorer()
        self.task.run_until.assert_not_called()

    def test_unverified_prompt_never_moves(self):
        self.frames = iter(['other_dialog'] * 4)
        with self.assertRaises(RealmRestartError):
            self.task._handle_unnamed_explorer()
        self.task.run_until.assert_not_called()
        self.task.click.assert_not_called()

    def test_map_navigation_requires_confirmed_overworld(self):
        self.task._in_realm = False
        self.task._approach_overworld_explorer = Mock()
        self.screen = 'world'
        self.task._handle_unnamed_explorer()
        self.task._approach_overworld_explorer.assert_called_once()
        self.screen = 'unknown'
        self.frames = iter(['unknown', 'unknown'])
        with self.assertRaises(RealmRestartError):
            self.task._handle_unnamed_explorer()
        self.task._approach_overworld_explorer.assert_called_once()

    def test_new_entry_does_not_restart_and_failed_approach_stops(self):
        self.screen = 'unknown'
        self.frames = iter(['unknown', 'spawn'])
        self.task.run_until.return_value = False
        with self.assertRaises(RealmRestartError):
            self.task._handle_unnamed_explorer()
        self.task.click.assert_not_called()
        self.task.run_until.assert_called_once()
        self.task.go_to_boss_minimap.assert_not_called()


class TestOverworldRestartFallback(unittest.TestCase):
    def _make_overworld_task(self, repeat_count):
        restart = patch('src.task.FarmEchoTask.prompt', return_value='restart')
        restart.start()
        self.addCleanup(restart.stop)
        task = object.__new__(FarmEchoTask)
        task.config = {'Boss': 'Other', 'Repeat Farm Count': repeat_count, 'Teleport to Boss': 'No', 'Combat Wait Time': 0}
        task.tr = str
        task.log_info = Mock()
        task.log_debug = Mock()
        task.log_error = Mock()
        task.in_realm = Mock(return_value=False)
        task.in_world = Mock(return_value=True)
        task.in_combat = Mock(return_value=False)
        task.find_treasure_icon = Mock(return_value=None)
        task.find_f_with_text = Mock(return_value=None)
        task.wait_until = Mock(return_value=False)
        task.sleep = Mock()
        task.scroll_relative = Mock()
        task.send_key = Mock()
        task.handle_claim_button = Mock(return_value=False)
        task.check_boss_name = Mock()
        task.combat_once = Mock(return_value=True)
        task.collect_echo_after_combat = Mock()
        task.go_to_boss_minimap = Mock()
        task.execute_treasure_hunt = Mock()
        task._just_entered_boss_realm = False
        return task

    def test_falls_back_to_minimap_when_treasure_and_f_missing_after_prior_treasure(self):
        task = self._make_overworld_task(repeat_count=2)
        task.walk_to_treasure_and_restart = Mock(side_effect=[True, None])
        task.find_f_with_text.side_effect = [True, True, False, False, False]

        task.do_run()

        self.assertTrue(task._has_treasure)
        task.go_to_boss_minimap.assert_called_once_with()
        task.execute_treasure_hunt.assert_called_once_with()

    def test_skips_minimap_when_treasure_restart_succeeds(self):
        task = self._make_overworld_task(repeat_count=2)
        task.walk_to_treasure_and_restart = Mock(return_value=True)
        task.find_f_with_text.side_effect = [True, True, False] * 2

        task.do_run()

        self.assertTrue(task._has_treasure)
        task.go_to_boss_minimap.assert_not_called()
        task.execute_treasure_hunt.assert_not_called()

    def test_skips_minimap_when_scroll_and_click_finds_f(self):
        task = self._make_overworld_task(repeat_count=1)
        task.find_f_with_text.side_effect = [True, False]

        task.do_run()

        task.go_to_boss_minimap.assert_not_called()
        task.execute_treasure_hunt.assert_not_called()
        task.send_key.assert_called_once_with('f')

    def test_chest_without_f_falls_back_even_when_walk_reported_success(self):
        for reached in (False, True, WaitFailedException()):
            with self.subTest(reached=reached):
                task = self._make_overworld_task(repeat_count=1)
                task.find_treasure_icon.return_value = True
                task.walk_to_box = Mock(side_effect=[reached])
                task.do_run()
                task.walk_to_box.assert_called_once()
                task.send_key.assert_not_called()
                task.go_to_boss_minimap.assert_called_once()
                task.collect_echo_after_combat.assert_called_once()

    def test_f_without_combat_waits_then_navigates_and_counts_only_the_fight(self):
        task = self._make_overworld_task(repeat_count=1)
        task.find_f_with_text.side_effect = [True, False]
        task.combat_once.side_effect = [False, True]
        task.do_run()
        self.assertEqual(2, task.combat_once.call_count)
        task.go_to_boss_minimap.assert_called_once()
        task.collect_echo_after_combat.assert_called_once()

    def test_no_combat_stops_after_three_failures_without_counting_or_switching(self):
        task = self._make_overworld_task(repeat_count=1)
        del task.combat_once  # Exercise the actual wait and early exit.
        task.info = {}
        task.wait_combat = Mock(return_value=False)
        task.switch_healer_enabled = Mock(return_value=True)
        task.switch_healer = Mock()
        task.do_run()
        self.assertEqual(3, task.wait_combat.call_count)
        self.assertEqual(3, task.go_to_boss_minimap.call_count)
        self.assertNotIn('Combat Count', task.info)
        task.switch_healer.assert_not_called()
        task.collect_echo_after_combat.assert_not_called()

    def test_realm_no_combat_never_uses_overworld_fallback(self):
        task = self._make_overworld_task(repeat_count=1)
        task.in_realm.return_value = True
        task.in_world.return_value = False
        task.restart_in_realm = Mock()
        task.combat_once.return_value = False
        task.do_run()
        task.go_to_boss_minimap.assert_not_called()
        self.assertEqual(3, task.combat_once.call_count)
        task.collect_echo_after_combat.assert_not_called()

    def test_interrupted_actions_retry_until_a_confirmed_combat_end(self):
        task = self._make_overworld_task(repeat_count=1)
        del task.combat_once
        task.info = {}
        task.chars = []
        task.switch_healer_enabled = Mock(return_value=False)
        task.wait_feature = Mock(return_value=False)
        task.find_one = Mock(return_value=False)
        task.reset_to_false = Mock(side_effect=lambda reason: setattr(task, '_in_combat', False))
        task.reset_combat_state = Mock(side_effect=lambda reason: setattr(task, '_in_combat', False))
        task.combat_end = Mock()
        task.wait_in_team_and_world = Mock()
        def enter_combat(**kwargs):
            task._in_combat = True
            return True

        task.wait_combat = Mock(side_effect=enter_combat)
        # The second attempt loses a frame while still marked in combat.
        task.in_combat.side_effect = lambda: None if task.wait_combat.call_count == 2 and task._in_combat else True
        task.get_current_char = Mock()

        def perform():
            if task.wait_combat.call_count == 1:
                task.raise_not_in_combat('switch interrupted')
            task.reset_to_false(reason='target lost')
            task.raise_not_in_combat('regular combat exit')

        task.get_current_char.return_value.perform.side_effect = perform
        task.do_run()
        self.assertEqual(3, task.wait_combat.call_count)
        self.assertEqual(2, task.reset_combat_state.call_count)
        self.assertEqual(1, task.info['Combat Count'])
        task.combat_end.assert_called_once()
        task.collect_echo_after_combat.assert_called_once()
        task.go_to_boss_minimap.assert_not_called()

    def test_success_resets_consecutive_failure_limit(self):
        task = self._make_overworld_task(repeat_count=2)
        task.combat_once.side_effect = [False, False, True, False, False, True]
        task.do_run()
        self.assertEqual(6, task.combat_once.call_count)
        self.assertEqual(2, task.collect_echo_after_combat.call_count)

    def test_exception_reteleports_are_bounded_even_before_starting_combat(self):
        task = self._make_overworld_task(repeat_count=1)
        task.config['Teleport to Boss'] = 'Boss Challenge'
        task._teleport_walk_result = 'combat'
        task.teleport_to_configured_boss_and_prepare = Mock()
        task.manage_boss_interactions = Mock(side_effect=RuntimeError('entry failed'))
        task.do_run()
        self.assertEqual(3, task.teleport_to_configured_boss_and_prepare.call_count)
        task.collect_echo_after_combat.assert_not_called()
