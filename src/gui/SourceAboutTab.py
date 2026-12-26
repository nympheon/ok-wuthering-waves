"""The local source build About page: version/disclaimer, runtime OCR summary, and config backup/restore."""

import json
from functools import partial
from importlib import import_module
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from ok import og
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import show_toast
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.switch import Switch
from ok.ui.qt.kit.theme import theme
from ok.ui.qt.settings.settings_page import SettingsPage
from ok.util.config import Config

from src.identity import DISPLAY_NAME
from src.ocr import get_ocr_backend_status, ocr_model_summary
from src.user_data_transfer import default_export_path, export_config, import_config, inspect_archive


def _tr(text):
    return og.app.tr(text) if og.app else text


def reload_restored_settings(working, restored, executor, window):
    """Refresh existing Config instances in place so bound controls keep their references."""
    if not restored or executor is None:
        return []
    from ok.ui.qt.tasks.config_form import ConfigForm
    from ok.ui.qt.widget.CustomTab import CustomTab
    from src.char.CharFactory import request_char_reload

    paths = {(working / rel).resolve() for rel in restored}
    tasks = executor.get_all_tasks()
    configs = [task.config for task in tasks]
    configs.extend(executor.global_config.configs.values())
    failed, updated = [], set()
    for config in configs:
        if not isinstance(config, Config) or id(config) in updated:
            continue
        path = Path(config.config_file).resolve()
        if path not in paths:
            continue
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig'))
            if not isinstance(data, dict):
                raise ValueError("Expected a settings object")
            if config.verify_config(data, config.default):
                config.save_file()
            updated.add(id(config))
        except (OSError, ValueError, TypeError):
            failed.append(path.name)
    if any(path.name == "default_character_sources.json" or "custom_teams" in path.parts for path in paths):
        request_char_reload(executor)
    if window is not None:
        for form in window.findChildren(ConfigForm):
            if id(form.config) in updated:
                form.update_config()
        for tab in window.findChildren(CustomTab):
            if refresh := getattr(tab, 'refresh_after_restore', None):
                refresh(paths)
    return failed


