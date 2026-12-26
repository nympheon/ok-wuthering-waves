"""Offline replay coverage for old timelines and optional combat diagnostics."""

import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from src.coco.recorder.RecorderTab import AxisRecorderTab
from src.coco.recorder.diagnostics import timing_environment


def sample(ms):
    return dict(count=1, mean=ms, p50=ms, p95=ms, p99=ms, max=ms)


class TestReplayTimingUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tab = AxisRecorderTab()
        self.addCleanup(self.tab.close)
        self.tab.root = self.root

    def write_run(self, minute, timing=None):
        folder = self.root / f'20261226_10{minute:02}00_000000'
        folder.mkdir()
        events = [
            dict(kind='start', t=0, mode='Automatic', team=[]),
            dict(kind='field', t=0, slot=0),
            dict(kind='input', t=1, action='key', key='2'),
            dict(kind='field', t=1.1, slot=None),
            dict(kind='field', t=6, slot=1),
            dict(kind='end', t=10, reason='Combat ended'),
        ]
        if timing is not None:
            events[-1]['timing'] = timing
        (folder / 'events.jsonl').write_text('\n'.join(map(json.dumps, events)), encoding='utf-8')

    def test_environment_and_stages_follow_selected_recording(self):
        self.write_run(1)
        self.write_run(2, dict(ms={'switch': sample(100)}, reuse={'frame': 2}))
        self.write_run(3, dict(
            ms={'switch_prepare': sample(42), 'switch_send': sample(6), 'switch_hud': sample(4900),
                'switch_target': sample(5000), 'switch_hidden': sample(4900), 'switch': sample(100),
                'portrait_scan': sample(27)},
            counts={'switch_retries': 2, 'switch_slow': 1, 'switch_unfinished': 0, 'frame_noncontiguous': 5},
            reuse={'concerto': 8},
            runtime=dict(opencv_threads=24, opencv_backend='Concurrency', ocr_mode='ECORE_ONLY',
                         ocr_threads=4, capture='WindowsGraphicsCaptureMethod', shape=[2160, 3840, 3],
                         strides=[11528, 3, 1], contiguous=False)))
        tab = self.tab
        tab.refresh()
        self.assertTrue(tab.timing_summary.isHidden())
        tab.page_tabs.set_current('timing')
        self.assertFalse(tab.timing_summary.isHidden())
        self.assertTrue(tab.timing_summary.wordWrap())
        for value in ('OpenCV Concurrency', '24 threads', 'OCR ECORE_ONLY', '4 threads', 'WindowsGraphicsCaptureMethod',
                      '3840 × 2160 × 3', '11528 / 3 / 1', 'Non-contiguous'):
            self.assertIn(value, tab.timing_summary.text())
        table = tab.timing_table
        metrics = {table.item(i, 0).text(): (table.item(i, 1).text(), table.item(i, 2).text())
                   for i in range(table.rowCount())}
        self.assertEqual(metrics['First key → target slot (full)'], ('1', '5000.00'))
        self.assertEqual(metrics['HUD hidden during switch'], ('1', '4900.00'))
        self.assertEqual(metrics['Switch confirmation'], ('1', '100.00'))
        self.assertAlmostEqual(tab.report.switch_total, .1)
        counts = tab.counter_table
        self.assertEqual(counts.columnCount(), 2)
        values = {counts.item(i, 0).text(): counts.item(i, 1).text() for i in range(counts.rowCount())}
        self.assertEqual(values['Full switches over 4 s'], '1')
        self.assertEqual(values['Unfinished switches'], '0')
        self.assertEqual(values['Repeated Concerto reads'], '8')
        self.assertEqual(values['Non-contiguous frames'], '5')
        self.assertNotIn('OCR', metrics)

        tab.run_picker.setCurrentIndex(1)
        self.assertEqual(tab.page_tabs.current_key(), 'timing')
        self.assertTrue(tab.timing_summary.isHidden())
        self.assertEqual(table.rowCount(), 1)
        self.assertEqual(counts.rowCount(), 1)
        tab.run_picker.setCurrentIndex(2)
        self.assertTrue(tab.timing_tab.isHidden())
        self.assertEqual(tab.page_tabs.current_key(), 'events')
        self.assertEqual(table.rowCount(), 0)
        self.assertEqual(counts.rowCount(), 0)

    def test_comparison_distinguishes_unavailable_and_zero(self):
        self.write_run(1, dict(ms={'cd_refresh': sample(27)}, counts={'switch_retries': 2}))
        self.write_run(2, dict(ms={'cd_refresh': sample(20), 'media_copy': sample(3)},
                               counts={'switch_retries': 0, 'switch_unfinished': 0}, runtime={'capture': 'WGC'}))
        tab = self.tab
        tab.refresh()
        tab.page_tabs.set_current('timing')
        self.assertEqual(tab.timing_summary.text(), 'WGC')
        tab.page_tabs.set_current('compare')
        self.assertTrue(tab.timing_summary.isHidden())
        self.assertIn('Cooldown refresh · P95 (ms)\t27.00\t20.00\t-7.00', tab.comparison_text)
        self.assertNotIn('Recording frame copy', tab.comparison_text)
        self.assertIn('Switch retries\t2\t0\t-2', tab.comparison_text)
        self.assertNotIn('Unfinished switches', tab.comparison_text)
        self.assertNotIn('Non-contiguous frames', tab.comparison_text)

    def test_counters_only_and_measured_zero(self):
        self.write_run(1)
        self.write_run(2, dict(ms={'ocr': {'count': 0}}, counts={'switch_confirmed': 2, 'switch_first': 0}))
        tab = self.tab
        tab.refresh()
        tab.page_tabs.set_current('timing')
        self.assertTrue(tab.timing_table.isHidden())
        counts = tab.counter_table
        self.assertFalse(counts.isHidden())
        values = {counts.item(i, 0).text(): counts.item(i, 1).text() for i in range(counts.rowCount())}
        self.assertEqual(values['First-press success (%)'], '0.0')
        tab.run_picker.setCurrentIndex(1)
        self.assertTrue(tab.timing_tab.isHidden())
        self.assertEqual(counts.rowCount(), 0)

    def test_runtime_metadata_can_be_partial(self):
        self.assertEqual(timing_environment({}, str), '')
        self.assertEqual(timing_environment({'runtime': {'shape': [720, 1280], 'contiguous': True}}, str),
                         '1280 × 720  ·  Contiguous')
