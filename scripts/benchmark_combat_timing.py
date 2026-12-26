r"""Offline Windows combat timing benchmark. No game, OS input or user recordings.

Run from the project root with .venv\Scripts\python.exe -X utf8 scripts/benchmark_combat_timing.py
"""

import argparse
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean, median, quantiles
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication
from ok.task.TaskExecutor import TaskExecutor

from src.char.BaseChar import BaseChar
from src.coco.recorder import hooks
from src.coco.recorder.recording import Recorder
from src.task.AutoCombatTask import AutoCombatTask


class SimulatedInput:
    def should_capture(self):
        return True

    def send_key(self, key, down_time=0.020):
        time.sleep(down_time)

    def click(self, down_time=0.010):
        time.sleep(down_time)


def offline_task():
    task = AutoCombatTask.__new__(AutoCombatTask)
    executor = TaskExecutor.__new__(TaskExecutor)
    executor._wake_condition = threading.Condition()
    executor._wake_version = 0
    executor.paused = executor.debug_mode = False
    executor.current_job = executor._exclusive_owner = executor.scene = None
    executor.exit_event = threading.Event()
    executor.thread = threading.current_thread()
    executor.device_manager = SimpleNamespace(interaction=SimulatedInput())
    executor.current_task = task
    task._executor = executor
    task._enabled = True
    task._paused = task.in_sleep_check = task._result_seen = False
    task._in_combat = True
    task.sleep_check_interval = -1
    task.next_monthly_card_start = 0
    task.chars = []
    task.name = 'Offline timing'
    return task


def measure(label, fn, count):
    cpu = time.process_time()
    times = [time.perf_counter()]
    for _ in range(count):
        fn()
        times.append(time.perf_counter())
    cpu_percent = (time.process_time() - cpu) / (times[-1] - times[0]) * 100
    ms = [(b - a) * 1000 for a, b in zip(times, times[1:])]
    cuts = quantiles(ms, n=100, method='inclusive')
    print(f'{label:30} {mean(ms):8.3f} {median(ms):8.3f} {cuts[94]:8.3f} '
          f'{cuts[98]:8.3f} {max(ms):8.3f} {cpu_percent:8.2f}', flush=True)


def compare(scenario, count):
    task = offline_task()
    device = task.executor.interaction

    def switch():
        device.send_key('2')
        task.sleep(.001)
        device.click()
        task.sleep(.001)

    def repeat():
        for _ in range(5):
            task.sleep(.010)

    for active in (False, True):
        # Outside combat, the identical task uses the unmodified ok-script wait.
        task._in_combat = active
        prefix = scenario + (' combat' if active else ' legacy')
        for ms in (1, 5, 10, 20, 50):
            measure(f'{prefix} {ms}ms', lambda: task.sleep(ms / 1000), count)
        measure(prefix + ' switch', switch, count)
        measure(prefix + ' 5x10ms', repeat, count)


def compare_recording(count):
    task = offline_task()
    device = task.executor.interaction
    hooks._observe_interaction_class(SimulatedInput)
    with tempfile.TemporaryDirectory() as folder:
        settings = dict(keep=2, keep_media=1, quality='High', media='Off', logs=False, reads=False)
        owner = SimpleNamespace(executor=task.executor, enabled=True, recording_settings=settings.copy)
        recorder = Recorder(owner, Path(folder))
        hooks._LOCAL.input_recorder = recorder
        try:
            for mode in ('off', 'events', 'timing'):
                if mode != 'off':
                    settings['timing'] = mode == 'timing'
                    recorder.start(task)
                measure('recording ' + mode, lambda: (device.click(), task.sleep(.001)), count * 4)
                recorder.stop('done')
        finally:
            hooks._LOCAL.input_recorder = None
            recorder.shutdown()
        if recorder.last.error:
            raise RuntimeError(recorder.last.error)


def compare_throttle():
    """Compare the former retry loop and BaseChar with the same 100 ms input gate."""
    task = offline_task()
    char = BaseChar.__new__(BaseChar)
    char.task = task
    counts = [0, 0]

    def send(key, interval):
        counts[0] += 1
        if task.check_interval(interval):
            task.executor.interaction.send_key(key)
            counts[1] += 1

    task.send_key = send
    for mode in ('legacy', 'combat'):
        counts[:] = [0, 0]
        task.last_click_time = 0
        cpu = time.process_time()
        start = time.perf_counter()
        if mode == 'legacy':
            while time.perf_counter() - start < 1:
                send('e', .1)
        else:
            char.continues_click('e', 1, interval=.1)
        elapsed = time.perf_counter() - start
        usage = 100 * (time.process_time() - cpu) / elapsed
        print(f'throttle {mode} attempts={counts[0]} sent={counts[1]} CPU={usage:.2f}%')


def with_ocr(count):
    import cv2
    from src.ocr import CpuEcoreOCR

    engine = CpuEcoreOCR(logger=logging.getLogger('benchmark'))
    image = cv2.imread(str(ROOT / 'tests/images/all_cd_1080p.png'))
    h, w = image.shape[:2]
    crop = image[int(.855*h):int(.93*h), int(.8*w):int(.98*w)].copy()
    if not engine.ocr(crop)[0]:
        raise RuntimeError('OCR sample was not recognized')
    stop = threading.Event()

    def load():
        n = 0
        while not stop.is_set():
            engine.ocr(crop)
            n += 1
            time.sleep(.002)
        return n

    with ThreadPoolExecutor(1) as pool:
        worker = pool.submit(load)
        try:
            compare('OCR', count)
        finally:
            stop.set()
        print('OCR calls', worker.result(), engine.scheduling_mode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples', type=int, default=32)
    parser.add_argument('--rounds', type=int, default=2)
    scenarios = ('idle', 'qt', 'ocr', 'recording', 'throttle')
    parser.add_argument('--scenarios', nargs='+', choices=(*scenarios, 'vision'), default=scenarios,
                        help='Include vision to compare OpenCV settings in isolated processes.')
    args = parser.parse_args()
    if args.samples < 2 or args.rounds < 1:
        parser.error('Use at least 2 samples and 1 round')
    print('All times in ms. CPU is process time as a percentage of one logical CPU, including OCR.')
    print(f'{"scenario":30}     mean      p50      p95      p99      max     CPU%')
    for index in range(args.rounds):
        if 'idle' in args.scenarios:
            compare('idle', args.samples)
        if 'qt' in args.scenarios:
            app = QApplication.instance() or QApplication([])
            animation = QTimer()
            animation.setTimerType(Qt.TimerType.PreciseTimer)
            animation.start(16)
            with ThreadPoolExecutor(1) as pool:
                worker = pool.submit(compare, 'Qt16', args.samples)
                done = QTimer()
                done.timeout.connect(lambda: app.quit() if worker.done() else None)
                done.start(100)
                app.exec()
                done.stop()
                animation.stop()
                worker.result()
        if 'ocr' in args.scenarios:
            with_ocr(args.samples)
        if 'recording' in args.scenarios:
            compare_recording(args.samples)
        if 'throttle' in args.scenarios:
            compare_throttle()
        if 'vision' in args.scenarios:
            # A fresh process for each setting avoids modifying an active OpenCV scheduler.
            settings = ('legacy', 'default')
            for setting in (settings[::-1] if index % 2 else settings):
                sys.stdout.flush()
                subprocess.run([sys.executable, '-B', '-X', 'utf8', '-u',
                                str(ROOT / 'scripts' / 'benchmark_combat_vision.py'),
                                setting, str(args.samples)], cwd=ROOT, check=True)


if __name__ == '__main__':
    main()
