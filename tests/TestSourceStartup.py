import importlib
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QPushButton
from ok import og
from ok.ui.qt.MainWindow import MainWindow

from src.globals import Globals
from src.gui.SourceAboutTab import SourceAboutTab
from src.identity import configure_process_identity


class TestSourceStartup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_source_startup_installs_page_without_updater_or_links(self):
        about_module = importlib.import_module('ok.ui.qt.about.AboutTab')
        with patch.object(about_module, 'AboutTab'), patch.object(og, 'config', {'gui': {'type': 'qt'}}):
            Globals(None)
            page = about_module.AboutTab({'gui_title': '回声 · EchoDesk'})
            try:
                self.assertIsInstance(page, SourceAboutTab)
                self.assertIsNone(page.update_card)
                self.assertIsNone(page.choose_update_source())
                self.assertIsNotNone(page.runtime_info)
                self.assertIsNotNone(page.export_button)
                self.assertIsNotNone(page.import_button)
                self.assertEqual(self.app.applicationName(), 'EchoDesk')
                self.assertEqual(self.app.applicationDisplayName(), '回声 · EchoDesk')
                self.assertEqual(self.app.organizationName(), 'Nympheon')
                self.assertEqual(self.app.desktopFileName(), 'Nympheon.EchoDesk')
                # The real framework returns before invoking an update check.
                MainWindow._startup_update_check(SimpleNamespace(about_tab=page))
            finally:
                page.deleteLater()

    def test_login_choices_are_independent_and_single_use(self):
        module = importlib.import_module('src.gui.SourceAboutTab')
        page = SourceAboutTab({})
        self.addCleanup(page.deleteLater)
        self.assertFalse(page.export_login_switch.isChecked())
        self.assertFalse(page.import_login_switch.isChecked())
        with patch.object(module.QFileDialog, 'getOpenFileName', return_value=('in.zip', '')), \
                patch.object(module.QFileDialog, 'getSaveFileName', return_value=('out.zip', '')) as save, \
                patch.object(module, 'inspect_archive', return_value={'version': 2, 'includes_login': True}), \
                patch.object(module, 'Dialog') as dialog, patch.object(module, 'show_toast'), \
                patch.object(module, 'import_config') as restore, \
                patch.object(module, 'export_config', return_value={'files': 1, 'bytes': 42}) as export:
            page.import_login_switch.setChecked(True)
            dialog.return_value.exec.return_value = False
            page._import_user_data()
            self.assertFalse(page.import_login_switch.isChecked())
            self.assertIn('kept', dialog.call_args.args[2])
            page._export_user_data()
            export.assert_called_once_with(Path.cwd(), Path('out.zip'), include_login=False)
            page.export_login_switch.setChecked(True)
            save.return_value = ('', '')
            page._export_user_data()
            self.assertFalse(page.export_login_switch.isChecked())
            page._import_user_data()
            restore.assert_not_called()
            save.return_value = ('out.zip', '')
            page.export_login_switch.setChecked(True)
            page._export_user_data()
            self.assertTrue(export.call_args.kwargs['include_login'])
            self.assertFalse(page.export_login_switch.isChecked())
            page.import_login_switch.setChecked(True)
            dialog.return_value.exec.return_value = True
            restore.side_effect = OSError('test failure')
            page._import_user_data()
            self.assertTrue(restore.call_args.kwargs['include_login'])
            self.assertFalse(page.import_login_switch.isChecked())

    def test_headless_globals_do_not_install_qt_page(self):
        with patch.object(og, 'config', {'gui': None}), \
                patch('src.gui.SourceAboutTab.install_source_ui') as install:
            Globals(None)
        install.assert_not_called()

    def test_partial_restore_names_the_folder_that_kept_local_files(self):
        module = importlib.import_module('src.gui.SourceAboutTab')
        page = SourceAboutTab({})
        self.addCleanup(page.deleteLater)
        merged = 'configs/custom_teams'
        synced = 'configs/custom_team_variants'
        result = {'files': 2, 'merged_team_roots': [merged], 'skipped': ['restore failed']}
        with patch.object(module.QFileDialog, 'getOpenFileName', return_value=('in.zip', '')), \
                patch.object(module, 'inspect_archive', return_value={'complete_team_roots': {synced: ['T/v/A.py']}}), \
                patch.object(module, 'Dialog') as dialog, patch.object(module, 'show_toast') as toast, \
                patch.object(module, 'import_config', return_value=result):
            dialog.return_value.exec.return_value = True
            page._import_user_data()
            self.assertIn(synced, dialog.call_args.args[2])
            self.assertIn(merged, toast.call_args.args[1])
            self.assertNotIn(synced, toast.call_args.args[1])
            self.assertEqual(toast.call_args.kwargs['tone'], 'warning')

    def test_startup_disables_shortcut_creation_and_settings(self):
        global_options = importlib.import_module('ok.util.GlobalConfig')
        shortcut = importlib.import_module('ok.util.shortcut')
        window_module = importlib.import_module('ok.ui.qt.MainWindow')
        from ok.util.config import Config

        with tempfile.TemporaryDirectory() as folder, \
                patch.object(Config, 'config_folder', folder), \
                patch.object(global_options, 'shortcut_supported'), \
                patch('pyappify.create_shortcut', return_value=[]) as create:
            configure_process_identity()
            settings = global_options.GlobalConfig([global_options.create_basic_options()])
            global_options.register_basic_options(settings)
            option = settings.config_options['Basic Options']
            for key in (global_options.CREATE_START_MENU_SHORTCUT, global_options.CREATE_DESKTOP_SHORTCUT):
                self.assertTrue(option.config_type[key]['hidden'])
            enabled_preferences = {
                global_options.CREATE_START_MENU_SHORTCUT: True,
                global_options.CREATE_DESKTOP_SHORTCUT: True,
            }
            for startup in (shortcut.create_app_shortcut, window_module.create_app_shortcut):
                worker = startup(enabled_preferences)
                if worker is not None:
                    worker.join()
            create.assert_not_called()

    def test_startup_leaves_opencv_parallelism_to_the_runtime(self):
        with patch('os.cpu_count', return_value=24), patch('cv2.setNumThreads') as override, \
                patch('ok.config_logger'), patch('ok.util.GlobalConfig.shortcut_supported'):
            configure_process_identity()
            override.assert_not_called()


if __name__ == '__main__':
    unittest.main()
