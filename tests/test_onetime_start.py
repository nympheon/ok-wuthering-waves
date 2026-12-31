"""点开始时自动把鸣潮切到前台 (src/task/WWOneTimeTask.py)。

12-30 矩阵实机: 从 Coco 点开始, 在最前面的一直是 Coco, 鸣潮在后面打; 按住左键跨切人的绯洛穗断轴, 估 17240 只打了 3645。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_onetime_start
"""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.task.FarmEchoTask import FarmEchoTask  # noqa: E402
from src.coco.endgame.MatrixTask import MatrixTask  # noqa: E402
from src.coco.endgame.TowerTask import TowerTask  # noqa: E402
from src.coco.endgame.WastesTask import WastesTask  # noqa: E402
from src.task.WWOneTimeTask import WWOneTimeTask  # noqa: E402


class Window:
    """鸣潮的窗口: front 在不在前台; allowed Windows 让不让切; slow 切完要看几次才算到前台。"""

    def __init__(self, front=False, allowed=True, slow=0):
        self.front, self.allowed, self.slow, self.brought = front, allowed, slow, 0

    def bring_to_front(self):
        self.brought += 1
        self.front = self.allowed
        return self.allowed

    def is_foreground(self):
        if self.front and self.brought and self.slow:
            self.slow -= 1
            return False
        return self.front


class GameToFrontTest(unittest.TestCase):
    def start(self, window, game_to_front=True, browser=False):
        """跑一遍 WWOneTimeTask.run -> 日志。时间跟着 sleep 走, 不真等。"""
        logs, clock = [], [100.0]

        def sleep(seconds):
            clock[0] += seconds

        executor = SimpleNamespace(interaction=None,
                                   get_task_by_class=lambda cls: SimpleNamespace(run=lambda: None))
        task = SimpleNamespace(hwnd=window, executor=executor, log_info=logs.append, sleep=sleep,
                               game_to_front=game_to_front, is_browser=lambda: browser)
        task.bring_game_to_front = lambda: WWOneTimeTask.bring_game_to_front(task)
        with mock.patch('src.task.WWOneTimeTask.time.time', lambda: clock[0]):
            WWOneTimeTask.run(task)
        self.waited = clock[0] - 100.0
        return logs

    def test_brought_to_front(self):
        for slow in (0, 3):
            window = Window(slow=slow)
            self.assertEqual(self.start(window), [])
            self.assertEqual((window.brought, window.front), (1, True))

    def test_already_in_front(self):
        window = Window(front=True)
        self.assertEqual(self.start(window), [])
        self.assertEqual(window.brought, 0)

    def test_refused_by_windows(self):
        """点完开始又点了别的窗口, Windows 不让抢前台: 日志里让人自己点一下, 任务照跑, 不一直等。"""
        window = Window(allowed=False)
        logs = self.start(window)
        self.assertEqual(len(logs), 1)
        self.assertIn('请点一下游戏窗口', logs[0])
        self.assertEqual(window.brought, 1)
        self.assertLess(self.waited, 3)

    def test_browser_and_child_session_leave_host_focus_alone(self):
        window = Window()
        self.start(window, browser=True)
        window.is_child_session = True
        self.start(window)
        self.assertEqual(window.brought, 0)

    def test_which_tasks(self):
        """深塔、矩阵、海墟切; 刷4C 不切(很多人挂在后面刷)。"""
        self.assertEqual([task.game_to_front for task in (TowerTask, MatrixTask, WastesTask, FarmEchoTask)],
                         [True, True, True, False])
        window = Window()
        self.start(window, game_to_front=False)
        self.assertEqual(window.brought, 0)


if __name__ == '__main__':
    unittest.main()
