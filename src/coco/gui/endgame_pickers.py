"""Character, team and rotation pickers used by the endgame planner."""
from collections import Counter
from dataclasses import dataclass
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QStyle, QStyledItemDelegate, QStyleOptionComboBox, QStyleOptionViewItem, QStylePainter, QToolButton,
    QVBoxLayout, QWidget,
)
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.icons import icon
from ok.ui.qt.kit.inputs import ComboBox
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.popover import Popover
from ok.ui.qt.kit.theme import rgba, theme
from src.coco.gui.TableRowDrag import CARD_GAP, GRIP_WIDTH, paint_card
from src.coco.gui.compact import FlowLayout
from src.coco.gui.portraits import HEAD_SIZE, TEAM_HEAD_GAP, dimmed, head_pixmap, team_icon
from src.char.TeamDetails import STYLE_COCO, STYLE_ZH
from src.coco.endgame.axis_catalog import (
    KIND_ADVANCED, KIND_FILL, KIND_GENERIC, KIND_LABELS, KIND_NATIVE, KIND_NORMAL, KIND_WASTES_UPPER, KIND_WHEELCHAIR,
)
from src.coco.endgame.characters import ROVER, member_zh, short_names, zh_name
from src.coco.endgame.planner import NATIVE_PICK, team_value
from src.coco.endgame.team_code import CODE_LIVE, CODE_VARIANT, code_status, code_status_label

SLOT_COLUMN = 0
MEMBER_ICON_SIZE = 20
ISSUE_ICON_SIZE = 16
CHECK_GAP = 16
CHAIN_ITEMS = ['?'] + [f'{chain}链' for chain in range(7)]
AXIS_TITLE_CHARS = 26
TEAM_CELL_HEAD = 26  # 「队伍」那格的头像
PICK_COMBO_CHARS = 22  # 「用哪份轴」那格的宽度(字数); 留足空间给「提示」列, 全名看选轴面板和悬停提示
MUTED = QColor(140, 140, 140)
WARN = QColor('#D9822B')


# ---------------- 头像(由 src.coco.gui.portraits 共享缓存) ----------------

TILE_WIDTH = 92
_icon_cache = {}


def axis_text(entry):
    """一份轴的短名: 标题(太长截断) + 作者 版本; 内置代码写明是内置。"""
    if not entry.runs_custom_code:
        return {KIND_GENERIC: '按定位凑的(内置代码)', KIND_FILL: '凑数(内置代码)'}.get(entry.kind, '内置代码')
    title = entry.title if len(entry.title) <= AXIS_TITLE_CHARS else entry.title[:AXIS_TITLE_CHARS] + '…'
    byline = ' '.join(part for part in (entry.author, entry.version) if part)
    return f'{title}  ({byline})' if byline else title


def kind_text(entry):
    """类别 · 来源; 两个一样时(内置)只写一个。"""
    if source := getattr(entry, 'workshop_source', ''):
        return f'{entry.kind_label} · {source}'
    if entry.kind_label == entry.source_label:
        return entry.kind_label
    return f'{entry.kind_label} · {entry.source_label}'


def axis_tag(entry, count=0):
    """「用哪份轴」那格右边的小字: 类别(内置代码的轴名里已经写了, 不重复)、代码不在本地的写上、这队不止一份轴的写几份。"""
    parts = []
    if entry.runs_custom_code:
        parts.append(entry.kind_label)
        if code_status(entry) not in (CODE_LIVE, CODE_VARIANT):
            parts.append(code_status_label(entry))
    if count > 1:
        parts.append(f'共 {count} 份')
    return ' · '.join(parts)


def issue_icon(ratio):
    """位置那格的橙色感叹号。先画成小图: 表格的图标尺寸是按三个头像定的, 矢量图标会被撑大。"""
    return QIcon(icon('alert', WARN, 2).pixmap(QSize(ISSUE_ICON_SIZE, ISSUE_ICON_SIZE), ratio))


class CharTile(QFrame):
    """一个角色(或漂泊者的一种形态): 头像(点一下切换用不用) + 名字 + 命座下拉(不用时灰着, 命座照样记着)。"""

    def __init__(self, key, title, tooltip, pixmap, on_owned, on_chain, parent=None):
        super().__init__(parent)
        self.key = key
        self.setFixedWidth(TILE_WIDTH)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        head = QIcon()
        head.addPixmap(pixmap, QIcon.Mode.Normal, QIcon.State.On)
        head.addPixmap(dimmed(pixmap), QIcon.Mode.Normal, QIcon.State.Off)
        self.button = QToolButton(self)
        self.button.setCheckable(True)
        self.button.setAutoRaise(True)
        self.button.setIcon(head)
        self.button.setIconSize(QSize(HEAD_SIZE, HEAD_SIZE))
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setToolTip(tooltip)
        layout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignHCenter)
        self.name_label = QLabel(title, self)
        self.name_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.name_label)
        self.chain_combo = ComboBox(CHAIN_ITEMS, parent=self)
        self.chain_combo.setToolTip('共鸣链(命座)。? = 不知道: 配队时不排除, 只提示')
        layout.addWidget(self.chain_combo)
        self.button.toggled.connect(lambda checked: on_owned(key, checked))
        self.chain_combo.currentIndexChanged.connect(
            lambda index: on_chain(key, None if index <= 0 else index - 1))

    def set_state(self, owned, chain):
        for widget in (self.button, self.chain_combo):
            widget.blockSignals(True)
        self.button.setChecked(owned)
        self.chain_combo.setCurrentIndex(0 if chain is None else chain + 1)
        self.chain_combo.setEnabled(owned)
        self.name_label.setEnabled(owned)
        for widget in (self.button, self.chain_combo):
            widget.blockSignals(False)


