"""Local OCR policy: Intel integrated graphics with dynamic inputs, then CPU."""

import os
import threading
from pathlib import Path

import cv2
from onnxocr import onnx_paddleocr
from onnxocr.onnx_paddleocr import ONNXPaddleOcr
from onnxocr.predict_base import PredictBase
from onnxocr.predict_det import TextDetector
from onnxocr.predict_rec import TextRecognizer

from src.coco.thread_priority import set_background_thread_priority

CL_CACHE_MAX_BYTES = 2 * 1024 * 1024 * 1024  # 2.0 GiB
CL_CACHE_TARGET_BYTES = int(1.2 * 1024 * 1024 * 1024)  # 1.2 GiB
_last_backend = None
_prune_started = False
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


def ocr_cache_dir():
    return Path.cwd() / 'cache' / 'openvino' / 'ocr-intel'


def ocr_cache_stats(cache_dir=None):
    folder = Path(cache_dir) if cache_dir is not None else ocr_cache_dir()
    if not folder.is_dir():
        return {'files': 0, 'bytes': 0, 'cl_files': 0, 'cl_bytes': 0}
    files = total = cl_files = cl_bytes = 0
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if not entry.is_file():
                    continue
                try:
                    size = entry.stat().st_size
                except OSError:
                    continue
                files += 1
                total += size
                if entry.name.endswith('.cl_cache'):
                    cl_files += 1
                    cl_bytes += size
    except OSError:
        pass
    return {'files': files, 'bytes': total, 'cl_files': cl_files, 'cl_bytes': cl_bytes}


def prune_cl_cache(cache_dir=None, *, max_bytes=CL_CACHE_MAX_BYTES, target_bytes=CL_CACHE_TARGET_BYTES, logger=None):
    """Trim oldest .cl_cache kernel files once above max_bytes; never touch .blob model caches."""
    folder = Path(cache_dir) if cache_dir is not None else ocr_cache_dir()
    if not folder.is_dir() or max_bytes <= 0:
        return {'removed': 0, 'freed_bytes': 0, 'remaining_bytes': 0}
    entries = []
    total = 0
    try:
        with os.scandir(folder) as it:
            for entry in it:
                if not entry.name.endswith('.cl_cache') or not entry.is_file():
                    continue
                try:
                    st = entry.stat()
                except OSError:
                    continue
                total += st.st_size
                entries.append((st.st_mtime_ns, st.st_size, entry.path))
    except OSError:
        return {'removed': 0, 'freed_bytes': 0, 'remaining_bytes': 0}

    if total <= max_bytes:
        return {'removed': 0, 'freed_bytes': 0, 'remaining_bytes': total}

    target = min(max(0, target_bytes), max_bytes)
    entries.sort(key=lambda item: item[0])
    removed = 0
    freed = 0
    for _mtime, size, path in entries:
        if total <= target:
            break
        try:
            os.unlink(path)
        except OSError:
            continue
        total -= size
        freed += size
        removed += 1
    if removed and logger is not None:
        logger.info(f'已回收 {removed} 个旧 OpenVINO .cl_cache（释放 {freed / (1024 * 1024):.1f} MB，'
                    f'剩余 {total / (1024 * 1024):.1f} MB）')
    return {'removed': removed, 'freed_bytes': freed, 'remaining_bytes': total}


def _schedule_cl_cache_prune(cache_dir, logger=None):
    global _prune_started
    if _prune_started:
        return
    _prune_started = True

    def worker():
        set_background_thread_priority()
        prune_cl_cache(cache_dir, logger=logger)

    threading.Thread(target=worker, name='OcrCachePrune', daemon=True).start()


def get_ocr_backend_status():
    """Return read-only status dict for UI/diagnostics without triggering OpenVINO init."""
    backend = _last_backend
    if backend is None:
        try:
            from ok import og
            executor = getattr(og, 'executor', None)
            lib = getattr(executor, 'ocr_lib', None)
            if isinstance(lib, IntelGpuOCR):
                backend = lib
        except Exception:
            backend = None
    if backend is None:
        return {'ready': False, 'device': '', 'device_name': '', 'fallback_reason': 'none', 'is_fallback': False}
    reason = getattr(backend, 'fallback_reason', 'none') or 'none'
    device = getattr(backend, 'device', '') or ''
    return {
        'ready': True,
        'device': device,
        'device_name': getattr(backend, 'device_name', '') or '',
        'fallback_reason': reason,
        'is_fallback': reason != 'none' or device == 'CPU',
    }


def select_intel_igpu(core):
    """GPU ordinals can change after a driver update; check adapter identity."""
    ov = _import_openvino()
    rejected = []
    for index in core.get_property('GPU', 'AVAILABLE_DEVICES'):
        device = f'GPU.{index}'
        try:
            name = core.get_property(device, 'FULL_DEVICE_NAME')
            kind = core.get_property(device, 'DEVICE_TYPE')
        except RuntimeError as error:
            rejected.append(f'{device}: {error}')
            continue
        if kind == ov.properties.device.Type.INTEGRATED and 'intel' in name.casefold():
            return device, name
        rejected.append(f'{device}: {name}, {kind}')
    raise RuntimeError('；'.join(['未找到可用的 Intel 核显', *rejected]))


