"""Offscreen interaction with the real placement dialog and guide painter."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QEvent, QPoint, QPointF, QTimer, Qt
from PySide6.QtGui import QFontDatabase, QImage, QKeyEvent, QMouseEvent, QPainter
from PySide6.QtWidgets import QApplication, QWidget
from ok.ui.qt.kit.theme import Theme, theme

from src.coco.guide.overlay import GuideLayout, GuideOverlay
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
                for widget in (*d.sliders.values(), d.ok_button, d.cancel_button, d.reset):
                    self.assertTrue(d.panel.rect().contains(widget.geometry()))
                self.assertFalse(d.panel.grab().isNull())
                self.assertTrue(d.preview.rect().contains(d.preview.queue_rect().toRect()))
