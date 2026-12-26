"""Offline UI contracts for the endgame and combat analysis pages."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QEvent
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication
from ok.util.config import Config
from src.coco.gui import EndgameTab as page
from src.coco.gui.CombatAnalysisTab import CombatAnalysisTab
from src.coco.gui.DashboardTab import DashboardTab
from src.coco.endgame.axis_catalog import AxisEntry, SOURCE_WORKSHOP
from src.coco.endgame.wastes_tokens import GOLD_DEFAULT


class TestCombatPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if QFontDatabase.addApplicationFont('C:/Windows/Fonts/msyh.ttc') >= 0:
            cls.addClassCleanup(cls.app.setFont, cls.app.font())
            cls.app.setFont(QFont('Microsoft YaHei UI', 10))

    def close_page(self, tab):
        tab.close()
        tab.deleteLater()
        self.app.sendPostedEvents(tab, QEvent.Type.DeferredDelete)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Config, 'config_folder', str(self.root)))
        self.enterContext(patch('src.coco.recorder.RecorderTab.run_directory', return_value=self.root))

    def test_browsing_a_different_mode_does_not_retarget_stop_or_drop_selection(self):
        book = page.load_book()
        members = ('Hsin', 'Lily', 'Suoming')
        for name in members:
            book.set_used(name)
        book.set_chain('Hsin', 2)
        self.enterContext(patch.multiple(page, load_book=lambda: book, load_effects=lambda: {},
                                         load_resist=lambda: {}, load_features=lambda: {}, load_monsters=lambda: {},
                                         load_titles=lambda _sub: {}, load_gold=lambda: GOLD_DEFAULT))
        tab = page.EndgameTab()
        self.addCleanup(self.close_page, tab)
        running = SimpleNamespace(name='自动深塔', info={'自动深塔': '第 4 层'}, config={},
                                  enabled=True, paused=False, running=True)
        tab.executor = SimpleNamespace(current_task=running, get_task_by_class={page.TowerTask: running}.get)
        tab._load_catalog = lambda: None
        tab.catalog = [AxisEntry(members, SOURCE_WORKSHOP, page.KIND_WHEELCHAIR, name='心锁莉', author='作者',
                                 version='1.3', description='心锁莉轮椅轴，适合深塔和终焉矩阵', workshop_source='coco')]
        tab._replan()
        tab.resize(680, 575)
        tab.show()
        self.app.processEvents()
        self.assertFalse(tab._roster_expanded)
        self.assertTrue(tab.run_stop.isVisible())
        self.assertIn('第 4 层', tab.run_progress.text())
        row = next(i for i, item in enumerate(tab.plan.rows) if isinstance(item, page.TeamPick))
        tab.plan_table.setCurrentCell(row, 0)
        tab.details_button.click()
        self.assertIn('作者', tab.plan_details.text())
        self.assertIn('coco', tab.plan_summary.text())
        self.assertIn('coco', tab._pick_choice(tab.plan.rows[row].candidate).search)
        key = tab.plan.rows[row].key
        with patch('ok.ui.qt.tasks.tasks_page.start_task') as start, patch('ok.ui.qt.tasks.tasks_page.stop_task') as stop:
            for mode in (page.MODE_MATRIX, page.MODE_WASTES, page.MODE_TOWER):
                tab.show_mode(mode)
                self.app.processEvents()
                self.assertTrue(tab.run_stop.isVisible())
                self.assertFalse(any(button.isVisible() for button in tab._mode_buttons.values()))
                self.assertIn('深塔', tab.run_progress.text())
                self.assertLessEqual(tab.view.width(), tab.viewport().width())
            self.assertEqual(tab.plan.rows[tab.plan_table.currentRow()].key, key)
            self.assertTrue(tab.plan_details.isVisible())
            tab.show_mode(page.MODE_MATRIX)
            stop.assert_not_called()
            tab.run_stop.click()
            stop.assert_called_once_with(running)
            running.enabled = False
            tab.run_stop.click()
            self.assertEqual(stop.call_count, 1)
            start.assert_not_called()

    def test_dashboard_distinguishes_recording_ready_paused_and_error(self):
        tab = DashboardTab()
        self.addCleanup(self.close_page, tab)
        tab.executor = SimpleNamespace(paused=False, get_task_by_class_name=lambda _: None)
        recorder = SimpleNamespace(owner=SimpleNamespace(enabled=False), snapshot=lambda: None)
        with patch('src.coco.gui.DashboardTab.recorder_for', return_value=recorder):
            tab.refresh()
            self.assertEqual(tab.status.text(), 'Recorder disabled')
            recorder.owner.enabled = True
            tab.refresh()
            self.assertEqual(tab.status.text(), 'Waiting for combat')
            snapshot = dict(header={'task': 'Trial', 'team': []}, error='', end=None, elapsed=12., active=None,
                            switches=[], switch_delays=[], counts={}, field_times={}, events=[], field=[], logs=[])
            recorder.snapshot = lambda: snapshot
            tab.refresh()
            self.assertEqual(tab.status.text(), 'Recording')
            self.assertEqual(tab.switches.text(), '0')
            self.assertFalse(tab.switches.parentWidget().isHidden())
            self.assertTrue(tab.switch_delay.parentWidget().isHidden())
            self.assertTrue(tab.rotation.parentWidget().isHidden())
            self.assertTrue(tab.logs_card.isHidden())
            self.assertTrue(tab.party_card.isHidden())
            snapshot.update(confirmed_switches=1, switch_delays=[.25])
            tab.refresh()
            self.assertEqual(tab.switch_delay.text(), '250 ms')
            self.assertFalse(tab.switch_delay.parentWidget().isHidden())
            snapshot.update(confirmed_switches=0, switch_delays=[])
            tab.refresh()
            self.assertEqual(tab.switch_delay.text(), '')
            self.assertTrue(tab.switch_delay.parentWidget().isHidden())
            tab.executor.paused = True
            tab.refresh()
            self.assertEqual(tab.status.text(), 'Executor paused')
            snapshot['error'] = 'Cannot save'
            tab.refresh()
            self.assertEqual(tab.status.property('tone'), 'danger')
            self.assertEqual(tab.notice.text(), 'Cannot save')

    def test_event_only_replays_keep_position_filter_and_baseline_when_switching_views(self):
        def write_run(minute):
            folder = self.root / f'20261226_10{minute:02}00_000000'
            folder.mkdir()
            events = [dict(kind='start', t=0, mode='Manual', team=[dict(slot=0, name='Lily')]),
                      dict(kind='input', action='key', key='e', t=1), dict(kind='end', t=5)]
            (folder / 'events.jsonl').write_text('\n'.join(map(json.dumps, events)), encoding='utf-8')
            return folder

        first, second, third = (write_run(i) for i in (1, 2, 3))
        analysis = CombatAnalysisTab()
        self.addCleanup(self.close_page, analysis)
        analysis.resize(680, 575)
        analysis.show()
        self.assertIsNone(analysis.replay)
        analysis.show_replay()
        self.app.processEvents()
        tab = analysis.replay
        self.assertTrue(tab.frame_view.isHidden())
        self.assertTrue(tab.table.isVisible())
        self.assertTrue(tab.timing_tab.isHidden())
        self.assertEqual(tab.folder, third)
        self.assertEqual(tab.baseline.currentData(), second)
        tab.baseline.setCurrentIndex(next(i for i in range(tab.baseline.count()) if tab.baseline.itemData(i) == first))
        tab.event_filter.setCurrentIndex(tab.event_filter.findData('input'))
        tab.table.selectRow(0)
        self.assertEqual(tab.position, 1)
        tab.play.click()
        self.assertTrue(tab.player.isActive())
        tab.page_tabs.set_current('compare')
        self.assertFalse(tab.player.isActive())
        self.assertTrue(tab.playback_panel.isHidden())
        self.assertTrue(tab.comparison_text)
        write_run(4)
        tab.refresh()
        self.assertEqual(tab.folder, third)
        self.assertEqual(tab.baseline.currentData(), first)
        tab.page_tabs.set_current('events')
        tab.play.click()
        analysis.show_dashboard()
        self.assertFalse(tab.player.isActive())
        analysis.show_replay()
        self.assertEqual(tab.folder, third)
        self.assertEqual(tab.position, 1)
        self.assertEqual(tab.event_filter.currentData(), 'input')
        self.assertEqual(tab.baseline.currentData(), first)