class MemberPicker(QWidget):
    """一行: 标签 + 三个选人下拉(深塔复写的层上期是谁打的)。"""
    changed = Signal()

    def __init__(self, label, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel(label, self)
        self.label.setMinimumWidth(128)
        self.label.setWordWrap(True)
        layout.addWidget(self.label)
        self.combos = []
        for _ in range(3):
            combo = ComboBox(parent=self)
            combo.setIconSize(QSize(MEMBER_ICON_SIZE, MEMBER_ICON_SIZE))
            combo.setMinimumWidth(120)
            combo.setToolTip('选择上期出战角色')
            combo.currentIndexChanged.connect(lambda _index: self.changed.emit())
            layout.addWidget(combo)
            self.combos.append(combo)
        layout.addStretch(1)

    def set_choices(self, choices, slots):
        """choices = [(类名, 显示名, 图标)]; slots = 三个框各选谁(None = 没填; 角色库里没有的当没填)。"""
        for index, combo in enumerate(self.combos):
            combo.blockSignals(True)
            combo.clear()
            combo.addItem('未填', None)
            for name, title, item_icon in choices:
                combo.addItem(item_icon, title, name)
            wanted = slots[index] if index < len(slots) else None
            found = combo.findData(wanted) if wanted else -1
            combo.setCurrentIndex(found if found >= 0 else 0)
            combo.blockSignals(False)

    def slots(self):
        """三个框各选了谁, 按位置(没填是 None), 存盘用。"""
        return tuple(combo.currentData() or None for combo in self.combos)


# ---------------- 选轴面板 ----------------

PICK_AUTO = ''  # 「自动」那行的值: 存的时候删掉这格的指定
PICK_PANEL_WIDTH = 780
PICK_LIST_HEIGHT = 420
PICK_LIST_MIN_HEIGHT = 180
PICK_ROW_HEIGHT = 50
PICK_ROW_HEAD = 26  # 面板里每行的小头像
PICK_FILTER_HEAD = 28  # 按角色筛那排头像
PICK_MAX_ROWS = 150  # 筛完还多于这么多行只列前面的(海墟按定位凑的组合上千个)
# 面板里按类型筛的那排: 有定位的按定位(轮椅、进阶、海墟上半和类别的 id 一样), 没有的按类别
PICK_KIND_ORDER = (
    KIND_WHEELCHAIR, KIND_NORMAL, KIND_ADVANCED, STYLE_COCO, KIND_WASTES_UPPER, KIND_NATIVE, KIND_GENERIC,
)
PICK_KIND_LABELS = {**KIND_LABELS, **STYLE_ZH}
VALUE_ROLE = Qt.ItemDataRole.UserRole
DETAIL_ROLE = Qt.ItemDataRole.UserRole + 1
TAG_ROLE = Qt.ItemDataRole.UserRole + 2
GROUP_ROLE = Qt.ItemDataRole.UserRole + 3
PICK_QSS = '''
QToolButton#pickHead {{ background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 1px; }}
QToolButton#pickHead:hover {{ background: {hover}; }}
QToolButton#pickHead:checked {{ background: {soft}; border-color: {accent}; }}
QToolButton#pickChip {{ background: {control}; border: 1px solid {border}; border-radius: 12px; padding: 3px 12px; }}
QToolButton#pickChip:hover {{ background: {hover}; }}
QToolButton#pickChip:checked {{ background: {soft}; border-color: {accent}; }}
QListWidget#axisPickList {{ background: transparent; border: 0; outline: 0; }}
QListWidget#axisPickList::item {{ border-radius: 8px; }}
QListWidget#axisPickList::item:hover {{ background: {hover}; }}
QListWidget#axisPickList::item:selected {{ background: {strong}; }}
QToolButton#teamSlot {{ background: {control}; border: 1px dashed {border}; border-radius: 10px; padding: 4px; }}
QToolButton#teamSlot:hover {{ background: {hover}; }}
'''
TEAM_PANEL_WIDTH = 720
TEAM_HEAD = 36  # 选人面板里每个人的头像
TEAM_SLOT_HEAD = 44  # 上面三格挑了的人
TEAM_LIST_HEIGHT = 200  # 「现成的队」列表
TEAM_LIST_MIN_HEIGHT = 96
TEAM_MAX_ROWS = 80


@dataclass
class PickChoice:
    """选轴面板里的一份轴。"""
    value: str  # 存进 manual_picks 的轴 id
    title: str  # 第一行: 轴名 (作者 版本)
    detail: str  # 第二行: 队伍、命座、要注意的
    tag: str  # 右上角: 类别 · 本地有没有
    tip: str  # 悬停: 轴的说明
    order: tuple  # 按号位的三个人(画头像)
    rover_form: object
    team: tuple  # 同一支队(漂泊者同一形态)的几份排在一起
    units: frozenset  # 按头像筛用的人, 见 member_unit
    kind: str
    local: bool  # 本地有代码(不用下载)
    search: str  # 搜索用(已转小写)


def member_unit(name, rover_form=None):
    """按头像筛时的一个人: 漂泊者分形态(雷主、风主各算一个), 别人只看类名。"""
    return name, rover_form if name == ROVER else None


def fit_popover(panel, anchor, list_widget, list_height, panel_width, min_height=PICK_LIST_MIN_HEIGHT):
    """面板宽高跟着窗口; 下面放得下放下面, 不然放空间大的那边、列表缩短。返回放不放上面。"""
    window = anchor.window()
    width = min(panel_width, max(360, window.width() - 16))
    panel.setFixedWidth(width)
    list_widget.setFixedHeight(list_height)
    layout = panel.layout()
    layout.activate()
    total = layout.totalHeightForWidth(width) if layout.hasHeightForWidth() else layout.totalSizeHint().height()
    others = total - list_height
    top = anchor.mapTo(window, QPoint(0, 0)).y()
    below = window.height() - (top + anchor.height()) - 12
    above_space = top - 12
    if below >= total:
        return False
    if above_space >= total:
        return True
    room = max(below, above_space)
    list_widget.setFixedHeight(max(min_height, room - others))
    return above_space > below


def list_fit(list_widget, cap):
    """列表的行加起来多高, 最多 cap: 这队只有一两份轴时面板别留一大片空(打开后搜、筛的时候高度不变)。"""
    height = 2 * list_widget.frameWidth()
    for row in range(list_widget.count()):
        height += list_widget.sizeHintForRow(row)
        if height >= cap:
            return cap
    return height


def special_icon(name, ratio=1.0):
    """「自动」「原代码」两行的图标: 和头像条一样宽, 中间一个线条图标。"""
    key = ('special', name, round(ratio, 3), bool(theme.is_dark()))
    cached = _icon_cache.get(key)
    if cached is None:
        width, height, glyph = PICK_ROW_HEAD * 3 + TEAM_HEAD_GAP * 2, PICK_ROW_HEAD, 20
        pixmap = QPixmap(max(1, round(width * ratio)), max(1, round(height * ratio)))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.drawPixmap(QPointF((width - glyph) / 2, (height - glyph) / 2),
                           icon(name, 'text_secondary').pixmap(QSize(glyph, glyph), ratio))
        painter.end()
        cached = _icon_cache[key] = QIcon(pixmap)
    return cached


CELL_WIDGET_INSET = 4  # 配队表里下拉离格子左右边


CARD_CELL_QSS = '''
QTableWidget[cards="true"] QComboBox { background: transparent; border-color: transparent; }
QTableWidget[cards="true"] QComboBox:hover, QTableWidget[cards="true"] QComboBox:on {
    background: rgba(128, 128, 128, 0.20); }
'''


class CellWidgetDelegate(QStyledItemDelegate):
    """配队表放下拉的格子(setCellWidget): 下拉占满格子宽, 左右各留 CELL_WIDGET_INSET, 列宽按下拉要的宽算。
    默认的会照表格 item 左右各 12px 的 padding 把下拉挤窄, 按内容定列宽时又不算这 24px, 队名就截掉了。
    drag.cards 时(矩阵)每行先画一张卡片, 能拖的第一格左边让出把手。"""

    drag = None  # TableRowDrag

    def _carded(self):
        return self.drag is not None and self.drag.cards

    def _gripped(self, index):
        return self._carded() and index.column() == SLOT_COLUMN and self.drag.rows_for(index.row()) is not None

    def paint(self, painter, option, index):
        if self._carded():
            grip = self._gripped(index)
            paint_card(painter, self.parent(), index.row(), option.rect, index.row() == self.drag.hover, grip)
            if grip:
                option = QStyleOptionViewItem(option)
                option.rect = option.rect.adjusted(GRIP_WIDTH, 0, 0, 0)
        super().paint(painter, option, index)

    def updateEditorGeometry(self, editor, option, index):
        super().updateEditorGeometry(editor, option, index)
        top, height = editor.geometry().top(), editor.geometry().height()
        if self._carded():
            top, height = option.rect.top() + CARD_GAP // 2 + 2, option.rect.height() - CARD_GAP - 4
        editor.setGeometry(option.rect.left() + CELL_WIDGET_INSET, top,
                           max(0, option.rect.width() - 2 * CELL_WIDGET_INSET), height)

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        view = self.parent()
        widget = view.indexWidget(index) if isinstance(view, QAbstractItemView) else None
        if widget is not None:
            widget.ensurePolished()  # 套上页面的样式(字号)再量
            size.setWidth(max(size.width(), widget.sizeHint().width() + 2 * CELL_WIDGET_INSET))
            if self._carded():
                size.setHeight(widget.sizeHint().height() + CARD_GAP + 4)
        if self._gripped(index):
            size.setWidth(size.width() + GRIP_WIDTH)
        return size

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if index.column() == SLOT_COLUMN:  # 图标放字后面, 有没有图标的行字都对齐
            option.decorationPosition = QStyleOptionViewItem.Position.Right
            option.decorationSize = QSize(ISSUE_ICON_SIZE, ISSUE_ICON_SIZE)


class PickDelegate(QStyledItemDelegate):
    """选轴面板的一行: 左边按号位三个头像; 右边两行字(轴名; 队伍、命座), 右上角类别和本地有没有。
    同一支队的第一行上面画一条分隔线。背景(悬停、选中)照 QSS 画。"""

    def sizeHint(self, option, index):
        return QSize(max(option.rect.width(), 200), PICK_ROW_HEIGHT)

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        title = opt.text
        item_icon = index.data(Qt.ItemDataRole.DecorationRole)  # 别拿 opt.icon: 下面清掉它时会一起变空
        item_icon = item_icon if isinstance(item_icon, QIcon) else QIcon()
        opt.text, opt.icon = '', QIcon()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)
        rect = opt.rect.adjusted(10, 0, -10, 0)
        painter.save()
        if index.data(GROUP_ROLE):
            painter.setPen(QPen(theme.color('border_strong'), 1))
            painter.drawLine(rect.left(), opt.rect.top(), rect.right(), opt.rect.top())
        icon_width = PICK_ROW_HEAD * 3 + TEAM_HEAD_GAP * 2
        if not item_icon.isNull():
            top = rect.top() + (rect.height() - PICK_ROW_HEAD) // 2
            item_icon.paint(painter, QRect(rect.left(), top, icon_width, PICK_ROW_HEAD),
                            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        enabled = bool(opt.state & QStyle.StateFlag.State_Enabled) and bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        main_color = theme.color('text' if enabled else 'text_tertiary')
        minor_color = theme.color('text_secondary' if enabled else 'text_tertiary')
        small = QFont(opt.font)
        small.setPixelSize(12)
        small_metrics, metrics = QFontMetrics(small), QFontMetrics(opt.font)
        tag = index.data(TAG_ROLE) or ''
        detail = index.data(DETAIL_ROLE) or ''
        x = rect.left() + (icon_width + 12 if not item_icon.isNull() else 0)
        tag_width = small_metrics.horizontalAdvance(tag) + 12 if tag else 0
        if detail:
            title_rect = QRect(x, rect.top() + 6, rect.right() - x - tag_width, 20)
        else:
            title_rect = QRect(x, rect.top(), rect.right() - x - tag_width, rect.height())
        align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        painter.setFont(opt.font)
        painter.setPen(main_color)
        painter.drawText(title_rect, align, metrics.elidedText(title, Qt.TextElideMode.ElideRight, title_rect.width()))
        painter.setFont(small)
        painter.setPen(minor_color)
        if tag:
            painter.drawText(QRect(rect.right() - tag_width, title_rect.top(), tag_width, title_rect.height()),
                             Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, tag)
        if detail:
            detail_rect = QRect(x, rect.top() + 27, rect.right() - x, 18)
            painter.drawText(detail_rect, align,
                             small_metrics.elidedText(detail, Qt.TextElideMode.ElideRight, detail_rect.width()))
        painter.restore()


class AxisPicker(Popover):
    """「用哪份轴」点开的面板: 配队表里列这一格这队的几份轴; 搜轴名、作者(空格隔开几个词都要有), 按类别、本地有没有筛;
    列的轴不止一支队时(测试、以后别处用)还能点头像只看带这些人的队, 同一支队的几份排在一起。
    最上面两行固定: 「自动」= 这队分最高的那份(海墟上半默认是内置代码); 「原代码」= 这队不用轴、内置角色逻辑打。"""
    chosen = Signal(object, str)  # (位置键, 存的值: '' 自动 / NATIVE_PICK / 轴 id)

    def __init__(self, parent):
        super().__init__(parent)
        self.key = None
        self.choices = []
        self.current = PICK_AUTO
        self.specials = []
        self.head_buttons = {}
        self.kind_chips = {}
        self.local_chip = None
        self.ratio = 1.0
        self.setFixedWidth(PICK_PANEL_WIDTH)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.body = QWidget(self)  # 面板自己的样式挂在这层: 换主题时 Popover 重设的是外层
        outer.addWidget(self.body)
        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(8)
        header = QHBoxLayout()
        self.title_label = Label('', role='strong')
        header.addWidget(self.title_label)
        header.addStretch(1)
        self.count_label = Label('', role='caption')
        header.addWidget(self.count_label)
        layout.addLayout(header)
        self.search = QLineEdit(self.body)
        self.search.setPlaceholderText('搜角色、轴名、作者(空格隔开多个词)')
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon('search', 'text_tertiary'), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self._refill)
        self.search.installEventFilter(self)
        layout.addWidget(self.search)
        self.heads_box = QWidget(self.body)
        self.heads_layout = FlowLayout(self.heads_box, spacing=2)
        layout.addWidget(self.heads_box)
        self.chips_box = QWidget(self.body)
        self.chips_layout = QHBoxLayout(self.chips_box)
        self.chips_layout.setContentsMargins(0, 0, 0, 0)
        self.chips_layout.setSpacing(6)
        layout.addWidget(self.chips_box)
        self.list = QListWidget(self.body)
        self.list.setObjectName('axisPickList')
        self.list.setItemDelegate(PickDelegate(self.list))
        self.list.setUniformItemSizes(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setMouseTracking(True)
        self.list.setFixedHeight(PICK_LIST_HEIGHT)
        self.list.itemClicked.connect(self._choose)
        self.list.itemActivated.connect(self._choose)
        layout.addWidget(self.list)
        layout.addWidget(Label('↑↓ 挑 · Enter 选中 · Esc 关闭 · 悬停看轴的说明', role='caption'))

    def open_for(self, anchor, key, slot_label, choices, current, auto_detail, native_detail=None, ratio=1.0):
        """在 anchor 下面(放不下就上面)打开。current = 这格现在存的值; native_detail 为 None 时不列「原代码」。"""
        self.key = key
        self.choices = list(choices)
        self.current = current or PICK_AUTO
        self.ratio = ratio
        self.title_label.setText(f'{slot_label} 用哪份轴')
        self.specials = [(PICK_AUTO, '自动', auto_detail, 'reset')]
        if native_detail is not None:
            self.specials.append((NATIVE_PICK, '原代码(不用轴)', native_detail, 'code'))
        self._apply_style()
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._build_filters()
        self._refill()
        above = fit_popover(self, anchor, self.list, list_fit(self.list, PICK_LIST_HEIGHT), PICK_PANEL_WIDTH)
        self.popup(anchor, above=above, gap=4)
        self.search.setFocus()

    def choose_value(self, value):
        """选值为 value 的那行(和点它一样); 列表里没有返回 False。"""
        for row in range(self.list.count()):
            item = self.list.item(row)
            if item.data(VALUE_ROLE) == value:
                return self._choose(item)
        return False

    def visible_values(self):
        """现在列出来的值(按显示顺序, 不含提示行)。"""
        values = (self.list.item(row).data(VALUE_ROLE) for row in range(self.list.count()))
        return [value for value in values if value is not None]

    # ---- 内部 ----

    def _apply_style(self):
        self.body.setStyleSheet(_pick_qss())

    def _clear_layout(self, layout):
        while (item := layout.takeAt(0)) is not None:
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _build_filters(self):
        self._clear_layout(self.heads_layout)
        self.head_buttons = {}
        counts = Counter(unit for choice in self.choices for unit in choice.units)
        for unit, count in sorted(counts.items(), key=lambda item: (-item[1], member_zh(*item[0]))):
            name, form = unit
            button = QToolButton(self.heads_box)
            button.setObjectName('pickHead')
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setIcon(QIcon(head_pixmap(name, PICK_FILTER_HEAD, self.ratio, form)))
            button.setIconSize(QSize(PICK_FILTER_HEAD, PICK_FILTER_HEAD))
            button.setToolTip(f'{member_zh(name, form)} · {count} 份: 点一下只看带{member_zh(name, form)}的')
            button.toggled.connect(self._refill)
            self.heads_layout.addWidget(button)
            self.head_buttons[unit] = button
        teams = {choice.team for choice in self.choices}
        self.heads_box.setVisible(len(teams) > 1 and len(self.head_buttons) > 1)  # 只有一支队时点头像没用
        self._clear_layout(self.chips_layout)
        self.kind_chips, self.local_chip = {}, None
        kinds = Counter(choice.kind for choice in self.choices)
        chips = []
        if len(kinds) > 1:
            for kind in PICK_KIND_ORDER:
                if kinds[kind]:
                    self.kind_chips[kind] = self._chip(f'{PICK_KIND_LABELS.get(kind, kind)} {kinds[kind]}')
                    chips.append(self.kind_chips[kind])
        local = sum(1 for choice in self.choices if choice.local)
        if 0 < local < len(self.choices):
            self.local_chip = self._chip(f'本地有 {local}')
            self.local_chip.setToolTip('只看本地已经有代码的(不用下载)')
            chips.append(self.local_chip)
        for chip in chips:
            self.chips_layout.addWidget(chip)
        self.chips_layout.addStretch(1)
        self.chips_box.setVisible(bool(chips))

    def _chip(self, text):
        chip = QToolButton(self.chips_box)
        chip.setObjectName('pickChip')
        chip.setText(text)
        chip.setCheckable(True)
        chip.setCursor(Qt.CursorShape.PointingHandCursor)
        chip.toggled.connect(self._refill)
        return chip

    @staticmethod
    def _matches(choice, tokens, heads, kinds, local_only):
        if heads and not heads <= choice.units:
            return False
        if kinds and choice.kind not in kinds:
            return False
        if local_only and not choice.local:
            return False
        return all(token in choice.search for token in tokens)

    def _refill(self, *_args):
        tokens = self.search.text().casefold().split()
        heads = {unit for unit, button in self.head_buttons.items() if button.isChecked()}
        kinds = {kind for kind, chip in self.kind_chips.items() if chip.isChecked()}
        local_only = self.local_chip is not None and self.local_chip.isChecked()
        filtering = bool(tokens or heads or kinds or local_only)
        matched = [choice for choice in self.choices if self._matches(choice, tokens, heads, kinds, local_only)]
        self.list.clear()
        for value, title, detail, icon_name in self.specials:
            item = QListWidgetItem(special_icon(icon_name, self.ratio), title)
            item.setData(VALUE_ROLE, value)
            item.setData(DETAIL_ROLE, detail)
            item.setToolTip(detail)
            self.list.addItem(item)
        previous = None
        for number, choice in enumerate(matched[:PICK_MAX_ROWS]):
            item = QListWidgetItem(team_icon(choice.order, choice.rover_form, self.ratio, PICK_ROW_HEAD), choice.title)
            item.setData(VALUE_ROLE, choice.value)
            item.setData(DETAIL_ROLE, choice.detail)
            item.setData(TAG_ROLE, choice.tag)
            item.setData(GROUP_ROLE, number == 0 or choice.team != previous)
            item.setToolTip(choice.tip)
            self.list.addItem(item)
            previous = choice.team
        hidden = len(matched) - PICK_MAX_ROWS
        if hidden > 0:
            self._add_note(f'还有 {hidden} 个没列出来: 点上面的头像或打字缩小范围')
        elif not matched:
            self._add_note('没有对得上的: 换个词, 或少点几个头像' if filtering else '这个位置没有能用的轴')
        self.count_label.setText(f'{len(matched)} / {len(self.choices)} 份' if filtering
                                 else f'共 {len(self.choices)} 份')
        reachable = {unit for choice in matched for unit in choice.units}
        for unit, button in self.head_buttons.items():
            button.setEnabled(button.isChecked() or unit in reachable)
        # 筛的时候先选中第一个对得上的(直接 Enter 就是它), 不筛的时候选中现在用的
        target = len(self.specials) if filtering and matched else None
        if target is None:
            target = next((row for row in range(self.list.count())
                           if self.list.item(row).data(VALUE_ROLE) == self.current), None)
        if target is not None:
            self.list.setCurrentRow(target)
            self.list.scrollToItem(self.list.item(target), QAbstractItemView.ScrollHint.EnsureVisible)

    def _add_note(self, text):
        item = QListWidgetItem(text)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.list.addItem(item)

    def _move(self, step):
        rows = [row for row in range(self.list.count())
                if self.list.item(row).flags() & Qt.ItemFlag.ItemIsSelectable]
        if not rows:
            return
        current = self.list.currentRow()
        if current in rows:
            target = rows[max(0, min(len(rows) - 1, rows.index(current) + step))]
        else:
            target = rows[0] if step > 0 else rows[-1]
        self.list.setCurrentRow(target)
        self.list.scrollToItem(self.list.item(target))

    def _choose(self, item):
        if item is None or self.key is None or not item.flags() & Qt.ItemFlag.ItemIsSelectable:
            return False
        value = item.data(VALUE_ROLE)
        if value is None:
            return False
        key, self.key = self.key, None  # 单击和双击会各来一次, 只认第一次
        self.close_popover()
        self.chosen.emit(key, value)
        return True

    def eventFilter(self, watched, event):
        if watched is self.search and event.type() == QEvent.Type.KeyPress:
            steps = {Qt.Key.Key_Down: 1, Qt.Key.Key_Up: -1, Qt.Key.Key_PageDown: 8, Qt.Key.Key_PageUp: -8}
            if event.key() in steps:
                self._move(steps[event.key()])
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._choose(self.list.currentItem())
                return True
        return super().eventFilter(watched, event)


class PickCombo(ComboBox):
    """「队伍」「用哪份轴」那格: 看着和下拉一样(显示这格现在用的), 点开是选人 / 选轴面板。"""

    def __init__(self, on_open, parent=None):
        super().__init__(parent=parent)
        self._on_open = on_open
        self._tag = ''

    def showPopup(self):
        self._on_open(self)

    def tag(self):
        return self._tag

    def set_tag(self, text):
        """箭头左边的小字; 名字太长时截名字, 小字总看得全。"""
        self._tag = text
        self.update()

    def paintEvent(self, event):
        if not self._tag:
            super().paintEvent(event)
            return
        painter = QStylePainter(self)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        field = self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                            QStyle.SubControl.SC_ComboBoxEditField, self)
        field.setRight(self.width() - 34)  # 样式算的文字区离箭头还空着一截, 小字贴着箭头放
        small = QFont(self.font())
        small.setPixelSize(12)
        tag_width = QFontMetrics(small).horizontalAdvance(self._tag)
        option.currentText = self.fontMetrics().elidedText(option.currentText, Qt.TextElideMode.ElideRight,
                                                           max(0, field.width() - tag_width - 16))
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)
        painter.setFont(small)
        painter.setPen(theme.color('text_secondary'))
        painter.drawText(field, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self._tag)


