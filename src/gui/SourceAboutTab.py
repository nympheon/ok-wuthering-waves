"""The local source build About page: version/disclaimer, runtime OCR summary, and config backup/restore."""

from importlib import import_module
from pathlib import Path
import threading

from PySide6.QtCore import Qt, QUrl, Signal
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
from ok.util.config import Config

from src.coco.thread_priority import set_background_thread_priority
from src.identity import DISPLAY_NAME
from src.ocr import clear_cl_cache, get_ocr_backend_status, ocr_cache_stats
from src.user_data_transfer import default_export_path, export_config, import_config, inspect_archive


class SourceAboutTab(QWidget):
    update_card = None
    _ocr_cache_cleared = Signal(dict)

    def __init__(self, config, exit_event=None, parent=None):
        super().__init__(parent)
        self._config = config or {}
        self._clearing_ocr_cache = False
        self._ocr_cache_cleared.connect(self._on_ocr_cache_cleared)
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

        # Card 2: Runtime OCR & cache diagnostics
        runtime_card = Card(container)
        runtime_layout = QVBoxLayout(runtime_card)
        runtime_layout.setContentsMargins(18, 16, 18, 16)
        runtime_layout.setSpacing(8)
        runtime_header = QHBoxLayout()
        runtime_header.addWidget(Label('OCR 与缓存状态', 'subtitle', runtime_card), 1)
        self.clear_ocr_cache_button = Button('清理 OCR 缓存', 'trash', size='small', parent=runtime_card)
        self.clear_ocr_cache_button.clicked.connect(self._clear_ocr_cache)
        runtime_header.addWidget(self.clear_ocr_cache_button)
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
        login_row = QHBoxLayout()
        self.include_login_switch = Switch(False, transfer_card)
        login_row.addWidget(self.include_login_switch)
        login_row.addWidget(Label('导出/导入时包含云游戏浏览器登录态（敏感隐私数据）', 'secondary', transfer_card), 1)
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
            ocr_line = 'OCR 后端：初始化中'
        elif ocr_info['is_fallback']:
            ocr_line = f"OCR 后端：{ocr_info['device']}（{ocr_info['device_name']}，已回退：{ocr_info['fallback_reason']}）"
        else:
            ocr_line = f"OCR 后端：{ocr_info['device']}（{ocr_info['device_name']}，动态输入）"
        stats = ocr_cache_stats()
        cl_mb = stats['cl_bytes'] / (1024 * 1024)
        total_mb = stats['bytes'] / (1024 * 1024)
        cache_line = (f"OpenVINO 缓存：{total_mb:.1f} MB（共 {stats['files']} 个文件，"
                      f"其中 .cl_cache {cl_mb:.1f} MB / {stats['cl_files']} 个；仅手动清理）")
        self.runtime_info.setText(f'{ocr_line}\n{cache_line}')
        self.clear_ocr_cache_button.setEnabled((not self._clearing_ocr_cache) and stats['cl_files'] > 0)

    def _clear_ocr_cache(self):
        if self._clearing_ocr_cache:
            return
        stats = ocr_cache_stats()
        if stats['cl_files'] <= 0:
            show_toast(self.window(), '当前没有可清理的 .cl_cache 文件。', title='OCR 缓存', tone='info')
            self._refresh_runtime_info()
            return
        cl_mb = stats['cl_bytes'] / (1024 * 1024)
        message = (
            f"将删除 {stats['cl_files']} 个 OpenCL 内核缓存文件（约 {cl_mb:.1f} MB），保留 .blob 模型缓存。\n\n"
            '清理不会影响识别准确率，仅在下次首次遇到各宽度文本时重新编译一次；适合在更新 Intel 核显驱动或缓存长期积压后使用。'
        )
        dialog = Dialog(self.window(), '确认清理 OCR 缓存', message, ok_text='确认清理', width=500)
        try:
            if not dialog.exec():
                return
        finally:
            dialog.deleteLater()
        self._clearing_ocr_cache = True
        self.clear_ocr_cache_button.setEnabled(False)
        self.clear_ocr_cache_button.setText('清理中…')

        def worker():
            set_background_thread_priority()
            result = clear_cl_cache()
            self._ocr_cache_cleared.emit(result)

        threading.Thread(target=worker, name='ClearOcrCache', daemon=True).start()

    def _on_ocr_cache_cleared(self, result):
        self._clearing_ocr_cache = False
        self.clear_ocr_cache_button.setText('清理 OCR 缓存')
        self._refresh_runtime_info()
        removed = result.get('removed', 0)
        freed_mb = result.get('freed_bytes', 0) / (1024 * 1024)
        failed = result.get('failed', 0)
        note = f'（{failed} 个文件正被占用已跳过）' if failed else ''
        show_toast(
            self.window(),
            f'已清理 {removed} 个 .cl_cache 文件，释放 {freed_mb:.1f} MB{note}。',
            title='OCR 缓存已清理',
            tone='success' if not failed else 'warning',
        )

    @staticmethod
    def _open_local_dir(path: Path):
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve())))

    def _export_user_data(self):
        working = Path.cwd()
        default_path = default_export_path(working)
        target, _ = QFileDialog.getSaveFileName(
            self, '导出 EchoDesk 配置备份', str(default_path), 'Zip Archive (*.zip)',
        )
        if not target:
            return
        include_login = self.include_login_switch.isChecked()
        try:
            stats = export_config(working, Path(target), include_login=include_login)
        except Exception as error:
            show_toast(self.window(), str(error), title='导出失败', tone='danger')
            return
        skipped = stats.get('skipped') or []
        note = f'（跳过 {len(skipped)} 个被占用文件）' if skipped else ''
        show_toast(
            self.window(),
            f"已导出 {stats['files']} 个文件（{stats['bytes'] / (1024 * 1024):.2f} MB）{note}",
            title='导出成功',
            tone='success',
        )

    def _import_user_data(self):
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
        include_login = self.include_login_switch.isChecked()
        has_login = bool(manifest.get('includes_login'))
        if has_login and not include_login:
            show_toast(
                self.window(),
                '该备份包含云游戏登录态，请先打开「包含云游戏浏览器登录态」开关后再导入。',
                title='需要显式确认',
                tone='warning',
            )
            return
        summary = (
            f"创建时间：{manifest.get('created_at', '未知')}\n"
            f"文件数量：{manifest.get('files', 0)} 个\n"
            f"覆盖目录：{', '.join(manifest.get('dirs', ()))}\n"
            f"包含云游戏登录态：{'是' if has_login else '否'}\n\n"
            '导入前会自动备份当前配置；导入完成后建议重启 EchoDesk 让所有页面生效。'
        )
        dialog = Dialog(self.window(), '确认导入配置备份', summary, ok_text='确认导入', width=520)
        try:
            if not dialog.exec():
                return
        finally:
            dialog.deleteLater()
        try:
            result = import_config(working, Path(source), include_login=include_login)
        except Exception as error:
            show_toast(self.window(), str(error), title='导入失败', tone='danger')
            return
        skipped = result.get('skipped') or []
        note = f'（跳过 {len(skipped)} 个被占用文件）' if skipped else ''
        show_toast(
            self.window(),
            f"已导入 {result['files']} 个文件{note}，建议重启 EchoDesk。",
            title='导入完成',
            tone='success',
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


def install_source_ui():
    # ok-script imports AboutTab inside MainWindow.__init__.
    # Replacing that factory avoids constructing its updater or starting checks.
    about_module = import_module('ok.ui.qt.about.AboutTab')
    about_module.AboutTab = SourceAboutTab
    _patch_default_startup_tab()
