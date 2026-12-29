"""手动跟轴页离线检查。真实 Qt 控件和 .axis 文件，替换会连接游戏的控制器。"""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QLineEdit
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.navigation import EXPANDED_WIDTH
from ok.ui.qt.kit.theme import Theme, theme

from src.coco.gui.GuideTab import GuideTab
from src.coco.guide.model import SAMPLE, parse
from src.coco.guide.storage import GuideStore


class OfflineController(QObject):
    status_changed = Signal(str)
    running = False
    resets = 0
    layout = None

    def set_layout(self, layout):
        self.layout = layout

    def start(self, plan, hotkey):
        self.layout_at_start = self.layout
        self.plan, self.hotkey = plan, hotkey
        self.running = True
        self.status_changed.emit('等待游戏前台')

    def reset(self):
        self.resets += 1

    def stop(self):
        self.running = False


class GuideEditorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        path = tempfile.TemporaryDirectory()
        self.addCleanup(path.cleanup)
        self.store = GuideStore(path.name)
        self.controller = OfflineController()
        self.tab = GuideTab(store=self.store, controller=self.controller)
        self.panel = self.tab.panel
        self.editor = self.panel.editor
        self.addCleanup(self.tab.deleteLater)
        self.addCleanup(self.tab.close)
        self.tab.show()
        self.app.processEvents()

    def test_selection_and_edits_preserve_comments_spaces_and_unicode(self):
        source = '# 🎯\n@角色 2 安娜\n[循环 A]\n  2  e（提示🔔）   a*2  Q   # 保留尾注\n\n3 E\n'
        e = self.editor
        e.source.setPlainText(source)
        self.assertEqual(e.preview.count(), 4)
        self.assertIn('安娜', e.preview.item(1).text())
        cursor = e.source.textCursor()
        cursor.setPosition(len(source[:source.index('a*2') + 1].encode('utf-16-le')) // 2)
        e.source.setTextCursor(cursor)
        self.assertEqual(e.preview.currentRow(), 1)
        self.assertEqual(e.count.value(), 2)
        e.count.setValue(4)
        e.note.insert('出手后切人')
        self.assertEqual(e.text, source.replace('a*2', 'A×4(出手后切人)'))
        e.action.setCurrentIndex(e.action.findData('A段'))
        self.assertEqual(e.text, source.replace('a*2', 'A4(出手后切人)'))
        e.preview.setCurrentRow(0)
        selections = e.source.extraSelections()
        self.assertEqual(selections[0].cursor.selectedText(), 'e（提示🔔）')
        self.assertEqual(e.note.text(), '提示🔔')
        self.assertFalse(e.count.isEnabled())

    def test_move_insert_remove_and_undo_with_repeated_actions(self):
        e = self.editor
        source = '[循环]\n1 E E  Q  # 行尾\n2 R\n'
        e.load(source)
        e.preview.setCurrentRow(1)
        e.next.click()
        self.assertEqual(e.text, source.replace('E E  Q', 'E Q  E'))
        self.assertFalse(e.next.isEnabled())
        e.previous.click()
        self.assertEqual(e.text, source)
        e.insert.click()
        self.assertEqual(e.text, source.replace('E E', 'E E A'))
        self.assertEqual(e.preview.currentRow(), 2)
        e.action.setCurrentIndex(e.action.findData('闪'))
        self.assertIn('E E 闪  Q', e.text)
        e.source.undo()
        self.assertIn('E E A  Q', e.text)
        e.preview.setCurrentRow(2)
        e.remove.click()
        self.assertEqual(e.text, source)
        e.preview.setCurrentRow(3)
        self.assertFalse(e.remove.isEnabled())
        self.assertFalse(e.previous.isEnabled())

    def test_invalid_code_cannot_run_or_replace_saved_file(self):
        self.store.save('本地', SAMPLE)
        self.panel.reload.click()
        self.editor.source.setPlainText('[循环]\n1 ???')
        self.assertIn('第 2 行', self.editor.validation.text())
        self.assertFalse(self.editor.controls.isEnabled())
        self.assertEqual(self.editor.preview.count(), 0)
        for button in (self.panel.on_switch, self.panel.copy, self.panel.save):
            self.assertFalse(button.isEnabled())
            button.click()
        self.assertFalse(self.controller.running)
        self.assertEqual(self.store.load('本地'), SAMPLE)
        self.editor.source.setPlainText('[循环]\n1 长E')
        self.assertTrue(self.panel.on_switch.isEnabled())
        self.assertTrue(self.panel.save.isEnabled())

    def test_library_create_copy_switch_save_and_confirm_delete(self):
        p = self.panel
        self.assertEqual(self.store.names(), [])
        self.assertEqual(self.editor.text, SAMPLE)

        def name_dialog():
            dialog = p.window().findChild(Dialog)
            dialog.findChild(QLineEdit).setText('队伍甲')
            dialog.accept()

        QTimer.singleShot(0, name_dialog)
        p.new.click()
        self.assertEqual(self.store.names(), ['队伍甲'])
        first = self.editor.text
        self.editor.source.setPlainText('[循环]\n3 跳 闪')
        with patch.object(p, '_ask_name', return_value='队伍乙'):
            p.copy.click()
        self.assertEqual(GuideStore(self.store.root).selected, '队伍乙')
        self.assertEqual(self.store.load('队伍甲'), first)
        self.assertEqual(self.store.load('队伍乙'), self.editor.text)
        self.editor.note.setFocus()
        self.app.processEvents()
        self.editor.note.setText('注意方向')
        p.shortcut.activated.emit()
        self.assertIn('跳(注意方向)', self.store.load('队伍乙'))
        self.editor.source.setPlainText(SAMPLE)
        with patch.object(p, '_confirm', return_value=False):
            p.files.setCurrentText('队伍甲')
            self.assertEqual(p.files.currentText(), '队伍乙')
            self.assertEqual(self.editor.text, SAMPLE)
            p.delete.click()
        self.assertEqual(len(self.store.names()), 2)
        with patch.object(p, '_confirm', return_value=True):
            p.delete.click()
            self.assertEqual(self.editor.text, first)
            p.delete.click()
        self.assertEqual(self.store.names(), [])
        self.assertEqual(self.editor.text, SAMPLE)
        self.assertFalse(p.delete.isEnabled())

    def test_external_editor_conflict_keeps_both_versions_on_cancel(self):
        p = self.panel
        self.store.save('外部轴', SAMPLE)
        p.reload.click()
        self.editor.source.setPlainText('[循环]\n1 Q')
        self.store.save('外部轴', '[循环]\n2 E')
        with patch.object(p, '_confirm', return_value=False) as ask:
            p.save.click()
            ask.assert_called_once()
        self.assertEqual(self.store.load('外部轴'), '[循环]\n2 E')
        self.assertEqual(self.editor.text, '[循环]\n1 Q')
        with patch.object(p, '_confirm', return_value=True):
            p.reload.click()
        self.assertEqual(self.editor.text, '[循环]\n2 E')

    def test_start_uses_draft_locks_edits_and_stops_on_close(self):
        p = self.panel
        self.assertEqual(self.tab.name, '手动跟轴')
        self.assertFalse(self.tab.icon.isNull())
        self.assertEqual(p.hotkey.currentText(), 'F8')
        p.hotkey.setCurrentText('F6')
        self.assertEqual(GuideStore(self.store.root).hotkey, 'F6')
        self.editor.source.setPlainText('[循环 A]\n3 长R')
        p.on_switch.click()
        self.assertEqual(self.controller.plan, parse(self.editor.text))
        self.assertEqual(self.controller.hotkey, 'F6')
        self.assertTrue(p.on_switch.isChecked())
        self.assertFalse(p.hotkey.isEnabled())
        self.assertFalse(self.editor.source.isEnabled())
        self.assertEqual(p.status.text(), '等待游戏前台')
        p.reset.click()
        self.assertEqual(self.controller.resets, 1)
        p.on_switch.click()
        self.assertFalse(self.controller.running)
        self.assertTrue(self.editor.source.isEnabled())
        p.on_switch.click()
        self.tab.close()
        self.assertFalse(self.controller.running)

    def test_overlay_button_applies_saved_layout_without_restarting(self):
        from src.coco.guide.overlay import GuideLayout
        from src.coco.guide.placement import _PlacementDialog

        p = self.panel
        before = GuideLayout(x=.1, y=.7, scale=80, opacity=60, count=2)
        self.store.layout = before
        p.on_switch.click()
        self.assertEqual(self.controller.layout_at_start, before)
        self.assertTrue(p.overlay_button.isEnabled())
        after = GuideLayout(x=.1, y=.7, scale=125, opacity=75, count=4)

        def configure():
            dialog = self.tab.findChild(_PlacementDialog)
            dialog.sliders['scale'].setValue(125)
            dialog.sliders['opacity'].setValue(75)
            dialog.sliders['count'].setValue(4)
            dialog.accept()

        QTimer.singleShot(0, configure)
        p.overlay_button.click()
        self.assertEqual(self.controller.layout, after)
        self.assertEqual(self.controller.layout_at_start, before)
        self.assertTrue(self.controller.running)
        self.assertEqual(self.controller.resets, 0)
        p.on_switch.click()
        self.assertTrue(p.overlay_button.isEnabled())
        self.assertEqual(GuideStore(self.store.root).layout, after)

    def test_dragged_position_survives_panel_hotkey_change(self):
        from src.coco.guide import controller
        from src.coco.guide.overlay import GuideLayout

        tab = GuideTab(store=self.store)
        self.addCleanup(tab.deleteLater)
        self.addCleanup(tab.close)
        with patch.object(controller, '_automation', return_value=SimpleNamespace(key_config={})), \
                patch.object(controller, 'PhysicalControls'), patch.object(controller, 'Vision'):
            tab.panel.on_switch.click()
            moved = GuideLayout(x=.74, y=.81)
            tab.panel.controller._overlay.moved.emit(moved)
            tab.panel.on_switch.click()
        tab.panel.hotkey.setCurrentText('F6')
        saved = GuideStore(self.store.root)
        self.assertEqual(saved.layout, moved)
        self.assertEqual(saved.hotkey, 'F6')

    def test_registered_guide_refuses_auto_combat_before_attaching(self):
        from config import config
        from ok.util.clazz import init_class_by_name
        from src.coco.guide import controller

        spec, = (spec for spec in config['custom_tabs'] if spec[1] == 'GuideTab')
        executor = SimpleNamespace(get_task_by_class_name=lambda _: SimpleNamespace(enabled=True))
        with patch('src.coco.gui.GuideTab.GuideStore', return_value=self.store), \
                patch.object(controller, 'og', SimpleNamespace(executor=executor)), \
                patch.object(controller, 'PhysicalControls') as controls, patch.object(controller, 'Vision') as vision:
            tab = init_class_by_name(*spec)
            self.addCleanup(tab.deleteLater)
            self.addCleanup(tab.close)
            tab.panel.on_switch.click()
            controls.assert_not_called()
            vision.assert_not_called()
            self.assertIn('自动战斗', tab.panel.status.text())
            self.assertFalse(tab.panel.on_switch.isChecked())
            self.assertFalse(tab.panel.reset.isEnabled())
            self.assertTrue(tab.panel.editor.source.isEnabled())

    def test_editor_fits_expanded_sidebar_in_both_themes(self):
        self.addCleanup(theme.set_theme, theme.mode)
        self.store.save('很长的队伍名称' * 10, SAMPLE)
        self.panel.reload.click()
        for mode in (Theme.LIGHT, Theme.DARK):
            theme.set_theme(mode)
            for width, source in ((960 - EXPANDED_WIDTH, SAMPLE), (590, '[循环]\n1 ' + 'Z' * 500)):
                with self.subTest(mode=mode, width=width):
                    self.tab.resize(width, 600)
                    self.editor.source.setPlainText(source)
                    self.app.processEvents()
                    self.app.processEvents()
                    self.assertLessEqual(self.tab.view.width(), self.tab.viewport().width())
                    label = self.editor.validation
                    self.assertGreaterEqual(label.height(), label.fontMetrics().lineSpacing())
                    for control in (self.panel.overlay_button, self.panel.save, self.editor.note, self.editor.remove):
                        self.assertTrue(control.parentWidget().rect().contains(control.geometry()))
