"""EchoDesk 的独立地图页可在展开侧栏时使用，测试只写临时目录。"""
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication

from ok import Config, og
from ok.ui.qt.kit.navigation import EXPANDED_WIDTH
from ok.util.clazz import init_class_by_name
from src.coco.gui.MapPanel import status_line
from src.coco.gui.MapTab import MapTab
from src.coco.mapoverlay import BACKGROUND, DEFAULTS, LOCAL_ONLY, NO_GAME, ON
from src.coco.mapoverlay.host import MapOverlay


class MapTabTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_registered_tab_reuses_host_when_window_is_rebuilt(self):
        from config import config

        with tempfile.TemporaryDirectory() as path, patch.object(Config, 'config_folder', path), \
                patch.object(og, 'config', {}), patch.object(og, 'device_manager', None):
            owner = init_class_by_name(*config['my_app'], None)
            with patch.object(og, 'my_app', owner, create=True):
                spec, = (row for row in config['custom_tabs'] if row[1] == 'MapTab')
                tab = init_class_by_name(*spec)
                self.addCleanup(tab.deleteLater)
                self.addCleanup(tab.close)
                self.assertIsNone(owner.map_overlay)
                owner.on_show_main_window(tab.window())
                host = owner.map_overlay
                self.addCleanup(host.dispose)
                tab.show()
                self.app.processEvents()
                self.assertEqual(tab.name, '悬浮大地图')
                self.assertFalse(tab.icon.isNull())
                self.assertFalse(host.settings[ON])
                self.assertFalse(host.running)
                self.assertIs(tab.panel._host, host)
                routes = host.trails()[0]
                self.assertEqual((len(routes), len({row['set'] for row in routes})), (8, 7))
                tab.panel.keep_switch.setChecked(True)
                owner.on_show_main_window(tab.window())
                self.assertIs(owner.map_overlay, host)
                self.assertTrue(host.settings['keep'])
                self.assertIsNone(owner.key_bar)

    def test_native_client_hint_keeps_mark_counts(self):
        for state in (BACKGROUND, NO_GAME):
            _, text = status_line({**DEFAULTS, ON: True}, {'state': state, 'marks': 124, 'kept': 37})
            for part in ('本机', '前台', '原生客户端', '124', '37'):
                self.assertIn(part, text)

    def test_cloud_game_or_child_session_explains_offline_routes(self):
        tone, text = status_line({**DEFAULTS, ON: True}, {'state': LOCAL_ONLY})
        self.assertEqual(tone, 'warning')
        for part in ('云游戏', '子会话', '管理路线'):
            self.assertIn(part, text)

    def test_route_actions_and_hotkeys_fit_expanded_sidebar(self):
        with tempfile.TemporaryDirectory() as path, patch.object(Config, 'config_folder', path):
            host = MapOverlay()
            self.addCleanup(host.dispose)
            with patch.object(og, 'my_app', SimpleNamespace(map_overlay=host), create=True):
                tab = MapTab()
                self.addCleanup(tab.deleteLater)
                self.addCleanup(tab.close)
                tab.show()
                card = tab.panel.trail_card
                # 选中跨地图的预装路线，显示较长的地图统计和全部操作。
                row = max(host.trails()[0], key=lambda trail: len(trail['maps']))
                next(cell for cell in card.wall.cells if cell.entry[0][1] == row['id'] and
                     cell.entry[1] == row['set']).click()
                self.assertFalse(host.running)
                for width in (1200, 960):
                    with self.subTest(window_width=width):
                        tab.resize(width - EXPANDED_WIDTH, 600)
                        self.app.processEvents()
                        self.app.processEvents()
                        self.assertLessEqual(tab.view.width(), tab.viewport().width())
                        self.assertTrue(card.remove_button.isVisible())
                        self.assertTrue(card.rect().contains(card.remove_button.geometry()))
                        for _, cap, _, _ in tab.panel.hotkeys:
                            cell = cap.parentWidget()
                            self.assertTrue(cell.parentWidget().rect().contains(cell.geometry()))
