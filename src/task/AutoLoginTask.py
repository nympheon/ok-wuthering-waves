import time

from ok import TriggerTask, Logger
from src.scene.WWScene import WWScene
from src.task.BaseWWTask import BaseWWTask
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)

LOGIN_MONTHLY_CARD_WINDOW = 60  # seconds after login in which the monthly card can still pop up


class AutoLoginTask(BaseWWTask, TriggerTask):
    _saw_login = False
    _monthly_card_deadline = 0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.default_config = {'_enabled': True}
        self.trigger_interval = 5
        self.name = "🔑 Auto Login"
        self.icon = task_icon('login')
        self.description = "Auto Login After Game Starts"

    def run(self):
        state = self.log_state()
        if state is not None and state.month_card_open and self.monthly_card_config.get('Check Monthly Card'):
            if self.handle_monthly_card():
                self._monthly_card_deadline = 0
                return True
        if self.logged_in:
            # The world is visible for a moment before the monthly card covers it.
            if time.monotonic() < self._monthly_card_deadline and self.handle_monthly_card():
                self._monthly_card_deadline = 0
                return True
        elif self.scene.in_team(self.in_team_and_world):
            self.logged_in = True
            if state is not None and state.login_success_at > 0 and time.time() - state.login_success_at < 30:
                self._saw_login = True
            self._after_login()
        else:
            result = self.wait_login()
            if self.login_screen_visible or (
                    state is not None and state.login_success_at > 0 and time.time() - state.login_success_at < 30):
                self._saw_login = True
            if self.logged_in:
                self._after_login()
            return result

    def _after_login(self):
        if self._saw_login and self.monthly_card_config.get('Check Monthly Card'):
            self._monthly_card_deadline = time.monotonic() + LOGIN_MONTHLY_CARD_WINDOW
        self._saw_login = False
