"""手动跟轴编辑器。预览和微调都用解析器给出的原文位置。"""
from PySide6.QtCore import QRect, QRegularExpression, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QPainter, QRegularExpressionValidator, QTextCursor
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit,
                               QSizePolicy, QStyle, QStyledItemDelegate, QTextEdit, QVBoxLayout, QWidget)

from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import Pill, show_toast
from ok.ui.qt.kit.inputs import ComboBox, NumberBox
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.theme import set_style_property, theme

from src.coco.guide.model import SAMPLE, Action, parse


SYNTAX = """请用以下规则编写纯文本队伍轴。
可在首段前写 @队伍 名称 和 @角色 1 角色名，每个声明单独一行。
先写 0～2 段 [开场]，再写 1～2 段 [循环]。同类段用不同名称区分，如 [循环 A] 和 [循环 B]。
每行以角色号位 1、2 或 3 开头，后接动作，全部用空格分隔。
A 表示一次普攻，A3 表示第三段，A×3 表示连续三段。段数为 1～99。
其他动作有 重击 E Q R 长E 长Q 长R 闪 跳 F。
单招提示紧跟动作，如 E(立即切回)。提示里不能有括号或 #。
# 后为行注释，不会显示在悬浮窗。"""


def _qt_offset(text, index):
    # QTextCursor 按 UTF-16 计数，含表情的备注和注释会让两种下标不同。
    return len(text[:index].encode('utf-16-le')) // 2


class _PreviewRow(QStyledItemDelegate):
    """键帽和号位始终可见，较长的说明可悬停查看。"""

    def sizeHint(self, option, index):
        return QSize(180, 34)

    def paint(self, painter, option, index):
        slot, token, detail = index.data(Qt.ItemDataRole.UserRole)
        selected = option.state & QStyle.StateFlag.State_Selected
        rect = option.rect.adjusted(1, 1, -1, -1)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        if selected or option.state & QStyle.StateFlag.State_MouseOver:
            background = theme.accent() if selected else theme.color('control_hover')
            if selected:
                background.setAlpha(32)
            painter.setBrush(background)
            painter.drawRoundedRect(rect, 7, 7)
        painter.setBrush(theme.accent() if selected else theme.color('control_hover'))
        key = QRect(rect.left() + 61, rect.top() + 4, 50, rect.height() - 8)
        painter.drawRoundedRect(key, 5, 5)
        painter.setFont(option.font)
        painter.setPen(theme.color('text_tertiary'))
        painter.drawText(QRect(rect.left(), rect.top(), 33, rect.height()), Qt.AlignmentFlag.AlignCenter,
                         f'{index.row() + 1:02}')
        painter.setPen(theme.color('text'))
        painter.drawText(QRect(rect.left() + 32, rect.top(), 27, rect.height()), Qt.AlignmentFlag.AlignCenter, slot)
        painter.setPen(theme.color('on_accent' if selected else 'text'))
        painter.drawText(key, Qt.AlignmentFlag.AlignCenter, token)
        text = rect.adjusted(121, 0, -6, 0)
        painter.setPen(theme.color('text' if selected else 'text_secondary'))
        painter.drawText(text, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                         option.fontMetrics.elidedText(detail, Qt.TextElideMode.ElideRight, text.width()))
        painter.restore()


