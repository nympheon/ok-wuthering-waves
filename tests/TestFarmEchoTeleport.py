import unittest
from unittest.mock import Mock, PropertyMock, patch

import numpy as np
from ok import Box, TaskDisabledException
from src.coco import boss_book, boss_entry
from src.task import boss_picker
from src.task.FarmEchoTask import FarmEchoTask
from src.task.WWOneTimeTask import WWOneTimeTask


class StaticGameLangFarm(FarmEchoTask):
    game_lang = 'zh_CN'


def make_task(config):
    task = StaticGameLangFarm.__new__(StaticGameLangFarm)
    task.config = config
    task.info = {}
    task.tr = str
    for name in ('ensure_main', 'info_set', 'openF2Book', 'open_boss_book', 'click', 'click_configured_boss_level',
                 'wait_click_travel', 'wait_in_team_and_world', 'sleep'):
        setattr(task, name, Mock())
    return task


class TestFarmEchoTeleport(unittest.TestCase):

    def test_special_nightmare_migrates_the_saved_position_to_a_name(self):
        task = make_task({'Teleport to Boss': 'Special Nightmare', 'Which Special Nightmare to Teleport': 3})
        with patch.object(boss_book, 'open_category') as open_category, \
                patch.object(boss_book, 'click_boss', return_value='梦魇·辉萤军势') as click_boss, \
                patch.object(boss_entry, 'wait_after_book_click', return_value=True), \
                patch.object(boss_entry, 'enter_challenge') as enter:
            self.assertTrue(task.teleport_to_configured_boss())

        open_category.assert_called_once_with(task, 'mengyan')
        click_boss.assert_called_once_with(task, 'mengyan', '梦魇·辉萤军势', 3)
        enter.assert_called_once_with(task)
        self.assertEqual(task.config['Special Nightmare Name'], '梦魇·辉萤军势')

    def test_saved_weekly_display_name_uses_its_realm_title(self):
        task = make_task({'Teleport to Boss': 'Weekly Challenge', 'Weekly Boss Name': '达妮娅（虚妄诞生之种）'})
        with patch.object(boss_book, 'open_category'), patch.object(boss_book, 'click_boss') as click_boss, \
                patch.object(boss_entry, 'wait_after_book_click', return_value=True), \
                patch.object(boss_entry, 'enter_challenge'):
            self.assertTrue(task.teleport_to_configured_boss())

        click_boss.assert_called_once_with(task, 'zhange', '虚妄诞生之种', 1)

    def test_other_game_languages_retain_positional_teleport(self):
        task = make_task({'Teleport to Boss': 'Boss Challenge', 'Which Boss Challenge to Teleport': 3})
        task.game_lang = 'en_US'
        task.book_targets = []
        task.click_on_book_target = lambda serial, total, structure=None: task.book_targets.append(
            (serial, total, structure)) or False
        self.assertFalse(task.teleport_to_configured_boss())

        self.assertEqual([(3, 25, None)], task.book_targets)
        task.wait_click_travel.assert_called_once_with()
        task.wait_in_team_and_world.assert_called_once_with(time_out=120)

    def test_reentry_from_f_uses_retry_after_selecting_level(self):
        task = make_task({})
        task.wait_until = Mock(return_value=True)
        task.send_key = Mock()
        task.init_parameters = Mock()
        with patch.object(boss_entry, 'enter_challenge') as enter:
            task.enter_configured_boss_realm_from_f()
        task.click_configured_boss_level.assert_called_once_with()
        enter.assert_called_once_with(task, level_selected=True)
        self.assertTrue(task._in_realm)

    def test_retry_skips_loading_and_handles_low_waveplate_popup(self):
        task = make_task({})
        now = 1000.0
        state = 'level'
        clicks = []

        def sleep(seconds):
            nonlocal now, state
            now += seconds
            if state == 'loading' and now > 1015:
                state = 'world'

        def click(box, after_sleep):
            nonlocal state
            clicks.append(box.name)
            if clicks == ['Solo Challenge', 'Solo Challenge']:
                state = 'dialog'
            elif box.name == 'Start Challenge':
                state = 'loading'
            sleep(after_sleep)

        def confirm():
            nonlocal state
            if state == 'dialog':
                clicks.append('confirm')
                state = 'team'
                return True
            return False

        labels = {'level': 'Solo Challenge', 'team': 'Start Challenge'}
        task.ocr = lambda *args, **kwargs: [Box(10, 10, 10, 10, name=labels[state])] if state in labels else []
        task.next_frame = Mock()
        task.in_team_and_world = lambda: state == 'world'
        task.click_skip_dialog_confirm = confirm
        task.find_one = Mock(return_value=None)
        task.log_info = Mock()
        task.click_box = click
        task.sleep = sleep

        with patch.object(boss_entry.time, 'monotonic', side_effect=lambda: now):
            boss_entry.enter_challenge(task, time_out=20)

        task.click_configured_boss_level.assert_called_once_with()
        self.assertEqual(clicks, ['Solo Challenge', 'Solo Challenge', 'confirm', 'Start Challenge'])

    def test_stopping_entry_does_not_run_popup_recovery(self):
        task = make_task({})
        task.teleport_to_configured_boss = Mock(side_effect=TaskDisabledException)
        with self.assertRaises(TaskDisabledException):
            task.teleport_to_configured_boss_and_prepare()

    def test_popup_mistaken_for_claim_is_retried_at_most_three_times(self):
        task = make_task({})
        task.do_run = Mock(side_effect=RuntimeError('Teleport to boss failed'))
        task.handle_claim_button = Mock(return_value=True)
        task.handle_monthly_card = Mock(return_value=False)

        with patch.object(WWOneTimeTask, 'run'), self.assertRaises(RuntimeError):
            task.run()

        self.assertEqual(4, task.do_run.call_count)

    def test_farm_continues_after_claim_popup_is_closed(self):
        task = make_task({})
        task.do_run = Mock(side_effect=[RuntimeError('Teleport to boss failed'), None])
        task.handle_claim_button = Mock(return_value=True)
        task.handle_monthly_card = Mock(return_value=False)

        with patch.object(WWOneTimeTask, 'run'):
            task.run()

        self.assertEqual(2, task.do_run.call_count)

    def test_fenrico_in_realm_skips_open_world_boss_teleport(self):
        task = make_task({'Boss': 'Fenrico'})
        task._in_realm = True
        task.boss_list = ['Fenrico']
        task.in_combat = Mock(return_value=False)
        task.find_f_with_text = Mock(return_value=False)
        task.teleport_to_nearest_boss = Mock()
        task.wait_until = Mock()

        task.manage_boss_interactions()

        task.teleport_to_nearest_boss.assert_not_called()
        task.wait_until.assert_not_called()

    def test_fenrico_in_open_world_teleports_to_nearest_boss(self):
        task = make_task({'Boss': 'Fenrico'})
        task._in_realm = False
        task.boss_list = ['Fenrico']
        task.in_combat = Mock(return_value=False)
        task.find_f_with_text = Mock(return_value=False)
        task.teleport_to_nearest_boss = Mock()
        task.run_until = Mock()
        task.execute_treasure_hunt = Mock()
        task.wait_until = Mock()

        task.manage_boss_interactions()

        task.teleport_to_nearest_boss.assert_called_once_with()
        task.execute_treasure_hunt.assert_called_once_with()
        task.wait_until.assert_called_once_with(task.in_combat, raise_if_not_found=False, time_out=300)

    def make_entry(self, mode, screens):
        task = make_task({'Teleport to Boss': mode})
        task._find_book_scroll_top = lambda: 0.25
        task._field_boss_target = Mock(return_value=None)
        task._book_proceed_buttons = lambda: [Mock()]
        task.draw_boxes = Mock()
        task.in_team = lambda: (task.screen == 'realm', 0, 3)
        task.in_realm = lambda: task.screen == 'realm'
        task.in_world = lambda: False

        def find_one(features, *args, **kwargs):
            if isinstance(features, str):
                return task.screen == 'story'
            if task.screen in ('team', 'map'):
                name = 'team_close' if task.screen == 'team' else 'gray_teleport'
                return Box(0, 0, 10, 10, name=name)

        task.find_one = find_one
        task.next_frame = Mock()
        task.ocr = Mock()
        task.init_parameters = Mock()
        task.log_info = Mock()
        task.walk_after_boss_teleport = Mock()

        def wait_until(check, **kwargs):
            while screens:
                task.screen = screens.pop(0)
                result = check()
                if result:
                    return result
            raise TimeoutError()

        task.wait_until = wait_until
        return task

    @staticmethod
    def story_boxes():
        return [[Box(0, 0, 10, 10, name=text)] for text in
                ('提前到达目标位置可能影响剧情体验，是否确认前往？', '取消', '确认')]

    def test_story_then_loading_directly_into_boss_realm(self):
        task = self.make_entry('Boss Challenge', ['story', 'loading', 'realm'])
        second_read = self.story_boxes()
        task.ocr.side_effect = self.story_boxes() + second_read
        task.teleport_to_configured_boss_and_prepare()
        self.assertIs(task.click.call_args.args[0], second_read[-1][0])
        self.assertTrue(task._in_realm)
        self.assertTrue(task._just_entered_boss_realm)
        self.assertEqual(task._teleport_walk_result, 'realm')
        self.assertEqual(task.click.call_count, 2)
        task.wait_click_travel.assert_not_called()
        task.walk_after_boss_teleport.assert_not_called()

    def test_weekly_story_uses_boss_entry_retry(self):
        task = self.make_entry('Weekly Challenge', ['story', 'team'])
        task.ocr.side_effect = self.story_boxes() + self.story_boxes()
        with patch.object(boss_entry, 'enter_challenge') as enter:
            self.assertTrue(task.teleport_to_configured_boss())
        enter.assert_called_once_with(task)

    def test_ordinary_map_without_story_does_not_confirm(self):
        task = self.make_entry('Boss Challenge', ['map'])
        self.assertFalse(task.teleport_to_configured_boss())
        task.wait_click_travel.assert_called_once()
        task.ocr.assert_not_called()
        self.assertEqual(task.click.call_count, 1)

    def test_fusion_migrates_legacy_coco_names_and_links_all_profiles(self):
        self.assertEqual(boss_picker.DISPLAY['划定时代之锚'], '沙多里斯 · 划定时代之锚')
        self.assertEqual(len(boss_picker.DISPLAY), 12)
        self.assertEqual(boss_picker.code_for_name(boss_picker.WEEKLY, '达妮娅（虚妄诞生之种）'), 4)
        self.assertEqual(boss_picker.code_for_name(boss_picker.FIELD, '芬莱克'), 11)
        nightmare_cfg = {'Teleport to Boss': 'Special Nightmare', 'Special Nightmare Name': '梦魇·赫卡忒', 'Boss': 'Other'}
        self.assertEqual(boss_picker.profile(nightmare_cfg), 'Nightmare: Hecate')
        task = make_task(nightmare_cfg)
        self.assertEqual(task._boss_profile(), 'Nightmare: Hecate')

    def test_non_16_9_portrait_uses_scaled_boss_picker(self):
        sample = boss_picker.catalog(boss_picker.FIELD)[11][1]
        task = make_task({'Teleport to Boss': 'Boss Challenge', '_field_portrait': 11})
        task._portrait_target = (boss_picker.FIELD, 11, '芬莱克', sample)
        task._wait_book_destination = Mock(return_value=False)
        button = Box(1800, 500, 45, 60, name='boss_proceed')
        with patch.object(StaticGameLangFarm, 'width', new_callable=PropertyMock, return_value=1920), \
                patch.object(StaticGameLangFarm, 'height', new_callable=PropertyMock, return_value=1200), \
                patch.object(boss_picker.BossRows, 'select', return_value=button) as select:
            self.assertFalse(task.teleport_to_configured_boss())
        select.assert_called_once_with(task, boss_picker.FIELD, '芬莱克', sample)
        task.open_boss_book.assert_not_called()
        task.click.assert_any_call(460, 529, name='qiangdi', after_sleep=2)
        task.click.assert_any_call(button, after_sleep=.8)
        task.wait_click_travel.assert_called_once_with()

    def test_portrait_selection_persists_across_config_reloads_and_migrates_legacy_disk_json(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from ok.util.config import Config

        with TemporaryDirectory() as folder:
            saved_folder = Config.config_folder
            Config.config_folder = folder
            try:
                ex = SimpleNamespace(locale='zh_CN', scene=None, debug_mode=False,
                                     global_config=SimpleNamespace(get_config=lambda *_: {}), text_fix={})
                # 1. Legacy disk JSON with coco Weekly Boss Name / Boss Challenge Name migrates before verify_config
                cfg_path = Path(folder) / 'FarmEchoTask.json'
                cfg_path.write_text(json.dumps({
                    'Teleport to Boss': 'Boss Challenge',
                    'Weekly Boss Name': '芙露德莉斯（命途断章之轮）',
                    'Boss Challenge Name': '芬莱克',
                    'Which Boss Challenge to Teleport': 1,
                }, ensure_ascii=False), encoding='utf-8')
                task1 = FarmEchoTask(ex, None)
                task1.after_init(ex, None)
                self.assertEqual(task1.config[boss_picker.IDS[boss_picker.WEEKLY]], 7)
                self.assertEqual(task1.config[boss_picker.IDS[boss_picker.FIELD]], 11)

                # 2. Reloading a second instance keeps persisted portrait IDs across restart
                task2 = FarmEchoTask(ex, None)
                task2.after_init(ex, None)
                self.assertEqual(task2.config[boss_picker.IDS[boss_picker.WEEKLY]], 7)
                self.assertEqual(task2.config[boss_picker.IDS[boss_picker.FIELD]], 11)

                # 3. Reset to default clears portrait IDs cleanly
                task2.config.reset_to_default()
                self.assertEqual(task2.config[boss_picker.IDS[boss_picker.WEEKLY]], 0)
                self.assertEqual(task2.config[boss_picker.IDS[boss_picker.FIELD]], 0)
            finally:
                Config.config_folder = saved_folder

    def test_early_travel_confirm_tolerates_minor_ocr_typo_but_rejects_unrelated_dialogs(self):
        task = make_task({'Teleport to Boss': 'Boss Challenge'})
        task.find_one = Mock(return_value=Box(0, 0, 10, 10, name='confirm_btn_hcenter_vcenter'))
        cancel_btn = Box(10, 10, 20, 10, name='取消')
        confirm_btn = Box(50, 10, 20, 10, name='确认')

        # 1-char OCR typo ('影晌') still matches via core phrase / similarity
        task.ocr = Mock(side_effect=[
            [Box(0, 0, 10, 10, name='提前到达目标位置可能影晌剧情体验，是否确认前往？')],
            [cancel_btn],
            [confirm_btn],
        ])
        self.assertIs(task._early_travel_confirm(), confirm_btn)

        # Unrelated dialog with same Cancel/Confirm buttons must still be rejected
        task.ocr = Mock(side_effect=[
            [Box(0, 0, 10, 10, name='是否消耗星声兑换结晶波片？')],
            [cancel_btn],
            [confirm_btn],
        ])
        self.assertIsNone(task._early_travel_confirm())


if __name__ == '__main__':
    unittest.main()
