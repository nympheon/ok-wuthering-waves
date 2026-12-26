import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication
from ok.task.TaskExecutor import TaskExecutor

from src.coco.combat_timing import combat_sleep, precise_wait
from src.coco.recorder import hooks
from src.coco.recorder.diagnostics import analyze_run, comparison_rows
from src.coco.recorder.recording import Recorder
from src.coco.recorder.RecorderTab import AxisRecorderTab
from src.coco.recorder.replay import read_recording
from src.coco.recorder.timing import CombatTiming, timing_for
from src.task.AutoCombatTask import AutoCombatTask


def make_task():
    executor = TaskExecutor.__new__(TaskExecutor)
    task = AutoCombatTask.__new__(AutoCombatTask)
    executor.thread = threading.current_thread()
    executor.current_task = task
    executor.debug_mode = executor.paused = False
    executor.current_job = executor._exclusive_owner = executor.scene = None
    executor.exit_event = threading.Event()
    executor.device_manager = SimpleNamespace(interaction=SimpleNamespace(should_capture=lambda: True))
    task._executor = executor
    task._enabled = task._in_combat = True
    task.in_sleep_check = task._paused = task._result_seen = False
    task.sleep_check_interval = -1
    task.next_monthly_card_start = 0
    task.name, task.chars = 'Auto Combat', []
    return task


class TestShortWait(unittest.TestCase):
    def setUp(self):
        self.task = make_task()
        self.executor = self.task.executor
        self.now = 10.
        self.slices = []
        self.enterContext(patch('ok.task.TaskExecutor.time', SimpleNamespace(time=lambda: self.now)))
        self.enterContext(patch('src.coco.combat_timing.time', SimpleNamespace(
            perf_counter=lambda: self.now, sleep=self.advance)))

    def advance(self, wait):
        self.slices.append(wait)
        self.now += wait

    def test_short_wait_retains_framework_checks_and_zero_sleep_reset(self):
        self.executor._frame = object()
        self.task.sleep(0)
        self.assertIsNone(self.executor._frame)
        self.task.sleep_check_interval = .4
        self.task.last_sleep_check_time = 0
        self.executor.next_frame = Mock()
        self.task.sleep_check = Mock(side_effect=lambda: self.advance(.003))
        self.assertTrue(self.task.sleep(.020))
        self.task.sleep_check.assert_called_once()
        self.assertAlmostEqual(self.now, 10.020)
        self.assertLessEqual(max(self.slices), .005)
        self.assertNotIn('_wait_for_activity', vars(self.executor))

    def test_cancel_can_interrupt_between_slices_and_restores_override(self):
        wait = self.executor._wait_for_activity = Mock()

        def cancel(wait):
            self.advance(wait)
            self.executor.exit_event.set()

        with patch('src.coco.combat_timing.time.sleep', cancel), self.assertRaises(SystemExit):
            self.task.sleep(.03)
        self.assertEqual(self.slices, [.005])
        self.assertIs(self.executor._wait_for_activity, wait)
        wait.assert_not_called()

    def test_inactive_long_and_versioned_waits_keep_original_method(self):
        original = self.executor._wait_for_activity = Mock(side_effect=self.advance)
        self.task._in_combat = False
        self.task.sleep(.001)
        self.task._in_combat = True
        self.task.sleep(.051)
        self.assertEqual(original.call_count, 2)
        original.side_effect = None
        combat_sleep(self.task, .01, lambda timeout: self.executor._wait_for_activity(timeout, 9))
        original.assert_called_with(.01, 9)
        self.assertIs(self.executor._wait_for_activity, original)

    def test_non_executor_thread_does_not_replace_wait(self):
        original = self.executor._wait_for_activity
        self.executor.thread = None
        combat_sleep(self.task, .003, lambda _: self.assertEqual(original, self.executor._wait_for_activity))

    def test_pause_during_short_wait_yields_to_framework_until_resume(self):
        def pause(seconds):
            self.advance(seconds)
            self.executor.paused = True

        def resume(seconds):
            self.assertEqual(seconds, .1)
            self.advance(seconds)
            self.executor.paused = False

        self.executor._wait_for_activity = resume
        with patch('src.coco.combat_timing.time.sleep', pause):
            self.task.sleep(.02)
        self.assertEqual(self.slices, [.005, .1])
        self.assertIs(self.executor._wait_for_activity, resume)


