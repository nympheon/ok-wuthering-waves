import unittest
from unittest.mock import Mock, patch

import numpy as np

from ok import Box
from src.task.resource_review import ResourceStep, ReviewRequired
from src.task.ChangeEchoTask import ChangeEchoTask


def label(name, x=300, y=322):
    return Box(x, y - 15, 60, 30, name=name)


class TestChangeEchoTask(unittest.TestCase):
    def setUp(self):
        self.reset_dialog()
        self.enterContext(patch('src.task.ChangeEchoTask.read_level', return_value=0))

    def reset_dialog(self):
        self.task = object.__new__(ChangeEchoTask)
        self.task.tr = str
        self.task.config_type = {'目标属性': {'options': ['暴击', '暴击伤害', '生命']}}
        self.task._executor = Mock()
        self.task._executor.method.width = 1920
        self.task._executor.method.height = 1080
        self.task._executor.frame = np.full((1080, 1920, 3), 255, dtype=np.uint8)
        self.task.out_of_ratio = Mock(return_value=False)
        self.task.frame[885:920, 1360:1700] = 25
        self.choices = [label('暴击'), label('暴击伤害', 775)]
        self.confirm = [label('确认', 1505, 903)]
        self.spend = [label('数据重构', 970, 982)]
        self.clicked = []
        self.task.ocr = self.read
        self.reward = [label('获得声骸')]
        self.task.send_key = Mock()
        self.task.wait_until = self.wait
        self.task.click = self.click

    def read(self, x=None, *args, **kwargs):
        if x is None:
            return self.reward
        if x == .09:
            return [label(self.clicked[0])]
        return {0.11: self.choices, 0.69: self.confirm, 0.37: self.spend}[x]

    def wait(self, condition, **kwargs):
        for _ in range(3):
            if result := condition():
                return result
        return None

    def click(self, box, **kwargs):
        self.clicked.append(box.name)
        if box.name == '确认':
            self.confirm = []
        else:
            x = 655 if box.x == 300 else 1130
            # A white tick on a dark disc, as the game draws it.
            self.task.frame[306:339, x-16:x+16] = 72
            self.task.frame[312:333, x-2:x+4] = 255

    def test_exact_match_in_either_order_and_one_spend(self):
        for target in ('暴击', '暴击伤害'):
            for reverse in (False, True):
                with self.subTest(target=target, reverse=reverse):
                    self.reset_dialog()
                    self.choices.sort(key=lambda b: b.name, reverse=reverse)
                    self.task._reconstruct(target)
                    self.assertEqual([target, '确认', '数据重构'], self.clicked)

    def test_current_stat_requires_exact_unambiguous_label(self):
        for names in ([], ['暴击'], ['暴击', '暴击伤害'], ['暴'], ['暴击伤害']):
            self.task.ocr = Mock(return_value=[label(name) for name in names])
            want = names[0] if names in (['暴击'], ['暴击伤害']) else None
            self.assertEqual(self.task._current_stat(), want)

    def test_no_click_on_disabled_missing_or_duplicate_stat(self):
        for choices in ([], [label('暴击伤害')], [label('暴击'), label('暴击', 775)], [label('暴击')]):
            self.choices = choices
            if len(choices) == 1 and choices[0].name == '暴击':
                self.task.frame[310:335, 640:670] = 165
            with self.assertRaises(ReviewRequired):
                self.task._reconstruct('暴击')
            self.assertEqual([], self.clicked)

    def test_disabled_radio_is_not_a_selection_even_with_an_active_button(self):
        self.task.frame[310:335, 640:670] = 165
        self.assertIsNone(self.task._stat_choice('暴击', selected=True))

    def test_wrong_radio_never_confirms(self):
        self.task.click = Mock(side_effect=lambda *a, **kw: self.click(self.choices[1]))
        with self.assertRaises(ReviewRequired):
            self.task._reconstruct('暴击')
        self.task.click.assert_called_once()

    def test_missing_duplicate_or_disabled_controls_stop_before_spending(self):
        for control, expected, y in (('confirm', ['暴击'], 903), ('spend', ['暴击', '确认'], 982)):
            for state in ('missing', 'duplicate', 'disabled'):
                with self.subTest(control=control, state=state):
                    self.reset_dialog()
                    if state == 'disabled':
                        self.task.frame[y-15:y+15] = 180
                    else:
                        setattr(self, control, getattr(self, control) * (2 if state == 'duplicate' else 0))
                    with self.assertRaises(ReviewRequired):
                        self.task._reconstruct('暴击')
                    self.assertEqual(expected, self.clicked)

    def test_stale_dialog_never_repeats_confirmation(self):
        self.task.click = Mock(side_effect=lambda box, **kw: self.click(box) if box.name != '确认' else None)
        with self.assertRaises(ReviewRequired):
            self.task._reconstruct('暴击')
        self.assertEqual(2, self.task.click.call_count)

    def test_result_timeout_does_not_repeat_spending(self):
        self.reward = []
        with self.assertRaises(ReviewRequired):
            self.task._reconstruct('暴击')
        self.assertEqual(['暴击', '确认', '数据重构'], self.clicked)

    def test_after_review_a_button_alone_cannot_authorize_reconstruction(self):
        step = ResourceStep(self.task, '主属性重构')
        step.reviewed = True
        with self.assertRaises(ReviewRequired):
            self.task._reconstruct('暴击', step)
        self.assertEqual(['暴击', '确认'], self.clicked)

    def test_resumed_selection_requires_original_echo_stat_and_target(self):
        self.task.ocr = Mock(return_value=[label('原声骸')])
        self.task._current_stat = Mock(return_value='生命')
        source = (self.task.frame, '生命')
        for name, selected, expected in [('另一个声骸', '暴击', False), ('原声骸', '暴击伤害', False),
                                         ('原声骸', '暴击', True)]:
            self.task.ocr.side_effect = [[label('原声骸')], [label(name)], [label(selected)]]
            self.assertEqual(bool(self.task._same_reconstruction(source, '暴击')), expected)

    def test_wrong_result_never_retries_spending(self):
        self.task._current_stat = Mock(return_value='暴击伤害')
        with self.assertRaises(ReviewRequired):
            self.task._reconstruct('暴击')
        self.assertEqual(['暴击', '确认', '数据重构'], self.clicked)

    def test_empty_batch_is_normal(self):
        self.task.config = {'目标属性': '暴击'}
        self.task.info = {}
        self.task.logger = Mock()
        self.task.log_info = Mock()
        self.task.find_echo_enhance = Mock(return_value=True)
        self.task.is_0_level = Mock(return_value=False)
        self.task.run()
        self.assertEqual([], self.clicked)
        self.assertEqual(0, self.task.info['成功声骸数量'])