@dataclass
class TeamChoice:
    """选人面板下面「现成的队」的一行: 一支有轴的队(或内置标准队), 点一下整队换上。"""
    value: str  # planner.team_value
    order: tuple  # 按号位的三个人(画头像)
    rover_form: object
    units: frozenset  # member_unit
    title: str  # 队伍 + 命座
    detail: str  # 分最高的那份轴, 一共几份
    tag: str  # 类别
    tip: str


class TeamPicker(Popover):
    """「队伍」那格点开的面板: 点头像挑三个人(再点一下拿掉, 点上面挑好的也是拿掉), 挑满三个点「确定」;
    下面列带着已经挑的人的现成的队(有轴的、内置标准队, 分高的在前), 点一行整队换上。
    搜名字按 Enter 加搜到的第一个。同一批位置里别的格子用了的人头像淡一点、悬停写在哪队(照样能挑, 重人会标在提示里)。
    「交回自动」清掉这格挑的人和指定的轴; 矩阵的格子还有「删掉这队」。"""
    chosen = Signal(object, str)  # (位置键, 存的值: '' 交回自动 / planner.team_value)
    removed = Signal(object)  # (位置键): 矩阵删掉这一队

    def __init__(self, parent):
        super().__init__(parent)
        self.key = None
        self.units = []  # 能挑的人 [(类名, 漂泊者形态)]
        self.selected = []  # 挑了的, 最多三个
        self.teams = []  # [TeamChoice]
        self.used_by = {}  # {类名: 别的哪一格在用}
        self.unit_tip = None
        self.tiles = {}
        self.ratio = 1.0
        self.setFixedWidth(TEAM_PANEL_WIDTH)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.body = QWidget(self)  # 面板自己的样式挂在这层(同选轴面板)
        outer.addWidget(self.body)
        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(8)
        self.title_label = Label('', role='strong')
        layout.addWidget(self.title_label)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.slot_buttons = []
        for index in range(3):
            button = QToolButton(self.body)
            button.setObjectName('teamSlot')
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setIconSize(QSize(TEAM_SLOT_HEAD, TEAM_SLOT_HEAD))
            button.setFixedWidth(TEAM_SLOT_HEAD + 40)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, index=index: self._remove(index))
            top.addWidget(button)
            self.slot_buttons.append(button)
        top.addStretch(1)
        self.delete_button = Button('删掉这队', icon='trash')
        self.delete_button.setToolTip('后面的队往前挪一格')
        self.delete_button.clicked.connect(self._remove_team)
        top.addWidget(self.delete_button)
        self.reset_button = Button('交回自动', icon='reset')
        self.reset_button.setToolTip('这格不自己挑了, 按自动排(连指定的轴一起清掉)')
        self.reset_button.clicked.connect(lambda: self._emit(''))
        top.addWidget(self.reset_button)
        self.confirm_button = Button('确定', icon='check', variant='primary')
        self.confirm_button.clicked.connect(self._confirm)
        top.addWidget(self.confirm_button)
        layout.addLayout(top)
        self.search = QLineEdit(self.body)
        self.search.setPlaceholderText('搜角色')
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon('search', 'text_tertiary'), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self._filter_tiles)
        self.search.installEventFilter(self)
        layout.addWidget(self.search)
        self.heads_box = QWidget(self.body)
        self.heads_layout = FlowLayout(self.heads_box, spacing=2)
        layout.addWidget(self.heads_box)
        self.list_label = Label('', role='caption')
        layout.addWidget(self.list_label)
        self.list = QListWidget(self.body)
        self.list.setObjectName('axisPickList')
        self.list.setItemDelegate(PickDelegate(self.list))
        self.list.setUniformItemSizes(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setMouseTracking(True)
        self.list.setFixedHeight(TEAM_LIST_HEIGHT)
        self.list.itemClicked.connect(self._choose_team)
        self.list.itemActivated.connect(self._choose_team)
        layout.addWidget(self.list)
        layout.addWidget(Label('点头像加人、再点拿掉 · 搜名字按 Enter 加 · Esc 关闭', role='caption'))

    def open_for(self, anchor, key, slot_label, units, current, teams, used_by=None, unit_tip=None,
                 can_reset=False, can_delete=False, ratio=1.0):
        """在 anchor 下面(放不下就上面)打开。current = 这格现在的三个人(先选上, 改一两个人方便);
        can_reset: 这格挑过人或指定过轴(才有「交回自动」); can_delete: 矩阵的格子、这个子模式不止一队(才有「删掉这队」)。"""
        self.key = key
        self.units = list(units)
        self.selected = [unit for unit in current if unit in self.units][:3]
        self.teams = list(teams)
        self.used_by = dict(used_by or {})
        self.unit_tip = unit_tip
        self.ratio = ratio
        self.title_label.setText(f'{slot_label} 用谁')
        self.reset_button.setVisible(bool(can_reset))
        self.delete_button.setVisible(bool(can_delete))
        self.body.setStyleSheet(_pick_qss())
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._build_tiles()
        self._sync()
        above = fit_popover(self, anchor, self.list, TEAM_LIST_HEIGHT, TEAM_PANEL_WIDTH, TEAM_LIST_MIN_HEIGHT)
        self.popup(anchor, above=above, gap=4)
        self.search.setFocus()

    def toggle(self, unit):
        """点了一个人的头像: 挑了的拿掉, 没挑的加进来(挑满三个、或已经有漂泊者时加不进)。"""
        if unit in self.selected:
            self.selected.remove(unit)
        elif self._addable(unit):
            self.selected.append(unit)
        self._sync()

    def visible_teams(self):
        """「现成的队」现在列出来的(按显示顺序, 不含提示行)。"""
        values = (self.list.item(row).data(VALUE_ROLE) for row in range(self.list.count()))
        return [value for value in values if value is not None]

    def choose_team(self, value):
        """点「现成的队」里值为 value 的那行; 列表里没有返回 False。"""
        for row in range(self.list.count()):
            item = self.list.item(row)
            if item.data(VALUE_ROLE) == value:
                return self._choose_team(item)
        return False

    # ---- 内部 ----

    def _addable(self, unit):
        if len(self.selected) >= 3:
            return False
        return unit[0] != ROVER or all(name != ROVER for name, _form in self.selected)  # 漂泊者只能上一个形态

    def _build_tiles(self):
        while (item := self.heads_layout.takeAt(0)) is not None:
            if item.widget() is not None:
                item.widget().deleteLater()
        self.tiles = {}
        small = QFont(self.font())
        small.setPixelSize(12)
        for unit in self.units:
            name, form = unit
            pixmap = head_pixmap(name, TEAM_HEAD, self.ratio, form)
            where = self.used_by.get(name)
            button = QToolButton(self.heads_box)
            button.setObjectName('pickHead')
            button.setCheckable(True)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFont(small)
            button.setIcon(QIcon(dimmed(pixmap, 0.4) if where else pixmap))
            button.setIconSize(QSize(TEAM_HEAD, TEAM_HEAD))
            button.setText(member_zh(name, form))
            tip = self.unit_tip(unit) if self.unit_tip is not None else member_zh(name, form)
            button.setToolTip(tip + (f'\n{where}' if where else ''))
            button.clicked.connect(lambda _checked=False, unit=unit: self.toggle(unit))
            self.heads_layout.addWidget(button)
            self.tiles[unit] = button

    def _sync(self):
        """头像勾没勾、能不能点, 上面三格, 「确定」, 下面的现成的队: 都照 self.selected 摆。"""
        for unit, button in self.tiles.items():
            chosen = unit in self.selected
            button.setChecked(chosen)
            button.setEnabled(chosen or self._addable(unit))
        for index, button in enumerate(self.slot_buttons):
            if index < len(self.selected):
                name, form = self.selected[index]
                button.setIcon(QIcon(head_pixmap(name, TEAM_SLOT_HEAD, self.ratio, form)))
                button.setText(member_zh(name, form))
                button.setToolTip('点一下拿掉')
            else:
                button.setIcon(icon('users', 'text_tertiary'))
                button.setText('选人')
                button.setToolTip('在下面点头像加人')
        self.confirm_button.setEnabled(len(self.selected) == 3)
        self._refill()

    def _refill(self):
        """没挑满: 只列带着挑了的人的队; 挑满三个(刚打开时是这格现在的三个人): 全列出来, 和这三个人重合多的在前,
        整队换或换一两个人都不用先点掉。"""
        chosen = set(self.selected)
        full = len(chosen) == 3
        if full:
            matched = sorted(self.teams, key=lambda team: -len(chosen & team.units))  # 同样多的照分数
        else:
            matched = [team for team in self.teams if chosen <= team.units]
        self.list.clear()
        exact = next((team for team in matched if team.units == chosen), None) if full else None
        if full and exact is None:
            self._note('这三个人没有现成的轴, 点「确定」用内置代码打')
        for team in matched[:TEAM_MAX_ROWS]:
            item = QListWidgetItem(team_icon(team.order, team.rover_form, self.ratio, PICK_ROW_HEAD), team.title)
            item.setData(VALUE_ROLE, team.value)
            item.setData(DETAIL_ROLE, team.detail)
            item.setData(TAG_ROLE, team.tag)
            item.setToolTip(team.tip)
            self.list.addItem(item)
            if team is exact:
                self.list.setCurrentItem(item)  # 挑的这三个人就是这队: 标出来
        if not matched and not full:
            self._note('没有带这几个人的现成的队' if chosen else '没有现成的队, 点头像挑三个人')
        self.list_label.setText(f'现成的队 {len(matched)}')

    def _note(self, text):
        note = QListWidgetItem(text)
        note.setFlags(Qt.ItemFlag.NoItemFlags)
        self.list.addItem(note)

    def _filter_tiles(self, text):
        tokens = text.casefold().split()
        for (name, form), button in self.tiles.items():
            words = ' '.join([member_zh(name, form), zh_name(name), name] + list(short_names(name))).casefold()
            button.setHidden(not all(token in words for token in tokens))
        self.heads_layout.invalidate()

    def _remove(self, index):
        if index < len(self.selected):
            self.selected.pop(index)
            self._sync()

    def _confirm(self):
        if len(self.selected) != 3:
            return False
        form = next((form for name, form in self.selected if name == ROVER), None)
        return self._emit(team_value([name for name, _form in self.selected], form))

    def _choose_team(self, item):
        if item is None or not item.flags() & Qt.ItemFlag.ItemIsSelectable:
            return False
        value = item.data(VALUE_ROLE)
        return bool(value) and self._emit(value)

    def _emit(self, value):
        key, self.key = self.key, None  # 单击和双击会各来一次, 只认第一次
        if key is None:
            return False
        self.close_popover()
        self.chosen.emit(key, value)
        return True

    def _remove_team(self):
        key, self.key = self.key, None
        if key is None:
            return False
        self.close_popover()
        self.removed.emit(key)
        return True

    def eventFilter(self, watched, event):
        if watched is self.search and event.type() == QEvent.Type.KeyPress \
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            found = [unit for unit, button in self.tiles.items()
                     if not button.isHidden() and unit not in self.selected and self._addable(unit)]
            if self.search.text().strip() and found:
                self.toggle(found[0])
                self.search.clear()
            else:
                self._confirm()
            return True
        return super().eventFilter(watched, event)


def _pick_qss():
    accent = theme.accent()
    tokens = theme.tokens()
    return PICK_QSS.format(hover=tokens['control_hover'], control=tokens['control'], border=tokens['border_strong'],
                           accent=accent.name(), soft=rgba(accent, 0.16), strong=rgba(accent, 0.30))
