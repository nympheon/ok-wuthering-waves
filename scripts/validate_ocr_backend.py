"""Check actual CPU E-Core dynamic-input OCR startup and ANY_CORE fallback using saved images."""

import json
import logging
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2

from config import config
from ok.task.TaskExecutor import TaskExecutor
from src import ocr


# Human-read targets, fixed before testing. Selected-text recall is not full
# character accuracy; graphics/icons can still produce additional OCR results.
CASES = [
    ('cooldowns', 'all_cd_1080p.png', (.80, .855, .98, .93), ['13.6', '18.4', '22.6']),
    ('quest', 'all_cd_1080p.png', (.03, .24, .32, .49),
     ['我们的故事才刚刚开始', '前往攻略', '12754米']),
    ('echo_stats', 'echo_enhance.png', (.68, .38, .96, .48), ['攻击', '生命', '3.6%', '456']),
    ('echo_skill', 'echo_enhance.png', (.675, .50, .96, .71),
     ['声骸技能', '合鸣效果', '长路启航之星', '热熔伤害提升']),
    ('echo_button', 'echo_enhance.png', (.82, .86, .97, .96), ['培养']),
    ('map_currency', 'teleport_boss.png', (.47, .025, .86, .09), ['0/6000', '246', '60/240']),
    ('map_button', 'teleport_boss.png', (.76, .90, .91, .96), ['切换地图']),
    ('map_full', 'teleport_boss.png', (0, 0, 1, 1), ['天槎空间站', '切换地图', '0/6000', '246', '60/240']),
    ('echo_full', 'echo_enhance.png', (0, 0, 1, 1), ['声骸', '2295/3000', '攻击', '生命', '3.6%', '456', '培养']),
]


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def load_cases():
    cases = []
    for name, filename, region, expected in CASES:
        image = cv2.imread(str(ROOT / 'tests' / 'images' / filename))
        assert image is not None, filename
        h, w = image.shape[:2]
        x1, y1, x2, y2 = [int(value * (w if index % 2 == 0 else h))
                          for index, value in enumerate(region)]
        cases.append((name, image[y1:y2, x1:x2].copy(), expected))
    return cases


def startup(capture):
    capture.messages.clear()
    executor = TaskExecutor(SimpleNamespace(), exit_event=threading.Event(),
                            global_config=SimpleNamespace(get_config=lambda name: {}),
                            config={'ocr': {'lib': config['ocr']['lib'],
                                            'params': dict(config['ocr']['params'])}})
    executor._ocr_init_thread.join(45)
    assert not executor._ocr_init_thread.is_alive(), 'OCR startup did not finish'
    assert 'default' in executor._ocr_lib, 'OCR startup failed; see preceding logs'
    engine = executor.ocr_lib()
    assert engine.device == 'CPU', engine.device
    for component in [engine.text_detector, engine.text_recognizer]:
        actual = component.session.get_property('EXECUTION_DEVICES')
        actual = [actual] if isinstance(actual, str) else list(actual)
        assert actual == ['CPU'], actual
        assert component.session.inputs[0].partial_shape.is_dynamic
        assert component.force_shape is None
        assert component.cpu_cache_capacity == ocr.CPU_RUNTIME_CACHE_CAPACITY
    summaries = [message for message in capture.messages if 'OCR 后端已就绪' in message]
    assert len(summaries) == 1, summaries
    return engine, summaries[0]


def clean(text):
    return ''.join(text.split()).replace('％', '%').replace('／', '/')


def check_images(engine, cases):
    report = []
    for name, image, expected in cases:
        result = engine.ocr(image)
        rows = [text for _, (text, _) in result[0]]
        texts = clean(''.join(rows))
        missing = [target for target in expected if clean(target) not in texts]
        assert not missing, (name, missing, rows)
        report.append(dict(name=name, hits=len(expected), texts=rows))
    assert sum(case['hits'] for case in report) == 31
    return report


def main():
    capture = Capture()
    logger = logging.getLogger('ok')
    logger.addHandler(capture)
    try:
        report, cases = {}, load_cases()
        engine, summary = startup(capture)
        report['normal_startup'] = dict(
            device=engine.device,
            device_name=engine.device_name,
            scheduling_mode=engine.scheduling_mode,
            threads=engine.threads,
            cache_capacity=engine.cpu_cache_capacity,
            summary=summary,
            cases=check_images(engine, cases),
        )

        # Simulate a non-hybrid CPU where ECORE_ONLY is unsupported.
        base_core = ocr.ov.Core

        class NoEcoreCore(base_core):
            def compile_model(self, model, device, options=None):
                if isinstance(options, dict) and 'SCHEDULING_CORE_TYPE' in options:
                    raise RuntimeError('validation: ECORE_ONLY unsupported on non-hybrid CPU')
                return super().compile_model(model, device, options)

        with patch.object(ocr.ov, 'Core', NoEcoreCore):
            fallback, fb_summary = startup(capture)
        assert fallback.scheduling_mode == 'ANY_CORE', fallback.scheduling_mode
        report['any_core_fallback'] = dict(
            device=fallback.device,
            device_name=fallback.device_name,
            scheduling_mode=fallback.scheduling_mode,
            threads=fallback.threads,
            cache_capacity=fallback.cpu_cache_capacity,
            summary=fb_summary,
            cases=check_images(fallback, cases),
        )

        output = ROOT / 'cache' / 'ocr-validation' / 'installed-backend-validation.json'
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'通过：CPU ({engine.device_name}) 使用 {engine.scheduling_mode} ({engine.threads} 线程) '
              f'动态输入 FP32 模型（形状缓存 {engine.cpu_cache_capacity}），仅输出一条启动摘要，命中 31/31 项。')
        print('通过：非混合架构 CPU 回退至 ANY_CORE 正常执行，命中 31/31 项。')
        print(f'验证结果已写入 {output}')
    finally:
        logger.removeHandler(capture)


if __name__ == '__main__':
    main()
