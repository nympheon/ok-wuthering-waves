import math

from ok import TriggerTask, Logger
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)


class MouseResetTask(TriggerTask):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.default_config = {'_enabled': True}
        self.trigger_interval = 10
        self.name = "🖱️ Prevent Wuthering Waves from moving the mouse"
        self.icon = task_icon('settings')
        self.description = "Turn on if you mouse jumps around"
        self.mouse_pos = None

    def enable(self):
        super().enable()
        self.run()

    def run(self):
        if not self.enabled or not self._uses_host_cursor():
            return
        logger.debug('已安排鼠标位置复原')
        self.post_mouse_reset(0.01)

    def post_mouse_reset(self, delay):
        if self.enabled:
            self.handler.post(self.mouse_reset, delay, remove_existing=True)

    def mouse_reset(self):
        if not self.enabled or not self._uses_host_cursor():
            return
        try:
            import win32api

            current_position = win32api.GetCursorPos()
            hwnd = self.hwnd
            if self.mouse_pos and hwnd and hwnd.exists and not hwnd.visible:
                capture = getattr(self.executor.interaction, 'capture', None)
                if capture is None:
                    self.mouse_pos = None
                    self.post_mouse_reset(1)
                    return
                center_pos = capture.get_abs_cords(self.width_of_screen(0.5), self.height_of_screen(0.5))
                close_to_center = math.sqrt(
                    (current_position[0] - center_pos[0]) ** 2
                    + (current_position[1] - center_pos[1]) ** 2
                ) < 50
                distance = math.sqrt(
                    (current_position[0] - self.mouse_pos[0]) ** 2
                    + (current_position[1] - self.mouse_pos[1]) ** 2
                )
                if distance > 200 and close_to_center:
                    logger.info(f'将鼠标移回 {self.mouse_pos}')
                    win32api.SetCursorPos(self.mouse_pos)
                    self.post_mouse_reset(1)
                    return
            self.mouse_pos = current_position
            self.post_mouse_reset(0.002)
        except Exception as e:
            self.mouse_pos = None
            logger.error('复原鼠标位置时出错', e)
            if not isinstance(e, ImportError):
                self.post_mouse_reset(1)

    def _uses_host_cursor(self):
        return not self.is_browser() and getattr(self.hwnd, 'is_child_session', False) is not True
