"""Offline resource checks. No application, account files or device input."""
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from ok import Box, TaskDisabledException
from ok.task.exceptions import CaptureException
from ok.task.task import OCR
from src.task.DailyTask import DailyTask
from src.task.EchoBoxMixin import EchoBoxMixin, EchoBoxResultUncertain
from src.task.MergeEchoTask import MergeEchoTask
from src.task.resource_review import ResourceStep, ReviewRequired, remember_account_frame, set_account
from src.task import waveplates


def label(text, x=0, w=30):
    return Box(x, 0, w, 24, name=text)


def bar(current, reserve):
    return [label(str(reserve), 15), label(f'{current}/240', 180, 95)]


def uid_result(*texts):
    return [[(None, (text, .99)) for text in texts]]


def setup_chain():
    executor = SimpleNamespace(check_enabled=Mock(), sleep=Mock())
    owner = SimpleNamespace(_executor=executor, executor=executor, paused=False, enabled=True,
                            pause=Mock(), log_warning=Mock())
    executor.current_task = owner
    nested = SimpleNamespace(_executor=executor, _target_account_key='account-A')
    set_account(nested, 1, 'account-A')
    task = SimpleNamespace(_executor=executor, next_frame=Mock(), screenshot=Mock(),
                           wait_until=lambda read, **kwargs: read(), has_claim_stamina=lambda: True,
                           click_dialog_left_button=Mock(), click_dialog_right_button=Mock(),
                           click=Mock(), find_one=Mock(return_value=True))
    return owner, nested, task