class TestCombatPerformance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.task = make_task()
        self.executor = self.task.executor
        self.settings = dict(keep=5, keep_media=1, quality='High', media='Off', logs=False, reads=False)
        owner = SimpleNamespace(executor=self.executor, enabled=True, recording_settings=self.settings.copy)
        self.recorder = Recorder(owner, self.root)
        self.addCleanup(self.recorder.shutdown)

    def test_opt_in_and_reset(self):
        first = self.recorder.start(self.task)
        self.assertIsNone(first.timing)
        self.settings['timing'] = True
        self.recorder.stop('done')
        self.assertNotIn('timing', first.ending)
        run = self.recorder.start(self.task)
        self.assertIs(timing_for(self.executor), run.timing)
        run.timing.reuse('frame')
        self.recorder.stop('done')
        self.assertIsNone(timing_for(self.executor))
        new = self.recorder.start(self.task)
        self.assertEqual(new.timing.summary()['reuse']['frame'], 0)
        self.assertEqual(run.ending['timing']['reuse']['frame'], 1)

    def test_hooks_measure_only_own_task_even_with_reads_and_media_off(self):
        self.settings['timing'] = True
        run = self.recorder.start(self.task)
        with patch.object(hooks._LOCAL, 'input_recorder', self.recorder, create=True):
            send = hooks._input_call('send_key', 'key', lambda device, key: key != 'x')
            send(self.executor.interaction, 'e')
            send(self.executor.interaction, 'x')
            send(self.executor.interaction, 'q')
        frame = hooks._frame(lambda executor: object())
        ocr = hooks._read_call('OCR', lambda task: [])
        frame(self.executor)
        ocr(self.task)
        self.task.sleep(.001)
        precise_wait(self.task, .001)
        self.executor.current_task = object()
        frame(self.executor)
        ocr(self.task)
        self.recorder.stop('done')
        ms = run.ending['timing']['ms']
        self.assertEqual(ms['input']['count'], 2)
        for name in ('interval', 'frame', 'ocr', 'combat_elapsed', 'macro_elapsed'):
            self.assertEqual(ms[name]['count'], 1)
        for name in ('combat_requested', 'macro_requested'):
            self.assertEqual(ms[name]['mean'], 1)
        self.assertEqual(run.counts['read'] + run.counts['frame'], 0)

    def test_full_recording_and_replay_agree_after_deque_eviction(self):
        self.settings['timing'] = True
        run = self.recorder.start(self.task)
        run.started -= 5
        for t, slot in [(0, 0), (1, '2'), (1.1, '2'), (1.2, None), (3.2, 0), (3.4, 1)]:
            if isinstance(slot, str):
                run.add('input', run.started + t, action='key', key=slot)
            else:
                run.add('field', run.started + t, slot=slot)
        for _ in range(4010):
            run.add('note', message='test')
        self.recorder.shutdown()
        report = analyze_run(*read_recording(run.path))
        self.assertAlmostEqual(report.switch_total, .4)
        self.assertEqual(report.timing['ms']['switch']['mean'], 400)
        self.assertEqual(report.timing['ms']['interval']['mean'], 100)
        self.assertEqual(report.timing, run.ending['timing'])

    def test_input_spacing_retains_submillisecond_precision(self):
        self.settings['timing'] = True
        run = self.recorder.start(self.task)
        for offset in (.001, .00135):
            run.add('input', run.started + offset, action='key', key='q')
        self.recorder.shutdown()
        self.assertEqual(run.ending['timing']['ms']['interval']['mean'], .35)

    def test_percentiles_and_comparison(self):
        stats = CombatTiming()
        for i in range(1, 101):
            stats.wait('macro', .010, .010 + i / 1000)
        a = analyze_run({}, {'t': 1, 'timing': stats.summary()}, [])
        self.assertEqual(a.timing['ms']['macro_overrun'], dict(
            count=100, mean=50.5, max=100, p50=50, p95=95, p99=99))
        b = analyze_run({}, {'t': 2, 'timing': CombatTiming().summary()}, [])
        self.assertIn(('Macro wait overrun · P95 (ms)', '95.00', '—', '—'), comparison_rows(a, b, str))
        self.assertNotIn('Macro wait', str(comparison_rows(a, analyze_run({}, None, []), str)))

    def test_timing_tab_is_only_visible_with_recorded_statistics(self):
        self.recorder.start(self.task)
        self.recorder.stop('no timing')
        self.settings['timing'] = True
        previous = self.recorder.start(self.task)
        previous.timing.measure('ocr', .012)
        self.recorder.stop('previous')
        run = self.recorder.start(self.task)
        run.timing.measure('ocr', .017)
        self.recorder.shutdown()
        tab = AxisRecorderTab()
        self.addCleanup(tab.close)
        tab.root = self.root
        tab.refresh()
        self.assertFalse(tab.timing_tab.isHidden())
        tab.page_tabs.set_current('timing')
        self.assertIs(tab.pages.currentWidget(), tab.timing_table)
        self.assertEqual(tab.timing_table.item(0, 2).text(), '17.00')
        tab.run_picker.setCurrentIndex(1)
        self.assertEqual(tab.page_tabs.current_key(), 'timing')
        self.assertEqual(tab.timing_table.item(0, 2).text(), '12.00')
        tab.pages.setCurrentIndex(1)
        self.assertIn('OCR · P95 (ms)', tab.comparison_text)
        tab.page_tabs.set_current('timing')
        tab.run_picker.setCurrentIndex(2)
        self.assertTrue(tab.timing_tab.isHidden())
        self.assertEqual(tab.page_tabs.current_key(), 'events')
