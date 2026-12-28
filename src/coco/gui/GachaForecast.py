"""「抽卡记录」里的「抽卡预期」: 填想要几个限定角色、几把限定武器和手上有的, 算全部出齐的概率和还差多少。

算法在 src/gacha/odds.py。填的存 configs/gacha/forecast.json, 下次打开还在; 已垫和大小保底照记录填,
手改过的只管到这个池读到新记录为止。
"""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QAbstractSpinBox, QFrame, QGridLayout, QHBoxLayout, QSizePolicy, QSpinBox, QVBoxLayout,
                               QWidget)

from ok import Logger
from ok.ui.qt.kit.inputs import NumberBox, require_focus_for_wheel
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.tabs import TabStrip
from ok.ui.qt.kit.theme import theme
from src.coco.gacha.odds import PITY, PULL_COST, Wish, forecast
from src.coco.gacha.records import load_inputs, save_inputs

logger = Logger.get_logger(__name__)

CHARACTER_POOL, WEAPON_POOL = 1, 2
POOLS = {CHARACTER_POOL: '角色', WEAPON_POOL: '武器'}
TIDES = {CHARACTER_POOL: '浮金波纹', WEAPON_POOL: '铸潮波纹'}
MAX_COUNT = 50
INPUT_WIDTH = 112
SIDE_WIDTH = 336
CURVE_POINTS = 400


def big_label(text='', size=24, accent=False, parent=None):
    """字号自己定的粗体数字; accent 的用强调色, 换主题时要再调一次 tint。"""
    label = Label(text, 'strong', parent)
    label.big_size, label.accent = size, accent
    tint(label)
    return label


def tint(label):
    color = f' color: {theme.accent().name()};' if label.accent else ''
    label.setStyleSheet(f'font-size: {label.big_size}px; font-weight: 700;{color}')


def line(vertical=False):
    frame = QFrame()
    frame.setObjectName('tabSeparator')
    frame.setFixedWidth(1) if vertical else frame.setFixedHeight(1)
    return frame


class OddsCurve(QWidget):
    """用星声、月相抽 k 抽内全部出齐的概率, 现在够抽到的位置打个点。波纹各池用各的, 不算在横轴里。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.result, self.afford = None, 0
        self.setFixedHeight(128)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self.update)

    def set_result(self, result, afford):
        self.result, self.afford = result, afford
        self.update()

    def paintEvent(self, _event):
        if self.result is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = painter.font()
        font.setPixelSize(11)
        painter.setFont(font)
        plot = QRectF(40, 8, self.width() - 60, self.height() - 44)
        curve = self.result.curve
        last = max(1, len(curve) - 1)

        def point(pulls, chance):
            return QPointF(plot.left() + pulls / last * plot.width(), plot.bottom() - chance * plot.height())

        for chance in (0, 0.5, 1):
            y = point(0, chance).y()
            painter.setPen(QPen(theme.color('border'), 1))
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(theme.color('text_tertiary'))
            painter.drawText(QRectF(0, y - 8, 34, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             f'{chance:.0%}')
        for pulls in sorted({round(last * part / 4) for part in range(5)}):
            painter.drawText(QRectF(point(pulls, 0).x() - 20, plot.bottom() + 3, 40, 16),
                             Qt.AlignmentFlag.AlignCenter, str(pulls))
        painter.drawText(QRectF(plot.left(), plot.bottom() + 19, plot.width(), 16), Qt.AlignmentFlag.AlignCenter,
                         '星声月相抽数')
        accent = theme.accent()
        painter.setPen(QPen(accent, 2))
        step = len(curve) // CURVE_POINTS + 1
        shown = [*range(0, len(curve) - 1, step), len(curve) - 1]
        line_points = [point(pulls, curve[pulls]) for pulls in shown]
        if len(curve) == 1:  # 波纹就够了
            line_points.append(point(last, 1))
        painter.drawPolyline(QPolygonF(line_points))
        here = min(self.afford, len(curve) - 1)
        dot = point(here, self.result.chance)
        painter.setPen(QPen(accent, 1, Qt.PenStyle.DashLine))
        painter.drawLine(point(here, 0), dot)
        painter.setPen(QPen(theme.color('surface'), 2))
        painter.setBrush(accent)
        painter.drawEllipse(dot, 5, 5)
        painter.end()


def percent(chance):
    if chance in (0, 1):
        return f'{chance:.0%}'
    return f'{chance:.1%}' if chance >= 0.001 else '<0.1%'


class StepBars(QWidget):
    """每多出一个的概率: 一根柱子一个, 按抽的顺序排, 角色、武器各一组。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.groups = ()  # (池, 每个的概率)
        self.setFixedHeight(118)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self.update)

    def set_groups(self, groups):
        self.groups = tuple(group for group in groups if group[1])
        self.update()

    def paintEvent(self, _event):
        count = sum(len(steps) for _pool, steps in self.groups)
        if not count:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = painter.font()
        font.setPixelSize(11)
        painter.setFont(font)
        gap = 24
        slot = min(76.0, (self.width() - gap * (len(self.groups) - 1)) / count)
        bar = min(40.0, slot * 0.7)
        every = int(36 / slot) + 1  # 柱子挤的时候隔几根写一次
        top, bottom = 18, self.height() - 36
        center = Qt.AlignmentFlag.AlignCenter
        left = 0.0
        for pool, steps in self.groups:
            for index, chance in enumerate(steps):
                middle = left + slot * (index + 0.5)
                full = QRectF(middle - bar / 2, top, bar, bottom - top)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(theme.color('control_hover'))
                painter.drawRoundedRect(full, 3, 3)
                painter.setBrush(theme.color('accent' if pool == CHARACTER_POOL else 'text_tertiary'))
                height = max(2.0, full.height() * chance)
                painter.drawRoundedRect(QRectF(full.left(), bottom - height, bar, height), 3, 3)
                if index % every == 0 or index == len(steps) - 1 and index % every > every / 2:
                    painter.setPen(theme.color('text'))
                    painter.drawText(QRectF(middle - 30, 0, 60, 16), center, percent(chance))
                    painter.setPen(theme.color('text_tertiary'))
                    painter.drawText(QRectF(middle - 30, bottom + 2, 60, 15), center, str(index + 1))
            width = slot * len(steps)
            painter.setPen(theme.color('text_secondary'))
            painter.drawText(QRectF(left + width / 2 - 40, bottom + 17, 80, 16), center, POOLS[pool])
            left += width + gap
        painter.end()