class ResourceWorkflow(unittest.TestCase):
    def test_missing_progress_cannot_mean_zero(self):
        d = DailyTask.__new__(DailyTask)
        d.tr = str
        d.log_info = d.openF2Book = d.click = d.info_set = Mock()
        d.wait_until = lambda read, **kwargs: read()
        d.ocr = Mock(return_value=[])
        with self.assertRaises(ReviewRequired):
            d.open_daily()
        d.ocr.side_effect = [[label('0/180')], [label('0')]]
        self.assertEqual((0, False), d.open_daily())
        d.ocr.side_effect = [[], [], [label('100')]]
        self.assertEqual((None, True), d.open_daily())

    def test_daily_points_need_two_acquisitions_and_accept_real_zero(self):
        daily = object.__new__(DailyTask)
        daily.info_set = Mock()
        daily._executor = SimpleNamespace(_last_frame_time=1.)
        daily._read_daily_points = Mock(return_value=0)

        def wait(read, **kwargs):
            self.assertIsNone(read())
            self.assertIsNone(read())
            daily._executor._last_frame_time = 2.
            return read()

        daily.wait_until = wait
        self.assertEqual(daily._wait_for_daily_points(), 0)
        daily.wait_until = Mock(side_effect=CaptureException())
        self.assertIsNone(daily._wait_for_daily_points())

    @patch('src.task.resource_review._read_uid', return_value='000001')
    def test_merge_capture_failure_resumes_only_at_receipt(self, _):
        owner, _, stub = setup_chain()
        merge = object.__new__(MergeEchoTask)
        merge._executor = owner.executor
        merge.wait_until = stub.wait_until
        merge.click_relative = Mock()
        merge.find_one = Mock(return_value='select')
        merge.click = Mock()
        merge._selected_count = Mock(return_value=0)
        merge._selection = Mock(return_value=(100,))
        merge._merge_response = Mock(side_effect=CaptureException())
        merge._merge_result = Mock(return_value=True)
        merge.next_frame = Mock()
        self.assertTrue(merge.merge_full_batch())
        owner.pause.assert_called_once()
        merge._merge_response.assert_called_once()
        merge._merge_result.assert_called_once()
        merge.click.assert_called_once_with('select', after_sleep=1)
        submits = [c for c in merge.click_relative.call_args_list if c.args == (.782, .910)]
        self.assertEqual(1, len(submits))

    def test_bar_requires_the_associated_reserve_and_waveplate_amounts(self):
        self.assertEqual(waveplates.parse_bar(bar(0, 0)), (0, 0, 0))
        for boxes in [[], [label('5000')], [label('55/180')], [label('50/240')],
                      bar(20, 999), bar(60, 5) + [label('100', 18)],
                      bar(60, 5) + [label('55/240')]]:
            with self.subTest(boxes=boxes):
                self.assertIsNone(waveplates.parse_bar(boxes))

    def test_balance_marker_needs_its_number_and_resume_needs_balance(self):
        task = SimpleNamespace(ocr=Mock())
        for remainder in (['剩余'], ['剩余', '20'], ['剩余2O'], ['剩余100'], ['剩余20', '剩余20']):
            task.ocr.return_value = [label(t) for t in ['退出副本', '重新挑战', *remainder]]
            self.assertFalse(waveplates.claim_result(task, 20))
        task.ocr.return_value = [label('退出副本'), label('重新挑战')]
        self.assertFalse(waveplates.claim_result(task, 20, require_balance=True))

    def test_invalid_then_missing_balance_needs_a_matching_receipt(self):
        owner, _, task = setup_chain()
        buttons = [label('退出副本'), label('重新挑战')]
        task.ocr = Mock(side_effect=[[label('60'), label('120', 300)], bar(80, 100),
                                     [*buttons, label('剩余')], buttons, [*buttons, label('剩余20')]])
        task.wait_until = lambda read, **kwargs: read() or read() or read()
        self.assertEqual((False, 60), waveplates.use_stamina(task, 60, 60))
        self.assertEqual(5, task.ocr.call_count)
        task.click_dialog_left_button.assert_called_once()
        owner.pause.assert_not_called()

    def test_last_echo_box_cannot_be_verified_by_selecting_another_item(self):
        task = EchoBoxMixin()
        task.tr = str
        task._echo_box_step = task.log_debug = Mock()
        task.ocr = Mock(return_value=[label('其他物品')])
        task.wait_until = lambda read, **kwargs: read() or read()
        task.is_special_inventory = lambda: True
        task.find_visible_boxes = Mock(return_value=[label('echo_box_item_1')])
        source = label('echo_box_item_1_selected')
        with self.assertRaises(EchoBoxResultUncertain):
            task.read_inventory_item(None, '声骸箱', 1, source)
        task.find_visible_boxes.return_value = []
        self.assertEqual(('其他物品', None), task.read_inventory_item(None, '声骸箱', 1, source))

    @patch('src.task.resource_review._read_uid', return_value='000001')
    def test_inventory_capture_failure_after_opening_never_repeats_click(self, read_uid):
        owner, _, task = setup_chain()
        task.tr = str
        task.game_lang = 'zh_CN'
        task.GAME_TEXT = EchoBoxMixin.GAME_TEXT
        task.open_special_inventory = task._echo_box_step = task.click_box = Mock()
        task.log_debug = task.log_info = task.quantity_region = Mock()
        task.find_visible_boxes = Mock(return_value=[label('echo_box_item_1')])
        task.read_inventory_item = Mock(side_effect=[('声骸箱', 2), CaptureException(), ('声骸箱', 1)])
        task.use_box_once = Mock(side_effect=lambda n, step: step.sent('使用前 2 个'))
        self.assertTrue(EchoBoxMixin.use_one_echo_box(task))
        task.use_box_once.assert_called_once()
        owner.pause.assert_called_once()
        self.assertEqual('confirmed', owner.resource_status['action'])

    def test_unverified_offer_pauses_outermost_task_before_spend(self):
        owner, runner, task = setup_chain()
        task.ocr = Mock(return_value=[])
        owner.pause.side_effect = TaskDisabledException
        with self.assertRaises(TaskDisabledException):
            waveplates.use_stamina(task, 60, 180)
        self.assertEqual(owner.resource_status['action'], 'review')
        self.assertFalse(owner.resource_status['sent'])
        task.click_dialog_left_button.assert_not_called()
        task.click_dialog_right_button.assert_not_called()

    @patch('src.task.resource_review._read_uid', return_value='000001')
    def test_delayed_receipt_account_mismatch_never_advances_or_resends(self, read_uid):
        owner, runner, task = setup_chain()
        task.ocr = Mock(side_effect=[[label('60'), label('120', 300)], bar(80, 100),
                                     [], [], [label('退出副本'), label('重新挑战'), label('剩余20')]])
        events = []
        def pause():
            events.append((owner.resource_status.copy(), task.ocr.call_count))
            self.assertEqual(1, task.click_dialog_left_button.call_count)
            self.assertLessEqual(len(events), 3)
            runner._target_account_key = 'account-B' if len(events) == 1 else 'account-A'
        owner.pause.side_effect = pause
        self.assertEqual((False, 60), waveplates.use_stamina(task, 60, 60))
        self.assertEqual([3, 3, 4], [n for _, n in events])
        for status, _ in events:
            self.assertTrue(status['sent'])
            self.assertEqual('账号 1', status['account'])
            self.assertNotIn('account-A', str(status))
        self.assertEqual('confirmed', owner.resource_status['action'])
        task.click_dialog_left_button.assert_called_once()
        task.click_dialog_right_button.assert_not_called()

    def test_changed_uid_blocks_resume_even_when_the_runner_has_not_changed(self):
        owner, _, task = setup_chain()
        owner.executor._frame = np.zeros((100, 100, 3), dtype=np.uint8)
        owner.executor.ocr_lib = Mock()
        owner.executor.ocr_lib().ocr.side_effect = [uid_result('UID 000001'), uid_result('UID 000002'),
                                                   uid_result('UID', '000001')]
        owner.pause.side_effect = [None, None]
        step = ResourceStep(task, '复核', sent=True)
        read = Mock(side_effect=[False, True])
        self.assertTrue(step.wait(read, '未确认'))
        self.assertEqual(owner.pause.call_count, 2)
        self.assertEqual(read.call_count, 2)
        task.screenshot.assert_called_once()
        self.assertNotIn('000001', str(owner.resource_status))

    def test_unknown_original_uid_cannot_be_replaced_by_an_account_seen_after_pause(self):
        owner, _, task = setup_chain()
        owner.executor._frame = np.zeros((100, 100, 3), dtype=np.uint8)
        owner.executor.ocr_lib = Mock()
        owner.executor.ocr_lib().ocr.side_effect = [uid_result('123456'), uid_result('UID 000002')]
        owner.pause.side_effect = [None, TaskDisabledException()]
        read = Mock(side_effect=[False, True])
        with self.assertRaises(TaskDisabledException):
            ResourceStep(task, '复核', sent=True).wait(read, '未确认')
        read.assert_called_once()
        self.assertIn('请停止', owner.resource_status['reason'])
        self.assertFalse(owner.resource_status['can_resume'])
        self.assertIn('请停止', owner.log_warning.call_args_list[0].args[0])
        self.assertNotIn('继续', owner.log_warning.call_args_list[0].args[0])
        task.next_frame.assert_not_called()

    def test_hidden_uid_can_use_saved_login_frame_but_needs_matching_uid_on_resume(self):
        owner, _, task = setup_chain()
        owner.executor._frame = np.ones((100, 100, 3), dtype=np.uint8)
        owner.executor.ocr_lib = Mock()
        read_uid = owner.executor.ocr_lib().ocr
        read_uid.side_effect = lambda frame: uid_result('UID 000001') if frame.any() else uid_result()
        remember_account_frame(task)
        read_uid.assert_not_called()
        task.next_frame.assert_not_called()
        owner.executor._frame.fill(0)

        def pause():
            if owner.pause.call_count == 2:
                owner.executor._frame.fill(1)
        owner.pause.side_effect = pause
        read = Mock(side_effect=[False, True])
        self.assertTrue(ResourceStep(task, '复核', sent=True).wait(read, '未确认'))
        self.assertEqual(owner.pause.call_count, 2)

    def test_stop_and_insufficient_reserve(self):
        owner, _, task = setup_chain()
        task.ocr = Mock(side_effect=[[label('60'), label('120', 300)], bar(15, 40)])
        self.assertEqual((False, 0), waveplates.use_stamina(task, 60, 180))
        task.click_dialog_left_button.assert_not_called()
        task.click_dialog_right_button.assert_not_called()
        owner.pause.side_effect = lambda: setattr(owner, 'enabled', False)
        with self.assertRaises(TaskDisabledException):
            ResourceStep(task, '复核').wait(lambda: None, '余额不明')
        task.next_frame.assert_not_called()

    def test_stopping_a_pending_claim_keeps_scheduled_tasks_queued(self):
        owner, _, task = setup_chain()
        queued = SimpleNamespace(enabled=True)
        owner.executor.onetime_tasks = [owner, queued]
        owner.executor.onetime_task_queue = [queued]
        owner.executor.pause = Mock()
        owner.pause.side_effect = TaskDisabledException
        with self.assertRaises(TaskDisabledException):
            ResourceStep(task, '领取', sent=True).wait(lambda: None, '未确认')
        owner.executor.pause.assert_called_once_with()
        self.assertEqual([queued], owner.executor.onetime_task_queue)
        self.assertTrue(queued.enabled)

    def test_reserve_only_at_verified_shortfall(self):
        owner, _, task = setup_chain()
        button = label('确认')
        task.ocr = Mock(side_effect=[[label('60'), label('120', 300)], bar(20, 100),
                                     [label('消耗40结晶单质补充40结晶波片')], [button],
                                     [label('60'), label('120', 300)], bar(60, 60),
                                     [label('退出副本'), label('重新挑战'), label('剩余0')]])
        self.assertEqual((False, 60), waveplates.use_stamina(task, 60, 60))
        task.click.assert_called_once_with(button)
        self.assertEqual(task.click_dialog_left_button.call_count, 2)
        self.assertFalse(owner.pause.called)
        for wording in ('消耗1结晶溶剂补充60结晶波片', '消耗40星声补充40结晶波片', '消耗80结晶单质补充80结晶波片'):
            task.ocr = Mock(return_value=[label(wording)])
            self.assertIsNone(waveplates.reserve_confirm(task, 40))

    @patch('src.task.resource_review._read_uid', return_value='000001')
    def test_replenishment_timeout_causes_no_repeat_confirmation(self, read_uid):
        owner, _, task = setup_chain()
        task.ocr = Mock(side_effect=[[label('60'), label('120', 300)], bar(20, 100),
                                     [label('消耗40结晶单质补充40结晶波片')], [label('确认')], [], []])
        owner.pause.side_effect = [None, TaskDisabledException()]
        with self.assertRaises(TaskDisabledException):
            waveplates.use_stamina(task, 60, 60)
        self.assertTrue(owner.resource_status['sent'])
        task.click.assert_called_once()
        task.click_dialog_left_button.assert_called_once()


