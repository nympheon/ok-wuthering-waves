import threading
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from src import ocr


class Port:
    def __init__(self, name, shape):
        self.name, self.partial_shape = name, shape

    def get_any_name(self):
        return self.name


class FakeCore:
    def __init__(self, reject_ecore=False, wrong_execution=None, static_input=False):
        self.reject_ecore = reject_ecore
        self.wrong_execution = wrong_execution
        self.static_input = static_input
        self.compiled = []
        self.probed_devices = []

    def set_property(self, values):
        raise AssertionError(f'CPU backend should not configure global CACHE_DIR: {values}')

    def get_property(self, device, prop):
        self.probed_devices.append((device, prop))
        if device == 'CPU' and prop == 'FULL_DEVICE_NAME':
            return 'Intel(R) Core(TM) Ultra 9 285K'
        raise AssertionError(f'Unexpected plugin probe: {device} {prop}')

    def read_model(self, path):
        if self.static_input:
            shape = [1, 3, 48, 320]
        else:
            shape = [-1, 3, 48, -1] if 'rec' in path else [-1, 3, -1, -1]
        return SimpleNamespace(inputs=[Port('input', ocr.ov.PartialShape(shape))])

    def compile_model(self, model, device, options):
        self.compiled.append((device, dict(options)))
        if self.reject_ecore and 'SCHEDULING_CORE_TYPE' in options:
            raise RuntimeError('ECORE_ONLY unsupported on this CPU')
        actual = self.wrong_execution or device
        threads = 16 if 'SCHEDULING_CORE_TYPE' in options else 24

        def get_prop(prop):
            if prop == 'EXECUTION_DEVICES':
                return [actual]
            if prop == 'INFERENCE_PRECISION_HINT':
                return options['INFERENCE_PRECISION_HINT']
            if prop == 'SCHEDULING_CORE_TYPE':
                return options.get(prop, ocr.ov.properties.hint.SchedulingCoreType.ANY_CORE)
            if prop == 'INFERENCE_NUM_THREADS':
                return threads
            return None

        return SimpleNamespace(
            inputs=model.inputs,
            outputs=[Port('output', None)],
            get_property=get_prop,
        )


@contextmanager
def fake_backend(core, smoke_effect=None):
    with patch.object(ocr.ov, 'Core', return_value=core), \
            patch.object(ocr.ov, 'AsyncInferQueue', return_value=Mock()), \
            patch.object(ocr.CpuEcoreOCR, '_smoke_test', side_effect=smoke_effect) as smoke:
        yield smoke


