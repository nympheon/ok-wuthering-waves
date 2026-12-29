"""本地手动跟轴页。跟轴只使用启动时校验过的当前草稿。"""
from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLineEdit, QSizePolicy, QVBoxLayout, QWidget

from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import Pill, StatusDot, show_toast
from ok.ui.qt.kit.icons import icon
from ok.ui.qt.kit.inputs import ComboBox
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.switch import Switch
from ok.ui.qt.widget.CustomTab import CustomTab

from src.coco.gui.compact import compact_page
from src.coco.guide.editor import GuideEditor
from src.coco.guide.model import SAMPLE
from src.coco.guide.storage import GuideStore


class GuideTab(CustomTab):
    def __init__(self, store=None, controller=None):
        super().__init__()
        compact_page(self)
        self.panel = GuidePanel(store=store, controller=controller)
        self.add_widget(self.panel)

    @property
    def name(self):
        return '手动跟轴'

    @property
    def icon(self):
        return icon('gamepad')

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 把说明和工具栏之外的高度留给代码与预览，矮窗口也能同时看到微调控件。
        editor = self.panel.editor
        viewport = self.viewport()
        controls = self.view.heightForWidth(viewport.width()) - editor.source.height()
        height = max(132, min(360, viewport.height() - controls))
        if height != editor.source.height():
            editor.source.setFixedHeight(height)
            editor.preview.setFixedHeight(height)
            editor.source.ensureCursorVisible()
            if item := editor.preview.currentItem():
                editor.preview.scrollToItem(item)

    def closeEvent(self, event):
        self.panel.controller.stop()
        super().closeEvent(event)