class ResourceSamples(unittest.TestCase):
    def test_annotated_waveplates_and_unselected_merge(self):
        from src.ocr import CpuEcoreOCR
        engine = CpuEcoreOCR(logger=logging.getLogger(__name__))
        task = OCR.__new__(OCR)
        task._executor = SimpleNamespace(
            config={'ocr': {'default': {'lib': 'onnxocr'}, 'auto_simplify': True}},
            ocr_lib=lambda name: engine, ocr_po_translation=None, locale='zh_CN', text_fix={},
            blocked_by_pause=lambda: False, check_enabled=lambda: None,
        )
        task.log_debug = False
        task.ocr_default_threshold = .2
        root = Path(__file__).resolve().parents[1] / 'ok_templates'
        for image, expected in [('5', (220, 365, 585)), ('16', (100, 74, 174)), ('43', (61, 365, 426))]:
            task.executor.frame = cv2.imread(str(root / (image + '.png')))
            self.assertEqual(expected, waveplates.read_bar(task))
        task.has_claim_stamina = lambda: True
        self.assertEqual((61, 365, 426), waveplates.claim_screen(task, 60))
        self.assertIsNone(waveplates.claim_screen(task, 40))
        task.executor.frame = cv2.imread(str(root / '46.png'))
        self.assertEqual(0, MergeEchoTask._selected_count(task))
        self.assertFalse(MergeEchoTask._discard_filter(task))
        task.executor.frame = cv2.imread(str(next(root.glob('22ed9455*.png'))))
        task.find_one = Mock(return_value=True)
        self.assertIsNone(waveplates.reserve_confirm(task, 60))
