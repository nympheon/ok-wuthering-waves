"""Local OCR policy: OpenVINO CPU dynamic inputs pinned to E-Cores when available."""

import os
import threading
from pathlib import Path

import cv2
from onnxocr import onnx_paddleocr
from onnxocr.onnx_paddleocr import ONNXPaddleOcr
from onnxocr.predict_base import PredictBase
from onnxocr.predict_det import TextDetector
from onnxocr.predict_rec import TextRecognizer

CPU_RUNTIME_CACHE_CAPACITY = 64
_last_backend = None
_ov_lock = threading.Lock()


def _import_openvino():
    """Import OpenVINO safely even if an elevated run locked openvino_ga_cid."""
    if 'ov' in globals():
        return globals()['ov']
    with _ov_lock:
        if 'ov' in globals():
            return globals()['ov']
        local_app_data = os.environ.get('LOCALAPPDATA')
        restore_local_app_data = False
        if local_app_data:
            cid_file = Path(local_app_data) / 'Intel Corporation' / 'openvino_ga_cid'
            try:
                if cid_file.exists():
                    with cid_file.open('r'):
                        pass
            except PermissionError:
                fallback = Path.cwd() / 'cache' / 'openvino' / 'telemetry'
                fallback.mkdir(parents=True, exist_ok=True)
                os.environ['LOCALAPPDATA'] = str(fallback)
                restore_local_app_data = True
        try:
            import openvino as _ov
        finally:
            if restore_local_app_data:
                os.environ['LOCALAPPDATA'] = local_app_data
        globals()['ov'] = _ov
        return _ov


def __getattr__(name):
    if name == 'ov':
        return _import_openvino()
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def get_ocr_backend_status():
    """Return read-only status dict for UI/diagnostics without triggering OpenVINO init."""
    backend = _last_backend
    if backend is None:
        try:
            from ok import og
            executor = getattr(og, 'executor', None)
            lib = getattr(executor, 'ocr_lib', None)
            if isinstance(lib, CpuEcoreOCR):
                backend = lib
        except Exception:
            backend = None
    if backend is None:
        return {
            'ready': False,
            'device': '',
            'device_name': '',
            'scheduling_mode': '',
            'threads': 0,
            'cache_capacity': CPU_RUNTIME_CACHE_CAPACITY,
            'models': {},
        }
    return {
        'ready': True,
        'device': backend.device,
        'device_name': backend.device_name,
        'scheduling_mode': backend.scheduling_mode,
        'threads': backend.threads,
        'cache_capacity': backend.cpu_cache_capacity,
        'models': {
            key: dict(scheduling_mode=model.scheduling_mode, threads=model.threads, precision=model.precision)
            for key, model in backend.models.items()
        },
    }


def ocr_model_summary(status, tr):
    labels = {'det': tr('Text detection'), 'rec': tr('Text recognition')}
    line = tr('{name} · {scheduling_mode} · {threads} threads · {precision}')
    return '\n'.join(line.format(name=labels[key], **model) for key, model in status['models'].items())


class _DynamicPredictor(PredictBase):
    def __init__(self, model_dir, use_openvino=True, use_npu=False, logger=None,
                 force_static_shape=False, openvino_num_requests=1,
                 openvino_cpu_cache_capacity=CPU_RUNTIME_CACHE_CAPACITY):
        # Compile strictly for OpenVINO CPU dynamic inputs. Never probe GPU/NPU plugins.
        ov = _import_openvino()
        self.is_openvino = True
        self.is_npu = False
        self.force_shape = None
        self.model_dir = str(model_dir)
        self.logger = logger
        self.cpu_cache_capacity = max(int(openvino_cpu_cache_capacity or 0), CPU_RUNTIME_CACHE_CAPACITY)
        model = self._core.read_model(self.model_dir)
        if not model.inputs[0].partial_shape.is_dynamic:
            raise RuntimeError(f'OCR 模型必须支持动态输入：{model_dir}')
        base_options = {
            'PERFORMANCE_HINT': 'LATENCY',
            'INFERENCE_PRECISION_HINT': ov.Type.f32,
            'CPU_RUNTIME_CACHE_CAPACITY': str(self.cpu_cache_capacity),
        }
        try:
            self.session = self._core.compile_model(model, 'CPU', {
                **base_options, 'SCHEDULING_CORE_TYPE': ov.properties.hint.SchedulingCoreType.ECORE_ONLY,
            })
        except RuntimeError:
            self.session = self._core.compile_model(model, 'CPU', base_options)

        actual = self.session.get_property('EXECUTION_DEVICES')
        actual = [actual] if isinstance(actual, str) else list(actual)
        if actual != ['CPU']:
            raise RuntimeError(f'OCR 执行设备不匹配，指定设备 CPU，实际设备 {actual}')
        # A CPU plugin can accept the hint but choose a different core type.
        self.scheduling_mode = self.session.get_property('SCHEDULING_CORE_TYPE').name
        self.threads = int(self.session.get_property('INFERENCE_NUM_THREADS'))
        precision = self.session.get_property('INFERENCE_PRECISION_HINT')
        if precision != ov.Type.f32:
            raise RuntimeError(f'OCR 模型需要 FP32，实际精度 {precision}：{model_dir}')
        self.precision = 'FP32'
        self._async_queue = ov.AsyncInferQueue(self.session, jobs=openvino_num_requests)
        self._async_submit_lock = threading.Lock()
        self._async_queue.set_callback(self._on_openvino_complete)

    def _run_openvino_async(self, input_feed):
        job = {'done': threading.Event(), 'outputs': None, 'error': None}
        with self._async_submit_lock:
            self._async_queue.start_async(input_feed, userdata=job, share_inputs=False)
            # A failed native inference skips the Python callback. Waiting on
            # its Event would hang forever; wait_all surfaces the native error.
            self._async_queue.wait_all()
        if job['error'] is not None:
            raise RuntimeError('读取 OpenVINO OCR 输出失败') from job['error']
        return job['outputs']


