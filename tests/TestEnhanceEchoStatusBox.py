"""Regression coverage for unequal status templates and automatic bag selection."""
import unittest
from unittest.mock import Mock, patch

from ok.feature.Box import Box
from src.task.EnhanceEchoTask import EnhanceEchoTask


class TestEnhanceEchoStatusBox(unittest.TestCase):
    def setUp(self):
        self.task = EnhanceEchoTask(Mock(), None)
        self.task.click = Mock()

    def check_pair(self, lock, boxes):
        self.task.get_box_by_name = boxes.__getitem__
        self.task.find_one = Mock(side_effect=[Box(0, 0, 1, 1, confidence=.98), None])
        with patch('src.echo_tuning.recognition.shackle_closed', return_value=True):
            self.assertTrue(self.task._flag(lock))
        self.assertEqual(len(self.task.find_one.call_args_list), 2)
        for call in self.task.find_one.call_args_list:
            search = call.kwargs['box']
            for b in boxes.values():
                self.assertLessEqual(search.x, b.x)
                self.assertLessEqual(search.y, b.y)
                self.assertGreaterEqual(search.x + search.width, b.x + b.width)
                self.assertGreaterEqual(search.y + search.height, b.y + b.height)

    def test_drop_search_box_covers_both_drop_templates(self):
        self.check_pair(False, {'echo_dropped': Box(534, 152, 28, 26),
                                'echo_not_dropped': Box(534, 151, 28, 29)})

    def test_lock_search_box_covers_both_lock_templates(self):
        self.check_pair(True, {'echo_locked': Box(631, 152, 23, 26),
                               'echo_not_locked': Box(631, 151, 24, 29)})

    def test_first_card_and_resort(self):
        first = (.13, .21)
        sort = (.35, .917)
        for levels, result in [([True], True), ([False, True], True), ([False, False], False)]:
            with self.subTest(levels=levels):
                self.task._selected_zero = Mock(side_effect=levels)
                self.task.click.reset_mock()
                self.assertEqual(self.task.select_0_level_echo(), result)
                self.assertEqual([c.args for c in self.task.click.call_args_list],
                                 [first] if len(levels) == 1 else [first, sort, sort, first])
