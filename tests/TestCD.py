import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests.offline import config
from ok.test.TaskTestCase import TaskTestCase
from src.task.AutoCombatTask import AutoCombatTask

config['debug'] = True


class TestCD(TaskTestCase):
    task_class = AutoCombatTask
    config = config

    def assert_cd_values(self, image, expected):
        self.task.do_reset_to_false()
        self.set_image(image)
        self.task.chars = [SimpleNamespace(index=0, is_current_char=True), None, None]
        self.task.refresh_cd()

        actual = {
            name: self.task.cds[0][name]
            for name in ('resonance', 'echo', 'liberation')
        }
        self.assertEqual(expected, actual)

    def test_cd_values_from_screenshots(self):
        cases = {
            'tests/images/in_combat.png': {
                'resonance': 0,
                'echo': 18.1,
                'liberation': 0,
            },
            'tests/images/in_combat3.png': {
                'resonance': 1.3,
                'echo': 14.1,
                'liberation': 18.0,
            },
            'tests/images/all_cd_1080p.png': {
                'resonance': 13.6,
                'echo': 18.4,
                'liberation': 22.6,
            },
            'tests/images/con_full2.png': {
                'resonance': 1.9,
                'echo': 21.3,
                'liberation': 0,
            },
        }

        for image, expected in cases.items():
            with self.subTest(image=image):
                self.assert_cd_values(image, expected)

    def test_incomplete_dim_row_keeps_bright_echo_on_original_frame(self):
        self.task.do_reset_to_false()
        self.set_image('tests/images/in_combat3.png')
        self.task.chars = [SimpleNamespace(index=0, is_current_char=True), None, None]
        self.task.cds.clear()
        self.task._cd_dim_text = True
        row = []
        for name, value in [('resonance', '1.3'), ('liberation', '18.0')]:
            box = self.task.get_box_by_name('box_' + name)
            row.append(SimpleNamespace(name=value, x=box.x, width=box.width))
        # Simulate a partial row. The omitted slot uses actual pixels and the real OCR backend.
        frame = self.task.frame
        with patch.object(self.task, '_cd_ocr_text', return_value=row), \
                patch.object(self.task, 'ocr', wraps=self.task.ocr) as read:
            self.task.refresh_cd()
        read.assert_called_once()
        self.assertIs(read.call_args.kwargs['frame'], frame)
        self.assertEqual(self.task.cds[0]['echo'], 14.1)
        self.assertTrue(self.task._cd_dim_text)

    def test_merged_ocr_box_is_read_per_skill(self):
        # The row reader can return R's number in a single box spanning E/Q/R.
        self.task.do_reset_to_false()
        self.set_image('tests/images/in_combat3.png')
        self.task.chars = [SimpleNamespace(index=0, is_current_char=True), None, None]
        e_box = self.task.get_box_by_name('box_resonance')
        r_box = self.task.get_box_by_name('box_liberation')
        merged = SimpleNamespace(name='20.0', x=e_box.x, width=r_box.x + r_box.width - e_box.x)
        ocr = self.task.ocr

        def merged_row(*args, **kwargs):
            return ocr(*args, **kwargs) if 'box' in kwargs else [merged]

        with patch.object(self.task, 'ocr', side_effect=merged_row):
            self.task.refresh_cd()
        actual = self.task.cds[0]
        self.assertEqual((actual['resonance'], actual['echo'], actual['liberation']), (1.3, 14.1, 18.0))


if __name__ == '__main__':
    unittest.main()
