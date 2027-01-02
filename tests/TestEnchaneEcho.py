import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

import cv2
from tests.offline import config
from ok.test.TaskTestCase import TaskTestCase

from src.echo_tuning.dialogs import read_dialog
from src.task.EnhanceEchoTask import EnhanceEchoTask


class TestEnchaneEcho(TaskTestCase):
    task_class = EnhanceEchoTask

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.config = dict(config, config_folder=folder.name, gui=None, windows=None, browser=None,
                          custom_tasks=False, onetime_tasks=[], screenshots_folder=folder.name)
        super().setUpClass()

    def test_0_level(self):
        self.set_image('tests/images/echo_enhance.png')
        self.assertTrue(self.task.find_echo_enhance())
        self.assertTrue(self.task.is_0_level())

    def test_find_add_mat(self):
        self.set_image('tests/images/find_add_mat.png')
        self.assertTrue(self.task.find_add_mat())
        self.assertIsNone(read_dialog(self.task))

    def test_only_recognized_dialogs(self):
        self.set_image('ok_templates/echo_enhance.png')
        self.assertEqual(len(self.task.find_confirm()), 1)
        self.assertEqual(read_dialog(self.task)[0], 'overflow')
        self.set_image(str(next(Path('ok_templates').glob('c6e4fdfc-BitBlt*.png'))))
        self.assertEqual(read_dialog(self.task)[0], 'upgrade')

    def test_locked_zero_is_selected_and_rejected_directly_with_z(self):
        # Use the paired locked and discarded screenshots of the same +5 item.
        # Only the in-game transition itself is simulated.
        task = self.task
        bag = 'tests/images/echo_enhance.png'
        self.set_image(bag)
        select = task.select_0_level_echo

        def select_first():
            return task.info_get('失败声骸数量') == 0 and select()

        def upgrade(previous):
            self.assertEqual(previous, ())
            self.set_image('ok_templates/1.png')
            self.assertTrue(task._flag(True))
            self.assertFalse(task._flag(False))
            return task._result(previous)

        def on_key(key):
            self.assertIn(key, ('z', 'esc'))
            self.set_image('ok_templates/8.png' if key == 'z' else bag)

        with patch.object(task, 'select_0_level_echo', side_effect=select_first), \
                patch.object(task, '_advance', side_effect=upgrade) as advance, \
                patch.object(task, 'send_key', side_effect=on_key) as send, \
                patch.object(task, 'click'), patch.object(task, 'log_info'), \
                patch.object(task, 'screenshot'), patch.object(task, 'pause') as pause:
            task.run()
            advance.assert_called_once_with(())
            self.assertEqual(send.call_args_list, [call('z'), call('esc')])
            pause.assert_not_called()
            self.assertEqual(task.tuning_status['action'], 'discard')
            self.assertEqual(task.tuning_status['failures'], 1)
            self.assertEqual(task.tuning_status['refund_tuners'], 3)

    def test_mark_status_at_different_sizes(self):
        # At 720p even a locked item can score higher against the unlocked template.
        for path, locked in [('ok_templates/1.png', True), ('ok_templates/8.png', False)]:
            image = cv2.imread(path)
            for height in (720, 900, 1080, 1440, 2160):
                with self.subTest(path=path, height=height):
                    frame = cv2.resize(image, (height * 16 // 9, height), interpolation=cv2.INTER_AREA)
                    self.task.executor._frame = frame
                    self.task.executor.feature_set.check_size(frame)
                    self.assertIs(self.task._flag(True), locked)
                    self.assertIs(self.task._flag(False), not locked)


if __name__ == '__main__':
    unittest.main()
