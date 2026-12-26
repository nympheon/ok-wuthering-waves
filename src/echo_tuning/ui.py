"""Qt-only editor for the single target and adapter for the standard task detail."""

from threading import Thread

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (QApplication, QBoxLayout, QButtonGroup, QFrame, QGridLayout, QHBoxLayout,
                               QPushButton, QScrollArea, QSlider, QVBoxLayout, QWidget)

from ok import og
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.switch import Switch
from ok.ui.qt.kit.theme import theme
from ok.ui.qt.tasks import tasks_page

from src.gui.task_progress import TaskProgress, task_snapshot
from .policy import DAMAGE_TIERS, RATE_TIERS, STATS, default_rules, solve, validate_rules
from .progress import STAT_LABELS, TuningProgress, format_amount


def _choices(name, items, changed, *, tiers=False):
    """Persist the integer choice ID independently of its label."""
    group = QButtonGroup()
    for key, label in items:
        button = QPushButton(label)
        button.setCheckable(True)
        button.setCursor(Qt.PointingHandCursor)
        button.setAccessibleName(f"{name} · {label.replace(chr(10), ' ')}")
        button.setFixedHeight(48 if tiers else 28)
        button.setProperty("pick", "tier" if tiers else "option")
        group.addButton(button, key)
    group.idClicked.connect(changed)
    return group


def _row(*widgets):
    layout = QHBoxLayout()
    layout.setSpacing(8)
    for widget in widgets:
        if widget is None:
            layout.addStretch(1)
        else:
            layout.addWidget(widget)
    return layout


def _strip(group):
    holder = QWidget()
    group.setParent(holder)
    box = QHBoxLayout(holder)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(3)
    for button in group.buttons():
        box.addWidget(button)
    return holder


