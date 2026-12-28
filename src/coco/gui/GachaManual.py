"""「抽卡记录」的「补录」弹窗: 官方只留 6 个月, 更早的五星在这里手动加、改、删。

只能补在这个池第一条读取记录那天之前, 免得同一段算两遍; 点「保存」才存。
"""
from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QAbstractSpinBox, QCompleter, QDateEdit, QGridLayout, QHBoxLayout, QSpinBox, QVBoxLayout, QWidget

from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.inputs import ComboBox, require_focus_for_wheel
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.theme import theme
from src.coco.gacha.icons import character_class, character_names, five_star_weapons
from src.coco.gacha.odds import PITY
from src.coco.gacha.records import POOLS, STANDARD_FIVE_STARS, WEAPON_POOLS, ManualStar

GAME_START = QDate(2024, 5, 22)
DATE_FORMAT = 'yyyy-MM-dd'
WIDTH = 720


def pool_kind(pool):
    return '武器' if pool in (*WEAPON_POOLS, 4) else '角色'


def star_names(account, kind):
    """给人挑的名字: 记录里出过的五星在前, 再是名单里的。"""
    seen = [pull.name for pulls in account.pools.values() for pull in pulls if pull.quality == 5 and pull.kind == kind]
    seen += [star.name for star in account.manual if star.kind == kind]
    if kind == '武器':
        rest = [name for name in sorted(STANDARD_FIVE_STARS) if character_class(name) is None] + five_star_weapons()
    else:
        rest = character_names()
    return list(dict.fromkeys(seen + rest))


