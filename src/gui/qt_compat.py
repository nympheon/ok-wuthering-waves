"""EchoDesk adaptations for the Qt hooks in ok-script 3.0.38."""
from PySide6.QtWidgets import QApplication
import shiboken6

from ok.ui.qt.kit import inputs
from ok.ui.qt.tasks import mouse_buttons


def _remove_input_filters():
    """Detach Python filters before widget destruction can re-enter them."""
    app = QApplication.instance()
    mouse = mouse_buttons._global_mouse_filter
    if mouse is not None:
        app.removeEventFilter(mouse)
        mouse_buttons._global_mouse_filter = None

    # The wheel filter is shared across widgets. Qt detaches it everywhere on deletion.
    wheel = inputs._focused_wheel_filter
    if wheel is not None and shiboken6.isValid(wheel):
        shiboken6.delete(wheel)
    inputs._focused_wheel_filter = None

    for widget in app.allWidgets():
        guard = getattr(widget, '_touch_scroll_click_guard', None)
        if guard is not None and shiboken6.isValid(guard):
            guard._deactivate()
            app.removeEventFilter(guard)


def install_qt_compat(app):
    if not isinstance(getattr(app, 'app', None), QApplication):
        return
    app.app.aboutToQuit.connect(_remove_input_filters)
    # The bundled controller translates the final part of the resolution warning
    # itself and doesn't yet read supported_resolution['hint'].
    controller = app.start_controller
    translate = controller.tr

    def with_resolution_hint(message):
        text = translate(message)
        if message == ', the supported min resolution is {min_size}':
            text += '。推荐在游戏设置里改成 1920×1080 窗口模式'
        return text

    controller.tr = with_resolution_hint
