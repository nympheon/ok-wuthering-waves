import os.path

import cv2

from ok import Config, Logger, get_path_relative_to_exe, og

logger = Logger.get_logger(__name__)


class Globals:

    def __init__(self, exit_event):
        if ((og.config or {}).get('gui') or {}).get('type') == 'qt':
            from src.gui.SourceAboutTab import install_source_ui
            from src.identity import apply_qt_identity
            apply_qt_identity()
            install_source_ui()
        self._yolo_model = None
        self.mini_map_arrow = None
        self.logged_in = False
        self.key_bar = None
        # DeviceManager shares this browser config and reads it when creating capture.
        if og.config.get('browser'):
            from src.cloud_compat import apply_browser_settings
            apply_browser_settings(og.config['browser'])
            if og.config['browser']:
                from src.cloud_window import monitor_cloud_window
                monitor_cloud_window(exit_event)
                from src.cloud_input import monitor_cloud_cursor
                monitor_cloud_cursor(exit_event)

    def ensure_key_bar(self):
        # 换语言会重建主窗口, 悬浮按键框是另一个独立窗口, 只建一次
        if self.key_bar is not None:
            return self.key_bar
        executor = getattr(og, 'executor', None)
        if executor is None:
            return None
        try:
            from PySide6.QtWidgets import QApplication
            from src.coco.keybar.bar import KeyBar
            self.key_bar = KeyBar(executor.global_config.get_config('Basic Options'))
            if app := QApplication.instance():
                app.aboutToQuit.connect(self.key_bar.dispose)
        except Exception as error:
            logger.error('悬浮按键框没建起来', error)
        return self.key_bar

    @property
    def yolo_model(self):
        if self._yolo_model is None:
            weights = get_path_relative_to_exe(os.path.join("assets", "echo_model", "echo.onnx"))
            if not og.config.get("ocr").get("params").get("use_openvino"):
                try:
                    from src.OnnxYolo8Detect import OnnxYolo8Detect
                except ImportError as error:
                    logger.warning(f"ONNX Runtime 不可用，声骸识别回退到 OpenVINO：{error}")
                else:
                    logger.info("声骸识别使用 ONNX Runtime YOLOv8")
                    self._yolo_model = OnnxYolo8Detect(weights=weights)
            if self._yolo_model is None:
                logger.info("声骸识别使用 OpenVINO YOLOv8")
                from src.OpenVinoYolo8Detect import OpenVinoYolo8Detect
                self._yolo_model = OpenVinoYolo8Detect(weights=weights)
        return self._yolo_model

    def yolo_detect(self, image, threshold=0.6, label=-1):
        return self.yolo_model.detect(image, threshold=threshold, label=label)


if __name__ == "__main__":
    glbs = Globals(exit_event=None)