class TuningDialog(Dialog):
    """Stage changes in a private copy. Only an explicit save updates the task."""

    estimated = Signal(int, object)

    def __init__(self, task, parent):
        title = '批量强化声骸 · 成品设置'
        if task.enabled and task.running:
            title += '（下批生效）'
        super().__init__(parent, title, ok_text='保存', cancel_text='取消', width=828)
        self.task = task
        self._wide = None
        self._revision = 0
        self._solving = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self._estimate)
        self.estimated.connect(self._receive, Qt.QueuedConnection)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        content.setObjectName('scrollContents')
        self.scroll.setWidget(content)
        self.body.addWidget(self.scroll, 1)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignTop)

        criteria = Card(look="inset")
        layout.addWidget(criteria)
        rules = QVBoxLayout(criteria)
        rules.setContentsMargins(14, 12, 14, 12)
        rules.setSpacing(8)
        self.mode = _choices('双暴判定', [(0, '独立档位'), (1, '双暴总计')], self._change)
        self.minimum = _choices('最低有效条数', [(i, str(i)) for i in range(1, 6)], self._change)
        self.top = QGridLayout()
        self.top.setHorizontalSpacing(14)
        self.top.setVerticalSpacing(6)
        self.mode_row = _row(Label('双暴判定', 'strong'), _strip(self.mode), None)
        self.minimum_row = _row(Label('最低有效条数', 'strong'), _strip(self.minimum))
        self.top.addLayout(self.mode_row, 0, 0)
        rules.addLayout(self.top)
        self.each = QWidget()
        self.tiers = QGridLayout(self.each)
        self.tiers.setContentsMargins(0, 0, 0, 0)
        self.tiers.setSpacing(5)
        self.tier_groups = {}
        self.tier_labels = []
        for key, name, values in (('rate', '暴击', RATE_TIERS), ('damage', '暴伤', DAMAGE_TIERS)):
            buttons = [(i, f'{i} 档\n{v:.1f}%') for i, v in enumerate(values, 1)]
            group = _choices(name, buttons, self._change, tiers=True)
            group.setParent(self.each)
            self.tier_groups[key] = group
            self.tier_labels.append(Label(name + ' ≥', 'strong'))
        rules.addWidget(self.each)
        self.total_area = QWidget()
        total_layout = QVBoxLayout(self.total_area)
        total_layout.setContentsMargins(0, 0, 0, 0)
        self.total_slider = QSlider(Qt.Horizontal)
        self.total_slider.setRange(0, 14)
        self.total_slider.setPageStep(1)
        self.total_slider.setAccessibleName('最低双暴总计')
        self.total_slider.valueChanged.connect(self._change)
        self.total_label = Label('', 'title')
        self.minus, self.plus = Button('−', size='small'), Button('+', size='small')
        self.minus.setAccessibleName('降低总计要求')
        self.plus.setAccessibleName('提高总计要求')
        self.minus.clicked.connect(lambda: self.total_slider.setValue(self.total_slider.value() - 1))
        self.plus.clicked.connect(lambda: self.total_slider.setValue(self.total_slider.value() + 1))
        total_layout.addLayout(_row(Label('暴击 + 暴伤 ÷ 2', 'strong'), None,
                                    self.minus, self.total_label, self.plus))
        total_layout.addWidget(self.total_slider)
        total_layout.addLayout(_row(Label('12.6', 'caption'), None, Label('16.8', 'caption'),
                                    None, Label('21.0', 'caption')))
        rules.addWidget(self.total_area)

        stats = Card(look="inset")
        layout.addWidget(stats)
        section = QVBoxLayout(stats)
        section.setContentsMargins(14, 10, 14, 12)
        self.count = Label('', 'caption')
        section.addLayout(_row(Label('副词条', 'strong'), None, self.count))
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(26)
        self.grid.setVerticalSpacing(6)
        self.stats = {}
        self.rows = []
        for name in STATS:
            group = _choices(name, [(2, '必需'), (1, '有效'), (0, '无效')], self._change)
            self.stats[name] = group
            for button in group.buttons():
                button.setProperty("grade", group.id(button))
            label = Label(STAT_LABELS.get(name, name), word_wrap=True)
            label.setToolTip(name)
            holder = QWidget()
            row = _row(label, None, _strip(group))
            row.setContentsMargins(0, 0, 0, 0)
            holder.setLayout(row)
            self.rows.append(holder)
        section.addLayout(self.grid)
        self.note = Label('', 'body', word_wrap=True)
        self.note.setTextFormat(Qt.PlainText)
        self.note.setContentsMargins(12, 9, 12, 9)
        self.note.setProperty("estimate", True)
        self.body.addWidget(self.note)
        self.pause = Switch()
        self.pause.setAccessibleName('成功后暂停')
        self.reset = Button('恢复默认', size='small', variant='subtle')
        self.reset.clicked.connect(lambda: self.load(default_rules()))
        self._buttons.insertWidget(0, Label('成功后暂停'))
        self._buttons.insertWidget(1, self.pause)
        self._buttons.insertWidget(2, self.reset)
        theme.changed.connect(self._style)
        self._style()
        try:
            initial = task.tuning_rules()
        except ValueError as error:
            self.load(default_rules())
            self._invalid(str(error))
        else:
            self.load(initial)

    def _style(self):
        blue, green = ('#93ccff', '#86dfc4') if theme.is_dark() else ('#045d9f', '#116859')
        tint, mint = ('#193955', '#193e36') if theme.is_dark() else ('#e1efff', '#e5f6ef')
        c = theme.tokens()
        self.panel.setStyleSheet(f"""
            QLabel[estimate="true"] {{ background: {tint}; color: {blue}; border-radius: 8px; }}
            QPushButton[pick] {{ background: {c['control']}; color: {c['text_secondary']};
                border: 1px solid {c['border']}; border-radius: 6px; padding: 0 8px; min-width: 15px; }}
            QPushButton[pick="tier"] {{ padding: 0; font-size: 12px; }}
            QPushButton[pick]:checked {{ background: {tint}; color: {blue}; font-weight: 600; border-color: {blue}; }}
            QPushButton[grade="1"]:checked {{ background: {mint}; color: {green}; border-color: {green}; }}
            QPushButton[grade="0"]:checked {{ background: {c['surface_alt']}; color: {c['text']};
                border-color: {c['text_tertiary']}; }}
            QPushButton[pick]:hover, QPushButton[pick]:focus {{ border: 2px solid {blue}; }}
            QPushButton[pick]:disabled {{ background: {c['surface_alt']}; color: {c['text_disabled']};
                border: 1px solid {c['border']}; }}
        """)

    def _fit(self):
        super()._fit()
        self.panel.setFixedHeight(min(662, max(260, self.height() - 36)))
        self.panel.move((self.width() - self.panel.width()) // 2, (self.height() - self.panel.height()) // 2)
        wide = self.panel.width() >= 668
        if self._wide == wide:
            return
        self._wide = wide
        self.top.removeItem(self.minimum_row)
        self.top.addLayout(self.minimum_row, 0 if wide else 1, 1 if wide else 0, Qt.AlignLeft)
        for i, row in enumerate(self.rows):
            self.grid.addWidget(row, i // 2 if wide else i, i % 2 if wide else 0)
        for i, group in enumerate(self.tier_groups.values()):
            self.tiers.addWidget(self.tier_labels[i], i if wide else 3 * i, 0, 1, 1 if wide else 4)
            for j, button in enumerate(group.buttons()):
                row, col = (i, j + 1) if wide else (3 * i + 1 + j // 4, j % 4)
                self.tiers.addWidget(button, row, col)

    def load(self, rules):
        self.mode.button(int(rules["mode"] == "sum")).setChecked(True)
        self.minimum.button(rules["minimum"]).setChecked(True)
        for key, group in self.tier_groups.items():
            group.button(rules[key]).setChecked(True)
        for name, group in self.stats.items():
            group.button(rules["stats"][name]).setChecked(True)
        with QSignalBlocker(self.total_slider):
            self.total_slider.setValue(round((rules["total"] * 10 - 126) / 6))
        self.pause.setChecked(rules["pause"])
        self._change()

    def rules(self):
        return dict(stats={name: group.checkedId() for name, group in self.stats.items()},
                    mode='sum' if self.mode.checkedId() else 'each', minimum=self.minimum.checkedId(),
                    total=(126 + self.total_slider.value() * 6) / 10, pause=self.pause.isChecked(),
                    **{key: group.checkedId() for key, group in self.tier_groups.items()})

    def _change(self):
        rules = self.rules()
        selected = rules['stats']
        each = rules['mode'] == 'each'
        self.each.setVisible(each)
        self.total_area.setVisible(not each)
        for key, name in (('rate', '暴击'), ('damage', '暴击伤害')):
            for button in self.tier_groups[key].buttons():
                button.setEnabled(bool(selected[name]))
        self.total_label.setText(f"{rules['total']:.1f}")
        self.minus.setEnabled(self.total_slider.value() > 0)
        self.plus.setEnabled(self.total_slider.value() < self.total_slider.maximum())
        required = sum(v == 2 for v in selected.values())
        valid = sum(bool(v) for v in selected.values())
        self.count.setText(f"必需 {required} 条 · 含必需共 {valid} 条")
        self._revision += 1
        try:
            validate_rules(rules)
        except ValueError as error:
            self._invalid(str(error))
            return
        self.ok_button.setEnabled(True)
        self.note.setStyleSheet('')
        self.note.setText('正在估算每件成品消耗…')
        self._timer.start()

    def _invalid(self, message):
        self._timer.stop()
        self.ok_button.setEnabled(False)
        bg = '#482d14' if theme.is_dark() else '#fff1de'
        self.note.setStyleSheet(f"background: {bg}; color: {theme.color('warning').name()};")
        self.note.setText(message)

    def _estimate(self):
        if self._solving or not self.isVisible():
            return
        self._solving = True
        revision, rules, signal = self._revision, self.rules(), self.estimated

        def run():
            try:
                result = solve(rules).estimate
            except Exception:
                result = None
            try:
                signal.emit(revision, result)
            except RuntimeError:  # Dialog closed before the background calculation finished.
                pass

        Thread(target=run, name="echo-estimate", daemon=True).start()

    def _receive(self, revision, estimate):
        self._solving = False
        if not self.isVisible() or not self.ok_button.isEnabled():
            return
        if revision != self._revision:
            if not self._timer.isActive():
                self._estimate()
            return
        if estimate:
            self.note.setText(f"每件成品预计消耗　胚子 {estimate['bases']:,.0f} 个　·　"
                              f"净调谐器 {estimate['tuners']:,.0f} 个　·　净经验 {format_amount(estimate['xp'])}")
        else:
            self.note.setText("暂时无法估算消耗。")

    def validate(self):
        if not self.ok_button.isEnabled():
            return False
        rules = self.rules()
        try:
            validate_rules(rules)
            self.task.save_tuning_rules(rules)
        except (OSError, ValueError) as error:
            self._invalid(str(error))
            return False
        return True


def open_settings(task):
    parent = getattr(og, 'main_window', None) or QApplication.activeWindow()
    dialog = TuningDialog(task, parent)
    try:
        return dialog.exec()
    finally:
        dialog.deleteLater()


class TuningTaskDetail(tasks_page.TaskDetail):
    """Add one lazy page without replacing the framework's table, form or task controls."""

    _echodesk_tuning = True
    tuning = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._header = self.card.layout().itemAt(0).layout()
        self._original_reset = self.reset_button.text()
        self._compact = False
        self.progress = None
        self.empty_info = None

    def show_task(self, task, is_trigger):
        if self.progress is not None:
            self.progress.hide()
        super().show_task(task, is_trigger)
        if hasattr(task, 'tuning_status'):
            self.description_label.setText(task.description)
        self._arrange_header()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange_header()

    def _arrange_header(self):
        compact = self.width() < 490 and (hasattr(self.task, 'tuning_status') or task_snapshot(self.task) is not None)
        if compact == self._compact:
            return
        self._compact = compact
        self._header.setDirection(QBoxLayout.TopToBottom if compact else QBoxLayout.LeftToRight)
        self._header.setSpacing(6 if compact else 16)
        self.reset_button.setText('' if compact else self._original_reset)
        self.reset_button.setToolTip(self._original_reset if compact else '')
        self.reset_button.setAccessibleName(self._original_reset)

    def _has_info(self):
        return (super()._has_info() or getattr(self.task, 'tuning_status', None) is not None
                or task_snapshot(self.task) is not None)

    def _show_progress(self, key):
        data = task_snapshot(self.task) if key == 'info' and not hasattr(self.task, 'tuning_status') else None
        if data is None:
            if self.progress is not None and not self.progress.isHidden():
                self.progress.hide()
                self.description_label.setVisible(bool(self.description_label.text()))
                if key == 'info' and self.pages.currentWidget() is self.empty_info:
                    self.pages.setCurrentWidget(self.info_table)
            return
        if self.progress is None:
            self.progress = TaskProgress()
            self.empty_info = QWidget()
            self.pages.addWidget(self.empty_info)
            self.card.layout().insertWidget(self.card.layout().indexOf(self.pages), self.progress)
        self.progress.bind(self.task, data)
        self.progress.show()
        self.description_label.hide()
        self.pages.setCurrentWidget(self.info_table if self.task.info else self.empty_info)
        self._arrange_header()

    def _show_tab(self, key):
        self._show_progress(key)
        show_progress = key == 'info' and getattr(self.task, 'tuning_status', None) is not None
        if self.task is not None and hasattr(self.task, 'tuning_status'):
            self.description_label.setVisible(bool(self.description_label.text()) and not show_progress)
        if show_progress:
            if self.tuning is None:
                self.tuning = TuningProgress()
                self.pages.addWidget(self.tuning)
            self.tuning.bind(self.task)
            self.pages.setCurrentWidget(self.tuning)
            self.reset_button.hide()
        elif self.progress is None or self.progress.isHidden() or self.task.info:
            super()._show_tab(key)

    def refresh(self):
        super().refresh()
        snapshot = task_snapshot(self.task) or {}
        if self.task is not None and self.task.enabled and self.task.paused and snapshot.get('can_resume') is False:
            self.run_button.hide()
        if self.task is None or self.tabs.current_key() != 'info':
            return
        # The executor may have begun running before it published its first snapshot.
        if getattr(self.task, 'tuning_status', None) is not None:
            self._show_tab('info')
        elif self.tuning is not None and self.pages.currentWidget() is self.tuning:
            self._show_tab('info')
        else:
            self._show_progress('info')


def install():
    """Run on the desktop startup path before ok-script constructs TasksPage."""
    if not getattr(tasks_page.TaskDetail, '_echodesk_tuning', False):
        # Both the list and detail use this formatter. Keep the scheduler's task.name unchanged.
        original = tasks_page.display_name

        def display_name(task):
            return '批量强化声骸' if hasattr(task, 'tuning_status') else original(task)

        tasks_page.display_name = display_name
        tasks_page.TaskDetail = TuningTaskDetail
