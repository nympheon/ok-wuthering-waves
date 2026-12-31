import time

from ok import Logger, PostMessageInteraction
from src.task.MouseResetTask import MouseResetTask

logger = Logger.get_logger(__name__)
FRONT_WAIT = 2.0  # 切前台以后最多等几秒看切过去没有


class WWOneTimeTask:
    # 开跑时把鸣潮切到前台: 深塔、矩阵、海墟切; 刷4C 不切(后台输入, 很多人挂在后面刷)
    game_to_front = False

    def run(self):
        # Reset interrupted rotations on the executor before startup can sleep.
        if hasattr(self, 'reset_combat_state'):
            self.reset_combat_state('onetime task start')
        mouse_reset_task = self.executor.get_task_by_class(MouseResetTask)
        mouse_reset_task.run()
        if isinstance(self.executor.interaction, PostMessageInteraction):
            self.executor.interaction.activate()
        if self.game_to_front and not self.is_browser():
            self.bring_game_to_front()
        self.sleep(0.5)

    def bring_game_to_front(self):
        """长按跨切人需要前台窗口。Windows 拒绝切换时提醒用户并继续任务。"""
        window = self.hwnd
        if window is None or getattr(window, 'is_child_session', False) or window.is_foreground():
            return True
        window.bring_to_front()
        deadline = time.time() + FRONT_WAIT
        while not window.is_foreground():
            if time.time() >= deadline:
                self.log_info('鸣潮没切到前台(Windows 没让切), 请点一下游戏窗口: 在后台打, 按住左键切人的队会断轴')
                return False
            self.sleep(0.1)
        logger.info('game window brought to front')
        return True