class SourceAboutTab(QWidget):
    update_card = None

    def __init__(self, config, exit_event=None, parent=None):
        super().__init__(parent)
        self._config = config or {}
        theme.install(self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        container = QWidget(scroll)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(28, 20, 28, 32)
        layout.setSpacing(14)

        # Card 1: App identity & disclaimer
        app_card = Card(container)
        app_layout = QVBoxLayout(app_card)
        app_layout.setContentsMargins(18, 16, 18, 16)
        app_layout.setSpacing(8)
        title = self._config.get('gui_title', DISPLAY_NAME)
        version = self._config.get('version', 'dev')
        app_layout.addWidget(Label(f'{title}', 'title', app_card))
        app_layout.addWidget(Label(f'个人源码版 · {version}', 'caption', app_card))
        if about_html := self._config.get('about'):
            disclaimer = Label('', 'body', app_card, word_wrap=True)
            disclaimer.setTextFormat(Qt.TextFormat.RichText)
            disclaimer.setText(about_html)
            app_layout.addWidget(disclaimer)
        folder_row = QHBoxLayout()
        logs_btn = Button('打开日志目录', 'folder', parent=app_card)
        logs_btn.clicked.connect(lambda: self._open_local_dir(Path.cwd() / 'logs'))
        cfg_btn = Button('打开配置目录', 'folder', parent=app_card)
        cfg_btn.clicked.connect(lambda: self._open_local_dir(Path(Config.config_folder or 'configs')))
        folder_row.addWidget(logs_btn)
        folder_row.addWidget(cfg_btn)
        folder_row.addStretch(1)
        app_layout.addLayout(folder_row)
        layout.addWidget(app_card)

        # Card 2: Runtime OCR diagnostics
        runtime_card = Card(container)
        runtime_layout = QVBoxLayout(runtime_card)
        runtime_layout.setContentsMargins(18, 16, 18, 16)
        runtime_layout.setSpacing(8)
        runtime_header = QHBoxLayout()
        runtime_header.addWidget(Label('OCR 运行状态', 'subtitle', runtime_card), 1)
        refresh_btn = Button('刷新', 'refresh', size='small', parent=runtime_card)
        refresh_btn.clicked.connect(self._refresh_runtime_info)
        runtime_header.addWidget(refresh_btn)
        runtime_layout.addLayout(runtime_header)
        self.runtime_info = Label('', 'secondary', runtime_card, word_wrap=True)
        self.runtime_info.setTextFormat(Qt.TextFormat.PlainText)
        runtime_layout.addWidget(self.runtime_info)
        layout.addWidget(runtime_card)

        # Card 3: Config export / import
        transfer_card = Card(container)
        transfer_layout = QVBoxLayout(transfer_card)
        transfer_layout.setContentsMargins(18, 16, 18, 16)
        transfer_layout.setSpacing(10)
        transfer_layout.addWidget(Label('配置备份与迁移', 'subtitle', transfer_card))
        transfer_layout.addWidget(Label(
            '一键备份或恢复所有任务配置、队伍代码/存档、角色默认代码、自动打本角色库与矩阵学习记录、'
            '悬浮按键学习及自定义脚本。云游戏登录态默认不包含，需单独勾选。',
            'caption', transfer_card, word_wrap=True,
        ))
        self.export_login_switch = Switch(False, transfer_card)
        self.import_login_switch = Switch(False, transfer_card)
        for switch, caption in (
            (self.export_login_switch, _tr('Include sensitive cloud login data in this export')),
            (self.import_login_switch, _tr('Restore sensitive cloud login data in this import')),
        ):
            login_row = QHBoxLayout()
            switch.setAccessibleName(caption)
            login_row.addWidget(switch)
            login_row.addWidget(Label(caption, 'secondary', transfer_card, word_wrap=True), 1)
            transfer_layout.addLayout(login_row)
        btn_row = QHBoxLayout()
        self.export_button = Button('导出配置备份', 'export', variant='primary', parent=transfer_card)
        self.export_button.clicked.connect(self._export_user_data)
        self.import_button = Button('导入配置备份', 'download', parent=transfer_card)
        self.import_button.clicked.connect(self._import_user_data)
        btn_row.addWidget(self.export_button)
        btn_row.addWidget(self.import_button)
        btn_row.addStretch(1)
        transfer_layout.addLayout(btn_row)
        layout.addWidget(transfer_card)

        layout.addStretch(1)
        scroll.setWidget(container)
        outer.addWidget(scroll)

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_runtime_info()

    def _refresh_runtime_info(self):
        ocr_info = get_ocr_backend_status()
        if not ocr_info['ready']:
            self.runtime_info.setText('OCR 后端：初始化中')
            return
        ocr_line = f"OCR 后端：{ocr_info['device']}（{ocr_info['device_name']}）"
        detail_line = (
            f"{ocr_model_summary(ocr_info, _tr)}\n动态输入 · 形状缓存 {ocr_info['cache_capacity']} · "
            '核显/独显/NPU 禁用'
        )
        self.runtime_info.setText(f'{ocr_line}\n{detail_line}')

    @staticmethod
    def _open_local_dir(path: Path):
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))

    def _export_user_data(self):
        include_login = self.export_login_switch.isChecked()
        self.export_login_switch.setChecked(False)
        working = Path.cwd()
        default_path = default_export_path(working)
        target, _ = QFileDialog.getSaveFileName(
            self, '导出 EchoDesk 配置备份', str(default_path), 'Zip Archive (*.zip)',
        )
        if not target:
            return
        try:
            stats = export_config(working, Path(target), include_login=include_login)
        except Exception as error:
            show_toast(self.window(), str(error), title='导出失败', tone='danger')
            return
        skipped = stats.get('skipped') or []
        note = _tr('Skipped {count} files.').format(count=len(skipped)) if skipped else ''
        show_toast(
            self.window(),
            f"已导出 {stats['files']} 个文件（{stats['bytes'] / (1024 * 1024):.2f} MB）{note}",
            title='导出成功',
            tone='warning' if skipped else 'success',
        )

    def _import_user_data(self):
        include_login = self.import_login_switch.isChecked()
        self.import_login_switch.setChecked(False)
        working = Path.cwd()
        source, _ = QFileDialog.getOpenFileName(
            self, '选择 EchoDesk 配置备份', str(Path.home() / 'Desktop'), 'Zip Archive (*.zip)',
        )
        if not source:
            return
        try:
            manifest = inspect_archive(Path(source))
        except Exception as error:
            show_toast(self.window(), str(error), title='无法读取备份', tone='danger')
            return
        has_login = bool(manifest.get('includes_login'))
        if has_login and not include_login:
            show_toast(
                self.window(),
                _tr('Enable login data for this import before opening this backup.'),
                title='需要显式确认',
                tone='warning',
            )
            return
        summary = (
            f"创建时间：{manifest.get('created_at', '未知')}\n"
            f"文件数量：{manifest.get('files', 0)} 个\n"
            f"覆盖目录：{', '.join(manifest.get('dirs', ()))}\n"
            f"包含云游戏登录态：{'是' if has_login else '否'}\n\n"
            '导入前会自动备份当前配置。导入后刷新已加载的任务设置，其他设置建议重启后使用。'
        )
        complete = manifest.get('complete_team_roots')
        if not complete:
            summary += '\n' + _tr('Extra local teams and saved variants will be kept.')
        else:
            summary += '\n' + _tr('Complete team folders will replace their local copies after backup.')
            summary += '\n' + ', '.join(sorted(complete))
        dialog = Dialog(self.window(), '确认导入配置备份', summary, ok_text='确认导入', width=520)
        try:
            if not dialog.exec():
                return
        finally:
            dialog.deleteLater()
        executor = og.executor
        if executor is not None and executor.current_task is not None:
            show_toast(self.window(), _tr('Stop the current task before restoring settings.'), tone='warning')
            return
        paused_here = executor is not None and executor.pause()
        try:
            if executor is not None and executor.current_task is not None:
                show_toast(self.window(), _tr('Stop the current task before restoring settings.'), tone='warning')
                return
            result = import_config(working, Path(source), include_login=include_login)
            failed = reload_restored_settings(working, result.get('restored'), executor, self.window())
        except Exception as error:
            show_toast(self.window(), str(error), title='导入失败', tone='danger')
            return
        finally:
            if paused_here:
                executor.start()
        skipped = result.get('skipped') or []
        note = _tr('Skipped {count} files.').format(count=len(skipped)) if skipped else ''
        if merged := result.get('merged_team_roots'):
            note += ' ' + _tr('Kept extra files in {folders}.').format(folders=', '.join(merged))
        outcome = _tr('Some settings could not be reloaded. Restart EchoDesk.' if failed else
                      'Settings reloaded. Restart EchoDesk for other changes.')
        show_toast(
            self.window(),
            f"已导入 {result['files']} 个文件。{outcome} {note}",
            title='导入完成',
            tone='warning' if skipped or failed else 'success',
        )

    def choose_update_source(self):
        return None