class ManualDialog(Dialog):
    def __init__(self, parent, account, pool):
        super().__init__(parent, '补录五星', ok_text='保存', cancel_text='取消', width=WIDTH)
        self.account = account
        self.manual, self.gaps = list(account.manual), dict(account.gaps)
        self.editing = None  # 正在改第几条
        self._build_form()
        self.error_label = Label('', 'secondary')
        self.error_label.setProperty('tone', 'danger')
        self.error_label.hide()
        self.body.addWidget(self.error_label)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(4)
        self.body.addLayout(self.rows)
        self.pool_box.setCurrentIndex(self.pool_box.findData(pool))
        self._on_pool()
        self.pool_box.currentIndexChanged.connect(self._on_pool)
        self.gap_box.valueChanged.connect(self._on_gap)
        self._show_rows()

    def _build_form(self):
        self.pool_box = ComboBox()
        for pool, name in POOLS.items():
            self.pool_box.addItem(name, pool)
        self.name_box = ComboBox()
        self.name_box.setEditable(True)
        self.name_box.setInsertPolicy(ComboBox.InsertPolicy.NoInsert)
        self.name_box.lineEdit().setStyleSheet(
            'QLineEdit { border: 0; background: transparent; min-height: 0; padding: 0; }')
        self.name_box.lineEdit().setPlaceholderText('选或输入')
        self.cost_box = self._spin(1, PITY)
        self.date_box = QDateEdit()
        self.date_box.setDisplayFormat(DATE_FORMAT)
        self.date_box.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.date_box.setMinimumDate(GAME_START)
        self.date_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        require_focus_for_wheel(self.date_box)
        self.add_star_button = Button('添加', icon='plus')
        self.add_star_button.clicked.connect(self._add)
        form = QGridLayout()
        form.setHorizontalSpacing(10)
        form.setVerticalSpacing(4)
        for column, (title, box, stretch) in enumerate((
                ('卡池', self.pool_box, 3), ('名字', self.name_box, 4), ('花了几抽', self.cost_box, 2),
                ('日期', self.date_box, 3))):
            form.addWidget(Label(title, 'caption'), 0, column)
            form.addWidget(box, 1, column)
            form.setColumnStretch(column, stretch)
        form.addWidget(self.add_star_button, 1, 4)
        self.body.addLayout(form)

        self.gap_row = QWidget()
        gap = QHBoxLayout(self.gap_row)
        gap.setContentsMargins(0, 0, 0, 0)
        self.gap_label = Label('', 'secondary')
        self.gap_box = self._spin(0, PITY)
        self.gap_box.setFixedWidth(72)
        gap.addWidget(self.gap_label)
        gap.addWidget(self.gap_box)
        gap.addWidget(Label('抽', 'secondary'))
        gap.addStretch(1)
        self.body.addWidget(self.gap_row)

    @staticmethod
    def _spin(low, high):
        box = QSpinBox()
        box.setRange(low, high)
        box.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        require_focus_for_wheel(box)
        return box

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._add()  # 接着录下一条, 不关
        else:
            super().keyPressEvent(event)

    def _on_pool(self, *_):
        pool = self.pool_box.currentData()
        text = self.name_box.currentText()
        self.name_box.clear()
        self.name_box.addItems(star_names(self.account, pool_kind(pool)))
        self.name_box.setCurrentIndex(self.name_box.findText(text) if text else -1)
        completer = QCompleter(self.name_box.model(), self.name_box)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.popup().setStyleSheet(
            f'background: {theme.color("surface_alt").name()}; color: {theme.color("text").name()};')
        self.name_box.setCompleter(completer)
        first = self.account.first_read(pool)
        last_day = QDate.fromString(first[:10], DATE_FORMAT).addDays(-1) if first else QDate.currentDate()
        self.date_box.setMaximumDate(last_day)
        self.date_box.setDate(last_day)
        self.gap_row.setVisible(bool(first))
        self.gap_label.setText(f'上一个五星之后, 到 {first[:10]} 开始有读取记录, 中间还垫了')
        self.gap_box.blockSignals(True)
        self.gap_box.setMaximum(self.account.gap_limit(pool))
        self.gap_box.setValue(self.account._replace(gaps=self.gaps).gap(pool))
        self.gap_box.blockSignals(False)

    def _on_gap(self, pulls):
        pool = self.pool_box.currentData()
        self.gaps.pop(pool, None)
        if pulls:
            self.gaps[pool] = pulls, self.account.first_read(pool)

    def _add(self):
        """加一条, 或者存正在改的那条。"""
        name = self.name_box.currentText().strip()
        if not name or len(name) > 40:
            self.error_label.setText('先填名字' if not name else '名字太长')
            self.error_label.show()
            return False
        self.error_label.hide()
        pool = self.pool_box.currentData()
        star = ManualStar(pool, self.date_box.date().toString(DATE_FORMAT), name, pool_kind(pool), self.cost_box.value())
        if self.editing is None:
            self.manual.append(star)
        else:
            self.manual[self.editing] = star
        self.manual.sort(key=lambda each: each.date)
        self._stop_editing()
        self._show_rows()
        return True

    def validate(self):
        # 填了名字没点「添加」就保存的, 也算数
        return self._add() if self.name_box.currentText().strip() else self.editing is None or self._add()

    def _stop_editing(self):
        self.editing = None
        self.add_star_button.setText('添加')
        self.name_box.setCurrentIndex(-1)
        self.name_box.clearEditText()
        self.cost_box.setValue(1)

    def _edit(self, index):
        star = self.manual[index]
        self.pool_box.setCurrentIndex(self.pool_box.findData(star.pool))
        self.name_box.setCurrentText(star.name)
        self.cost_box.setValue(star.cost)
        self.date_box.setDate(QDate.fromString(star.date, DATE_FORMAT))
        self.editing = index
        self.add_star_button.setText('改好')

    def _delete(self, index):
        del self.manual[index]
        self._stop_editing()
        self._show_rows()

    def _show_rows(self):
        while self.rows.count():
            row = self.rows.takeAt(0).widget()
            row.hide()
            row.deleteLater()
        for index in reversed(range(len(self.manual))):
            star = self.manual[index]
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            for text, role, width in ((star.date, 'secondary', 84), (POOLS.get(star.pool, str(star.pool)), 'secondary', 84),
                                      (star.name, 'strong', 150), (f'{star.cost} 抽', 'body', 56)):
                label = Label(text, role)
                label.setFixedWidth(width)
                layout.addWidget(label)
            if not self.account.counts(star):
                layout.addWidget(Label('读取记录里已有这段, 不计', 'caption'))
            layout.addStretch(1)
            for title, action in (('修改', self._edit), ('删除', self._delete)):
                button = Button(title, variant='subtle', size='small')
                button.clicked.connect(lambda _checked=False, act=action, at=index: act(at))
                layout.addWidget(button)
            self.rows.addWidget(row)