class GuidePanel(QWidget):
    def __init__(self, parent=None, store=None, controller=None):
        super().__init__(parent)
        self.store = store or GuideStore()
        if controller is None:
            from src.coco.guide.controller import GuideController
            controller = GuideController(self, store=self.store)
        self.controller = controller
        self.name = ''
        self.original = SAMPLE
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(14)
        page.addWidget(self._run_card())
        self.library = self._library_card()
        page.addWidget(self.library)
        page.addStretch()
        self.controller.status_changed.connect(self._status)
        QApplication.instance().aboutToQuit.connect(self.controller.stop)
        self.destroyed.connect(self.controller.stop)
        self._load(self.store.selected)

    def _run_card(self):
        card = Card(look='inset')
        column = QVBoxLayout(card)
        column.setContentsMargins(18, 13, 18, 14)
        header = QHBoxLayout()
        header.addWidget(Label('手动跟轴', 'title'))
        header.addWidget(Pill('仅提示', 'accent'))
        header.addStretch()
        self.hotkey = ComboBox([f'F{i}' for i in range(1, 9)])
        self.hotkey.setAccessibleName('重置键')
        self.hotkey.setMinimumWidth(74)
        self.hotkey.setCurrentText(self.store.hotkey)
        self.hotkey.currentTextChanged.connect(self._set_hotkey)
        header.addWidget(Label('重置键', 'secondary'))
        header.addWidget(self.hotkey)
        self.reset = Button('重置', icon='reset')
        self.reset.setToolTip('从第一招重新开始')
        self.reset.clicked.connect(self.controller.reset)
        header.addWidget(self.reset)
        header.addSpacing(10)
        self.on_switch = Switch()
        self.on_switch.setAccessibleName('启用手动跟轴')
        self.on_switch.toggled.connect(self._toggle)
        header.addWidget(self.on_switch)
        column.addLayout(header)
        status = QHBoxLayout()
        self.dot = StatusDot()
        self.status = Label('未启动', 'strong', word_wrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        status.addWidget(self.dot)
        status.addWidget(self.status, 1)
        column.addLayout(status)
        column.addWidget(Label('请先关闭自动战斗，按提示手动操作。停止跟轴后可继续编辑。',
                               'secondary', word_wrap=True))
        placement = QHBoxLayout()
        placement.setSpacing(16)
        placement.addWidget(Label('游戏中按住 Ctrl+Alt 拖动定位。可调大小、提示数量和透明度，战斗时置顶且点击穿透。',
                                  'secondary', word_wrap=True), 1)
        self.overlay_button = Button('调整悬浮窗', icon='panel', variant='tonal', size='small')
        self.overlay_button.setAccessibleName('调整悬浮窗')
        self.overlay_button.clicked.connect(self._adjust_overlay)
        placement.addWidget(self.overlay_button)
        column.addLayout(placement)
        return card

    def _library_card(self):
        card = Card(look='inset')
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(12)
        row = QHBoxLayout()
        row.setSpacing(7)
        row.addWidget(Label('队伍轴', 'strong'))
        self.files = ComboBox()
        self.files.setAccessibleName('本地队伍轴')
        self.files.setPlaceholderText('内置示例')
        self.files.setMinimumWidth(116)
        self.files.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.files.currentTextChanged.connect(self._choose)
        row.addWidget(self.files, 1)
        self.new = Button('新建', icon='plus', size='small')
        self.copy = Button('复制', icon='layers', size='small')
        self.reload = Button(icon='refresh', size='small')
        self.delete = Button(icon='trash', variant='subtle', size='small')
        self.save = Button('保存', icon='check', variant='primary', size='small')
        for button, hint, callback in (
            (self.new, '新建队伍轴', self._new), (self.copy, '将当前代码另存为新轴', self._copy),
            (self.reload, '刷新列表并重新读取本地文件', self._reload), (self.delete, '删除当前队伍轴', self._delete),
            (self.save, '保存队伍轴 (Ctrl+S)', self._save),
        ):
            button.setToolTip(hint)
            button.setAccessibleName(hint)
            button.clicked.connect(callback)
            row.addWidget(button)
        self.shortcut = QShortcut(QKeySequence.StandardKey.Save, card, self._save_shortcut,
                                  context=Qt.ShortcutContext.WidgetWithChildrenShortcut)
        layout.addLayout(row)
        info = QHBoxLayout()
        self.draft = Pill()
        info.addWidget(self.draft)
        self.location = Label('', 'caption')
        self.location.setTextFormat(Qt.TextFormat.PlainText)
        self.location.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.location.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        info.addWidget(self.location, 1)
        layout.addLayout(info)
        self.editor = GuideEditor()
        self.editor.changed.connect(self._sync)
        layout.addWidget(self.editor)
        return card

    def _sync(self):
        running = self.controller.running
        valid = self.editor.plan is not None
        dirty = self.editor.text != self.original
        self.draft.setText('未保存' if dirty else ('已保存' if self.name else '示例'))
        self.draft.set_tone('warning' if dirty else 'neutral')
        self.delete.setEnabled(bool(self.name))
        self.copy.setEnabled(valid)
        self.save.setEnabled(valid and (dirty or not self.name))
        self.hotkey.setEnabled(not running)
        self.reset.setEnabled(running)
        self.library.setEnabled(not running)
        self.on_switch.setEnabled(running or valid)
        with QSignalBlocker(self.on_switch):
            self.on_switch.setChecked(running)

    def _status(self, message):
        self.dot.set_tone('success' if self.controller.running else 'neutral')
        self.status.setText(message)
        self._sync()

    def _toggle(self, enabled):
        if enabled:
            self.status.setText('正在启动')
            try:
                self.controller.set_layout(self.store.layout)
                self.controller.start(self.editor.plan, self.hotkey.currentText())
            except ValueError as exc:
                self._status(str(exc))
                self.dot.set_tone('warning')
        else:
            self.controller.stop()
            self._status('已停止')
        self._sync()

    def _adjust_overlay(self):
        from src.coco.guide.placement import configure_overlay
        configure_overlay(self, self.store)
        self.controller.set_layout(self.store.layout)

    def _set_hotkey(self, key):
        try:
            self.store.hotkey = key
        except OSError as exc:
            self._error(exc)
            with QSignalBlocker(self.hotkey):
                self.hotkey.setCurrentText(self.store.hotkey)

    def _error(self, exc):
        show_toast(self, str(exc), tone='danger')

    def _confirm(self, title, message, ok_text):
        dialog = Dialog(self, title, message, ok_text=ok_text, cancel_text='取消', danger=True)
        dialog.message_label.setTextFormat(Qt.TextFormat.PlainText)
        accepted = dialog.exec()
        dialog.deleteLater()
        return accepted

    def _can_leave(self):
        return self.editor.text == self.original or self._confirm(
            '放弃未保存的修改？', '继续会丢失当前草稿。取消后可先保存，或复制为另一份队伍轴。', '放弃修改')

    def _load(self, name):
        names = self.store.names()
        if name not in names:
            name = names[0] if names else ''
        try:
            text = self.store.load(name) if name else SAMPLE
            if name and self.store.selected != name:
                self.store.selected = name
        except (OSError, ValueError) as exc:
            self._error(exc)
            if self.editor.text or self.name:
                with QSignalBlocker(self.files):
                    self.files.setCurrentIndex(self.files.findText(self.name))
                return
            text, name = SAMPLE, ''
        with QSignalBlocker(self.files):
            self.files.clear()
            self.files.addItems(names)
            self.files.setCurrentIndex(self.files.findText(name))
        self.name = name
        path = self.store.root / (name + '.axis') if name else self.store.root
        self.location.setText(str(path))
        self.location.setToolTip(str(path.resolve()))
        self.editor.load(text)
        self.original = self.editor.text
        self._sync()

    def _choose(self, name):
        if self._can_leave():
            self._load(name)
        else:
            with QSignalBlocker(self.files):
                self.files.setCurrentIndex(self.files.findText(self.name))

    def _reload(self):
        if self._can_leave():
            self._load(self.name)

    def _ask_name(self, title, suggestion):
        names = {name.casefold() for name in self.store.names()}
        name = suggestion
        index = 2
        while name.casefold() in names:
            name = f'{suggestion} {index}'
            index += 1
        dialog = Dialog(self, title, '输入文件名，保存时自动添加 .axis 后缀。', ok_text='保存', cancel_text='取消')
        edit = QLineEdit(name)
        edit.setMaxLength(96)
        edit.setAccessibleName('队伍轴文件名')
        dialog.body.addWidget(edit)
        edit.selectAll()
        QTimer.singleShot(0, edit, edit.setFocus)
        accepted = dialog.exec()
        name = edit.text().strip().removesuffix('.axis')
        dialog.deleteLater()
        if accepted:
            if not name or name.casefold() in names:
                self._error('请输入未被使用的队伍轴名称')
                return ''
            return name
        return ''

    def _new(self):
        if self._can_leave():
            name = self._ask_name('新建队伍轴', '新队伍轴')
            if name:
                self._write(name, '[循环 A]\n1 E A×3\n2 Q\n3 R\n')

    def _copy(self):
        name = self._ask_name('复制当前代码', (self.name or '示例') + ' 副本')
        if name:
            self._write(name, self.editor.text)

    def _save_shortcut(self):
        self.editor.count.spin_box.interpretText()
        self.editor.note.clearFocus()
        self.save.click()

    def _save(self):
        name = self.name or self._ask_name('保存队伍轴', self.editor.plan.name or '新队伍轴')
        if not name:
            return
        if self.name:
            try:
                changed = self.store.load(name) != self.original
            except FileNotFoundError:
                changed = True
            except (ValueError, OSError) as exc:
                self._error(exc)
                return
            if changed and not self._confirm('本地文件已变更', '保存会覆盖外部修改。取消后可复制草稿，再重新载入原文件。', '覆盖'):
                return
        self._write(name, self.editor.text)

    def _write(self, name, text):
        try:
            self.store.save(name, text)
        except (OSError, ValueError) as exc:
            self._error(exc)
            return
        if name == self.name:
            self.original = text
            self._sync()
        else:
            self._load(name)
        show_toast(self, '队伍轴已保存', tone='success')

    def _delete(self):
        if self._confirm('删除队伍轴？', f'将删除「{self.name}.axis」及当前草稿，无法撤销。', '删除'):
            try:
                self.store.delete(self.name)
            except (OSError, ValueError) as exc:
                self._error(exc)
                return
            self._load('')