def _whole(value):
    return value if type(value) is int else 0


class ForecastView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.records = {pool: (0, pool == WEAPON_POOL, '') for pool in POOLS}  # 照记录是 (已垫, 必为限定, 最后一条的时间)
        self.edited = {}  # 手改过的, 同上; 时间是改的时候的
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 14, 0, 6)
        layout.setSpacing(24)
        layout.addWidget(self._build_inputs())
        layout.addWidget(line(vertical=True))
        layout.addLayout(self._build_result(), 1)
        self._restore()
        self._show_result()
        self.inputs = (self.astrite, self.lunite, *self.counts.values(), *self.tides.values(), *self.pity.values())
        for box in self.inputs:
            box.valueChanged.connect(self._on_input)
        for strip in (self.sure, self.first):
            strip.current_changed.connect(self._on_input)
        theme.changed.connect(self._on_theme)

    def _build_inputs(self):
        side = QWidget()
        side.setFixedWidth(SIDE_WIDTH)
        grid = QGridLayout(side)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(0, 1)
        right = Qt.AlignmentFlag.AlignRight
        # 手上有的都在上面, 整宽一行一个; 下面两列是按池分的
        wide = INPUT_WIDTH * 2 + 10
        self.astrite, self.lunite = (self._number(9_999_999, wide) for _ in range(2))
        self.tides = {pool: self._number(99_999, wide) for pool in POOLS}
        for row, (title, box) in enumerate((('星声', self.astrite), ('月相', self.lunite),
                                            *((TIDES[pool], self.tides[pool]) for pool in POOLS))):
            grid.addWidget(Label(title, 'secondary'), row, 0)
            grid.addWidget(box, row, 1, 1, 2, right)
        for row, title in enumerate(('想要限定', '已垫'), 5):
            grid.addWidget(Label(title, 'secondary'), row, 0)
        self.counts, self.pity = {}, {}
        for column, (pool, name) in enumerate(POOLS.items(), 1):
            grid.addWidget(Label(name, 'strong'), 4, column, Qt.AlignmentFlag.AlignCenter)
            count = self.counts[pool] = NumberBox(int(pool == CHARACTER_POOL), 0, MAX_COUNT)
            count.setFixedWidth(INPUT_WIDTH)
            for button in (count.minus_button, count.plus_button):
                button.setFixedWidth(32)
            self.pity[pool] = self._number(PITY - 1)
            for row, boxes in enumerate((self.counts, self.pity), 5):
                grid.addWidget(boxes[pool], row, column)
        self.sure = TabStrip()
        self.sure.add_tab('', '小保底')
        self.sure.add_tab('sure', '大保底')
        self.first = TabStrip()
        for pool, name in POOLS.items():
            self.first.add_tab(str(pool), name)
        self.first_label = Label('先抽', 'secondary')
        for row, (label, strip) in enumerate(((Label('角色下个五星', 'secondary'), self.sure),
                                              (self.first_label, self.first)), 7):
            grid.addWidget(label, row, 0)
            grid.addWidget(strip, row, 1, 1, 2, right)
        grid.setRowStretch(9, 1)
        return side

    @staticmethod
    def _number(maximum, width=INPUT_WIDTH):
        box = QSpinBox()
        box.setRange(0, maximum)
        box.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        box.setAlignment(Qt.AlignmentFlag.AlignRight)
        box.setFixedWidth(width)
        # 框里的样式给上下按钮留了 24px, 这里没有按钮
        box.setStyleSheet('QSpinBox { padding-right: 10px; font-size: 15px; font-weight: 600; }')
        require_focus_for_wheel(box)
        return box

    def _build_result(self):
        result = QVBoxLayout()
        result.setSpacing(12)
        pulls = QGridLayout()
        pulls.setHorizontalSpacing(20)
        pulls.setVerticalSpacing(0)
        self.pulls_labels = {}
        for column, (pool, name) in enumerate(POOLS.items()):
            self.pulls_labels[pool] = big_label('', 32)
            pulls.addWidget(Label(f'{name}最多可抽', 'secondary'), 0, column)
            pulls.addWidget(self.pulls_labels[pool], 1, column)
            pulls.setColumnStretch(column, 1)
        pulls.addWidget(Label('星声月相两边共用', 'caption'), 2, 0, 1, 2)
        result.addLayout(pulls)
        result.addWidget(line())
        top = QHBoxLayout()
        top.setSpacing(20)
        chance = QVBoxLayout()
        chance.setSpacing(0)
        self.chance_title = Label('', 'secondary')
        self.chance_label = big_label('', 52, accent=True)
        self.chance_label.setMinimumWidth(190)
        chance.addStretch(1)
        chance.addWidget(self.chance_title)
        chance.addWidget(self.chance_label)
        chance.addStretch(1)
        top.addLayout(chance)
        self.curve = OddsCurve()
        top.addWidget(self.curve, 1)
        result.addLayout(top)
        result.addWidget(line())
        numbers = QHBoxLayout()
        self.cells = {}
        for key, title in (('expected', '总预期'), ('worst', '最多'), ('to_expected', '到预期还差'),
                           ('to_certain', '到必出还差')):
            column = QVBoxLayout()
            column.setSpacing(2)
            value, note = big_label('', 24), Label('', 'caption')
            for widget in (Label(title, 'secondary'), value, note):
                column.addWidget(widget)
            numbers.addLayout(column, 1)
            self.cells[key] = value, note
        result.addLayout(numbers)
        self.steps_box = QWidget()
        steps = QVBoxLayout(self.steps_box)
        steps.setContentsMargins(0, 0, 0, 0)
        steps.setSpacing(8)
        steps.addWidget(line())
        self.steps_label = Label('', 'secondary')
        steps.addWidget(self.steps_label)
        self.steps = StepBars()
        steps.addWidget(self.steps)
        result.addWidget(self.steps_box)
        result.addStretch(1)
        result.addWidget(Label('软保底按社区实测估算', 'caption'))
        return result

    def _on_theme(self):
        tint(self.chance_label)

    # ---------------- 填数、存 ----------------

    def _restore(self):
        saved = load_inputs()
        self.astrite.setValue(_whole(saved.get('astrite')))
        self.lunite.setValue(_whole(saved.get('lunite')))
        self.first.set_current(str(WEAPON_POOL if saved.get('first') == WEAPON_POOL else CHARACTER_POOL))
        pools = saved.get('pools')
        for pool in POOLS:
            each = pools.get(str(pool)) if isinstance(pools, dict) else None
            if not isinstance(each, dict):
                continue
            self.counts[pool].setValue(_whole(each.get('count')))
            self.tides[pool].setValue(_whole(each.get('tides')))
            edited = each.get('edited')
            if isinstance(edited, list) and len(edited) == 3:
                self.edited[pool] = _whole(edited[0]), pool == WEAPON_POOL or bool(edited[1]), edited[2]

    def _save(self):
        pools = {}
        for pool in POOLS:
            pools[str(pool)] = {'count': self.counts[pool].value(), 'tides': self.tides[pool].value()}
            if pool in self.edited:
                pools[str(pool)]['edited'] = self.edited[pool]
        try:
            save_inputs({'astrite': self.astrite.value(), 'lunite': self.lunite.value(),
                         'first': int(self.first.current_key()), 'pools': pools})
        except OSError as e:
            logger.warning(f'forecast inputs not saved: {type(e).__name__}')

    def prefill(self, summary):
        """已垫、大小保底照记录填; 手改过的留着, 直到这个池读到新记录。"""
        for pool in POOLS:
            stats = summary.pool(pool)
            self.records[pool] = (min(stats.pity, PITY - 1) if stats else 0,
                                  pool == WEAPON_POOL or bool(stats and stats.guaranteed), stats.last if stats else '')
            if pool in self.edited and self.edited[pool][2] != self.records[pool][2]:
                del self.edited[pool]
            pity, sure, _last = self.edited.get(pool, self.records[pool])
            self.pity[pool].blockSignals(True)
            self.pity[pool].setValue(pity)
            self.pity[pool].blockSignals(False)
            if pool == CHARACTER_POOL:
                self.sure.blockSignals(True)
                self.sure.set_current('sure' if sure else '')
                self.sure.blockSignals(False)
        self._show_result()

    def _pool_state(self, pool):
        return self.pity[pool].value(), pool == WEAPON_POOL or self.sure.current_key() == 'sure'

    def _on_input(self, *_):
        for pool in POOLS:
            state = self._pool_state(pool)
            if state == self.records[pool][:2]:
                self.edited.pop(pool, None)
            else:
                self.edited[pool] = *state, self.records[pool][2]
        self._save()
        self._show_result()

    def _show_result(self):
        order = sorted(POOLS, key=lambda pool: str(pool) != self.first.current_key())
        wishes = [Wish(self.counts[pool].value(), self.tides[pool].value(), *self._pool_state(pool),
                       always=pool == WEAPON_POOL) for pool in order]
        astrite = self.astrite.value() + self.lunite.value()
        result = forecast(astrite, wishes)
        total, both = sum(wish.count for wish in wishes), all(wish.count for wish in wishes)
        # 星声、月相折的抽数两个池共用, 波纹各用各的
        shared = result.pulls - sum(wish.tides for wish in wishes if wish.count)
        for pool, label in self.pulls_labels.items():
            label.setText(f'{shared + self.tides[pool].value()} 抽')
        self.first.setVisible(both)
        self.first_label.setVisible(both)
        self.steps_box.setVisible(total > 1)
        self.curve.setVisible(total > 0)
        if not total:
            self.chance_title.setText('选想要几个')
            self.chance_label.setText('—')
            for value, note in self.cells.values():
                value.setText('—')
                note.setText('')
            return
        self.chance_title.setText(f'{"全部出齐" if total > 1 else "出限定"}概率')
        self.chance_label.setText(percent(result.chance))
        self.curve.set_result(result, shared)
        self.steps_label.setText(f'出到第几个的概率{f" · 先{POOLS[order[0]]}后{POOLS[order[1]]}" if both else ""}')
        self.steps.set_groups(zip(order, result.steps))
        texts = {'expected': (f'{result.expected:.1f} 抽', f'约 {result.expected_astrite} 星声'),
                 'worst': (f'{result.worst} 抽', f'{(len(result.curve) - 1) * PULL_COST} 星声')}
        for key in ('to_expected', 'to_certain'):
            pulls, stars = getattr(result, key)
            texts[key] = (f'{pulls} 抽', f'{stars} 星声') if pulls else ('够了', '')
        for key, (text, note_text) in texts.items():
            value, note = self.cells[key]
            value.setText(text)
            note.setText(note_text)
