import gettext
import importlib
import os
import runpy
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

    def test_qt_resolution_hint_and_input_filter_cleanup(self):
        from PySide6.QtWidgets import QScrollArea, QSpinBox
        from ok.ui.qt.kit import inputs
        from ok.ui.qt.tasks import mouse_buttons
        from ok.ui.qt.util.touch_scroll import enable_touch_scrolling
        from src.gui.qt_compat import install_qt_compat, _remove_input_filters
        import shiboken6

        area, spin = QScrollArea(), QSpinBox()
        self.addCleanup(area.deleteLater)
        self.addCleanup(spin.deleteLater)
        controller = SimpleNamespace(tr=str)
        install_qt_compat(SimpleNamespace(app=self.app, start_controller=controller))
        self.addCleanup(self.app.aboutToQuit.disconnect, _remove_input_filters)
        self.assertEqual(controller.tr('Ready'), 'Ready')
        self.assertIn('1920×1080', controller.tr(', the supported min resolution is {min_size}'))
        with patch.object(inputs, '_focused_wheel_filter', None), \
                patch.object(mouse_buttons, '_global_mouse_filter', None), \
                patch.object(QApplication, 'allWidgets', return_value=[area, spin]):
            enable_touch_scrolling(area)
            mouse_buttons.ensure_global_filter()
            inputs.require_focus_for_wheel(spin)
            wheel = inputs._focused_wheel_filter
            self.assertIsNotNone(mouse_buttons._global_mouse_filter)
            self.assertTrue(area._touch_scroll_click_guard._active)
            self.assertTrue(shiboken6.isValid(wheel))
            _remove_input_filters()
            self.assertIsNone(mouse_buttons._global_mouse_filter)
            self.assertFalse(area._touch_scroll_click_guard._active)
            self.assertFalse(shiboken6.isValid(wheel))

    def test_desktop_and_headless_use_simplified_chinese_without_saving_preferences(self):
        from ok.ui.qt.common.config import Language, cfg

        root = Path(__file__).resolve().parents[1]
        with patch.object(cfg, 'language', Language.ENGLISH), patch.object(cfg, 'save') as save:
            app_config = runpy.run_path(str(root / 'config.py'))['config']
            self.assertEqual('zh_CN', app_config['locale'])
            self.assertEqual('zh_CN', cfg.language.value.name())
            save.assert_not_called()

    def test_main_quest_translations_are_compiled(self):
        folder = Path(__file__).resolve().parents[1] / 'i18n'
        locales = {'zh_CN', 'zh_TW', 'es_ES', 'ko_KR', 'ja_JP'}
        for ext in ('po', 'mo'):
            self.assertEqual(locales, {p.parents[1].name for p in folder.glob(f'*/LC_MESSAGES/ok.{ext}')})
        for locale in locales:
            with self.subTest(locale=locale):
                tr = gettext.translation('ok', localedir=folder, languages=[locale]).gettext
                for key in ('🧭 Auto Main Quest', 'Main Quest Stuck - Manual Takeover Needed',
                            'Automatic control restored. Main quest continues.'):
                    self.assertNotEqual(tr(key), key)

    def test_settings_keep_theme_and_debug_generation_uses_one_catalog(self):
        from ok.ui.qt.settings import settings_page
        from src.gui.SourceAboutTab import install_source_ui

        app = SimpleNamespace(to_translate={'Team Setup'}, tr=str)
        with patch.object(og, 'app', app), patch.object(og, 'executor', None), \
                patch.object(settings_page, 'SettingsPage', settings_page.SettingsPage), \
                patch('ok.core.translation.update_po_file') as generate:
            install_source_ui()
            install_source_ui()
            settings = settings_page.SettingsPage()
            self.addCleanup(settings.deleteLater)
            self.assertTrue(settings.language_combo.parentWidget().isHidden())
            self.assertFalse(settings.theme_tabs.parentWidget().isHidden())
            app.gen_tr_po_files()
            generate.assert_called_once_with(app.to_translate, 'zh_CN')

    def test_restored_task_and_global_settings_are_reloaded_in_place(self):
        from ok.util.config import Config
        from src.gui.SourceAboutTab import reload_restored_settings
        with tempfile.TemporaryDirectory() as tmp:
            defaults = {'enabled': False, 'count': 1}
            a = Config('task', defaults, folder=tmp)
            b = Config('global', defaults, folder=tmp)
            c = Config('unchanged', defaults, folder=tmp)
            tasks = [SimpleNamespace(config=cfg) for cfg in (a, c)]
            executor = SimpleNamespace(get_all_tasks=lambda: tasks,
                                       global_config=SimpleNamespace(configs={'global': b}))
            for cfg in (a, b, c):
                Path(cfg.config_file).write_text('{"enabled":false,"count":9}', encoding='utf-8')
            failures = reload_restored_settings(Path(tmp), ['task.json', 'global.json'], executor, None)
            self.assertFalse(failures)
            for cfg in (a, b):
                cfg['enabled'] = True
                self.assertIn('"count": 9', Path(cfg.config_file).read_text(encoding='utf8'))
            self.assertEqual(c['count'], 1)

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
