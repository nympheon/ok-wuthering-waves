import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

import cv2
import numpy as np

from ok import Box
from src.char.BaseChar import Elements
from src.coco.characters.suisui import Suisui
from src.coco.concerto import con_colors, con_hud_visible, measure_con_arc
from src.coco.macrokit import MacroKit
from src.coco.recorder.hooks import _read_call
from src.task.BaseCombatTask import BaseCombatTask


IMAGES = Path(__file__).parent / 'images' / 'con_ring'


def load_ring(name):
    return cv2.imdecode(np.fromfile(IMAGES / f'2k_{name}.png', dtype=np.uint8), cv2.IMREAD_COLOR)


class TestCocoConcerto(unittest.TestCase):
    def test_reads_real_rings_through_colored_effects(self):
        cases = [
            ('tint_fire_29', Elements.FIRE, 0.20, 0.40),
            ('tint_fire_83_flash', Elements.FIRE, 0.70, 0.95),
            # The filename predates the one-sided tint check. The visible gap runs
            # from 3 o'clock to about 5:20 (70 degrees), leaving ~81% of the arc.
            ('tint_fire_90', Elements.FIRE, 57 / 72, 59 / 72),
            ('fire_21', Elements.FIRE, 0.15, 0.30),
            ('spectro_78', Elements.SPECTRO, 0.70, 0.86),
            ('ice_69', Elements.ICE, 0.60, 0.78),
            ('electric_74', Elements.ELECTRIC, 0.66, 0.82),
            ('full_fire_red_bg', Elements.FIRE, 1, 1),
            ('full_fire_red_bg2', Elements.FIRE, 1, 1),
            ('full_electric_light_bg', Elements.ELECTRIC, 1, 1),
            ('full_electric_3_ticks', Elements.ELECTRIC, 1, 1),
            ('full_wind_blue_bg', Elements.WIND, 1, 1),
            ('full_spectro', Elements.SPECTRO, 1, 1),
        ]
        for name, element, low, high in cases:
            with self.subTest(name=name):
                frame = load_ring(name)
                self.assertTrue(con_hud_visible(frame))
                value = measure_con_arc(frame, element)
                self.assertGreaterEqual(value, low)
                self.assertLessEqual(value, high)

    def test_scales_ring_detection_at_4k(self):
        partial_4k = cv2.resize(load_ring('tint_fire_90'), (126, 126), interpolation=cv2.INTER_CUBIC)
        full_4k = cv2.resize(load_ring('full_fire_red_bg'), (126, 126), interpolation=cv2.INTER_CUBIC)
        self.assertLessEqual(measure_con_arc(partial_4k, Elements.FIRE), 0.85)
        self.assertEqual(1.0, measure_con_arc(full_4k, Elements.FIRE))

    def test_no_hud_effects_read_zero_for_every_element(self):
        for name in ('purple', 'peach', 'blue_texture', 'orange', 'sky'):
            frame = load_ring(f'nohud_{name}')
            with self.subTest(name=name):
                self.assertFalse(con_hud_visible(frame))
                self.assertEqual([0] * len(con_colors),
                                 [measure_con_arc(frame, index) for index in range(len(con_colors))])

    def test_no_hud_does_not_lock_unknown_character_element(self):
        frame = load_ring('nohud_purple')
        height, width = frame.shape[:2]
        char = SimpleNamespace(ring_index=-1)
        task = SimpleNamespace(get_current_char=lambda: char,
                               get_con_box=lambda: Box(0, 0, width, height),
                               frame=frame, calculate_color_percentage=Mock())
        self.assertEqual(-1, BaseCombatTask._ensure_ring_index(task))
        self.assertEqual(-1, char.ring_index)
        task.calculate_color_percentage.assert_not_called()

    def test_macro_read_records_the_concerto_box(self):
        frame = np.zeros((20, 20, 3), dtype=np.uint8)
        recorder = Mock()
        executor = SimpleNamespace(_frame=frame, _axis_recording=recorder, is_executor_thread=lambda: True)
        task = SimpleNamespace(executor=executor, frame=frame, get_con_box=lambda: Box(2, 3, 5, 4))
        task.get_current_con = MethodType(_read_call('Concerto', lambda self: 0.75), task)
        recorder.run = SimpleNamespace(task=task, settings={'reads': True})
        holder = MacroKit()
        holder.task = task
        holder.CON_SOFT_RATIO = (0.98, 1.02)
        holder.CON_SOFT_FRAMES = 2

        self.assertEqual(0.75, holder.con_now())

        _, entry, captured = recorder.read.call_args.args
        self.assertEqual(('Concerto', 0.75), (entry['reader'], entry['value']))
        self.assertEqual([2, 3, 5, 4], entry['region'])
        self.assertIn('macrokit.py', entry['source'])
        self.assertIs(frame, captured)

    def test_coco_suisui_switches_once_after_skill(self):
        char = Suisui(SimpleNamespace(), 0)
        char.has_intro = False
        char.time_elapsed_accounting_for_freeze = lambda start: 0.0
        char.forte3_available = lambda: False
        char.forte2_available = lambda: False
        char.cycle_start = Mock()
        char.try_e = Mock(return_value=True)
        char.switch_next_char = Mock()
        char.do_perform()
        char.try_e.assert_called_once()
        char.switch_next_char.assert_called_once()