class TestOCRBackend(unittest.TestCase):
    def make_reshape_predictor(self):
        from openvino import opset16 as ops
        data = ops.parameter([-1], dtype=np.float32, name='data')
        shape = ops.parameter([2], dtype=np.int64, name='shape')
        model = ocr.ov.Model([ops.reshape(data, shape, False)], [data, shape])
        compiled = ocr.ov.Core().compile_model(model, 'CPU')
        predictor = ocr._DynamicPredictor.__new__(ocr._DynamicPredictor)
        predictor._async_queue = ocr.ov.AsyncInferQueue(compiled, jobs=1)
        predictor._async_submit_lock = threading.Lock()
        predictor._async_queue.set_callback(predictor._on_openvino_complete)
        return predictor

    def test_real_async_execution_error_raises_even_when_callback_is_skipped(self):
        predictor = self.make_reshape_predictor()
        with self.assertRaises(RuntimeError):
            predictor._run_openvino_async({
                'data': np.zeros(6, dtype=np.float32),
                'shape': np.array([2, 4], dtype=np.int64),
            })

    def test_real_async_execution_returns_owned_outputs(self):
        predictor = self.make_reshape_predictor()
        outputs = predictor._run_openvino_async({
            'data': np.arange(6, dtype=np.float32),
            'shape': np.array([2, 3], dtype=np.int64),
        })
        np.testing.assert_array_equal(outputs[0], np.arange(6).reshape(2, 3))

    def test_cpu_ecore_backend_uses_dynamic_inputs_and_never_probes_gpu_or_npu(self):
        core, logger = FakeCore(), Mock()
        with fake_backend(core):
            engine = ocr.CpuEcoreOCR(logger=logger, use_npu=True)
        self.assertEqual(engine.device, 'CPU')
        self.assertEqual(engine.scheduling_mode, 'ECORE_ONLY')
        self.assertEqual(engine.threads, 16)
        self.assertEqual(engine.cpu_cache_capacity, 64)
        self.assertEqual([device for device, _ in core.compiled], ['CPU', 'CPU'])
        for _, opts in core.compiled:
            self.assertEqual(opts['PERFORMANCE_HINT'], 'LATENCY')
            self.assertEqual(opts['INFERENCE_PRECISION_HINT'], ocr.ov.Type.f32)
            self.assertEqual(opts['CPU_RUNTIME_CACHE_CAPACITY'], '64')
            self.assertEqual(opts['SCHEDULING_CORE_TYPE'], ocr.ov.properties.hint.SchedulingCoreType.ECORE_ONLY)
        self.assertTrue(all(device == 'CPU' for device, _ in core.probed_devices))
        self.assertIsNone(engine.text_detector.force_shape)
        self.assertIsNone(engine.text_recognizer.force_shape)
        self.assertTrue(engine.text_detector.session.inputs[0].partial_shape.is_dynamic)
        self.assertTrue(engine.text_recognizer.session.inputs[0].partial_shape.is_dynamic)
        summaries = [str(call) for call in logger.info.call_args_list if 'OCR 后端已就绪' in str(call)]
        self.assertEqual(len(summaries), 1)
        self.assertIn('调度=ECORE_ONLY (16 线程)', summaries[0])
        self.assertIn('形状缓存=64', summaries[0])
        self.assertIn('核显/独显/NPU=禁用', summaries[0])
        status = ocr.get_ocr_backend_status()
        self.assertTrue(status['ready'])
        self.assertEqual((status['device'], status['scheduling_mode'], status['threads']), ('CPU', 'ECORE_ONLY', 16))

    def test_non_hybrid_cpu_falls_back_from_ecore_only_to_any_core(self):
        core, logger = FakeCore(reject_ecore=True), Mock()
        with fake_backend(core):
            engine = ocr.CpuEcoreOCR(logger=logger)
        self.assertEqual(engine.device, 'CPU')
        self.assertEqual(engine.scheduling_mode, 'ANY_CORE')
        self.assertEqual(engine.threads, 24)
        self.assertEqual([device for device, _ in core.compiled], ['CPU', 'CPU', 'CPU', 'CPU'])
        self.assertNotIn('SCHEDULING_CORE_TYPE', core.compiled[-1][1])

    def test_execution_device_mismatch_is_rejected(self):
        core = FakeCore(wrong_execution='GPU.0')
        with fake_backend(core):
            with self.assertRaisesRegex(RuntimeError, 'OCR 执行设备不匹配'):
                ocr.CpuEcoreOCR(logger=Mock())

    def test_accepted_hint_is_not_mistaken_for_actual_recognizer_scheduling(self):
        class MixedCore(FakeCore):
            def compile_model(self, model, device, options):
                if len(self.compiled) == 1:
                    options = dict(options)
                    options.pop('SCHEDULING_CORE_TYPE')
                return super().compile_model(model, device, options)

        logger = Mock()
        with fake_backend(MixedCore()):
            engine = ocr.CpuEcoreOCR(logger=logger)
        self.assertEqual(engine.scheduling_mode, 'MIXED')
        status = ocr.get_ocr_backend_status()
        text = ocr.ocr_model_summary(status, str)
        self.assertIn('Text detection · ECORE_ONLY · 16 threads · FP32', text)
        self.assertIn('Text recognition · ANY_CORE · 24 threads · FP32', text)
        self.assertIn('rec=ANY_CORE', str(logger.info.call_args))

    def test_rejects_unexpected_compiled_precision(self):
        class LowPrecisionCore(FakeCore):
            def compile_model(self, model, device, options):
                return super().compile_model(model, device, dict(options, INFERENCE_PRECISION_HINT=ocr.ov.Type.f16))

        with fake_backend(LowPrecisionCore()):
            with self.assertRaisesRegex(RuntimeError, 'FP32'):
                ocr.CpuEcoreOCR(logger=Mock())

    def test_static_input_model_is_rejected(self):
        core = FakeCore(static_input=True)
        with fake_backend(core):
            with self.assertRaisesRegex(RuntimeError, '必须支持动态输入'):
                ocr.CpuEcoreOCR(logger=Mock())

    def test_project_config_installs_backend_in_real_framework_factory(self):
        from config import config
        from ok.task.TaskExecutor import TaskExecutor
        core = FakeCore()
        ocr.install_ocr_backend()
        ocr.install_ocr_backend()
        self.assertIs(ocr.onnx_paddleocr.ONNXPaddleOcr, ocr.CpuEcoreOCR)
        self.assertFalse(config['ocr']['params']['use_npu'])
        executor = TaskExecutor.__new__(TaskExecutor)
        executor.config = {'ocr': {'default': config['ocr']}}
        with fake_backend(core):
            engine = executor._create_ocr_lib('default')
        self.assertIsInstance(engine, ocr.CpuEcoreOCR)
        self.assertEqual(engine.device, 'CPU')
        self.assertEqual(engine.scheduling_mode, 'ECORE_ONLY')


if __name__ == '__main__':
    unittest.main()
