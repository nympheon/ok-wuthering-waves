import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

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
    def test_manual_switch_before_first_portrait(self):
        report = analyze_run(header(), dict(t=2), [key(0.1, '2'), field(0.3, 1)])
        self.assertIn('Unknown → Iuno', diagnostic_text(report, str))

    def test_late_combat_end_cannot_stop_next_run(self):
        from src.coco.recorder.recording import Recorder
        owner = SimpleNamespace(enabled=True, executor=SimpleNamespace())
        recorder = Recorder(owner)
        owner.executor._axis_recording = recorder
        task = SimpleNamespace(executor=owner.executor)
        recorder.run = SimpleNamespace(task=task, mode='Automatic')
        next_run = SimpleNamespace(task=task, mode='Automatic', close=Mock())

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
        self.assertEqual(rows['Rotation anchor'], ['Iuno', 'Iuno', '—'])

    def test_automation_hook_records_actual_f_break_caller(self):
        from src.combat.CombatCheck import CombatCheck

        emitter = SimpleNamespace()
        def send_key(self, key, **kwargs):
            return True
        send = hooks._input_call('send_key', 'key', send_key)
        task = SimpleNamespace(can_break=True, send_key=lambda key, **kwargs: send(emitter, key), click=Mock())
        run = SimpleNamespace(mode='Automatic', scheduled_task=task)
        recorder = SimpleNamespace(executor=SimpleNamespace(current_task=task, interaction=emitter),
                                   run=run, event=Mock())
        # Simulate a single execution-loop iteration without waiting or sending input.
        with patch.object(hooks._LOCAL, 'input_recorder', recorder, create=True), \
                patch('src.combat.CombatCheck.time.time', side_effect=[0, 0.1, 6, 6]):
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
                def make(mode):
                    return Recording(Path(tmp), task, task, mode, settings).header
                self.assertNotIn('team_ver', make('Automatic'))
                type(members[0]).__module__ = 'ok_ww_team_example'
                self.assertEqual(make('Automatic')['team_ver'], '1.2')
                self.assertNotIn('team_ver', make('Manual'))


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
