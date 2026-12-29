"""Offscreen interaction with the real placement dialog and guide painter."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QTimer, Qt
from PySide6.QtGui import QFontDatabase, QImage, QKeyEvent, QMouseEvent, QPainter
from PySide6.QtWidgets import QApplication, QWidget
from ok.ui.qt.kit.theme import Theme, theme

from src.coco.guide.overlay import GuideLayout, GuideOverlay, paint_guide
from src.coco.guide.placement import _PlacementDialog, configure_overlay
from src.coco.guide.storage import GuideStore


class GuidePlacementTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        for file in ('msyh.ttc', 'msyhbd.ttc', 'segoeui.ttf'):
            font = QFontDatabase.addApplicationFont(str(Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / file))
            if font >= 0:
                cls.addClassCleanup(QFontDatabase.removeApplicationFont, font)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = GuideStore(folder.name)
        self.window = QWidget()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)
        self.window.resize(960, 680)
        self.window.show()

    def dialog(self):
        dialog = _PlacementDialog(self.window, self.store)
        dialog.open()
        self.app.processEvents()
        return dialog

    @staticmethod
    def drag(preview, point):
        for kind, pos, key, held in (
                (QEvent.MouseButtonPress, preview.queue_rect().center(), Qt.LeftButton, Qt.LeftButton),
                (QEvent.MouseMove, QPointF(point), Qt.NoButton, Qt.LeftButton),
                (QEvent.MouseButtonRelease, QPointF(point), Qt.LeftButton, Qt.NoButton)):
            QApplication.sendEvent(preview, QMouseEvent(kind, pos, preview.mapToGlobal(pos), key, held, Qt.NoModifier))

    def test_drag_warns_on_conflict_and_clamps_to_visible_bounds(self):
        d = self.dialog()
        preview = d.preview
        self.assertFalse(preview.conflict())
        self.drag(preview, preview.rect().center())
        self.assertIn('战斗视野', d.hint.text())
        self.assertAlmostEqual(preview.settings.x, .5, delta=.01)
        self.assertAlmostEqual(preview.settings.y, .5, delta=.01)
        self.drag(preview, preview.rect().bottomRight())
        self.assertEqual((preview.settings.x, preview.settings.y), (1., 1.))
        self.assertIn('技能栏', d.hint.text())
        self.drag(preview, QPoint(1, 1))
        self.assertEqual((preview.settings.x, preview.settings.y), (0., 0.))
        d.cancel_button.click()
        self.assertFalse((self.store.root / 'settings.json').exists())

    def test_live_preview_restore_and_persistence(self):
        d = self.dialog()
        preview = d.preview
        initial = preview.queue_rect()
        self.assertIn('736 × 212', d.dimensions.text())
        d.sliders['scale'].setValue(140)
        self.assertGreater(preview.queue_rect().width(), initial.width())
        d.sliders['opacity'].setValue(45)
        d.sliders['count'].setValue(1)
        self.assertIn('683 × 297', d.dimensions.text())
        self.assertEqual(preview.settings, GuideLayout(scale=140, opacity=45, count=1))
        self.assertLess(preview.queue_rect().width(), initial.width())
        self.drag(preview, preview.rect().bottomRight())
        d.reset.click()
        self.assertEqual(preview.settings, GuideLayout())
        self.assertEqual(preview.queue_rect(), initial)
        for key, slider in d.sliders.items():
            self.assertEqual(slider.value(), getattr(GuideLayout(), key))
        d.sliders['count'].setValue(4)
        d.sliders['scale'].setValue(75)
        d.sliders['opacity'].setValue(100)
        self.drag(preview, preview.rect().center())
        self.assertEqual(self.store.layout, GuideLayout())
        d.ok_button.click()
        self.assertTrue(d.result())
        self.assertEqual(GuideStore(self.store.root).layout, preview.settings)

    def test_demo_uses_example_actions_and_resets_after_playback(self):
        with patch('src.coco.guide.placement.perf_counter', return_value=100.) as clock:
            d = self.dialog()
            preview = d.preview
            start = preview.view
            self.assertIsNone(preview.frame)
            self.assertFalse(preview.timer.isActive())
            clock.assert_not_called()
            static = preview.grab().toImage()
            d.demo.click()
            self.assertTrue(preview.timer.isActive())
            self.assertEqual(d.demo.text(), '停止演示')

            def at(seconds):
                clock.return_value = 100 + seconds
                preview.timer.timeout.emit()
                return preview.view

            self.assertEqual(at(.6).progress, (0, 3))
            self.assertGreater(preview.frame.slide, 0)
            self.assertNotEqual(preview.grab().toImage(), static)
            self.assertEqual(at(1.2).progress, (1, 3))
            self.assertGreater(preview.frame.progress, 0)
            self.assertLess(preview.frame.progress, 1 / 3)
            self.assertEqual(at(1.85).feedback, 'error')
            self.assertEqual(preview.frame.feedback, 'error')
            self.assertGreater(preview.frame.flash, 0)
            self.assertIn('目标 A2', d.hint.text())
            self.assertEqual(at(2.85).feedback, 'success')
            self.assertEqual(preview.view.progress, (2, 3))
            self.assertEqual(at(4.3).current, '切 2 号位')
            second = at(5.1)
            self.assertEqual(second.slot, 2)
            # One slow tick spanning Q, E and the switch must catch up entirely.
            self.assertEqual(at(5.96).step_id, second.step_id + 3)
            self.assertEqual(preview.frame.previous, '')
            self.assertGreater(preview.frame.slide, 0)
            self.assertEqual(preview.view.slot, 1)
            self.assertEqual(at(7.1), start)
            self.assertFalse(preview.timer.isActive())
            self.assertIsNone(preview.frame)
            self.assertEqual(d.demo.text(), '演示动效')
            self.assertEqual(preview.grab().toImage(), static)
            self.assertFalse((self.store.root / 'settings.json').exists())

    def test_demo_is_local_and_stops_on_hide_cancel_or_accept(self):
        d = self.dialog()
        preview = d.preview
        d.demo.click()
        self.drag(preview, preview.rect().center())
        d.sliders['count'].setValue(4)
        self.assertTrue(preview.timer.isActive())
        self.assertEqual(preview.settings.count, 4)
        self.assertIn('战斗视野', d.hint.text())
        d.demo.click()
        self.assertFalse(preview.timer.isActive())
        self.assertEqual(preview.settings.count, 4)
        d.demo.click()
        self.assertTrue(preview.timer.isActive())
        d.hide()
        self.assertFalse(preview.timer.isActive())
        d.open()
        d.demo.click()
        d.cancel_button.click()
        self.assertFalse(preview.timer.isActive())
        self.assertEqual(self.store.layout, GuideLayout())
        d.open()
        d.demo.click()
        d.ok_button.click()
        self.assertFalse(preview.timer.isActive())
        self.assertEqual(self.store.layout, preview.settings)

    def test_4k_transition_keeps_full_combo_and_dims_identical_future_keys(self):
        import numpy as np

        from src.coco.guide.engine import Engine
        from src.coco.guide.model import parse
        from src.coco.guide.motion import GuideMotion

        e = Engine(parse('[循环]\n1 E A1 A2 A3 A4 重击 R R R R'))
        old = e.view()
        e.press('E', 1)
        v = e.view()
        motion = GuideMotion()
        motion.change(old, v, 1)
        layout = GuideLayout(count=4)
        _, _, w, h = layout.bounds(3840, 2160)

        def draw(at):
            image = QImage(w, h, QImage.Format_ARGB32_Premultiplied)
            image.fill(Qt.transparent)
            with QPainter(image) as painter:
                paint_guide(painter, QRectF(image.rect()), layout, v, '一', 'F8', None, frame=motion.frame(at))
            return image

        settled = draw(1.2)
        title = (26, 58, 304, 72)
        self.assertEqual(settled.copy(*title), draw(1).copy(*title))
        self.assertNotEqual(settled.copy(356, 24, 480, 108), draw(1).copy(356, 24, 480, 108))
        pixels = np.frombuffer(settled.constBits(), dtype=np.uint8).reshape(h, w, 4)
        brightness = [pixels[60:120, x:x + 110, :3].max() for x in range(356, 730, 124)]
        self.assertTrue(all(a > b for a, b in zip(brightness, brightness[1:])))

    def test_4k_default_preserves_game_hud_and_scales_once(self):
        import cv2
        import numpy as np

        from src.coco.guide.vision import FrameReader
        from src.coco.guide.session import GuideSession
        from src.coco.guide.model import parse

        fixture = Path(__file__).resolve().parents[1] / 'tests/images/luhesi_lib_in_cd.png'
        image = QImage(str(fixture)).convertToFormat(QImage.Format_ARGB32)
        self.assertEqual((image.width(), image.height()), (3840, 2160))

        def frame():
            rgba = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(2160, 3840, 4)
            return cv2.cvtColor(rgba, cv2.COLOR_BGRA2BGR)

        expected = FrameReader().read(frame(), 10.1)
        self.assertTrue(expected.fighting)
        session = GuideSession(parse('[循环 A]\n1 A1 A2(第二段出手后切人)\n2 E\n1 A3 A4 Q'), 10)
        session.visual(expected)
        session.input('A', 10.2)
        overlay = GuideOverlay()
        self.addCleanup(overlay.close)
        overlay.display(session.view(), '陆·赫斯', 'F8', expected.concerto, {1: '陆·赫斯', 2: '散华'})
        x, y, width, height = GuideLayout().bounds(image.width(), image.height())
        self.assertEqual((width, height), (736, 212))
        self.assertLess(width * height / (3840 * 2160), .02)
        self.assertGreater(y, .093 * image.height())
        self.assertLess(y + height, .24 * image.height())
        scale = overlay.devicePixelRatioF()
        overlay.resize(round(width / scale), round(height / scale))
        pixmap = overlay.grab()
        self.assertAlmostEqual(pixmap.width(), width, delta=1)
        self.assertAlmostEqual(pixmap.height(), height, delta=1)
        pixmap.setDevicePixelRatio(1)
        painter = QPainter(image)
        painter.drawPixmap(x, y, pixmap)
        painter.end()
        self.assertEqual(FrameReader().read(frame(), 10.1), expected)

    def test_modal_cancel_preserves_existing_settings(self):
        saved = GuideLayout(x=.3, scale=135, count=2)
        self.store.layout = saved

        def dismiss():
            dialog = self.window.findChild(_PlacementDialog)
            dialog.reset.click()
            QApplication.sendEvent(dialog, QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))

        QTimer.singleShot(0, dismiss)
        configure_overlay(self.window, self.store)
        self.assertEqual(GuideStore(self.store.root).layout, saved)

    def test_light_dark_and_narrow_windows(self):
        self.addCleanup(theme.set_theme, theme.mode)
        d = self.dialog()
        for width, height, mode in ((458, 560, Theme.DARK), (960, 680, Theme.LIGHT), (370, 454, Theme.LIGHT)):
            with self.subTest(width=width):
                theme.set_theme(mode)
                self.window.resize(width, height)
                self.app.processEvents()
                self.assertTrue(self.window.rect().contains(d.panel.geometry()))
                for widget in (*d.sliders.values(), d.ok_button, d.cancel_button, d.reset, d.demo):
                    self.assertTrue(d.panel.rect().contains(widget.geometry()))
                self.assertFalse(d.demo.geometry().intersects(d.title_label.geometry()))
                self.assertIn('736 × 212', d.dimensions.text())
                d.demo.click()
                self.assertFalse(d.panel.grab().isNull())
                d.demo.click()
                self.assertTrue(d.preview.rect().contains(d.preview.queue_rect().toRect()))
