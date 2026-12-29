"""Animation time is independent of combat timestamps and Qt timer delivery."""
import os
import unittest
from dataclasses import replace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from src.coco.guide.engine import Engine
from src.coco.guide.model import parse
from src.coco.guide.motion import GuideMotion
from src.coco.guide.overlay import GuideLayout, GuideOverlay, paint_guide
from src.coco.guide.session import GuideSession


def guide(axis):
    return Engine(parse('[循环]\n' + axis))


class MotionTest(unittest.TestCase):
    def setUp(self):
        self.m = GuideMotion()
        self.v = None

    def change(self, engine, now):
        v = engine.view()
        self.m.change(self.v, v, now)
        self.v = v
        return self.m.frame(now)

    def test_repeated_actions_pulse_once_per_step(self):
        e = guide('1 E E R')
        self.change(e, 0)
        self.assertGreater(self.m.frame(1).breath, self.m.frame(0).breath)
        self.assertFalse(self.m.moving(1))
        e.press('E', 1)
        f = self.change(e, 1)
        self.assertEqual((f.slide, f.previous, f.flash), (1, '', 0))
        self.assertGreater(self.m.frame(1.06).pop, 0)
        e.feed([dict(t=1.05, k='skill', slot=1, n='E', how='in')])
        f = self.change(e, 1.07)
        self.assertEqual((f.feedback, f.flash), ('success', 1))
        self.assertLess(f.slide, .1)
        e.feed([], gap=True)
        self.assertLess(self.change(e, 1.1).flash, 1)
        self.assertFalse(self.m.moving(1.22))
        e.press('E', 1.25)
        f = self.change(e, 1.25)
        self.assertEqual((f.previous, f.exit_alpha, f.flash), ('E', 1, 0))
        self.assertAlmostEqual(self.m.frame(1.33).exit_alpha, 0)
        self.assertFalse(self.m.moving(1.38))

    def test_attack_progress_retargets_without_waiting_for_previous_hit(self):
        e = guide('1 A1 A2 A3 R')
        self.change(e, 0)

        def hit(n, t):
            e.feed([dict(t=t, k='skill', slot=1, n=f'A{n}', how='in')])
            return self.change(e, t)

        self.assertEqual(hit(1, 1).progress, 0)
        partial = self.m.frame(1.02).progress
        self.assertTrue(0 < partial < 1 / 3)
        self.assertAlmostEqual(hit(2, 1.02).progress, partial)
        self.assertAlmostEqual(self.m.frame(1.12).progress, 2 / 3)
        self.assertEqual(hit(1, 1.2).feedback, 'error')
        self.assertEqual(self.v.progress, (2, 3))
        self.assertEqual(hit(3, 1.22).feedback, 'success')
        self.assertEqual(self.v.current, 'R')
        self.assertTrue(2 / 3 < self.m.frame(1.26).progress < 1)
        self.assertEqual(self.m.frame(1.35).progress_alpha, 0)

    def test_rejection_interrupts_slide_and_new_key_cancels_warning(self):
        e = guide('1 Q R')
        self.change(e, 0)
        e.press('Q', 1)
        self.change(e, 1)
        e.feed([dict(t=1.01, k='rej', slot=1, n='Q')])
        f = self.change(e, 1.01)
        self.assertEqual((self.v.current, f.slide, f.flash, f.feedback), ('Q', 0, 1, 'error'))
        e.press('Q', 1.03)
        self.assertEqual(self.change(e, 1.03).flash, 0)
        self.assertEqual(self.v.current, 'R')

    def test_first_hit_can_arrive_in_the_fight_start_batch(self):
        for hit, result in (('A1', 'success'), ('A3', 'error')):
            s = GuideSession(parse('[循环]\n1 A1 A2 R'), 10)
            waiting = s.view()
            s.input('A', 10.1)
            s.log([dict(k='skill', n=hit, how='in', t=10.12),
                   dict(k='infight', v=True, t=10.14)], 10.5)
            self.m.change(waiting, s.view(), 11)
            f = self.m.frame(11)
            self.assertEqual((f.feedback, f.flash), (result, 1))
            self.assertEqual(self.m.frame(11.2).progress, .5 if hit == 'A1' else 0)


class LiveOverlayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        clock = patch('src.coco.guide.overlay.time')
        self.now = clock.start().perf_counter
        self.addCleanup(clock.stop)
        self.now.return_value = 0
        self.panel = GuideOverlay()
        self.addCleanup(self.panel.deleteLater)
        self.addCleanup(self.panel.close)
        _, _, w, h = GuideLayout().bounds(3840, 2160)
        self.panel.resize(w, h)
        self.panel.show()

    def test_every_20ms_new_step_wins_before_any_timer_tick(self):
        e = guide('1 A1 A2\n2 E\n1 A3 A4 Q R')
        p = self.panel
        p.display(e.view(), '一', 'F8')
        for i, (key, expected) in enumerate(zip(('2', 'E', '1', 'Q', 'R'),
                                                ('E', '切 1 号位', 'A3 A4', 'R', 'A1 A2'))):
            at = self.now.return_value = 1 + i * .02
            e.press(key, at)
            p.display(e.view(), str(e.view().slot), 'F8')
            self.assertEqual(p._data[0].current, expected)
            self.assertEqual(p._timer.interval(), 16)
            f = p._motion.frame(at)
            self.assertEqual((f.previous, f.flash), ('', 0))
            self.assertLess(f.slide, .4)
        # Qt coalesced every update. Its next actual paint must use the latest
        # full view, even if the timer has not run yet.
        with patch('src.coco.guide.overlay.paint_guide', wraps=paint_guide) as draw:
            p.grab()
            self.assertEqual(draw.call_args.args[3], e.view())
            self.assertEqual(draw.call_args.kwargs['frame'].previous, '')
        self.now.return_value = 1.1
        before = p._motion.frame(1.1)
        p.display(e.view(), '真实角色名', 'F8', .92)
        self.assertEqual(p._motion.frame(1.1), before)
        self.now.return_value = 3
        p._timer.timeout.emit()
        self.assertEqual(p._timer.interval(), 40)
        self.assertEqual(p._motion.frame(3).slide, 0)
        self.assertEqual(p._data[0], e.view())

    def test_idle_hidden_drag_and_reset_disable_frame_clock(self):
        s = GuideSession(parse('[循环]\n1 E Q R'), 0)
        p = self.panel
        p.display(s.view(), '一', 'F8')
        self.assertFalse(p._timer.isActive())
        s.log([dict(t=1, k='infight', v=True)], 1)
        p.display(s.view(), '一', 'F8')
        self.assertTrue(p._timer.isActive())
        s.input('E', 1.1)
        p.display(s.view(), '一', 'F8')
        p.hide()
        self.assertFalse(p._timer.isActive())
        p.show()
        self.assertTrue(p._timer.isActive())
        self.assertFalse(p._motion.moving(0))
        for editing in (True, False):
            p.set_editing(editing)
            p.show()
            self.assertEqual(p._timer.isActive(), not editing)
            self.assertEqual(bool(p.windowFlags() & Qt.WindowTransparentForInput), not editing)
        s.input('reset', 1.2)
        p.display(s.view(), '一', 'F8')
        self.assertFalse(p._timer.isActive())

    def test_terminal_flash_then_stop(self):
        p = self.panel
        v = guide('1 Q E').view()
        p.display(v, '一', 'F8')
        stopped = replace(v, stopped=True, feedback='error', feedback_id=1)
        p.display(stopped, '一', 'F8')
        self.assertTrue(p._timer.isActive())
        self.assertEqual(p._motion.frame(0).feedback, 'error')
        self.now.return_value = .01
        p.display(stopped, '一', 'F8', .88)
        self.assertTrue(0 < p._motion.frame(.01).flash < 1)
        self.now.return_value = .15
        p._timer.timeout.emit()
        self.assertFalse(p._timer.isActive())
