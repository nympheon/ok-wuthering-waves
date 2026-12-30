import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from src.coco.guide import controller
from src.coco.guide.inputs import PhysicalControls, bindings
from src.coco.guide.model import SAMPLE, Action, parse
from src.coco.guide.overlay import GuideLayout, GuideOverlay
from src.coco.guide.session import GuideSession
from src.coco.guide.storage import GuideStore
from src.coco.guide.vision import VisualSample


class NotationTests(unittest.TestCase):
    def test_offsets_and_comments(self):
        code = '# 轴🎵\r\n@队伍 双循环\r\n@角色 1 安娜\r\n[循环 A]\r\n 1 A3(切回) A*4 E（放完就切） # 原注释'
        plan = parse(code)
        self.assertEqual(plan.members, {1: '安娜'})
        turn = plan.sections[0].turns[0]
        self.assertEqual(turn.line, 5)
        self.assertEqual([a.token for a in turn.actions], ['A3', 'A×4', 'E'])
        self.assertEqual([code[a.start:a.end] for a in turn.actions], ['A3(切回)', 'A*4', 'E（放完就切）'])
        self.assertEqual(parse(SAMPLE).loop_start, 2)
        self.assertEqual(Action('重击', '看到白光').render(), '重击(看到白光)')

    def test_bad_input(self):
        for code in ('', '[开场]\n1 A', '[循环]\n1 E\n[开场]\n2 Q', '[循环]\n1 A0',
                     '[循环]\n4 F', '[循环]\n1 E()', '[循环]\n1 E()#x',
                     '[循环]\n1 E R\n[循环 B]', '[循环]\n1 print(1)', '[循环]\n1 R\n[循环]\n2 Q'):
            with self.subTest(code=code), self.assertRaises(ValueError):
                parse(code)

    def test_store_unicode_and_no_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = GuideStore(tmp)
            store.save('测试', SAMPLE)
            store.selected, store.hotkey = '测试', 'F6'
            saved = GuideStore(tmp)
            self.assertEqual((saved.selected, saved.hotkey), ('测试', 'F6'))
            self.assertEqual(saved.load('测试'), SAMPLE)
            for bad in ('CON', 'bad:', '..', '../outside', 'a/b', 'a\\b', 'x.'):
                with self.assertRaises(ValueError):
                    saved.save(bad, SAMPLE)
            self.assertEqual(len(list(Path(tmp).glob('*.axis'))), 1)
            saved.delete('测试')
            self.assertEqual(saved.names(), [])


