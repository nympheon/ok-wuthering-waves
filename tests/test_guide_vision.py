import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.coco.guide import vision


ROOT = Path(__file__).resolve().parents[1]


def screenshot(name):
    image = cv2.imread(str(ROOT / name))
    if image is None:
        raise FileNotFoundError(name)
    return image


class TestGuideVision(unittest.TestCase):
    def setUp(self):
        self.reader = vision.FrameReader()

    def test_real_hud_lock_and_cooldowns_are_from_the_same_frame(self):
        locked = screenshot('tests/images/in_combat.png')
        unlocked = screenshot('tests/images/in_combat3.png')
        with patch.object(vision, 'capture_desktop_by_bitblt', side_effect=AssertionError), \
                patch('src.char.CharFactory.get_char_by_pos', side_effect=AssertionError), \
                patch('src.ocr.create_line_recognizer', side_effect=AssertionError) as ocr:
            first = self.reader.read(locked, 1)
            self.assertEqual(first.slot, 1)
            self.assertEqual(first.names, {1: 'Iuno', 2: 'Roccia', 3: 'ShoreKeeper'})
            self.assertTrue(first.fighting)
            self.assertEqual(first.cooldowns, {'Q'})
            self.assertEqual(first.concerto, 1)
            second = self.reader.read(unlocked, 1.1)
            self.assertFalse(second.fighting)
            self.assertFalse(second.settled)
            self.assertEqual(second.cooldowns, {'E', 'Q', 'R'})
            ocr.assert_not_called()

    def test_skill_icon_and_shifted_cooldown_layout(self):
        for path, expected in (
                ('tests/images/con_full2.png', {'E', 'Q'}),
                ('tests/images/aemeath_lib.png', set()),
                ('tests/images/luhesi_lib_in_cd.png', {'R'}),
                ('ok_templates/lily-validation.png', {'E', 'Q'})):
            with self.subTest(path=path):
                sample = self.reader.read(screenshot(path), 10)
                self.assertIsNotNone(sample.slot)
                self.assertEqual(sample.cooldowns, expected)

    def test_720p_digit_strokes_and_bright_icon(self):
        for at, path, expected in ((1, 'tests/images/in_combat3.png', {'E', 'Q', 'R'}),
                                   (2, 'tests/images/aemeath_lib.png', set())):
            frame = cv2.resize(screenshot(path), (1280, 720), interpolation=cv2.INTER_AREA)
            self.reader.read(frame, at)
            sample = self.reader.read(frame, at + .1)
            self.assertIsNotNone(sample.slot)
            self.assertEqual(sample.cooldowns, expected)

    def test_weak_digit_requires_two_separate_frames_and_an_unbroken_hud(self):
        weak = screenshot('tests/images/absorb.png')
        self.assertIsNone(self.reader.read(weak, 10).slot)
        self.assertIsNone(self.reader.read(weak, 10).slot)
        self.assertIsNone(self.reader.read(np.zeros_like(weak), 10.1).slot)
        self.assertIsNone(self.reader.read(weak, 10.2).slot)
        sample = self.reader.read(weak, 10.3)
        self.assertEqual(sample.slot, 2)
        self.assertEqual(sample.names, {1: 'Mortefi', 2: 'Jinhsi', 3: 'Verina'})
        self.assertAlmostEqual(sample.concerto, .63, delta=.04)
        self.assertFalse(sample.fighting)

    def test_4k_skins_and_no_stale_portraits_during_team_change(self):
        first = self.reader.read(screenshot('ok_templates/hiyuki-skin.png'), 1)
        self.assertEqual(first.slot, 1)
        self.assertEqual(first.names, {1: 'Hiyuki', 2: 'Linnai', 3: 'Chisa'})
        second = self.reader.read(screenshot('ok_templates/hiyuki-skin-inactive.png'), 1.1)
        self.assertEqual(second.slot, 3)
        self.assertEqual(second.names, first.names)
        self.assertEqual(second.concerto, 1)
        lobby = screenshot('ok_templates/abyss_tower_start.png')
        self.assertNotIn('Hiyuki', self.reader.read(lobby, 1.2).names.values())
        changed = self.reader.read(lobby, 2)
        self.assertEqual(changed.names[1], 'Roccia')
        self.assertFalse(changed.fighting)
        self.assertEqual(changed.concerto, 0)

    def test_two_characters_require_stable_portraits_on_separate_frames(self):
        duo = screenshot('ok_templates/WindowsGraphicsCaptureMethod_3840x2160_title_None_Client-Win64-Shipping-exe_'
                         '3840x2160_459936_1_False_1727011470332-693_original_png.rf.e04d81f33cb471525371c0aeb7ba202b.jpg')
        self.assertIsNone(self.reader.read(duo, 1).slot)
        self.assertIsNone(self.reader.read(duo, 1).slot)
        confirmed = self.reader.read(duo, 1.1)
        self.assertEqual(confirmed.slot, 1)
        self.assertEqual(confirmed.names, {1: 'Xiangliyao', 2: 'Verina'})
        self.reader.features.get_box_by_name(duo, 'box_char_2').crop_frame(duo)[:] = 0
        for at in (1.2, 1.3):
            self.assertIsNone(self.reader.read(duo, at).slot)

    def test_partly_hidden_trio_never_counts_as_two(self):
        trio = screenshot('ok_templates/lily-start.png')
        self.reader.features.get_box_by_name(trio, 'char_3_text').scale(1.8).crop_frame(trio)[:] = 0
        for at in (1, 1.1):
            self.assertIsNone(self.reader.read(trio, at).slot)
        # Cover the third face too, but leave its health bar visible.
        trio[953:1093, 3500:3690] = 0
        for at in (3, 3.1):
            self.assertIsNone(self.reader.read(trio, at).slot)

    def test_ultrawide_hud_anchors(self):
        # Replay the original right-aligned and centre-aligned HUD sections at 21:9.
        game = screenshot('tests/images/in_combat.png')
        wide = np.zeros((900, 2100, 3), np.uint8)
        wide[:, 730:1250] = game[:, 480:1000]
        wide[:, 1500:] = game[:, 1000:]
        sample = self.reader.read(wide, 1)
        self.assertEqual((sample.slot, sample.names.get(1)), (1, 'Iuno'))
        self.assertTrue(sample.fighting)
        self.assertEqual(sample.cooldowns, {'Q'})
        self.assertEqual(sample.concerto, 1)

    def test_only_explicit_settlement_text_ends_combat(self):
        # Never run the recognizer on black transitions or momentary HUD loss.
        self.reader.read(screenshot('tests/images/in_combat.png'), 1)
        blank = np.zeros((900, 1600, 3), np.uint8)
        title = blank.copy()
        title[249:285, 742:852] = 220
        recognize = Mock(side_effect=[[('返回', .99)], [('挑战结束', .50)], [('挑戰成功', .98)]])
        self.reader.results.recognizer = recognize
        self.assertFalse(self.reader.read(title, 1.5).settled)
        transition = self.reader.read(blank, 3)
        self.assertEqual(transition, vision.VisualSample(3))
        recognize.assert_not_called()
        self.assertFalse(self.reader.read(title, 4).settled)
        self.assertFalse(self.reader.read(title, 4.1).settled)
        self.assertFalse(self.reader.read(title, 5).settled)
        self.assertTrue(self.reader.read(title, 6).settled)
        self.assertFalse(self.reader.read(title, 7).settled)
        self.assertEqual(recognize.call_count, 3)


