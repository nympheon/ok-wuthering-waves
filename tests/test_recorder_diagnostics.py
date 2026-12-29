import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import cv2
import numpy as np
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from src.coco.recorder import hooks
from src.coco.recorder.diagnostics import analyze_run, comparison_rows, diagnostic_text
from src.coco.recorder.RecorderTab import AxisRecorderTab, FrameView
from src.coco.recorder.recording import Recording
from src.coco.recorder.replay import read_recording


NAMES = ('Augusta', 'Iuno', 'Shorekeeper')


def header(names=NAMES, **meta):
    return dict(kind='start', t=0, team=[dict(slot=i, name=n) for i, n in enumerate(names)], **meta)


def field(t, slot):
    return dict(kind='field', t=t, slot=slot)


def key(t, key, source='', action='key'):
    return dict(kind='input', t=t, key=key, action=action, source=source)


class TestRecorderDiagnostics(unittest.TestCase):
    def test_legacy_recorder_config_only_keeps_automatic_recording_enabled(self):
        from ok.util.config import Config
        from src.coco.recorder.AxisRecorder import AxisRecorderTask

        for mode, enabled in (('Manual', True), ('Manual', False), ('Automatic', True), ('Automatic', False)):
            with self.subTest(mode=mode, enabled=enabled), tempfile.TemporaryDirectory() as tmp, \
                    patch.object(Config, 'config_folder', tmp), \
                    patch('src.coco.recorder.AxisRecorder.install_hooks') as install:
                legacy = {'Recording mode': mode, 'Manual recording hotkey': 'F8',
                          'Start manual recording on enemy': True, 'Manual idle seconds': 8}
                path = Path(tmp) / 'AxisRecorderTask.json'
                path.write_text(json.dumps({**legacy, '_enabled': enabled, 'Combat recording quality': 'Original'}))
                executor = Mock(trigger_tasks=[])
                task = AxisRecorderTask(executor=executor, app=None)
                task.after_init()
                self.addCleanup(task.on_destroy)
                saved = json.loads(path.read_text(encoding='utf-8'))
                expected = enabled and mode == 'Automatic'
                self.assertEqual(task.enabled, expected)
                self.assertEqual(saved['_enabled'], expected)
                self.assertEqual(install.called, expected)
                self.assertFalse(legacy.keys() & saved.keys())
                self.assertEqual(task.recording_settings()['quality'], 'Original')
                self.assertFalse(task.recording_settings()['timing'])
                task.config['Record combat timing'] = True
                self.assertTrue(task.recording_settings()['timing'])
                self.assertFalse(task.should_trigger())
                self.assertEqual(task.trigger_interval, 0)

    def test_recorder_replaced_in_place_by_task_reload(self):
        class AxisRecorderTask:
            def __init__(self):
                self.recorder = object()

        old, new = AxisRecorderTask(), AxisRecorderTask()
        executor = SimpleNamespace(trigger_tasks=[old])
        self.assertIs(hooks.recorder_for(executor), old.recorder)
        executor.trigger_tasks[:] = [new]
        self.assertIs(hooks.recorder_for(executor), new.recorder)
        executor.trigger_tasks[:] = [object(), new]
        self.assertIs(hooks.recorder_for(executor), new.recorder)
        executor.trigger_tasks.clear()
        self.assertIsNone(hooks.recorder_for(executor))

    def test_switch_before_first_portrait(self):
        report = analyze_run(header(), dict(t=2), [key(0.1, '2'), field(0.3, 1)])
        self.assertIn('Unknown → Iuno', diagnostic_text(report, str))

    def test_late_combat_end_cannot_stop_next_run(self):
        from src.coco.recorder.recording import Recorder
        owner = SimpleNamespace(enabled=True, executor=SimpleNamespace())
        recorder = Recorder(owner)
        owner.executor._axis_recording = recorder
        task = SimpleNamespace(executor=owner.executor)
        recorder.run = SimpleNamespace(task=task)
        next_run = SimpleNamespace(task=task, close=Mock())

        @hooks._combat_end
        def end(_task):
            recorder.run = next_run

        end(task)
        next_run.close.assert_not_called()
        self.assertIs(recorder.run, next_run)

    def test_switch_latency_counts_visible_retries_and_excludes_hidden_intervals(self):
        events = [
            field(0, 2), key(0.5, '3'), key(1, '1'), key(1.1, '1', action='key down'),
            field(1.2, None), key(3.1, '1'), key(6.1, '1'), field(7.2, 2),
            field(7.4, 0), key(8, '2'), field(13, 1),
        ]
        report = analyze_run(header(), dict(t=15), events)
        self.assertEqual(len(report.switches), 1)
        switch = report.switches[0]
        self.assertEqual((switch.before, switch.after, switch.presses), (2, 0, 2))
        self.assertAlmostEqual(switch.duration, 0.4)
        self.assertAlmostEqual(report.on_field[2], 1.4)
        self.assertEqual(report.entries[2], [0])

    def test_retry_after_four_visible_seconds_does_not_reset_first_press(self):
        events = [field(0, 0), key(1, '2'), key(5.1, '2'), field(5.2, 1)]
        self.assertEqual(analyze_run(header(), dict(t=6), events).switches, [])

    def test_automated_f_source_and_cluster_overlap_ignore_pickup_release_and_manual_keys(self):
        events = [
            field(0, 0), key(1, '2'), field(1.25, 1),
            key(1.3, 'F', 'CombatCheck.py:116 f_break'), key(1.4, 'f', 'BaseChar.py:1054 f_break'),
            key(1.5, 'f', 'BaseWWTask.py:593 pick_up'), key(1.6, 'f'),
            key(1.7, 'f', 'CombatCheck.py:116 f_break', 'key up'), key(2.2, 'f', 'macrokit.py:1415 break_press'),
            dict(kind='log', t=3, level='WARNING'), dict(kind='log', t=4, level='CRITICAL'),
        ]
        report = analyze_run(header(), None, events)
        self.assertEqual(report.duration, 4)
        self.assertEqual((report.f_count, report.f_switch_count), (3, 2))
        self.assertAlmostEqual(report.f_seconds, 0.34)
        self.assertAlmostEqual(report.f_switch_seconds, 0.22)
        self.assertEqual((report.warnings, report.errors), (1, 1))

    def test_comparison_matches_rotation_anchor_by_name_across_slot_changes(self):
        base = analyze_run(header(), dict(t=11), [
            field(0, 1), field(1, 0), field(5, 1), field(7, 2), field(10, 1),
        ])
        current = analyze_run(header(('Iuno', 'Augusta', 'Shorekeeper')), dict(t=10), [
            field(0, 0), field(2, 2), field(3, 0), field(5, 1), field(7, 0),
        ])
        rows = {label: values for label, *values in comparison_rows(base, current, str)}
        self.assertEqual(rows['Complete rotations'], ['2', '2', '+0'])
        self.assertEqual(rows['Median rotation (s)'], ['5.00', '3.50', '-1.50'])
        self.assertEqual(rows['On field · Augusta'], ['4.0 s / 1 entries', '2.0 s / 1 entries', '-2.0 s / +0 entries'])
        self.assertEqual(rows['Rotation anchor'], ['Iuno', 'Iuno', ''])

    def test_automation_hook_records_actual_f_break_caller(self):
        from src.combat.CombatCheck import CombatCheck

        emitter = SimpleNamespace()
        def send_key(self, key, **kwargs):
            return True
        send = hooks._input_call('send_key', 'key', send_key)
        task = SimpleNamespace(can_break=True, send_key=lambda key, **kwargs: send(emitter, key), click=Mock())
        run = SimpleNamespace(scheduled_task=task)
        recorder = SimpleNamespace(executor=SimpleNamespace(current_task=task, interaction=emitter),
                                   run=run, event=Mock())
        # Simulate a single execution-loop iteration without waiting or sending input.
        ticks = iter((0, 0.1))
        with patch.object(hooks._LOCAL, 'input_recorder', recorder, create=True), \
                patch('src.combat.CombatCheck.time') as clock:
            clock.time.side_effect = lambda: next(ticks, 6)
            CombatCheck.f_break(task)
        source = recorder.event.call_args.kwargs['source']
        self.assertRegex(source, r'CombatCheck\.py:\d+ f_break$')

    def test_team_version_written_only_when_team_code_loaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            from ok.util.config import Config
            from src.char.CustomCharLoader import get_custom_team_folder

            settings = dict(media='Off', quality='High')
            with patch.object(Config, 'config_folder', tmp):
                team_dir = get_custom_team_folder(NAMES, create=True)
                (team_dir / 'team.json').write_text('{"name":"Test team","version":"1.2"}', encoding='utf-8')
                members = []
                for i, name in enumerate(NAMES):
                    member = type(name, (), {})()
                    member.index = i
                    members.append(member)
                task = SimpleNamespace(chars=members, name='Auto Combat')
                first = Recording(Path(tmp), task, task, settings).header
                self.assertEqual(first['mode'], 'Automatic')
                self.assertNotIn('team_ver', first)
                type(members[0]).__module__ = 'ok_ww_team_example'
                self.assertEqual(Recording(Path(tmp), task, task, settings).header['team_ver'], '1.2')


class TestRecorderComparisonPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_zoom_reset_ends_drag(self):
        view = FrameView()
        view.set_zoom(2)
        view.drag = Mock()
        view.set_zoom(1)
        self.assertIsNone(view.drag)
        view.deleteLater()

    def write_run(self, root, minute, names=NAMES, duration=10, **meta):
        folder = root / f'20261129_10{minute:02}00_000000'
        folder.mkdir(exist_ok=True)
        events = [header(names, **meta), field(0, 0), key(1, '2'), field(1.25, 1),
                  dict(kind='end', t=duration, reason='Combat ended')]
        (folder / 'events.jsonl').write_text('\n'.join(map(json.dumps, events)), encoding='utf-8')
        return folder

    def test_legacy_manual_run_remains_readable_and_comparable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            automatic = self.write_run(root, 5, mode='Automatic', task='Auto Combat')
            legacy = self.write_run(root, 10, mode='Manual', task='Manual combat')
            tab = AxisRecorderTab()
            self.addCleanup(tab.close)
            tab.root = root
            tab.refresh()
            self.assertEqual(tab.folder, legacy)
            self.assertEqual(tab.baseline.currentData(), automatic)
            self.assertEqual(len(tab.report.switches), 1)
            tab.pages.setCurrentIndex(1)
            self.assertTrue(tab.comparison_text)

    def test_image_replay_prefetch_follows_latest_seek_and_drops_hidden_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            baseline = self.write_run(root, 5)
            folder = self.write_run(root, 10)
            image = QImage(32, 32, QImage.Format.Format_BGR888)
            events = [header()]
            for index in range(10):
                name = f'frame_{index:06}.jpg'
                image.fill(index * 20)
                self.assertTrue(image.save(str(folder / name)))
                events.append(dict(kind='frame', t=index, file=name))
            events.append(dict(kind='end', t=10))
            (folder / 'events.jsonl').write_text('\n'.join(map(json.dumps, events)), encoding='utf-8')
            tab = AxisRecorderTab()
            tab.root = root
            tab.show()
            try:
                self.assertEqual(tab.baseline.currentData(), baseline)
                self.assertFalse(tab.frame_view.image.isNull())
                # Leave the first completion queued while repeatedly moving the slider.
                for index in range(2, 9):
                    tab._seek(index)
                self.assertTrue(tab._prefetch_pool.waitForDone(3000))
                self.app.processEvents()
                self.assertNotIn(1, tab._frame_cache)
                tab.hide()
                self.assertTrue(tab._prefetch_pool.waitForDone(3000))
                self.app.processEvents()
                self.assertFalse(tab._frame_cache)
                self.assertEqual(tab._frame_cache_bytes, 0)
                tab.show()
                for _ in range(4):
                    self.assertTrue(tab._prefetch_pool.waitForDone(3000))
                    self.app.processEvents()
                self.assertIn(9, tab._frame_cache)
                self.assertFalse(tab._frame_cache[9].isNull())
            finally:
                tab.close()

    def test_video_replay_keeps_one_capture_cursor_and_reuses_cached_frame(self):
        capture = Mock()
        capture.isOpened.return_value = True
        capture.read.side_effect = [(True, np.full((32, 32, 3), value, np.uint8)) for value in (0, 255)]
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(cv2, 'VideoCapture', return_value=capture, create=True) as open_video, \
                patch.object(cv2, 'CAP_PROP_POS_FRAMES', 1, create=True):
            folder = self.write_run(Path(tmp), 10)
            (folder / 'video.mp4').touch()
            events = [header(), dict(kind='frame', t=0, index=0), dict(kind='frame', t=0.5, index=1),
                      dict(kind='end', t=1)]
            (folder / 'events.jsonl').write_text('\n'.join(map(json.dumps, events)), encoding='utf-8')
            tab = AxisRecorderTab()
            tab.root = Path(tmp)
            try:
                tab.refresh()
                self.assertFalse(tab.frame_view.image.isNull())
                tab._seek(0.5)
                self.assertGreater(tab.frame_view.image.pixelColor(0, 0).red(), 200)
                tab._seek(0)
                self.assertLess(tab.frame_view.image.pixelColor(0, 0).red(), 10)
                self.assertEqual(tab.media.video_index, 1)
                self.assertIsNone(tab._prefetching)
                open_video.assert_called_once()
                self.assertEqual(capture.read.call_count, 2)
            finally:
                tab._reset()
                tab.close()
            capture.release.assert_called_once()

    def record_video(self, root):
        settings = dict(media='Video', quality='Standard', keep=5, keep_media=5)
        task = SimpleNamespace(name='Auto Combat', chars=[])
        run = Recording(root, task, task, settings)
        with patch('src.coco.recorder.recording.monotonic', side_effect=[run.started + i for i in range(5)]):
            for level in (0, 80, 160, 240):
                run.frame(np.full((48, 64, 3), level, np.uint8))
            run.close('Combat ended')
        run._write()
        self.assertIsNone(run.error)
        return run.path

    @unittest.skipUnless(shutil.which('ffmpeg'), 'Requires local FFmpeg')
    def test_ffmpeg_record_replay_seek_and_close(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(cv2, 'VideoWriter', None, create=True), \
                patch.object(cv2, 'VideoCapture', None, create=True), \
                patch('src.coco.recorder.RecorderTab.REPLAY_FRAME_CACHE_LIMIT', 1):
            folder = self.record_video(Path(tmp))
            self.assertGreater((folder / 'video.mp4').stat().st_size, 0)
            tab = AxisRecorderTab()
            tab.root = Path(tmp)
            try:
                tab.refresh()
                decoder = tab.media.capture.process
                for i, level in enumerate((0, 80, 160, 240)):
                    tab._seek(i)
                    self.assertIs(tab.media.capture.process, decoder)
                    self.assertFalse(tab.frame_view.image.isNull())
                    self.assertAlmostEqual(tab.frame_view.image.pixelColor(0, 0).red(), level, delta=6)
                tab._seek(1)
                self.assertIsNotNone(decoder.poll())
                self.assertAlmostEqual(tab.frame_view.image.pixelColor(0, 0).red(), 80, delta=6)
                decoder = tab.media.capture.process
            finally:
                tab._reset()
                tab.close()
            self.assertIsNotNone(decoder.poll())

    def test_missing_video_backend_records_images_and_still_replays_video_events(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(cv2, 'VideoWriter', None, create=True), \
                patch.object(cv2, 'VideoCapture', None, create=True), \
                patch('src.coco.recorder.video.shutil.which', return_value=None):
            folder = self.record_video(Path(tmp))
            _, end, events = read_recording(folder)
            frames = [event for event in events if event['kind'] == 'frame']
            self.assertEqual(len(frames), 4)
            self.assertTrue(all((folder / frame['file']).is_file() for frame in frames))
            (folder / 'video.mp4').touch()
            video = [header(), dict(kind='frame', t=0, index=0), field(1, 0), end]
            (folder / 'events.jsonl').write_text('\n'.join(map(json.dumps, video)), encoding='utf-8')
            tab = AxisRecorderTab()
            self.addCleanup(tab.close)
            tab.root = Path(tmp)
            tab.refresh()
            self.assertTrue(tab.media.video_unavailable)
            self.assertTrue(tab.frame_view.image.isNull())
            self.assertIn('video.mp4', tab.frame_view.message)
            self.assertEqual(tab.events, [field(1, 0)])

    def test_replay_cache_evicts_by_both_bytes_and_frame_count(self):
        tab = AxisRecorderTab()
        self.addCleanup(tab.close)
        frame = QImage(16, 16, QImage.Format.Format_BGR888)
        for i in range(49):
            tab._cache_frame(i, frame)
        self.assertEqual(list(tab._frame_cache), list(range(1, 49)))
        with patch('src.coco.recorder.RecorderTab.REPLAY_FRAME_CACHE_BYTES', 2 * frame.sizeInBytes()):
            tab._cache_frame(47, frame)
            tab._cache_frame(49, frame)
            self.assertEqual(list(tab._frame_cache), [47, 49])
            self.assertEqual(tab._frame_cache_bytes, 2 * frame.sizeInBytes())

    def test_current_excluded_previous_same_team_preserved_and_table_matches_copied_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = self.write_run(root, 5)
            changed = self.write_run(root, 10, ('Chixia', 'Iuno', 'Shorekeeper'))
            selected = self.write_run(root, 15, NAMES[::-1], 9, team_dir='Team', team_ver='1.1')
            latest = self.write_run(root, 20)
            tab = AxisRecorderTab()
            self.addCleanup(tab.close)
            tab.root = root
            tab.refresh()
            self.assertEqual(tab.folder, latest)
            self.assertEqual(tab.baseline.currentData(), selected)
            self.assertIn('0.25 s', tab.status.toolTip())
            tab.run_picker.setCurrentIndex(1)
            self.assertEqual(tab.folder, selected)
            self.assertEqual(tab.baseline.currentData(), first)
            self.assertNotIn(selected, [tab.baseline.itemData(i) for i in range(tab.baseline.count())])
            tab.pages.setCurrentIndex(1)
            self.assertIn('v1.1', tab.comparison_text.splitlines()[1])
            self.assertIn('Duration (s)\t10.00\t9.00\t-1.00', tab.comparison_text)
            tab.copy_compare.click()
            self.assertEqual(self.app.clipboard().text(), tab.comparison_text)
            tab.baseline.setCurrentIndex(next(i for i in range(tab.baseline.count()) if tab.baseline.itemData(i) == changed))
            new = self.write_run(root, 25)
            tab.refresh()
            self.assertEqual(tab.folder, selected)
            self.assertEqual(tab.baseline.currentData(), changed)
            self.assertCountEqual([tab.baseline.itemData(i) for i in range(tab.baseline.count())],
                                  [new, latest, changed, first])
            self.write_run(root, 10, duration=17)
            tab._refresh_comparison()
            self.assertIn('Duration (s)\t17.00\t9.00\t-8.00', tab.comparison_text)
            for path in (first, changed, latest, new):
                (path / 'events.jsonl').unlink()
            tab.refresh()
            self.assertEqual(tab.compare_table.rowCount(), 0)
            self.assertFalse(tab.copy_compare.isEnabled())
            self.assertEqual(tab.comparison_text, '')

    def test_partial_final_line_is_ignored_for_legacy_or_active_recording(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            lines = [header(), field(0, 0), key(1, 'f', 'BaseWWTask.py:593 pick_up'), field(2, 1)]
            (folder / 'events.jsonl').write_text('\n'.join(map(json.dumps, lines)) + '\n{"kind":', encoding='utf-8')
            report = analyze_run(*read_recording(folder))
            self.assertEqual(report.duration, 2)
            self.assertEqual(report.f_count, 0)