def _patch_default_startup_tab():
    """Land on HomeTab on startup unless launched with --task."""
    mw_module = import_module('ok.ui.qt.MainWindow')
    MainWindow = mw_module.MainWindow
    if getattr(MainWindow.startup_task_tab, '_echodesk_home_default', False):
        return
    original = MainWindow.startup_task_tab

    def startup_task_tab(self):
        ok_instance = getattr(og, 'ok', None)
        args = getattr(ok_instance, 'args', None) or {}
        if not args.get('task'):
            try:
                from src.coco.gui.HomeTab import HomeTab
                home = self.findChild(HomeTab)
                if home is not None:
                    return home
            except Exception:
                pass
        return original(self)

    startup_task_tab._echodesk_home_default = True
    MainWindow.startup_task_tab = startup_task_tab


class SourceSettingsPage(SettingsPage):
    def _add_appearance(self):
        super()._add_appearance()
        # The combo, its caption and its separator belong to the same SettingRow.
        self.language_combo.parentWidget().hide()


def install_source_ui():
    from ok.core.translation import update_po_file
    from ok.ui.qt.settings import settings_page
    from src.echo_tuning.ui import install as install_tuning_panel

    settings_page.SettingsPage = SourceSettingsPage
    if getattr(og.app, 'to_translate', None) is not None:
        # The framework's debug command would recreate every language catalog.
        og.app.gen_tr_po_files = partial(update_po_file, og.app.to_translate, 'zh_CN')

    # ok-script imports AboutTab inside MainWindow.__init__.
    # Replacing that factory avoids constructing its updater or starting checks.
    about_module = import_module('ok.ui.qt.about.AboutTab')
    about_module.AboutTab = SourceAboutTab
    _patch_default_startup_tab()
    install_tuning_panel()
