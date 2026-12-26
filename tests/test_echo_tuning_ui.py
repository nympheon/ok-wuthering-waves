"""Real ok-script 3.0.34 task detail, temporary settings and synthetic status only."""

import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QAbstractAnimation, QCoreApplication, QEvent, QLocale, QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QComboBox, QWidget
from ok import og
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.theme import theme
from ok.ui.qt.tasks import tasks_page
from ok.util.config import Config

from src.echo_tuning import ui
from src.echo_tuning.policy import STATS, default_rules, solve
from src.task.EnhanceEchoTask import EnhanceEchoTask


ROLLS = (('攻击百分比', 8.6), ('防御', 50), ('暴击', 8.1), ('共鸣技能伤害加成', 9.4), ('暴击伤害', 16.2))


class TuningUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        for name in ('msyh.ttc', 'msyhbd.ttc', 'segoeui.ttf'):
            QFontDatabase.addApplicationFont('C:/Windows/Fonts/' + name)

    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(Config, 'config_folder', folder))
        app = SimpleNamespace(tr=str, locale=QLocale('zh_CN'), start_controller=None)
        self.enterContext(patch.object(og, 'app', app))
        self.executor = Mock(paused=False)
        self.enterContext(patch.object(og, 'executor', self.executor))
        self.window = QWidget()
        self.window.resize(960, 680)
        theme.install(self.window)
        self.window.show()
        self.enterContext(patch.object(og, 'main_window', self.window))
        self.task = EnhanceEchoTask(self.executor, app)
        self.task.log_info = Mock()
        self.task.load_config()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)

    def wait(self, test):
        deadline = time.monotonic() + 4
        while not test() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(test())

    def dialog(self):
        dialog = ui.TuningDialog(self.task, self.window)
        dialog.open()
        self.app.processEvents()
        self.addCleanup(dialog.reject)
        return dialog

    def detail(self):
        self.enterContext(patch.object(tasks_page, 'TaskDetail', tasks_page.TaskDetail))
        self.enterContext(patch.object(tasks_page, 'display_name', tasks_page.display_name))
        ui.install()
        ui.install()
        detail = tasks_page.TaskDetail()
        theme.install(detail)
        detail.resize(316, 490)
        detail.show()
        detail.show_task(self.task, False)
        self.app.processEvents()
        self.addCleanup(detail.deleteLater)
        self.addCleanup(detail.close)
        return detail

    def test_resource_and_farm_status_clear_and_keep_zero_on_narrow_detail(self):
        from src.task.FarmEchoTask import FarmEchoTask
        detail = self.detail()
        task = FarmEchoTask(self.executor, og.app)
        task.load_config()
        task._enabled = task.running = task._paused = True
        task.resource_status = dict(step='体力奖励', target='第 1 次', reason='未确认到账', action='review',
                                    sent=True, last=0, account='账号 2')
        detail.show_task(task, False)
        self.app.processEvents()
        progress = detail.progress
        self.assertTrue(progress.isVisible())
        self.assertIs(detail.pages.currentWidget(), detail.empty_info)
        self.assertIn('已暂停', progress.labels[0].text())
        self.assertIn('0', progress.labels[2].text())
        self.assertIn('只核对结果', progress.labels[3].text())
        self.assertTrue(detail.run_button.isVisible() and detail.stop_button.isVisible())
        self.assertLessEqual(progress.widget().width(), progress.viewport().width())
        task.resource_status = dict(task.resource_status, can_resume=False, reason='未确认原账号，请停止并人工核对结果')
        detail.refresh()
        self.assertFalse(detail.run_button.isVisible())
        self.assertTrue(detail.stop_button.isVisible())
        self.assertEqual('', progress.labels[3].text())
        task._paused = False
        task.info['进度'] = 0
        task.resource_status = None
        task.farm_status = dict(phase='pickup', since=time.monotonic(), completed=4, total=12, echoes=0, uncertain=1)
        detail.refresh()
        self.assertIs(detail.pages.currentWidget(), detail.info_table)
        self.assertIn('已吸收 0', progress.labels[2].text())
        self.assertNotIn('每小时', progress.labels[2].text())
        self.assertNotIn('账号', progress.labels[0].text())
        detail._open_tab('settings')
        self.assertFalse(progress.isVisible())
        detail._open_tab('info')
        task.info_clear()
        detail.refresh()
        self.assertFalse(progress.isVisible())
        detail.show_task(self.task, False)
        self.assertFalse(progress.isVisible())

    def test_actual_config_form_opens_without_exposing_dict_or_writing_on_cancel(self):
        detail = self.detail()
        self.assertEqual(detail.form.config_keys, ['强化目标'])
        self.assertTrue(detail.description_label.isVisible())
        self.assertIn('弃置', detail.description_label.text())
        self.assertEqual(detail.title_label.text(), '批量强化声骸')
        self.assertEqual(tasks_page.display_name(self.task), '批量强化声骸')
        self.assertIn('简体', self.task.name)
        button = detail.form.config_widget_by_key['强化目标'].findChild(Button)
        self.assertTrue(button.isVisible())
        opened = []

        def close_editor():
            dialog = self.window.findChild(ui.TuningDialog)
            opened.append(dialog)
            dialog.minimum.button(2).click()
            dialog.cancel_button.click()

        QTimer.singleShot(0, close_editor)
        button.click()
        self.assertEqual(len(opened), 1)
        self.assertEqual(self.task.tuning_rules(), default_rules())
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertIsNone(self.window.findChild(ui.TuningDialog))

    def test_mutually_exclusive_rules_and_persistence(self):
        dialog = self.dialog()
        self.assertFalse(dialog.findChildren(QComboBox))
        self.assertEqual(tuple(dialog.stats), STATS)
        self.assertEqual(len(dialog.tier_groups['rate'].buttons()), 8)
        self.assertEqual(dialog.rules(), default_rules())
        dialog.stats['暴击'].button(0).click()
        self.assertFalse(dialog.tier_groups['rate'].button(4).isEnabled())
        dialog.mode.button(1).click()
        self.assertFalse(dialog.ok_button.isEnabled())
        self.assertIn('必需', dialog.note.text())
        dialog.accept()
        self.assertTrue(dialog.isVisible())
        dialog.stats['暴击'].button(2).click()
        self.assertTrue(dialog.ok_button.isEnabled())
        dialog.total_slider.setValue(0)
        self.assertFalse(dialog.minus.isEnabled())
        dialog.total_slider.setValue(14)
        self.assertFalse(dialog.plus.isEnabled())
        dialog.minus.click()
        dialog.minimum.button(3).click()
        dialog.pause.click()
        dialog.ok_button.click()
        self.task.load_config()
        rules = self.task.tuning_rules()
        self.assertEqual((rules['mode'], rules['minimum'], rules['total'], rules['pause']), ('sum', 3, 20.4, False))
        again = self.dialog()
        self.assertEqual(again.rules(), rules)
        again.reset.click()
        self.assertEqual(again.rules(), default_rules())
        self.assertEqual(self.task.tuning_rules(), rules)

    def test_invalid_number_of_required_or_eligible_stats_blocks_save(self):
        dialog = self.dialog()
        for name in STATS[:6]:
            dialog.stats[name].button(2).click()
        self.assertFalse(dialog.ok_button.isEnabled())
        dialog.reset.click()
        dialog.minimum.button(5).click()
        dialog.stats[STATS[3]].button(0).click()
        self.assertFalse(dialog.ok_button.isEnabled())
        dialog.stats[STATS[5]].button(1).click()
        self.assertTrue(dialog.ok_button.isEnabled())

    def test_estimate_is_async_and_latest_revision_wins(self):
        started, release = threading.Event(), threading.Event()
        worker_ids = []

        def compute(rules):
            worker_ids.append(threading.get_ident())
            started.set()
            release.wait(2)
            return solve(rules)

        with patch.object(ui, 'solve', side_effect=compute):
            dialog = self.dialog()
            self.wait(started.is_set)
            self.assertTrue(dialog.ok_button.isEnabled())
            dialog.minimum.button(2).click()
            dialog.minimum.button(3).click()
            expected = solve(dialog.rules()).estimate['tuners']
            release.set()
            self.wait(lambda: f'{expected:,.0f}' in dialog.note.text())
        self.assertEqual(len(worker_ids), 2)
        self.assertNotIn(threading.get_ident(), worker_ids)

    def test_narrow_reflow_keeps_values_and_validation_in_chinese(self):
        dialog = self.dialog()
        for w in (1200, 565, 960):
            self.window.resize(w, 680)
            self.app.processEvents()
            self.assertEqual(dialog.rules(), default_rules())
            self.assertLessEqual(dialog.scroll.widget().width(), dialog.scroll.viewport().width())
            self.assertTrue(dialog.panel.rect().contains(dialog.ok_button.geometry()))
        dialog.mode.button(1).click()
        dialog.stats['暴击'].button(1).click()
        self.assertIn('暴击', dialog.note.text())

    def test_task_status_is_observational_and_stops_animation_on_pause_or_hide(self):
        detail = self.detail()
        self.task._enabled = self.task.running = True
        self.task._start_batch()
        detail.refresh()
        self.app.processEvents()
        progress = detail.tuning
        self.assertTrue(progress.isVisible())
        self.assertFalse(detail.description_label.isVisible())
        self.assertTrue(detail.stop_button.isVisible())
        with patch('src.echo_tuning.progress._motion_enabled', return_value=True):
            decision = self.task.policy.decide(ROLLS[:4])
            self.task._publish(decision.action, decision.reason, stage=4, stats=ROLLS[:4], valid=decision.valid,
                               spent_xp=79500, spent_tuners=40)
            progress.refresh()
            self.assertEqual(progress.animation.state(), QAbstractAnimation.State.Running)
        self.assertIn('16.2%', progress.band.reason.text())
        self.assertEqual(progress.cells[4].text(), '0')
        self.assertEqual(progress.cells[5].text(), '79,500')
        self.task._paused = True
        detail.refresh()
        self.assertFalse(progress.timer.isActive())
        self.assertEqual(progress.animation.state(), QAbstractAnimation.State.Stopped)
        self.assertEqual(progress.track.progress, 4.)
        self.task._paused = False
        self.task._publish('ready', '核对标记', stage=5, stats=ROLLS, valid=4)
        detail.refresh()
        self.assertNotIn('锁定', progress.band.headline.text())
        self.assertNotIn('+30', progress.band.next_cost.text())
        self.task._publish('lock', '成功', successes=1)
        detail.refresh()
        self.assertIn('已锁定', progress.band.headline.text())
        detail.tabs.set_current('settings')
        self.assertFalse(progress.timer.isActive())
        self.assertTrue(detail.description_label.isVisible())
        self.executor.next_frame.assert_not_called()
        self.executor.ocr_lib.assert_not_called()

    def test_review_and_reduced_motion_fall_back_to_native_info_for_other_tasks(self):
        self.task._enabled = self.task.running = True
        self.task._start_batch()
        detail = self.detail()
        with patch('src.echo_tuning.progress._motion_enabled', return_value=False):
            self.task._publish('review', '复核读数', stage=1, stats=ROLLS[:1], valid=1)
            detail.refresh()
        self.assertIn('复核', detail.tuning.band.headline.text())
        self.assertEqual(detail.tuning.track.progress, 1.)
        self.assertEqual(detail.tuning.animation.state(), QAbstractAnimation.State.Stopped)
        other = EnhanceEchoTask(self.executor, og.app)
        other.load_config()
        other.name = "Other"
        del other.tuning_status
        other.info['progress'] = 'sample'
        detail.show_task(other, False)
        self.assertEqual(detail.title_label.text(), 'Other')
        detail.tabs.set_current('info')
        detail.refresh()
        self.assertIs(detail.pages.currentWidget(), detail.info_table)
        self.assertEqual(detail.info_table.item(0, 1).text(), 'sample')

    def test_first_crit_in_sum_mode_matches_policy_and_active_batch_keeps_target(self):
        rules = dict(default_rules(), mode='sum')
        self.task.save_tuning_rules(rules)
        self.task._enabled = self.task.running = True
        self.task._start_batch()
        dialog = self.dialog()
        self.assertIn('下批生效', dialog.title_label.text())
        dialog.minimum.button(2).click()
        dialog.ok_button.click()
        self.assertEqual(self.task.tuning_status['rules'], rules)
        detail = self.detail()
        for value, label in ((6.3, '总计不足'), (8.1, '待补齐双暴')):
            stats = (('暴击', value),)
            decision = self.task.policy.decide(stats)
            self.task._publish('ready', decision.reason, stats=stats, stage=1, valid=decision.valid)
            detail.refresh()
            self.assertEqual(detail.tuning.badge.text(), label)
            self.assertEqual(bool(detail.tuning.track.rolls[0][2]), bool(decision.valid))
