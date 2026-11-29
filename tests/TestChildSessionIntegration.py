import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from ok.device.capture_methods.child_session import ChildSessionCaptureMethod, ChildSessionWindow
from ok.device.interaction_methods.child_session import ChildSessionInteraction
from src.coco.f_key_start import FKeyStart
from src.coco.macrokit import MacroKit
from src.coco.recorder.manual import ManualDriver
from src.task.RahaiBlocksTask import RahaiBlocksTask


class TestChildSessionIntegration(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.call.return_value = {'exists': True, 'foreground': True}
        exit_event = Event()
        self.window = ChildSessionWindow(self.client, exit_event)
        capture = ChildSessionCaptureMethod(self.client, self.window, exit_event)
        self.interaction = ChildSessionInteraction(capture, self.window, self.client)
        manager = SimpleNamespace(hwnd_window=self.window, capture_method=capture,
                                  get_preferred_device=lambda: {'device': 'windows'})
        self.executor = SimpleNamespace(interaction=self.interaction, device_manager=manager)

    def test_macro_long_press_goes_to_child_agent(self):
        holder = MacroKit()
        holder.task = SimpleNamespace(executor=self.executor, mouse_down=self.interaction.mouse_down)

        with patch('src.coco.macrokit.send_input_left') as host_press:
            self.assertFalse(holder.attack_down(direct=True))

        host_press.assert_not_called()
        self.client.call.assert_called_once_with('mouse_down', x=-1, y=-1, key='left')

    def test_rahai_uses_child_interaction_for_board_input(self):
        task = SimpleNamespace(
            executor=self.executor, hwnd=self.window, frame=np.zeros((720, 1280, 3), dtype=np.uint8),
            next_frame=Mock(), wait_until=Mock(return_value=True), _stage_list=Mock(),
            _drag_ready=RahaiBlocksTask._drag_ready, _first_page=Mock(return_value=[]),
            _scroll_stages=Mock(return_value=([], False)), log_info=Mock(),
        )
        with patch('src.task.RahaiBlocksTask.PynputInteraction') as host_interaction:
            RahaiBlocksTask.run(task)

        host_interaction.assert_not_called()
        task._scroll_stages.assert_called_once_with(self.interaction, 1, [])

    def test_host_hotkeys_do_not_use_child_window_focus(self):
        game = SimpleNamespace(hwnd=self.window, is_browser=lambda: False)
        self.assertFalse(FKeyStart(game)._game_in_foreground())
        self.assertEqual(0, ManualDriver._game_window(self.executor))
        self.client.call.assert_not_called()