class FollowTests(unittest.TestCase):
    def guide(self, text='1 A1 A2\n2 E\n1 A3 A4 R'):
        return GuideSession(parse('[循环]\n' + text), 10, {1: 'Anna', 2: 'Denia'})

    def test_first_key_before_start_and_replay_after_reset(self):
        session = self.guide('1 E Q R')
        session.input('E', 10.1)
        self.assertFalse(session.active)
        session.log([dict(t=10.2, k='infight', v=True)], 10.6)
        self.assertEqual(session.view().current, 'Q')
        session.visual(VisualSample(10.7, 1, fighting=True))
        self.assertEqual(session.view().current, 'Q')
        session.input('reset', 10.9)
        session.log([dict(t=10.8, k='infight', v=True), dict(t=11, t0=10.2, k='rej', id=1, n='共鸣技能')], 11)
        self.assertFalse(session.active)
        self.assertEqual(session.view().current, 'E')
        session.input('E', 11.1)
        self.assertEqual(session.view().current, 'Q')

    def test_same_batch_and_different_identifiers(self):
        session = self.guide()
        session.visual(VisualSample(10, 1, fighting=True))
        for i, key in enumerate(['A', '2', 'E', '1', 'A']):
            session.input(key, 10.1 + .1 * i)
        self.assertEqual(session.view().current, 'A3 A4')
        events = [
            dict(t=10.15, k='skill', w=41, n='强化普攻1', how='in', id=4),
            dict(t=10.21, k='swap', w=42),
            dict(t=10.21, k='swap_exec', w=41),
            dict(t=10.21, k='possess', bp='Daniya'),
            dict(t=10.31, k='skill', w=42, n='共鸣技能', how='in', id=5, requested=True),
            dict(t=10.32, k='rej', w=42, n='共鸣技能', id=5, t0=10.31),
            dict(t=10.42, k='swap', w=41),
            dict(t=10.42, k='swap_exec', w=42),
            dict(t=10.42, k='possess', bp='Anna'),
        ]
        snapshot = SimpleNamespace(eid_to_bp={41: 'Anna', 42: 'Daniya'})
        session.log(events, 10.55, snapshot)
        self.assertEqual(session.view().current, 'A3 A4')
        self.assertIn('E', session.view().warning)
        session.log([dict(t=10.51, k='skill', w=41, n='普攻3', how='cache', id=6, requested=True),
                     dict(t=10.53, k='skill', w=42, n='普攻1', how='trig', id=1)], 10.8, snapshot)
        session.log([dict(t=11.1, k='skill_end', w=41, id=6, t0=10.51, d=.59)], 11.2, snapshot)
        self.assertIn('A3', session.view().status)
        session.input('R', 11.3)
        self.assertEqual(session.view().lap, 2)

    def test_opener_log_before_combat(self):
        session = self.guide('1 A1 E')
        session.input('A', 10.2)
        session.log([dict(t=10.23, k='skill', id=3, w=10, n='普攻1', how='in', requested=True),
                     dict(t=10.32, k='infight', v=True),
                     dict(t=10.7, k='skill_end', id=3, w=10, t0=10.23, d=.47)], 10.9)
        self.assertEqual(session.view().current, 'E')

    def test_phase_gap_and_settlement(self):
        session = self.guide('1 E Q')
        session.visual(VisualSample(10.1, 1, fighting=True))
        session.input('E', 10.2)
        session.log([dict(t=10.3, k='infight', v=False)], 10.35, gap=True)
        session.visual(VisualSample(17))
        session.visual(VisualSample(18, 1, fighting=True))
        self.assertEqual(session.view().current, 'Q')
        session.log([dict(t=18.1, k='settle')], 18.3)
        session.visual(VisualSample(18.4, 1, fighting=True))
        self.assertTrue(session.active)
        session.visual(VisualSample(19, settled=True))
        self.assertFalse(session.active)
        self.assertEqual(session.view().current, 'E')

    def test_waiting_for_correct_opener(self):
        session = self.guide('3 E R')
        session.visual(VisualSample(11, 1))
        self.assertIn('3', session.view().current)
        session.input('E', 11.1)
        session.visual(VisualSample(11.2, 3, fighting=True))
        self.assertEqual(session.view().current, 'E')

    def test_initial_wrong_slot_does_not_skip_opener(self):
        session = self.guide('1 E\n2 R')
        session.visual(VisualSample(10.1, 2, fighting=True))
        self.assertEqual(session.view().current, '切 1 号位')
        self.assertEqual(session.view().future_slots[0], 1)
        session.input('1', 10.2)
        session.input('E', 10.3)
        session.visual(VisualSample(10.4, 1, fighting=True))
        self.assertEqual(session.view().current, '切 2 号位')

    def test_opening_switch_precedes_first_fight_frame(self):
        session = self.guide('1 E\n2 R\n1 A3')
        session.visual(VisualSample(10.05, 1))
        session.input('E', 10.1)
        session.input('2', 10.2)
        session.input('R', 10.25)
        session.visual(VisualSample(10.3, 2, fighting=True))
        self.assertTrue(session.active)
        self.assertEqual(session.view().current, '切 1 号位')

    def test_same_slot_taps_preserve_the_opener_and_delayed_skill_attribution(self):
        session = self.guide('1 E\n2 A1 R')
        session.input('E', 10.01)
        for i in range(60):
            session.input('1', 10.02 + .005 * i)
            session.input('1', 10.023 + .005 * i, False)
        session.log([dict(t=10.4, k='infight', v=True)], 10.4)
        self.assertEqual(session.view().current, '切 2 号位')
        session.input('3', 10.45)  # unplanned switch
        session.input('2', 10.5)
        for i in range(60):
            session.input('2', 10.55 + .005 * i)
            session.input('2', 10.553 + .005 * i, False)
        self.assertEqual(list(session._visits), [(10, 1, 0), (10.5, 2, 2)])
        session.log([dict(t=10.51, k='skill', w=42, id=1, how='in', n='普攻1')], 10.9)
        self.assertEqual(session.view().current, 'R')

    def test_fast_switches_separate_same_skill_and_ignore_late_confirmations(self):
        session = self.guide('1 E\n2 E\n1 E Q')
        session.visual(VisualSample(10, 1, fighting=True))
        for key, when in [('E', 10.02), ('2', 10.06), ('2', 10.07), ('E', 10.08),
                          ('1', 10.11), ('1', 10.12), ('E', 10.13)]:
            session.input(key, when)
        session.log([dict(t=10.03, k='skill', id=7, w=41, how='in', n='E'),
                     dict(t=10.065, k='possess', bp='Denia'),
                     dict(t=10.09, k='skill', id=7, w=42, how='cache', n='E'),
                     dict(t=10.115, k='possess', bp='Anna'),
                     dict(t=10.14, k='skill', id=7, w=41, how='in', n='E')], 10.2)
        self.assertEqual(list(session._visits), [(10, 1, 0), (10.06, 2, 2), (10.11, 1, 4)])
        self.assertEqual(session.view().current, 'Q')
        self.assertEqual([p.state for p in session.engine._past], ['done'] * 5)

    def test_last_tap_inside_lead_in_survives_when_the_first_expires(self):
        session = self.guide('1 E\n2 Q')
        session.visual(VisualSample(10, 1))
        for at in (10.1, 10.2, 11.4):
            session.input('2', at)
        session.visual(VisualSample(11.8, 2, fighting=True))
        self.assertTrue(session.active)
        self.assertEqual(list(session._visits), [(10.3, 1, 0), (11.4, 2, 2)])

    def test_possess_can_start_a_visit_without_a_key_and_duplicates_do_not_move_it(self):
        session = self.guide('1 Q\n2 A1 R')
        session.visual(VisualSample(10, 1, fighting=True))
        session.log([dict(t=10.1, k='possess', bp='Denia'),
                     dict(t=10.15, k='possess', bp='Denia'),
                     dict(t=10.12, k='skill', id=8, w=7, how='in', n='普攻1')], 10.18)
        self.assertEqual(list(session._visits), [(10, 1, 0), (10.1, 2, 2)])
        self.assertEqual(session.view().current, 'R')
        session.interrupted(10.2)
        session.input('2', 10.21)
        self.assertFalse(session._visits)
        session.visual(VisualSample(10.4, 2))
        self.assertEqual(list(session._visits), [(10.4, 2, 3)])

    def test_failed_switch_does_not_leave_a_false_visit(self):
        session = self.guide('1 Q\n2 E')
        session.visual(VisualSample(10, 1, fighting=True))
        session.input('2', 10.1)
        session.visual(VisualSample(10.14, 1))
        session.visual(VisualSample(10.9, 1))
        self.assertEqual(session.view().current, '切 2 号位')
        self.assertEqual(list(session._visits), [(10, 1, 0)])
        session.input('2', 11)
        self.assertEqual(list(session._visits), [(10, 1, 0), (11, 2, 2)])

    def test_unconfirmed_round_trip_is_removed_when_the_hud_never_changed(self):
        session = self.guide('1 Q\n2 E\n1 R')
        session.visual(VisualSample(10, 1, fighting=True))
        for key, when in (('2', 10.1), ('E', 10.15), ('1', 10.2)):
            session.input(key, when)
        self.assertEqual(session.view().current, 'R')
        session.slot_visual(1, 10.23)
        session.slot_visual(1, 10.95)
        self.assertEqual(session.view().current, '切 2 号位')
        self.assertEqual(list(session._visits), [(10, 1, 0)])

    def test_slot_crops_do_not_start_combat_clear_cooldowns_or_affect_settlement(self):
        session = self.guide('1 E\n2 R')
        session.slot_visual(2, 10.01)
        self.assertFalse(session.active)
        self.assertIsNone(session.slot)
        session.visual(VisualSample(10.1, 1, fighting=True, cooldowns=frozenset('E'), concerto=.7))
        session.log([dict(k='settle', t=10.15)], 10.2)
        session.slot_visual(1, 10.25)
        self.assertEqual(session.concerto, .7)
        self.assertEqual(session.engine._hud[1], frozenset('E'))
        self.assertEqual(session._settle_at, 10.15)
        session.slot_visual(2, 10.3)
        self.assertIsNone(session.concerto)
        self.assertEqual((session.slot, session.view().slot), (2, 2))
        self.assertEqual(list(session._visits), [(10, 1, 0), (10.3, 2, 2)])
        session.slot_visual(2, 10.35)
        self.assertTrue(session.active)
        session.visual(VisualSample(10.4))
        session.visual(VisualSample(10.5))
        self.assertFalse(session.active)

    def test_late_crops_and_frames_cannot_restore_a_previous_visit(self):
        session = self.guide('1 Q\n2 E\n1 R')
        session.visual(VisualSample(10.2, 1, fighting=True, concerto=.4))
        session.slot_visual(2, 10.1)
        self.assertEqual((session.slot, session.concerto), (1, .4))
        session.slot_visual(2, 10.3)
        session.slot_visual(1, 10.29)
        session.visual(VisualSample(10.28, 1, concerto=.55))
        self.assertEqual((session.slot, session.concerto), (2, None))
        session.slot_visual(2, 10.5)
        session.visual(VisualSample(10.4, 2, concerto=.68))
        self.assertEqual((session.slot, session.concerto), (2, .68))
        session.slot_visual(1, 10.6)
        session.visual(VisualSample(10.27, 1, concerto=.99))
        self.assertEqual((session.slot, session.concerto), (1, None))
        session.interrupted(10.7)
        session.slot_visual(2, 10.65)
        self.assertIsNone(session.slot)

    def test_late_frame_and_missing_stop_start(self):
        session = self.guide('1 E R')
        session.visual(VisualSample(10.1, 1, fighting=True))
        session.input('E', 10.2)
        session.log([dict(t=10.35, k='stop_end', t0=None),
                     dict(t=10.4, k='infight', v=False)], 10.5)
        session.visual(VisualSample(10.3, 1, fighting=True))
        session.visual(VisualSample(15.8, 1))
        self.assertFalse(session.active)

    def test_team_refresh_cuts_off_old_inputs(self):
        session = self.guide('1 E R')
        session.input('E', 10.1)
        session.log([dict(k='team_refresh', t=10.2), dict(t=10.4, k='infight', v=True)], 10.55)
        self.assertEqual(session.view().current, 'E')

    def test_conflict_time_excludes_background(self):
        session = self.guide('1 E\n2 R')
        session.visual(VisualSample(10.1, 1, fighting=True))
        session.visual(VisualSample(10.2, 3))
        session.interrupted(10.3)
        session.visual(VisualSample(30, 3))
        self.assertFalse(session.view().stopped)
        session.interrupted(30.1)
        session.visual(VisualSample(32, 1))
        self.assertFalse(session.view().warning)


