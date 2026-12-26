"""Worker for benchmark_combat_timing.py --scenarios vision. Only uses repository images."""

import logging
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import cycle
from pathlib import Path
from statistics import median, quantiles
from types import SimpleNamespace

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def run(setting, count):
    if setting == 'legacy':
        cv2.setNumThreads(8)
    from config import config
    from ok.feature.FeatureSet import FeatureSet
    from ok.util.color import find_color_rectangles
    from scripts.benchmark_combat_timing import measure
    from src.char.CharFactory import char_names, find_best_portrait
    from src.combat.CombatCheck import enemy_health_color_red
    from src.combat.health_bar import HealthBarDetector
    from src.ocr import CpuEcoreOCR
    from src.task.AutoCombatTask import AutoCombatTask
    from src.task.BaseWWTask import isolate_white_text_to_black

    images = [cv2.imread(str(ROOT / 'tests' / 'images' / (name + '.png')))
              for name in ('luhesi_lib_in_cd', 'douling_gua_g', 'douling_gua_zzg', 'angle_130')]
    if any(f is None or f.shape != (2160, 3840, 3) for f in images):
        raise RuntimeError('Expected the four 4K combat fixtures')
    options = dict(config['template_matching'])
    options['template_folder'] = str(ROOT / options['template_folder'])
    task = AutoCombatTask.__new__(AutoCombatTask)
    task._executor = SimpleNamespace(frame=images[0], feature_set=FeatureSet(False, None, **options))
    boxes = [task.get_box_by_name(f'box_char_{i}') for i in (1, 2, 3)]
    detector = HealthBarDetector()

    def serial(f):
        task.executor.frame = f
        return [task.find_best_match_in_box(b, char_names, .6) for b in boxes]

    def batch(f):
        task.executor.frame = f
        return [find_best_portrait(task, b, .6) for b in boxes]

    def check_known(f):
        task.executor.frame = f
        return [task.find_one(hit.name, box=b, threshold=.85)
                for b, hit in zip(boxes, known[id(f)]) if hit is not None]

    def original(f):
        return find_color_rectangles(f, enemy_health_color_red, 100, 9, max_height=27, threshold=.95)

    def split(f):
        return detector.find(f, enemy_health_color_red, 100, 9, 27)

    def signature(matches):
        return [None if b is None else (b.name, b.x, b.y, b.width, b.height, b.confidence) for b in matches]

    def bench(label, fn, repeats=count):
        for f in images:
            fn(f)
        frames = cycle(images)
        measure(label, lambda: fn(next(frames)), repeats)

    try:
        known = {id(f): serial(f) for f in images}
        for f in images:
            if signature(known[id(f)]) != signature(batch(f)) or signature(original(f)) != signature(split(f)):
                raise AssertionError('Vision output differs from the original algorithm')
        print(f'{setting} OpenCV {cv2.__version__}, threads={cv2.getNumThreads()}')
        bench('portrait serial', serial)
        bench('portrait batch', batch)
        bench('portrait known', check_known, count * 4)
        bench('health original', original, count * 3)
        bench('health split', split, count * 3)
        bench('4K resize', lambda f: cv2.resize(f, (1600, 900), interpolation=cv2.INTER_AREA), count * 4)

        engine = CpuEcoreOCR(logger=logging.getLogger('benchmark'))
        print('OCR', engine.scheduling_mode, engine.threads)
        crop = images[0][1857:2008, 3148:3724]

        def read(_):
            return engine.ocr(isolate_white_text_to_black(crop))

        bench('cooldown OCR', read)
        def background(stop):
            times = []
            while not stop.is_set():
                start = time.perf_counter()
                read(None)
                times.append(1000 * (time.perf_counter() - start))
                time.sleep(.002)
            return times

        with ThreadPoolExecutor(1) as pool:
            for label, check in [('original', original), ('split', split)]:
                stop = threading.Event()
                worker = pool.submit(background, stop)
                try:
                    bench('OCR + HUD ' + label, lambda f: (check_known(f), check(f)), count * 4)
                finally:
                    stop.set()
                    times = worker.result()
                if len(times) >= 2:
                    p95 = quantiles(times, n=100, method='inclusive')[94]
                    print(f'concurrent OCR {label} n={len(times)} p50={median(times):.3f} p95={p95:.3f}')
    finally:
        detector.stop()


if __name__ == '__main__':
    run(sys.argv[1], int(sys.argv[2]))
