import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication
from ok.task.TaskExecutor import TaskExecutor

from src.coco.combat_timing import combat_sleep, precise_wait
from src.coco.recorder import hooks
from src.coco.recorder.diagnostics import analyze_run, comparison_rows
from src.coco.recorder.recording import Recorder
from src.coco.recorder.RecorderTab import AxisRecorderTab
from src.coco.recorder.replay import read_recording
from src.coco.recorder.timing import CombatTiming, timed_task_method, timing_for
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
        frame = hooks._frame(lambda executor: np.zeros((10, 20, 4), np.uint8)[:, :, :3])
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
        runtime = run.ending['timing']['runtime']
        self.assertEqual(runtime['shape'], [10, 20, 3])
        self.assertEqual(runtime['strides'], [80, 4, 1])
        self.assertFalse(runtime['contiguous'])
        self.assertEqual(runtime['opencv_threads'], cv2.getNumThreads())
        self.assertEqual(run.ending['timing']['counts']['frame_noncontiguous'], 1)
        self.assertNotIn('media_copy', ms)

    def test_entry_retains_only_the_successful_check(self):
        owner = self.recorder.owner
        owner.config = {'Record combat timing': True}
        owner.accepts_automatic = lambda task: True
        self.settings['timing'] = True

        @hooks._combat_check
        @timed_task_method('load_chars')
        def check(task, success):
            timing_for(task.executor, task).measure('portrait_scan', .03)
            return success

        with patch.object(hooks, 'recorder_for', return_value=self.recorder), \
                patch.object(hooks, '_observe_interaction_class'), \
                patch.object(hooks._LOCAL, 'input_recorder', None, create=True):
            self.assertFalse(check(self.task, False))
            self.assertIsNone(timing_for(self.executor, self.task))
            self.assertIsNone(self.recorder.run)
            self.assertTrue(check(self.task, True))
        self.recorder.shutdown()
        stats = self.recorder.last.ending['timing']['ms']
        for key in ('load_chars', 'portrait_scan'):
            self.assertEqual(stats[key]['count'], 1)

    def test_switch_phases_use_first_key_and_unfiltered_confirmation(self):
        self.settings['timing'] = True
        run = self.recorder.start(self.task)
        t = run.started
        run.add('field', t, slot=0)
        with patch('src.coco.recorder.timing.monotonic', return_value=t + .15):
            self.task._apply_intro_flags(SimpleNamespace(is_sub_dps=False), SimpleNamespace(index=1), True)
        with patch.object(hooks._LOCAL, 'input_recorder', self.recorder, create=True), \
                patch.object(hooks, 'monotonic', side_effect=[t + .4, t + .42, t + .5, t + .52]):
            send = hooks._input_call('send_key', 'key', lambda device, key: True)
            send(self.executor.interaction, '2')
            send(self.executor.interaction, '2')
        with patch('src.coco.recorder.recording.monotonic', return_value=t + .55):
            run.field(0)  # Same slot, no duplicate field event in the recording.
        run.add('field', t + .6, slot=None)
        run.add('field', t + 4.7, slot=1)
        run.add('input', t + 5, action='key', key='3')
        self.recorder.shutdown()
        timing = run.ending['timing']
        for key, ms in [('switch_prepare', 250), ('switch_send', 20), ('switch_hud', 130),
                        ('switch_target', 4300), ('switch_hidden', 4100), ('switch', 200)]:
            self.assertEqual(timing['ms'][key]['mean'], ms, key)
        self.assertEqual(timing['counts']['switch_slow'], 1)
        self.assertEqual(timing['counts']['switch_retries'], 1)
        self.assertEqual(timing['counts']['switch_unfinished'], 1)
        self.assertFalse(any('returned_at' in event for event in run.events))

    def test_aborted_macro_does_not_assign_its_decision_to_the_next_key(self):
        self.settings['timing'] = True
        run = self.recorder.start(self.task)

        @hooks._switch_call
        def quick_switch(owner, target):
            raise RuntimeError('interrupted')

        with self.assertRaises(RuntimeError):
            quick_switch(SimpleNamespace(task=self.task), SimpleNamespace(index=1))
        run.add('input', action='key', key='2')
        run.field(1)
        run.add('input', action='key', key='3')
        run.add('input', action='key', key='1')
        self.recorder.stop('done')
        result = run.ending['timing']
        self.assertNotIn('switch_prepare', result['ms'])
        self.assertNotIn('switch_send', result['ms'])
        self.assertEqual(result['counts']['switch_unfinished'], 2)

    def test_macro_waits_for_handoff_even_after_a_weak_target_hit(self):
        self.settings['timing'] = True
        run = self.recorder.start(self.task)
        owner = SimpleNamespace(task=self.task)
        target = SimpleNamespace(index=1)
        t = run.started
        run.add('field', t, slot=0)

        @hooks._macro_handoff
        def handoff(owner, from_char, to_char, con_full):
            return True

        @hooks._switch_call
        def switch_into_lib(owner, target, succeeds):
            run.add('input', t + .1, action='key', key='2')
            run.add('field', t + .2, slot=1)
            run.add('input', t + .25, action='key', key='2')
            if succeeds:
                return handoff(owner, None, target, False)
            run.add('field', t + .3, slot=0)
            return False

        with patch.object(hooks, 'monotonic', side_effect=lambda: t + .4), \
                patch('src.coco.recorder.timing.monotonic', side_effect=lambda: t + .05):
            self.assertFalse(switch_into_lib(owner, target, False))
            t += 1
            self.assertTrue(switch_into_lib(owner, target, True))
        stats = run.timing.summary()
        self.assertEqual(stats['counts']['switch_retries'], 2)
        self.assertEqual(stats['counts']['switch_unfinished'], 1)
        self.assertEqual(stats['ms']['switch_target']['count'], 1)
        self.assertEqual(stats['ms']['switch_target']['mean'], 300)

    def test_runtime_lookup_failure_cannot_block_writer_shutdown(self):
        self.settings['timing'] = True
        run = self.recorder.start(self.task)
        run.timing.measure('ocr', .015)
        with patch('src.coco.recorder.recording.runtime_info', side_effect=RuntimeError('device closed')), \
                self.assertLogs('src.coco.recorder.recording', level='WARNING'):
            self.recorder.shutdown()
        self.assertFalse(run.worker.is_alive())
        self.assertEqual(read_recording(run.path)[1]['timing']['ms']['ocr']['mean'], 15)

    def test_media_copy_measures_only_frames_queued_for_writing(self):
        self.settings.update(timing=True, media='Images')
        run = self.recorder.start(self.task)
        image = np.zeros((18, 32, 3), dtype=np.uint8)
        with patch('src.coco.recorder.recording.monotonic', return_value=run.started + 1):
            run.frame(image)
            run.frame(image)
        self.recorder.shutdown()
        self.assertEqual(run.ending['timing']['ms']['media_copy']['count'], 1)
        self.assertIsNone(run.error)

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

    def test_same_switch_in_live_and_replay_with_and_without_timing(self):
        for enabled in (False, True):
            self.settings['timing'] = enabled
            run = self.recorder.start(self.task)
            run.started -= 2
            run.add('field', run.started, slot=0)
            for t in (1., 1.1):
                run.add('input', run.started + t, action='key', key='2')
            run.add('field', run.started + 1.15, slot=None)
            run.add('field', run.started + 1.60, slot=0)
            run.add('field', run.started + 1.70, slot=1)
            self.assertEqual(run.snapshot()['confirmed_switches'], 1)
            self.assertAlmostEqual(run.snapshot()['switch_delays'][0], .25)
            self.recorder.stop('done')
            run.worker.join(timeout=2)
            report = analyze_run(*read_recording(run.path))
            self.assertAlmostEqual(report.switch_average, .25)
            self.assertEqual(report.switches[0].presses, 2)
            self.assertEqual(bool(report.timing), enabled)

    def test_handoff_waits_for_confirmation_even_without_timing(self):
        run = self.recorder.start(self.task)
        run.field(0)
        self.task.chars = [object()] * 3
        read = hooks._field_read(lambda task: (True, 1, 2))

        @hooks._switch_call
        def switch_next_char(task):
            run.add('input', action='key', key='2')
            read(task)
            self.assertEqual(run.snapshot()['confirmed_switches'], 0)
            hooks._handoff(task, 1)

        switch_next_char(self.task)
        self.assertEqual(run.snapshot()['confirmed_switches'], 1)
        self.assertEqual(run.slot, 1)

    def test_frame_request_and_decision_use_only_returned_frame(self):
        stats = CombatTiming()
        frame = np.zeros((1, 1, 3), np.uint8)
        stats.frame_return(None, 1., 1.1)
        stats.frame_return(frame, 1.2, 1.3)
        with patch('src.coco.recorder.timing.monotonic', return_value=1.32):
            stats.decide(1, frame=frame)
            stats.decide(2, frame=frame.copy())
        data = stats.summary()
        self.assertEqual(data['counts']['frame_requests'], 2)
        self.assertEqual(data['counts']['frames_returned'], 1)
        self.assertEqual(data['ms']['frame_decision']['count'], 1)
        self.assertEqual(data['ms']['frame_decision']['mean'], 20)
        self.assertNotIn('source_fps', data['counts'])

    def test_optional_readback_statistics_hidden_on_session_change(self):
        self.settings['timing'] = True
        method = self.executor.device_manager.capture_method = SimpleNamespace()
        method.session = SimpleNamespace(stats=Mock(side_effect=[
            dict(readback_bytes=125, slow_readbacks=1, readback_timeouts=2),
            dict(readback_bytes=80, slow_readbacks=3, readback_timeouts=2)]))
        run = self.recorder.start(self.task)
        run.timing.frame_return(np.zeros((2, 2, 3), np.uint8), 1., 1.1)
        self.recorder.stop('done')
        counts = run.ending['timing']['counts']
        self.assertEqual(counts['last_readback_bytes'], 80)
        self.assertEqual(counts['slow_readbacks'], 2)
        self.assertEqual(counts['readback_timeouts'], 0)
        first = method.session = SimpleNamespace(stats=lambda: dict(readback_timeouts=1))
        run = self.recorder.start(self.task)
        method.session = SimpleNamespace(stats=lambda: dict(readback_timeouts=9))
        self.assertIsNot(first, method.session)
        self.recorder.stop('done')
        self.assertNotIn('readback_timeouts', run.ending['timing']['counts'])

    def test_missing_readbacks_are_not_reported_as_zero(self):
        self.settings['timing'] = True
        values = dict(readback_timeouts=None, readback_bytes=-1, slow_readbacks=3)
        method = self.executor.device_manager.capture_method = SimpleNamespace()
        method.session = SimpleNamespace(stats=lambda: values)
        run = self.recorder.start(self.task)
        values['slow_readbacks'] += 1
        run.timing.frame_return(np.zeros((2, 2, 3), np.uint8), 1., 1.1)
        self.recorder.stop('done')
        counts = run.ending['timing']['counts']
        self.assertNotIn('readback_timeouts', counts)
        self.assertNotIn('last_readback_bytes', counts)
        self.assertEqual(counts['slow_readbacks'], 1)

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
        self.assertNotIn('Macro wait overrun', str(comparison_rows(a, b, str)))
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
        self.assertIs(tab.pages.currentWidget(), tab.timing_page)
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