# The library constructors' super() calls reach our CPU E-Core compilation policy,
# while their preprocessing and recognition implementations stay unchanged.
class _Detector(TextDetector, _DynamicPredictor):
    def __init__(self, args, core):
        self._core = core
        super().__init__(args)


class _Recognizer(TextRecognizer, _DynamicPredictor):
    def __init__(self, args, core):
        self._core = core
        super().__init__(args)


def create_line_recognizer(logger=None):
    """Recognize pre-cropped text lines without loading the detection model."""
    from onnxocr.utils import infer_args

    args = infer_args().parse_args([])
    args.rec_image_shape = '3, 48, 320'
    args.use_openvino, args.use_npu = True, False
    args.logger = logger
    return _Recognizer(args, _import_openvino().Core())


class CpuEcoreOCR(ONNXPaddleOcr):
    def __init__(self, logger=None, **kwargs):
        global _last_backend
        self._backend_lock = threading.RLock()
        kwargs.update(use_openvino=True, use_npu=False, use_angle_cls=False)
        super().__init__(logger=logger, **kwargs)
        _last_backend = self
        self._log_backend()

    def _initialize_models(self, params):
        ov = _import_openvino()
        self.args = params
        self.use_angle_cls = False
        self.drop_score = params.drop_score
        self.crop_image_res_index = 0
        self._core = ov.Core()
        self.text_detector = _Detector(self.args, self._core)
        self.text_recognizer = _Recognizer(self.args, self._core)
        self.device = 'CPU'
        self.device_name = self._core.get_property('CPU', 'FULL_DEVICE_NAME')
        det, rec = self.text_detector, self.text_recognizer
        self.models = {'det': det, 'rec': rec}
        self.scheduling_mode = det.scheduling_mode if det.scheduling_mode == rec.scheduling_mode else 'MIXED'
        self.threads = det.threads if det.threads == rec.threads else 0
        self.cpu_cache_capacity = self.text_detector.cpu_cache_capacity
        self._smoke_test()

    def _log_backend(self):
        ov = _import_openvino()
        shapes = ', '.join(
            f'{label}={component.session.inputs[0].partial_shape}'
            for label, component in self.models.items()
        )
        schedules = {key: f'{model.scheduling_mode} ({model.threads} 线程)' for key, model in self.models.items()}
        schedule = schedules['det'] if schedules['det'] == schedules['rec'] else (
            f"det={schedules['det']}, rec={schedules['rec']}"
        )
        self.logger.info(
            f'OCR 后端已就绪 | 设备={self.device} | 名称={self.device_name} '
            f'| 调度={schedule} | 输入=动态 ({shapes}) '
            f'| 精度={self.text_detector.precision} | 形状缓存={self.cpu_cache_capacity} | 核显/独显/NPU=禁用 '
            f'| 自检=通过 | OpenVINO={ov.__version__}'
        )

    def _smoke_test(self):
        frame = self._npu_test_frame()
        for image in (frame, cv2.resize(frame, (320, 80))):
            result = ONNXPaddleOcr.ocr(self, image)
            texts = ''.join(text for _, (text, _) in result[0]).casefold()
            if 'okscript' not in texts:
                raise RuntimeError(f'OCR 后端自检失败：{texts!r}')

    def ocr(self, *args, **kwargs):
        with self._backend_lock:
            return super().ocr(*args, **kwargs)


def install_ocr_backend():
    """Use the normal framework factory without editing installed packages."""
    onnx_paddleocr.ONNXPaddleOcr = CpuEcoreOCR
