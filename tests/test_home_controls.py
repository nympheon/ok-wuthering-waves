"""Exercise the real home widgets without connecting to the game."""

import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from src.coco.gui import HomeTab as home


class HomeControlsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.auto = SimpleNamespace(enabled=True, config={k: False for k, _, _ in home.COMBAT_OPTIONS})
        self.tasks = {'AutoCombatTask': self.auto}
        for name, _, _ in home.QUICK_TASKS.values():
            self.tasks[name] = SimpleNamespace(
                enabled=False, paused=False, running=False, config={}, info={},
                CONFIG_ONLY='only', CONFIG_REHEARSAL='rehearsal', CONFIG_SUB='sub', CONFIG_MAX='max',
            )
        self.basic = {home.KEY_BAR_SHOW: False}
        self.window = Mock(setting_tab=None, settings_page=None)
        self.window.tasks_page.detail.task = self.auto
        executor = SimpleNamespace(current_task=None, get_task_by_class_name=self.tasks.get,
                                   global_config=SimpleNamespace(get_config=lambda _: self.basic))
        self.enterContext(patch.object(home.og, 'main_window', self.window))
        self.enterContext(patch.object(home.og, 'executor', executor))
        self.enterContext(patch.object(home.og, 'my_app', SimpleNamespace(key_bar=None)))
        self.enterContext(patch.object(home, 'load_settings', return_value={}))
        self.enterContext(patch('src.coco.gui.MatrixAidDialog.load_settings', return_value={}))
        self.enterContext(patch.object(home, 'load_last_runs', return_value={}))
        self.enterContext(patch.object(home, 'get_ocr_backend_status', return_value={'ready': False}))
        self.tab = home.HomeTab()
        self.tab.resize(984, 700)
        self.tab.show()
        self.addCleanup(self.tab.deleteLater)
        self.addCleanup(self.tab.close)
        self.app.processEvents()

    def test_options_sync_both_ways_without_changing_farm_or_trigger(self):
        controls = self.tab.options.switches
        form = self.window.tasks_page.detail.form
        self.assertEqual(len(controls), 4)
        for key, switch in controls.items():
            switch.click()
            self.assertTrue(self.auto.config[key])
            self.auto.config[key] = False
            self.tab.refresh()
            self.assertFalse(switch.isChecked())
        self.assertEqual(form.update_config.call_count, 4)
        self.assertEqual(self.tasks['FarmEchoTask'].config, {})
        self.auto.enabled = False
        self.tab.refresh()
        self.tab.key_bar_toggle.click()
        self.assertTrue(self.basic[home.KEY_BAR_SHOW])
        self.basic[home.KEY_BAR_SHOW] = False
        self.tab.refresh()
        self.assertFalse(self.tab.key_bar_toggle.isChecked())
        self.assertFalse(self.auto.enabled)

    def test_each_row_targets_its_own_task_and_preserves_progress(self):
        self.tasks['DailyTask'].info['current_stamina'] = 125
        self.tasks['FarmEchoTask'].info['Echo Count'] = 31
        self.tab.refresh()
        self.assertIn('125', self.tab.task_rows[home.DAILY_MODE].details.text())
        self.assertIn('31', self.tab.task_rows[home.FARM_MODE].details.text())
        with patch.object(home, 'start_task') as start, patch.object(home, 'stop_task') as stop:
            for mode, (name, title, _) in home.QUICK_TASKS.items():
                row = self.tab.task_rows[mode]
                self.assertEqual(row.title.text(), self.tab.tr(title))
                task = self.tasks[name]
                row.button.click()
                start.assert_called_once_with(task, self.tab)
                start.reset_mock()
                task.enabled = task.running = True
                self.tab.refresh()
                self.assertEqual(row.button.text(), self.tab.tr('Stop'))
                row.button.click()
                stop.assert_called_once_with(task)
                stop.reset_mock()
                task.paused = True
                self.tab.refresh()
                self.assertEqual(row.button.text(), self.tab.tr('Resume'))
                task.enabled = task.running = task.paused = False

    def test_open_workshop_from_snapshot_without_requesting_frames(self):
        tab = self.window.findChild.return_value
        team = ('Hiyuki', 'Lucilla', 'Suisui')
        self.auto.next_frame = Mock(side_effect=AssertionError('unexpected capture'))
        for names, expected in ((team, team), (team[:2], None), (team[:2] + ('BaseChar',), None),
                                (team[:2] + ('Hiyuki',), None), ((), None)):
            self.auto.chars = [type(name, (), {'index': i})() for i, name in enumerate(names)]
            self.tab.refresh()
            self.tab.workshop.click()
            tab.open_workshop_for_team.assert_called_once_with(expected)
            tab.open_workshop_for_team.reset_mock()
        self.auto.next_frame.assert_not_called()
        self.window.switch_to.assert_not_called()

    def test_matrix_progress_never_renders_candidate_data(self):
        task = self.tasks['MatrixTask']
        task.enabled = task.running = True
        task.planned = {1: 'private candidate data'}
        task.results = [('1', 'team', '打完', '')]
        self.tab.refresh()
        details = self.tab.task_rows[home.MODE_MATRIX].details.text()
        self.assertIn(self.tab.tr('Progress {count}').format(count=1), details)
        self.assertNotIn('candidate', details)

    def test_loaded_registry_hides_only_missing_rows_and_restores_them(self):
        executor = home.og.executor
        task = self.tasks.pop('FarmEchoTask')
        self.tab.refresh()
        row = self.tab.task_rows[home.FARM_MODE]
        self.assertFalse(row.isHidden())
        executor.onetime_tasks = list(self.tasks.values())
        self.tab.refresh()
        self.assertTrue(row.isHidden())
        self.assertTrue(self.tab.dividers[home.FARM_MODE].isHidden())
        self.assertTrue(self.tab.portraits.isHidden())
        self.assertFalse(self.tab.workshop.isHidden())
        self.tasks['FarmEchoTask'] = task
        self.tab.refresh_after_restore(set())
        self.assertFalse(row.isHidden())
        self.assertFalse(self.tab.dividers[home.FARM_MODE].isHidden())

    def test_default_code_without_date_keeps_native_and_hides_missing_alternative(self):
        from src.coco.gui import DefaultCharacterTab as defaults
        with patch.object(defaults, 'source_preferences', return_value={}):
            tab = defaults.DefaultCharacterTab()
        self.addCleanup(tab.deleteLater)
        name = tab._selected
        tab.native_versions = {}
        tab.versions = {defaults.COCO: {}}
        tab._update_details()
        date, native = tab.cards[defaults.NATIVE]
        other_date, other = tab.cards[defaults.COCO]
        self.assertTrue(date.isHidden())
        self.assertFalse(native.parentWidget().isHidden())
        self.assertTrue(other.parentWidget().isHidden())
        tab.choices = {name: defaults.COCO}
        tab._update_details()
        self.assertFalse(other.parentWidget().isHidden())
        self.assertTrue(other_date.text())
        self.assertTrue(native.isEnabled())
        tab.choices.clear()
        tab._update_details()
        self.assertEqual('', other_date.text())

    def test_resizing_preserves_widgets_and_settings(self):
        controls = self.tab.options.switches.copy()
        form = self.window.tasks_page.detail.form
        for width in (744, 984, 1270, 744):
            self.tab.resize(width, 580)
            self.app.processEvents()
            # Reflow posts a second layout request to the scroll area's content.
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()
            self.assertEqual(self.tab.options.switches, controls)
            self.assertLessEqual(self.tab.view.width(), self.tab.viewport().width())
            for row in self.tab.task_rows.values():
                self.assertTrue(row.isVisible())
                self.assertGreaterEqual(row.button.width(), row.button.minimumSizeHint().width())
        form.update_config.assert_not_called()
        self.tab.hide()
        self.assertFalse(self.tab.timer.isActive())