class _DynamicPredictor(PredictBase):
    def __init__(self, model_dir, use_openvino=True, use_npu=False, logger=None,
                 force_static_shape=False, openvino_num_requests=1,
                 openvino_cpu_cache_capacity=16):
        # Keep the library's asynchronous run/decoding path, replacing only its
        # NPU/CPU-only compilation policy. Never pass GPU/AUTO/MULTI/HETERO.
        ov = _import_openvino()
        self.is_openvino = True
        self.is_npu = False
        self.force_shape = None
        self.model_dir = str(model_dir)
        self.logger = logger
        model = self._core.read_model(self.model_dir)
        if not model.inputs[0].partial_shape.is_dynamic:
            raise RuntimeError(f'OCR 模型必须支持动态输入：{model_dir}')
        options = {'PERFORMANCE_HINT': 'LATENCY'}
        if self._device == 'CPU':
            options['CPU_RUNTIME_CACHE_CAPACITY'] = str(openvino_cpu_cache_capacity)
        self.session = self._core.compile_model(model, self._device, options)
        actual = self.session.get_property('EXECUTION_DEVICES')
        actual = [actual] if isinstance(actual, str) else list(actual)
        if actual != [self._device]:
            raise RuntimeError(f'OCR 执行设备不匹配，指定设备 {self._device}，实际设备 {actual}')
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


# The library constructors' super() calls reach our compilation policy, while
# their preprocessing and recognition implementations stay unchanged.
class _Detector(TextDetector, _DynamicPredictor):
    def __init__(self, args, core, device):
        self._core, self._device = core, device
        super().__init__(args)


class _Recognizer(TextRecognizer, _DynamicPredictor):
    def __init__(self, args, core, device):
        self._core, self._device = core, device
        super().__init__(args)


class IntelGpuOCR(ONNXPaddleOcr):
    def __init__(self, logger=None, **kwargs):
        global _last_backend
        self._backend_lock = threading.RLock()
        self.fallback_reason = 'none'
        kwargs.update(use_openvino=True, use_npu=False, use_angle_cls=False)
        super().__init__(logger=logger, **kwargs)
        _last_backend = self
        self._log_backend('OCR 后端已就绪')

    def _initialize_models(self, params):
        ov = _import_openvino()
        self.args = params
        self.use_angle_cls = False
        self.drop_score = params.drop_score
        self.crop_image_res_index = 0
        self._core = ov.Core()
        cache = ocr_cache_dir()
        cache.mkdir(parents=True, exist_ok=True)
        # OpenVINO owns compiled-cache compatibility checks, including drivers.
        self._core.set_property({'CACHE_DIR': str(cache)})
        try:
            device, name = select_intel_igpu(self._core)
            self._load_models(device, name)
            self._smoke_test()
            _schedule_cl_cache_prune(cache, logger=getattr(self, 'logger', None))
        except RuntimeError as error:
            self.fallback_reason = ' '.join(str(error).split())
            self._load_cpu()

    def _load_models(self, device, name):
        detector = _Detector(self.args, self._core, device)
        recognizer = _Recognizer(self.args, self._core, device)
        self.text_detector, self.text_recognizer = detector, recognizer
        self.device, self.device_name = device, name

    def _load_cpu(self):
        self._load_models('CPU', self._core.get_property('CPU', 'FULL_DEVICE_NAME'))
        self._smoke_test()

    def _log_backend(self, event):
        ov = _import_openvino()
        shapes = ', '.join(
            f'{label}={component.session.inputs[0].partial_shape}'
            for label, component in (('det', self.text_detector), ('rec', self.text_recognizer))
        )
        is_fallback = self.fallback_reason != 'none'
        level = self.logger.warning if is_fallback else self.logger.info
        reason = self.fallback_reason if is_fallback else '无'
        level(f'{event} | 设备={self.device} | 名称={self.device_name} | 输入=动态 '
              f'({shapes}) | 回退设备=CPU | 独立显卡=禁止 | NPU=禁用 '
              f'| 自检=通过 | OpenVINO={ov.__version__} | 回退原因={reason}')

    def _notify_runtime_fallback(self):
        try:
            from ok import og
            if getattr(og, 'main_window', None) is None:
                return
            from ok.core.events import communicate
            communicate.notification.emit(
                f'Intel 核显 OCR 运行异常，已自动回退到 CPU：{self.fallback_reason}',
                'OCR 后端已切换',
                True,
                False,
                None,
                None,
                None,
            )
        except Exception:
            pass

    def _smoke_test(self):
        frame = self._npu_test_frame()
        for image in (frame, cv2.resize(frame, (320, 80))):
            result = ONNXPaddleOcr.ocr(self, image)
            texts = ''.join(text for _, (text, _) in result[0]).casefold()
            if 'okscript' not in texts:
                raise RuntimeError(f'OCR 后端自检失败：{texts!r}')

    def ocr(self, *args, **kwargs):
        # Notification and task callers may overlap; switch both models together
        # and retry only once after a GPU inference failure.
        with self._backend_lock:
            try:
                return super().ocr(*args, **kwargs)
            except RuntimeError as error:
                if self.device == 'CPU':
                    raise
                self.fallback_reason = ' '.join(str(error).split())
                self._load_cpu()
                self._log_backend('OCR 后端已切换至 CPU')
                self._notify_runtime_fallback()
                return super().ocr(*args, **kwargs)


def install_ocr_backend():
    """Use the normal framework factory without editing installed packages."""
    onnx_paddleocr.ONNXPaddleOcr = IntelGpuOCR