class GuideEditor(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.plan = None
        self.steps = []
        self.text = ''
        self.source = QPlainTextEdit()
        self.source.setAccessibleName('轴代码')
        self.source.setTabChangesFocus(True)
        self.source.setPlaceholderText('[循环 A]\n1 E A×3\n2 Q R')
        self.preview = QListWidget()
        self.preview.setAccessibleName('逐招预览')
        self.preview.setObjectName('featureList')
        self.preview.setItemDelegate(_PreviewRow(self.preview))
        self.preview.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.preview.setUniformItemSizes(True)
        self.preview.setMouseTracking(True)
        self.length = Pill()
        self.validation = Label('', 'secondary', word_wrap=True)
        self.validation.setTextFormat(Qt.TextFormat.PlainText)
        self.validation.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.validation.setMinimumHeight(24)
        self.help_button = Button('语法', icon='help', variant='subtle', size='small')
        self.help_button.clicked.connect(self._help)
        columns = QHBoxLayout()
        columns.setSpacing(16)
        for title, control, body in [('轴代码', self.help_button, self.source), ('逐招预览', self.length, self.preview)]:
            column = QVBoxLayout()
            row = QHBoxLayout()
            heading = Label(title, 'subtitle')
            heading.setMinimumHeight(self.help_button.height())
            row.addWidget(heading)
            row.addStretch()
            row.addWidget(control)
            column.addLayout(row)
            body.setFixedHeight(238)
            column.addWidget(body)
            columns.addLayout(column, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)
        layout.addLayout(columns)
        layout.addWidget(self.validation)
        self.controls = self._controls()
        layout.addWidget(self.controls)
        self.source.textChanged.connect(self._parse)
        self.source.cursorPositionChanged.connect(self._locate)
        self.preview.currentRowChanged.connect(self._select)
        theme.changed.connect(self._highlight)
        theme.changed.connect(self.preview.viewport().update)

    def _controls(self):
        controls = QWidget()
        layout = QVBoxLayout(controls)
        layout.setContentsMargins(0, 0, 0, 0)
        actions = QHBoxLayout()
        self.selection = Label('选择一招微调', 'strong')
        actions.addWidget(self.selection)
        actions.addStretch()
        self.previous = Button('前移', icon='chevron-left', size='small')
        self.next = Button('后移', icon='chevron-right', size='small')
        self.insert = Button('插入', icon='plus', size='small')
        self.remove = Button('删招', icon='trash', variant='subtle', size='small')
        self.previous.clicked.connect(lambda: self._move(-1))
        self.next.clicked.connect(lambda: self._move(1))
        self.insert.clicked.connect(self._insert)
        self.remove.clicked.connect(self._remove)
        self.insert.setToolTip('在当前招式后插入一次普攻')
        self.remove.setToolTip('同一行至少保留一招。整行请在代码里删除')
        for button in (self.previous, self.next, self.insert, self.remove):
            actions.addWidget(button)
        layout.addLayout(actions)

        fields = QHBoxLayout()
        self.action = ComboBox()
        self.action.setAccessibleName('动作')
        for token, label in [('A', 'A  普攻'), ('A段', 'A  指定段'), ('A×', 'A  连打')]:
            self.action.addItem(label, token)
        for token in ('重击', 'E', 'Q', 'R', '长E', '长Q', '长R', '闪', '跳', 'F'):
            self.action.addItem(token, token)
        self.action.setMinimumWidth(116)
        self.count = NumberBox(1, 1, 99)
        self.count.setFixedWidth(120)
        self.count.spin_box.setAccessibleName('段数')
        self.note = QLineEdit()
        self.note.setAccessibleName('单招提示')
        self.note.setPlaceholderText('单招提示，如「第二刀出手就切」')
        self.note.setClearButtonEnabled(True)
        self.note.setValidator(QRegularExpressionValidator(QRegularExpression(r'[^()（）#\r\n]*'), self.note))
        self.note.inputRejected.connect(lambda: show_toast(self, '提示请写在一行内，不能包含括号或 #', tone='warning'))
        fields.addWidget(self.action)
        fields.addWidget(Label('段数', 'secondary'))
        fields.addWidget(self.count)
        fields.addWidget(self.note, 1)
        layout.addLayout(fields)
        self.action.currentIndexChanged.connect(self._update_action)
        self.count.valueChanged.connect(self._update_action)
        self.note.textEdited.connect(self._update_action)
        self.note.editingFinished.connect(self._update_action)
        return controls

    def _help(self):
        dialog = Dialog(self, '队伍轴语法', SYNTAX, ok_text='复制语法和示例', cancel_text='关闭',
                        width=570, scroll_message=True)
        example = QPlainTextEdit(SAMPLE)
        example.setReadOnly(True)
        example.setFixedHeight(118)
        dialog.body.addWidget(example)
        if dialog.exec():
            QApplication.clipboard().setText(SYNTAX + '\n\n' + SAMPLE)
            show_toast(self, '已复制语法和示例，可直接发给 AI', tone='success')
        dialog.deleteLater()

    def load(self, text):
        with QSignalBlocker(self.source):
            self.source.setPlainText(text)
        self._parse(0)

    def _parse(self, row=None):
        self.text = self.source.toPlainText()
        self.plan = None
        self.steps.clear()
        try:
            self.plan = parse(self.text)
        except ValueError as exc:
            message = str(exc)
            self.validation.setText(message if len(message) <= 64 else message[:63] + '…')
            set_style_property(self.validation, 'tone', 'danger')
        with QSignalBlocker(self.preview):
            self.preview.clear()
            if self.plan:
                for section in self.plan.sections:
                    for turn in section.turns:
                        for action in turn.actions:
                            self.steps.append((turn, action))
                            member = self.plan.members.get(turn.slot, '')
                            detail = ' · '.join(filter(None, [section.name, member, action.note]))
                            item = QListWidgetItem(f'{turn.slot} 号位 {action.token}  {detail}')
                            item.setToolTip(item.text())
                            item.setData(Qt.ItemDataRole.UserRole, (f'{turn.slot}位', action.token, detail))
                            self.preview.addItem(item)
                opening = self.plan.loop_start
                self.validation.setText(f'语法通过  ·  {opening} 段开场  ·  {len(self.plan.sections) - opening} 段循环')
                set_style_property(self.validation, 'tone', 'success')
        self.length.setText(f'{len(self.steps)} 招')
        self.controls.setEnabled(bool(self.steps))
        if self.steps:
            if row is None:
                self._locate()
            else:
                self.preview.setCurrentRow(row)
        else:
            self.selection.setText('先修正轴代码')
            self.note.clear()
            self._highlight()
        self.changed.emit()

    def _locate(self):
        if not self.steps or self.source.toPlainText() != self.text:
            return
        cursor = self.source.textCursor()
        cursor.setPosition(0, QTextCursor.MoveMode.KeepAnchor)
        pos = len(cursor.selectedText())
        row = next((i for i, (_, action) in enumerate(self.steps) if action.end >= pos), len(self.steps) - 1)
        if row != self.preview.currentRow():
            # 手写代码时只同步预览，不移动输入光标。
            with QSignalBlocker(self.preview):
                self.preview.setCurrentRow(row)
            self._select(row, jump=False)

    def _select(self, row, jump=True):
        if row < 0:
            return
        turn, action = self.steps[row]
        if jump:
            cursor = self.source.textCursor()
            cursor.setPosition(_qt_offset(self.text, action.start))
            self.source.setTextCursor(cursor)
            self.source.ensureCursorVisible()
        self._highlight()
        self.selection.setText(f'第 {row + 1} 招  ·  第 {turn.line} 行')
        self.previous.setEnabled(action is not turn.actions[0])
        self.next.setEnabled(action is not turn.actions[-1])
        self.remove.setEnabled(len(turn.actions) > 1)
        token, count = action.token, 1
        if token.startswith('A×'):
            token, count = 'A×', int(token[2:])
        elif token.startswith('A') and len(token) > 1:
            token, count = 'A段', int(token[1:])
        with QSignalBlocker(self.action), QSignalBlocker(self.count):
            self.action.setCurrentIndex(self.action.findData(token))
            self.count.setValue(count)
            self.count.setEnabled(token in ('A段', 'A×'))
        if self.note.text().strip() != action.note:
            self.note.setText(action.note)

    def _highlight(self):
        row = self.preview.currentRow()
        if row < 0:
            self.source.setExtraSelections([])
            return
        _, action = self.steps[row]
        highlight = QTextEdit.ExtraSelection()
        highlight.cursor = self.source.textCursor()
        highlight.cursor.setPosition(_qt_offset(self.text, action.start))
        highlight.cursor.setPosition(_qt_offset(self.text, action.end), QTextCursor.MoveMode.KeepAnchor)
        color = theme.accent()
        color.setAlpha(55)
        highlight.format.setBackground(color)
        self.source.setExtraSelections([highlight])

    def _replace(self, start, end, replacement, row):
        # 通过 QTextCursor 做一次可撤销的局部编辑。保留用户写下的缩进、注释和其他动作的写法。
        with QSignalBlocker(self.source):
            cursor = self.source.textCursor()
            cursor.setPosition(_qt_offset(self.text, start))
            cursor.setPosition(_qt_offset(self.text, end), QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText(replacement)
        self._parse(row)

    def _update_action(self):
        row = self.preview.currentRow()
        if row < 0:
            return
        _, action = self.steps[row]
        token = self.action.currentData()
        if token in ('A段', 'A×'):
            token = token.removesuffix('段') + str(self.count.value())
        updated = Action(token, self.note.text().strip())
        try:
            rendered = updated.render()
        except ValueError as exc:
            show_toast(self, str(exc), tone='warning')
            self._select(row)
            return
        if updated != action:
            self._replace(action.start, action.end, rendered, row)

    def _move(self, delta):
        row = self.preview.currentRow()
        left, right = sorted((self.steps[row][1], self.steps[row + delta][1]), key=lambda a: a.start)
        swapped = self.text[right.start:right.end] + self.text[left.end:right.start] + self.text[left.start:left.end]
        self._replace(left.start, right.end, swapped, row + delta)

    def _insert(self):
        row = self.preview.currentRow()
        _, action = self.steps[row]
        self._replace(action.end, action.end, ' A', row + 1)

    def _remove(self):
        row = self.preview.currentRow()
        turn, action = self.steps[row]
        if turn.actions[0] is action:
            self._replace(action.start, self.steps[row + 1][1].start, '', row)
        else:
            self._replace(self.steps[row - 1][1].end, action.end, '', row - 1)