class TestGuideCapture(unittest.TestCase):
    def test_slot_worker_uses_only_the_digit_strip_and_aborts_on_focus_loss(self):
        image = screenshot('ok_templates/hiyuki-skin-inactive.png')
        for lost in (False, True):
            with self.subTest(lost=lost):
                received = []
                worker = vision.Vision(None, lambda slot, at: received.append(slot))
                worker._stop = stop = threading.Event()

                def capture(ctx, width, height, left, top):
                    self.assertLess(width * height, 3840 * 2160 * .005)
                    x, y = left + 1920, top - 25
                    crop = image[y:y + height, x:x + width]
                    return cv2.cvtColor(crop, cv2.COLOR_BGR2BGRA)

                with patch.object(vision, 'pin_background_thread_to_ecores'), \
                        patch.object(vision.grab, 'client_rect', return_value=(-1920, 25, 3840, 2160)), \
                        patch.object(vision, '_foreground', side_effect=[2, 2, None if lost else 2]), \
                        patch.object(vision, 'capture_desktop_by_bitblt', side_effect=capture) as read, \
                        patch.object(vision, 'clean_up_desktop_bitblt') as cleanup:
                    worker.watch_switch(2)
                    worker.watch_switch(2)
                    with patch.object(worker._wake, 'wait') as wake, \
                            patch.object(stop, 'wait', side_effect=lambda _: worker.stop()):
                        wake.side_effect = lambda: worker.stop() if wake.call_count > 1 else True
                        worker._slots(stop)
                self.assertEqual(received, [] if lost else [3])
                read.assert_called_once()
                cleanup.assert_called_once_with(read.call_args.args[0])

    def test_foreground_must_be_local_game(self):
        window = SimpleNamespace(hwnd=91, exe_full_path='Client-Win64-Shipping.exe')
        manager = Mock(hwnd_window=window)
        manager.uses_child_session.return_value = False
        manager.get_preferred_device.return_value = {'device': 'windows'}
        with patch.object(vision, 'og', SimpleNamespace(device_manager=manager)), \
                patch.object(vision.grab, 'OFFSCREEN', False), \
                patch.object(vision.grab, 'user32', SimpleNamespace(IsIconic=lambda _: False)), \
                patch.object(vision, 'is_foreground_window', return_value=True) as front:
            self.assertEqual(vision._foreground(), 91)
            front.return_value = False
            self.assertIsNone(vision._foreground())
            front.return_value = True
            manager.uses_child_session.return_value = True
            self.assertIsNone(vision._foreground())
            manager.uses_child_session.return_value = False
            manager.get_preferred_device.return_value = {'device': 'browser'}
            self.assertIsNone(vision._foreground())
            manager.get_preferred_device.return_value = {'device': 'windows'}
            window.exe_full_path = 'other.exe'
            self.assertIsNone(vision._foreground())

    def test_private_capture_retries_an_error_and_discards_lost_focus(self):
        receives = []
        reader = Mock()
        reader.read.return_value = vision.VisualSample(3, slot=1)
        frame = np.zeros((720, 1280, 4), np.uint8)
        worker = vision.Vision(receives.append)
        stop = Mock()
        stop.is_set.side_effect = [False] * 7 + [True]
        with patch.object(vision, 'pin_background_thread_to_ecores'), \
                patch.object(vision.grab, 'client_rect', return_value=(14, 37, 1280, 720)), \
                patch.object(vision, 'FrameReader', side_effect=[RuntimeError('init'), reader]), \
                patch.object(vision, '_foreground', side_effect=[2, 2, 2, None, 2, 2, 2, 2]), \
                patch.object(vision, 'capture_desktop_by_bitblt', return_value=frame) as capture, \
                patch.object(vision, 'clean_up_desktop_bitblt') as cleanup:
            worker._run(stop)
        self.assertEqual(capture.call_count, 2)
        self.assertEqual(capture.call_args.args[1:], (1280, 720, 14, 37))
        self.assertEqual(reader.read.call_count, 1)
        self.assertEqual(reader.read.call_args.args[0].shape, (720, 1280, 3))
        self.assertEqual([item.error for item in receives], ['init', ''])
        cleanup.assert_called_once_with(capture.call_args.args[0])
