"""Application identity for the personal EchoDesk source build."""

import ctypes
import logging
import os
from functools import partial

APP_NAME = 'EchoDesk'
DISPLAY_NAME = '回声 · EchoDesk'
APP_ID = 'Nympheon.EchoDesk'
ORGANIZATION_NAME = 'Nympheon'
LOG_NAME = 'echodesk'


def configure_process_identity():
    import ok
    import ok.util.GlobalConfig as global_options
    from ok.util.logger import config_logger

    # Disable both startup creation and the framework's shortcut settings.
    global_options.shortcut_supported = lambda: False
    # The pinned framework resolves this callable before constructing the app.
    ok.config_logger = partial(config_logger, name=LOG_NAME)
    if (os.cpu_count() or 0) >= 16:
        try:
            import cv2
            cv2.setNumThreads(8)
        except Exception:
            pass
    if os.name == 'nt':
        setter = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        setter.argtypes = [ctypes.c_wchar_p]
        setter.restype = ctypes.c_long
        result = setter(APP_ID)
        if result < 0:
            logging.getLogger(__name__).warning('无法设置应用程序标识，HRESULT %s', result)


def apply_qt_identity():
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    if isinstance(app, QGuiApplication):
        app.setApplicationName(APP_NAME)
        app.setApplicationDisplayName(DISPLAY_NAME)
        app.setOrganizationName(ORGANIZATION_NAME)
        app.setDesktopFileName(APP_ID)
