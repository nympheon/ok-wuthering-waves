"""Exercise the real batch loop against delayed screen changes, with input disabled."""
import unittest
from unittest.mock import Mock, call, patch
from ok import TaskDisabledException

from src.echo_tuning.dialogs import read_dialog
from src.echo_tuning.policy import default_rules
from src.task.EnhanceEchoTask import EnhanceEchoTask


WIN = (('暴击', 6.9), ('攻击百分比', 8.6), ('共鸣技能伤害加成', 9.4),
       ('暴击伤害', 21.0), ('防御', 50))
MISS = (('暴击', 6.9), ('防御', 50))


class TestBatch(unittest.TestCase):
    def setUp(self):
        self.task = task = EnhanceEchoTask(Mock(), None)
        task.executor.current_task = task
        task._enabled = True
        task.config = {'Echo tuning': default_rules() | {'mode': 'sum', 'minimum': 3}}
        task.pause = Mock()
        task.screenshot = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.click = Mock()
        task.send_key = Mock()
        task.box_of_screen = Mock()
        task.wait_until = self.wait
        task._start_batch()

    @staticmethod
    def wait(read, **kwargs):
        for _ in range(12):
            result = read()
            if result:
                return result

    def test_batch_two_pieces_late_flags_and_recycling_only_on_verified_discard(self):
        # The first low CRIT roll reaches +10 on both. One locks and one stops at +10.
        task = self.task
        task.find_echo_enhance = Mock(return_value='train')
        # The success pause resumes on the enhancement screen, followed by Esc.
        task.find_echo_enhance.side_effect = ('train', 'train', None, 'train', 'train', 'train')
        task.select_0_level_echo = Mock(side_effect=(True, True, False))
        task.find_add_mat = Mock(return_value='add')
        task.ocr = Mock(return_value='enhance')
        state = {'stage': 0, 'marked': False, 'piece': 0, 'lag': 0}

        def keypress(key):
            if key == 'esc':
                state.update(stage=0, piece=state['piece'] + 1, marked=False)
            else:
                state.update(marked=True, lag=2)

        def read_flag(lock):
            if state['lag']:
                state['lag'] -= 1
                return False
            return state['marked']

        def click(button):
            if button == 'enhance':
                state['stage'] += 1

        task.send_key.side_effect = keypress
        task.click.side_effect = click
        task._flag = read_flag
        with patch('src.task.EnhanceEchoTask.recognition') as ocr:
            ocr.read_level.side_effect = lambda t: 5 * state['stage']
            ocr.read_preview.side_effect = lambda t, current: current + 5
            ocr.read_stats.side_effect = lambda t, n, **kw: (WIN, MISS)[state['piece']][:n]
            task.run()
        self.assertEqual(task.send_key.call_args_list, [call('c'), call('esc'), call('z'), call('esc')])
        self.assertEqual(task.click.call_args_list.count(call('enhance')), 7)
        self.assertEqual(task.click.call_args_list.count(call('add')), 7)
        task.pause.assert_called_once()
        self.assertEqual(task.screenshot.call_count, 2)
        self.assertIn('/success/', task.screenshot.call_args_list[0].kwargs['name'])
        self.assertIn('/failed/', task.screenshot.call_args_list[1].kwargs['name'])
        s = task.tuning_status
        self.assertEqual((s['successes'], s['failures'], s['index'], s['stage']), (1, 1, 2, 2))
        self.assertEqual((s['spent_xp'], s['spent_tuners']), (159500, 70))
        self.assertEqual((s['refund_xp'], s['refund_tuners']), (12000, 6))
        self.assertEqual(s['action'], 'discard')

    @patch('src.task.EnhanceEchoTask.recognition')
    def test_bad_preview_never_commits_or_repeats_insertion(self, ocr):
        task = self.task
        ocr.read_level.return_value = 0
        ocr.read_preview.return_value = 25
        task.find_add_mat = Mock(return_value='add')
        task.ocr = Mock(return_value='enhance')
        task.pause.side_effect = TaskDisabledException
        with self.assertRaises(TaskDisabledException):
            task._advance(())
        self.assertIn('预览', task.resource_status['reason'])
        task.click.assert_called_once_with('add')
        task.send_key.assert_not_called()
        task.pause.assert_called_once()
        self.assertEqual(task.tuning_status['action'], 'review')
        self.assertEqual(task.tuning_status['spent_xp'], 0)

    def test_low_crit_does_not_force_an_expensive_last_roll(self):
        # At +20 only the top CRIT DMG tier can still save the item.
        self.assertEqual(self.task.policy.decide(WIN[:1]).action, 'continue')
        self.assertEqual(self.task.policy.decide(WIN[:3] + (WIN[-1],)).action, 'discard')

    @patch('src.task.EnhanceEchoTask.read_dialog')
    @patch('src.task.EnhanceEchoTask.recognition')
    def test_lagging_dialog_partial_rows_and_mismatched_previous_stats(self, ocr, dialog):
        ocr.read_level.side_effect = [None] * 6 + [10] * 6
        ocr.read_stats.side_effect = [(), MISS[:1], (('暴击', 8.1), MISS[1]), MISS, MISS]
        dialog.side_effect = [('overflow', 'yes')] * 2 + [('upgrade_title', 'early'),
                              ('upgrade', 'back'), ('return', 'fade'), ('upgrade', 'back')] + [None] * 3
        self.assertEqual(self.task._result(MISS[:1]), MISS)
        self.assertEqual(self.task.click.call_args_list, [call('yes'), call('back')])

    @patch('src.task.EnhanceEchoTask.read_dialog', return_value=None)
    @patch('src.task.EnhanceEchoTask.recognition')
    def test_unreadable_line_never_discarded(self, ocr, dialog):
        ocr.read_level.return_value = 5
        ocr.read_stats.return_value = None
        self.task.pause.side_effect = TaskDisabledException
        with self.assertRaises(TaskDisabledException):
            self.task._result(())
        self.assertIn('词条', self.task.resource_status['reason'])
        self.task.pause.assert_called_once()
        self.task.click.assert_not_called()
        self.task.send_key.assert_not_called()

    @patch('src.task.EnhanceEchoTask.recognition')
    def test_failed_mark_does_not_repeat_key_or_count_refund(self, ocr):
        task = self.task
        task.tuning_status.update(stage=2, stats=MISS)
        task._flag = Mock(return_value=False)
        ocr.read_level.return_value = 10
        ocr.read_stats.return_value = MISS
        task.pause.side_effect = TaskDisabledException
        with self.assertRaises(TaskDisabledException):
            task._finish_echo(task.policy.decide(MISS))
        self.assertIn('弃置成功', task.resource_status['reason'])
        task.send_key.assert_called_once_with('z')
        task.pause.assert_called_once()
        self.assertEqual(task.info_get('失败声骸数量'), 0)
        self.assertEqual(task.tuning_status['refund_xp'], 0)

    @patch('src.task.EnhanceEchoTask.recognition')
    def test_already_locked_is_not_toggled(self, ocr):
        task = self.task
        task.tuning_status.update(stage=5, stats=WIN)
        task._flag = Mock(return_value=True)
        ocr.read_level.return_value = 25
        ocr.read_stats.return_value = WIN
        task._mark(True)
        task.send_key.assert_not_called()

    def test_unrelated_warning_not_confirmed(self):
        task = self.task
        task.ocr_batch = Mock(return_value=[None, None, Mock()])
        task.ocr_batch.return_value[-1].name = '本次登录不再提示'
        task.ocr = Mock(return_value=[])
        task.find_confirm = Mock()
        self.assertIsNone(read_dialog(task))
        task.find_confirm.assert_not_called()
