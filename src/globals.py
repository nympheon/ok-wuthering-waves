from ok import Logger, og

logger = Logger.get_logger(__name__)


class Globals:

    def __init__(self, exit_event):
        if ((og.config or {}).get('gui') or {}).get('type') == 'qt':
            from src.gui.SourceAboutTab import install_source_ui
            from src.gui.qt_compat import install_qt_compat
            from src.identity import apply_qt_identity
            apply_qt_identity()
            install_source_ui()
            install_qt_compat(og.app)
        self.mini_map_arrow = None
        self.logged_in = False
        self.key_bar = None
        self.map_overlay = None
        # DeviceManager shares this browser config and reads it when creating capture.
        if og.config.get('browser'):
            from src.cloud_compat import apply_browser_settings
            apply_browser_settings(og.config['browser'])
            if og.config['browser']:
                from src.cloud_window import monitor_cloud_window
                monitor_cloud_window(exit_event)
                from src.cloud_input import monitor_cloud_cursor
                monitor_cloud_cursor(exit_event)

    def on_show_main_window(self, main_window):
        # Qt 重建主窗口时复用同一个地图进程，开关关闭时只加载本地设置。
        if self.map_overlay is not None:
            return
        try:
            from PySide6.QtWidgets import QApplication
            from src.coco.mapoverlay.host import MapOverlay
            self.map_overlay = MapOverlay(device_manager=og.device_manager)
            QApplication.instance().aboutToQuit.connect(self.map_overlay.dispose)
        except Exception as error:
            logger.error('悬浮大地图初始化失败', error)

    def ensure_key_bar(self):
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


if __name__ == "__main__":
    glbs = Globals(exit_event=None)