class InputTests(unittest.TestCase):
    @patch('src.coco.guide.inputs.dragging_enabled', return_value=False)
    @patch('src.coco.guide.inputs.is_foreground_window')
    def test_passive_bindings(self, front, editing):
        sink = Mock()
        keys = bindings({'Echo Key': 'mouse5', 'Resonance Key': 'x'}, 'F8')
        inputs = PhysicalControls(keys, sink)
        inputs.focus(100)
        front.return_value = True
        for flag in (16, 2, 0, 0):
            inputs._keyboard(0x100, SimpleNamespace(flags=flag, vkCode=ord('X')))
        inputs._keyboard(0x101, SimpleNamespace(flags=0, vkCode=ord('X')))
        inputs._mouse(0x20b, SimpleNamespace(flags=0, mouseData=2 << 16))
        inputs._mouse(0x201, SimpleNamespace(flags=1))
        inputs._keyboard(0x100, SimpleNamespace(flags=0, vkCode=ord('B')))
        editing.return_value = True
        inputs._mouse(0x201, SimpleNamespace(flags=0))
        inputs._keyboard(0x104, SimpleNamespace(flags=0x20, vkCode=ord('X')))
        editing.return_value = False
        front.return_value = False
        inputs._mouse(0x201, SimpleNamespace(flags=0))
        self.assertEqual([(c.args[0], c.args[2]) for c in sink.call_args_list],
                         [('E', True), ('E', False), ('Q', True)])
        with self.assertRaises(ValueError):
            bindings({}, 'F2')


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_overlay_is_passive(self):
        overlay = GuideOverlay()
        self.addCleanup(overlay.close)
        self.assertTrue(overlay.windowFlags() & Qt.WindowTransparentForInput)
        self.assertTrue(overlay.windowFlags() & Qt.WindowDoesNotAcceptFocus)
        session = GuideSession(parse(SAMPLE), 0)
        overlay.display(session.view(), '穗穗', 'F8')
        self.assertFalse(overlay.grab().isNull())

    def test_overlay_drag_then_relock_and_restore(self):
        overlay = GuideOverlay()
        self.addCleanup(overlay.close)
        layout = GuideLayout()
        self.assertEqual(layout.bounds(1920, 1080)[2:], (368, 106))
        with tempfile.TemporaryDirectory() as root:
            store = GuideStore(root)
            overlay.moved.connect(lambda pos: setattr(store, 'layout', pos))
            with patch('src.coco.guide.overlay.client_rect', return_value=(-1920, 45, 1920, 1080)), \
                    patch('src.coco.guide.overlay._user32'), \
                    patch('src.coco.guide.overlay._cursor', side_effect=[(-1050, 200), (-3000, 2400)]):
                overlay.set_editing(True)
                overlay.place(12)
                self.assertFalse(overlay.windowFlags() & Qt.WindowTransparentForInput)
                overlay.mousePressEvent(SimpleNamespace(button=lambda: Qt.LeftButton))
                overlay.mouseMoveEvent(None)
                overlay.set_editing(False)
                self.assertTrue(overlay.windowFlags() & Qt.WindowTransparentForInput)
            saved = GuideStore(root).layout
            self.assertEqual((saved.x, saved.y), (0, 1))
            for w, h in ((1280, 720), (2560, 1440), (3440, 1440), (3840, 2160)):
                left, top, width, height = saved.bounds(w, h)
                self.assertEqual((left, top + height), (0, h))
                self.assertLess(width, w)

    def test_start_focus_reset_stop(self):
        auto = SimpleNamespace(enabled=True, key_config={})
        executor = SimpleNamespace(current_task=None, onetime_tasks=[], get_task_by_class_name=lambda _: auto)
        with patch.object(controller, 'og', SimpleNamespace(executor=executor)), \
                patch.object(controller, 'PhysicalControls') as controls, patch.object(controller, 'Vision'), \
                patch.object(controller, '_foreground', return_value=22) as front, \
                patch.object(controller, 'GuideOverlay') as overlay, \
                patch.object(controller, 'is_live_fusion_enabled', return_value=False):
            ui = controller.GuideController()
            self.addCleanup(ui.stop)
            with self.assertRaisesRegex(ValueError, '自动战斗'):
                ui.start(parse(SAMPLE))
            controls.assert_not_called()
            auto.enabled = False
            from src.task.MainQuestTask import MainQuestTask
            executor.current_task = MainQuestTask(Mock(debug=False), None)
            executor.onetime_tasks = [executor.current_task]
            with self.assertRaisesRegex(ValueError, '一次性任务'):
                ui.start(parse(SAMPLE))
            controls.assert_not_called()
            executor.current_task = None
            ui.start(parse(SAMPLE))
            ui._tick()
            at = ui._session.since
            ui._on_visual(VisualSample(at + .01, 3, fighting=True))
            ui._on_input('Q', at + .02, True)
            self.assertEqual(overlay.return_value.display.call_args.args[0].current, 'E')
            front.return_value = 0
            ui._tick()
            controls.return_value.focus.assert_called_with(0)
            overlay.return_value.hide.assert_called()
            ui.reset()
            self.assertEqual(ui._session.view().current, 'Q')
            auto.enabled = True
            ui._tick()
            self.assertFalse(ui.running)
            controls.return_value.stop.assert_called_once()
