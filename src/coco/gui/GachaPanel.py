"""「其他」页里的「抽卡记录」: 总览、卡池、每个池的五星, 还有「抽卡预期」。

点「读取」从游戏日志里找唤取记录链接、问官方接口, 并进本地历史后重画; 打开页面先显示本地存着的。
读取、统计、图标都在 src/gacha/, 这里只管显示。口径: 歪掉的常驻五星花的抽数算在下一个限定头上。
页面上只放数字, 少写说明(用户嫌说明多); 底板颜色统一, 重点靠大小和强调色(用户定的)。
"""
import threading
from datetime import date
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, QStandardPaths, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QSizePolicy, QVBoxLayout, QWidget)

from ok import Logger
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import Pill, show_toast
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.tabs import TabStrip
from ok.ui.qt.kit.theme import theme
from src.coco.thread_priority import set_background_thread_priority
from src.coco.gacha.icons import character_class, fetch_weapon_icons, weapon_icons
from src.coco.gacha.odds import PITY
from src.coco.gacha.records import (CHARACTER_POOLS, EVENT_POOLS, REMIND_DAYS, WEAPON_POOLS, Account, days_to_gap,
                               export_account, import_file, load_accounts, merge_and_save, save_manual, summarize)
from src.coco.gacha.source import GachaError, pasted_link, read_pools
from src.coco.gui.portraits import head_pixmap, screen_ratio
from src.coco.gui.GachaForecast import CHARACTER_POOL, ForecastView, big_label, line, tint
from src.coco.gui.GachaManual import ManualDialog

logger = Logger.get_logger(__name__)

CHARACTER, WEAPON = '角色', '武器'
STAR_ICON = 44
FIRST_ROWS = 8  # 五星列表先显示这么多
POOL_COLUMNS = 5
RING = 70
PAGE_SPACING = 12
# 累计抽数的环分三段: (名字, 深色主题的颜色, 浅色主题的); 前两段是卡池 1、2, 剩下的都算其他。
# 金、蓝、青绿: 用户要色相分得开的; 算过对比度和三种色弱下的差别, 换颜色要重算
SHARES = (('角色活动', '#F2C14E', '#BF8A0E'), ('武器活动', '#3F86EE', '#2563EB'), ('其他', '#2BB8A0', '#12A594'))
# (不超过几抽, 颜色, 图例)
COST_COLORS = ((40, 'success', '1–40'), (65, 'warning', '41–65'), (PITY, 'danger', '66 以上'))


def average_text(value):
    return '—' if value is None else f'{value:.1f}'


def _luminance(color):
    def channel(value):
        s = value / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(color.red()) + 0.7152 * channel(color.green()) + 0.0722 * channel(color.blue())


def text_on(fill):
    """Dark or white, whichever reads better on ``fill``."""
    lum = _luminance(QColor(fill))
    dark, light = QColor('#18181B'), QColor('#FFFFFF')
    dark_ratio = (max(lum, _luminance(dark)) + 0.05) / (min(lum, _luminance(dark)) + 0.05)
    light_ratio = (max(lum, _luminance(light)) + 0.05) / (min(lum, _luminance(light)) + 0.05)
    return dark if dark_ratio >= light_ratio else light


def text_pixmap(name, size, ratio):
    """没有图标的(新角色、图标没下到): 灰底写第一个字。"""
    pixmap = QPixmap(round(size * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(theme.color('border_strong'))
    rect = QRectF(0, 0, size, size)
    painter.drawRoundedRect(rect, 8, 8)
    font = painter.font()
    font.setPixelSize(round(size * 0.45))
    painter.setFont(font)
    painter.setPen(theme.color('text_secondary'))
    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, name[:1])
    painter.end()
    return pixmap


def rounded(source):
    pixmap = QPixmap(source.size())
    pixmap.setDevicePixelRatio(source.devicePixelRatio())
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, STAR_ICON, STAR_ICON), 8, 8)
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, source)
    painter.end()
    return pixmap


def star_pixmap(star, weapon_files, ratio):
    if star.kind == CHARACTER:
        class_name = character_class(star.name)
        if class_name:
            return rounded(head_pixmap(class_name, STAR_ICON, ratio))
    elif star.name in weapon_files:
        source = QPixmap(str(weapon_files[star.name]))
        if not source.isNull():
            physical = round(STAR_ICON * ratio)
            pixmap = source.scaled(physical, physical, Qt.AspectRatioMode.KeepAspectRatio,
                                   Qt.TransformationMode.SmoothTransformation)
            pixmap.setDevicePixelRatio(ratio)
            return rounded(pixmap)
    return text_pixmap(star.name, STAR_ICON, ratio)


def cost_color(cost):
    return next(color for limit, color, _title in COST_COLORS if cost <= limit or limit == PITY)


class Bar(QWidget):
    """横条: 填到 share(0~1), 数字写在填色的右端。"""

    def __init__(self, share=0.0, color='accent', text='', height=18, parent=None):
        super().__init__(parent)
        self.share, self.color, self.text = share, color, text
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self.update)

    def set_share(self, share):
        self.share = share
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        rect = QRectF(self.rect())
        painter.setBrush(theme.color('control_hover'))
        painter.drawRoundedRect(rect, 4, 4)
        if self.share > 0:
            fill = theme.color(self.color)
            rect.setWidth(max(28 if self.text else 8, rect.width() * min(1, self.share)))
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, 4, 4)
            font = painter.font()
            font.setPixelSize(12)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(text_on(fill))
            painter.drawText(rect.adjusted(0, 0, -7, 0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                             self.text)
        painter.end()


class PoolButton(QAbstractButton):
    """一个卡池: 圆环是已垫 / 80, 选中的描强调色边。"""

    def __init__(self, stats, parent=None):
        super().__init__(parent)
        self.stats = stats
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setText(f'{stats.name} {stats.pulls} 抽')  # 只给读屏, 画的在下面
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.changed.connect(self.update)

    def sizeHint(self):
        return QSize(120, 132)

    def _write(self, painter, rect, text, size, color, bold=False):
        font = painter.font()
        font.setPixelSize(size)
        font.setBold(bold)
        painter.setFont(font)
        painter.setPen(theme.color(color))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width = self.width()
        if self.isChecked() or self.underMouse() or self.hasFocus():
            painter.setPen(QPen(theme.color('accent' if self.isChecked() else 'border_strong'), 2))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 9, 9)
        ring = QRectF((width - RING) / 2, 8, RING, RING).adjusted(4, 4, -4, -4)
        painter.setPen(QPen(theme.color('border_strong'), 7))
        painter.drawEllipse(ring)
        painter.setPen(QPen(theme.color('accent'), 7, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        painter.drawArc(ring, 90 * 16, -round(min(1, self.stats.pity / PITY) * 360 * 16))
        self._write(painter, QRectF(ring.left(), ring.top() + 12, ring.width(), 26), str(self.stats.pity), 22, 'text', True)
        self._write(painter, QRectF(ring.left(), ring.top() + 37, ring.width(), 13), '已垫', 10, 'text_tertiary')
        self._write(painter, QRectF(0, 84, width, 20), self.stats.name, 14, 'text', True)
        self._write(painter, QRectF(0, 104, width, 18),
                    f'{self.stats.pulls} 抽 · 均 {average_text(self.stats.average)}', 12, 'text_secondary')
        painter.end()

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()


class StarRow(QWidget):
    """一个五星: 图标、名字、抽数条、日期。"""

    def __init__(self, star, pool, pixmap, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 6)
        layout.setSpacing(12)
        picture = QLabel(self)
        picture.setFixedSize(STAR_ICON, STAR_ICON)
        picture.setPixmap(pixmap)
        layout.addWidget(picture)
        names = QWidget(self)
        names.setFixedWidth(170)
        texts = QVBoxLayout(names)
        texts.setContentsMargins(0, 0, 0, 0)
        texts.setSpacing(1)
        title = QHBoxLayout()
        title.setSpacing(6)
        title.addWidget(Label(star.name, 'strong', names))
        if pool in EVENT_POOLS and not star.limited:
            title.addWidget(Pill('歪', 'danger', names))
        elif pool == CHARACTER_POOL and not star.lost:
            title.addWidget(Pill('没歪', 'success', names))
        if star.manual:
            title.addWidget(Pill('补录', 'neutral', names))
        title.addStretch(1)
        texts.addLayout(title)
        texts.addWidget(Label(f'连歪共 {star.total} 抽' if star.lost else star.kind, 'caption', names))
        layout.addWidget(names)
        layout.addWidget(Bar(star.cost / PITY, cost_color(star.cost), str(star.cost), parent=self), 1)
        layout.addWidget(Label(star.time[:10], 'caption', self))
        steps = [f'{each.name} {each.cost} 抽' for each in (*star.lost, star)] if star.lost else []
        self.setToolTip('\n'.join((star.time, *steps)))


def pull_shares(summary):
    """累计抽数分三段: [(抽数, 百分之几)], 照 SHARES 的顺序; 百分数加起来正好 100。"""
    counts = [stats.pulls if (stats := summary.pool(pool)) else 0 for pool in (1, 2)]
    counts.append(summary.total - sum(counts))
    exact = [count * 100 / max(1, summary.total) for count in counts]
    whole = [int(value) for value in exact]
    left = round(sum(exact)) - sum(whole)
    for index in sorted(range(len(exact)), key=lambda i: whole[i] - exact[i])[:left]:
        whole[index] += 1
    return list(zip(counts, whole))


def share_color(index):
    _name, dark, light = SHARES[index]
    return QColor(dark if theme.is_dark() else light)


class ShareRing(QWidget):
    """累计抽数的大圆环, 中间的字用布局往里放。"""
    SIZE, WIDTH, GAP = 164, 12, 2.0  # GAP: 两段之间空几度

    def __init__(self, parent=None):
        super().__init__(parent)
        self.counts = ()
        self.setFixedSize(self.SIZE, self.SIZE)
        theme.changed.connect(self.update)

    def set_counts(self, counts):
        self.counts = tuple(counts)
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        half = self.WIDTH / 2
        ring = QRectF(self.rect()).adjusted(half, half, -half, -half)
        total = sum(self.counts)
        if not total:
            painter.setPen(QPen(theme.color('control_hover'), self.WIDTH))
            painter.drawEllipse(ring)
        gap = self.GAP if sum(map(bool, self.counts)) > 1 else 0
        start = 90.0
        for index, count in enumerate(self.counts):
            if not count:
                continue
            span = count / total * 360
            painter.setPen(QPen(share_color(index), self.WIDTH, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            painter.drawArc(ring, round(start * 16), -round(max(1.0, span - gap) * 16))
            start -= span
        painter.end()


class ShareDot(QWidget):
    def __init__(self, index, parent=None):
        super().__init__(parent)
        self.index = index
        self.setFixedSize(8, 8)
        theme.changed.connect(self.update)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(share_color(self.index))
        painter.drawEllipse(self.rect())
        painter.end()


class LinkDialog(Dialog):
    """粘贴唤取记录链接。链接等于看记录的钥匙: 不显示出来, 取走就清空。"""

    def __init__(self, parent):
        super().__init__(parent, '粘贴唤取记录链接', ok_text='读取', cancel_text='取消')
        self.link = None
        self.link_edit = QLineEdit()
        self.link_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.link_edit.setPlaceholderText('https://aki-gm-resources…')
        self.error_label = Label('', 'secondary')
        self.error_label.setProperty('tone', 'danger')
        self.error_label.hide()
        self.body.addWidget(self.link_edit)
        self.body.addWidget(self.error_label)

    def open(self):
        super().open()
        self.link_edit.setFocus()

    def validate(self):
        self.link = pasted_link(self.link_edit.text())
        self.link_edit.setText('')  # clear() 还能撤销回来
        if self.link is None:
            self.error_label.setText('这不是唤取记录链接')
            self.error_label.show()
        return self.link is not None


class GachaPanel(QWidget):
    # 后台线程干完活, 把(回调, 结果, 异常)交回界面线程
    background_done = Signal(object, object, object)

    def __init__(self):
        super().__init__()
        page = QVBoxLayout(self)
        page.setContentsMargins(0, 0, 0, 0)
        page.setSpacing(PAGE_SPACING)
        self.background_done.connect(lambda done, result, error: done(result, error))
        self.account = None
        self.summary = summarize(Account('', {}))
        self.weapon_files = {}
        self.pool = CHARACTER_POOL
        self.expanded = False
        self._loaded = False
        page.addLayout(self._build_header())
        page.addLayout(self._build_overview())
        page.addWidget(self._build_details())
        self._set_busy(False)
        self._render()
        theme.changed.connect(self._on_theme)

    # ---------------- 搭页面 ----------------

    def _build_header(self):
        self.status_label = Label('', 'secondary')
        self.remind_label = Label('', 'secondary')
        self.remind_label.setProperty('tone', 'warning')
        self.manual_button = Button('补录', icon='plus')
        self.manual_button.setToolTip('手动补官方查不到的老五星')
        self.manual_button.clicked.connect(self._edit_manual)
        self.import_button = Button('导入', icon='download')
        self.import_button.clicked.connect(self._import)
        self.export_button = Button('导出', icon='export')
        self.export_button.clicked.connect(self._export)
        self.link_button = Button('粘贴链接', icon='link')
        self.link_button.setToolTip('手机、云游戏、别的电脑上的唤取记录链接')
        self.link_button.clicked.connect(self._read_link)
        self.read_button = Button('读取', icon='refresh', variant='primary')
        self.read_button.setToolTip('先在游戏里打开一次唤取记录页。官方记录有约 30 分钟延迟, 只留 6 个月; 读过的存在本地')
        self.read_button.clicked.connect(self._read)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.status_label)
        row.addSpacing(8)
        row.addWidget(self.remind_label)
        row.addStretch(1)
        for button in (self.manual_button, self.import_button, self.export_button, self.link_button,
                       self.read_button):
            row.addWidget(button)
        return row

    def _build_overview(self):
        """大小错落: 左边通高的是累计抽数和它的卡池占比环, 小保底次之。"""
        self.numbers = {
            'total': big_label('', 44), 'flips': big_label('', 52), 'character': big_label('', 40), 'weapon': big_label('', 20),
            'limited': big_label('', 20)}
        numbers = self.numbers
        grid = QGridLayout()
        grid.setSpacing(PAGE_SPACING)
        for column, stretch in enumerate((125, 150, 115, 95)):
            grid.setColumnStretch(column, stretch)
        for row, height in enumerate((58, 58, 146)):
            grid.setRowMinimumHeight(row, height)

        grid.addWidget(self._build_total(), 0, 0, 3, 1)

        flips, box = self._stat_card((20, 14, 20, 16))
        box.addWidget(Label('小保底没歪', 'secondary'))
        box.addWidget(numbers['flips'])
        box.addStretch(1)
        self.flips_bar = Bar(height=8)
        box.addWidget(self.flips_bar)
        grid.addWidget(flips, 0, 1, 2, 1)

        character, box = self._stat_card((20, 14, 20, 16))
        box.addWidget(Label('限定角色平均', 'secondary'))
        box.addWidget(numbers['character'])
        box.addStretch(1)
        grid.addWidget(character, 0, 2, 2, 1)

        for row, (key, title) in enumerate((('weapon', '限定武器平均'), ('limited', '限定全部平均'))):
            card = Card()
            line_box = QHBoxLayout(card)
            line_box.setContentsMargins(16, 0, 16, 0)
            line_box.addWidget(Label(title, 'secondary'))
            line_box.addStretch(1)
            line_box.addWidget(numbers[key])
            grid.addWidget(card, row, 3)

        pools = Card()
        self.pool_grid = QGridLayout(pools)
        self.pool_grid.setContentsMargins(6, 6, 6, 6)
        self.pool_grid.setSpacing(4)
        self.pool_group = QButtonGroup(self)
        self.pool_group.idClicked.connect(self._on_pool)
        grid.addWidget(pools, 2, 1, 1, 3)
        return grid

    def _build_total(self):
        card, box = self._stat_card((22, 16, 22, 14))
        center = Qt.AlignmentFlag.AlignCenter
        self.share_ring = ShareRing()
        inside = QVBoxLayout(self.share_ring)
        inside.setContentsMargins(0, 0, 0, 0)
        inside.setSpacing(0)
        self.stars_label = Label('', 'caption')
        inside.addStretch(1)
        for label in (Label('累计抽数', 'secondary'), self.numbers['total'], self.stars_label):
            inside.addWidget(label, 0, center)
        inside.addStretch(1)
        box.addWidget(self.share_ring, 0, Qt.AlignmentFlag.AlignHCenter)
        box.addStretch(1)
        self.share_rows = []
        for index, (name, _dark, _light) in enumerate(SHARES):
            row = QWidget()
            line_box = QHBoxLayout(row)
            line_box.setContentsMargins(0, 2, 0, 2)
            line_box.setSpacing(7)
            count, share = Label('', 'strong'), Label('', 'caption')
            share.setFixedWidth(36)
            share.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            line_box.addWidget(ShareDot(index))
            line_box.addWidget(Label(name, 'secondary'))
            line_box.addStretch(1)
            line_box.addWidget(count)
            line_box.addWidget(share)
            box.addWidget(row)
            self.share_rows.append((row, count, share))
        return card

    @staticmethod
    def _stat_card(margins):
        card = Card()
        box = QVBoxLayout(card)
        box.setContentsMargins(*margins)
        box.setSpacing(0)
        return card, box

    def _build_details(self):
        card, box = self._stat_card((20, 14, 20, 10))
        head = QHBoxLayout()
        head.setSpacing(16)
        self.pages = TabStrip()
        self.pages.add_tab('stars', '五星记录')
        self.pages.add_tab('forecast', '抽卡预期')
        self.pages.current_changed.connect(lambda _page: self._show_pool())
        head.addWidget(self.pages)
        self.list_title = Label('', 'subtitle')
        head.addWidget(self.list_title)
        head.addStretch(1)
        self.legend = QWidget()
        legend = QHBoxLayout(self.legend)
        legend.setContentsMargins(0, 0, 0, 0)
        legend.setSpacing(5)
        for _limit, color, title in COST_COLORS:
            mark = Bar(1, color, height=10)
            mark.setFixedWidth(10)
            legend.addWidget(mark)
            legend.addWidget(Label(title, 'caption'))
            legend.addSpacing(8)
        head.addWidget(self.legend)
        box.addLayout(head)
        box.addSpacing(10)
        box.addWidget(line())
        self.star_list = QWidget()
        self.star_rows = QVBoxLayout(self.star_list)
        self.star_rows.setContentsMargins(0, 0, 0, 0)
        self.star_rows.setSpacing(0)
        box.addWidget(self.star_list)
        self.forecast = ForecastView()
        box.addWidget(self.forecast)
        return card

    # ---------------- 显示 ----------------

    def _render(self):
        summary, numbers = self.summary, self.numbers
        won, flips = summary.coin_flips()
        numbers['total'].setText(str(summary.total))
        stars = sum(len(stats.stars) for stats in summary.pools)
        self.stars_label.setText(f'{stars} 五星 · 均 {average_text(summary.average_all())}' if summary.total else '还没有记录')
        shares = pull_shares(summary)
        self.share_ring.set_counts(count for count, _share in shares)
        for (row, count_label, share_label), (count, share) in zip(self.share_rows, shares):
            row.setVisible(count > 0)
            count_label.setText(str(count))
            share_label.setText(f'{share}%' if share else '<1%')
        numbers['flips'].setText(f'{won / flips:.0%}' if flips else '—')
        self.flips_bar.set_share(won / flips if flips else 0)
        for key, value in (('character', summary.average_limited(CHARACTER_POOLS)),
                           ('weapon', summary.average_limited(WEAPON_POOLS)),
                           ('limited', summary.average_limited(CHARACTER_POOLS + WEAPON_POOLS))):
            numbers[key].setText(average_text(value))

        for button in self.pool_group.buttons():
            self.pool_group.removeButton(button)
        self._clear(self.pool_grid)
        for index, stats in enumerate(summary.pools):
            button = PoolButton(stats)
            self.pool_group.addButton(button, stats.pool)
            self.pool_grid.addWidget(button, index // POOL_COLUMNS, index % POOL_COLUMNS)
        for column in range(POOL_COLUMNS):
            self.pool_grid.setColumnStretch(column, 1)
        if not summary.pools:
            self.pool_grid.addWidget(Label('点「读取」看记录', 'secondary'), 0, 0, 1, POOL_COLUMNS,
                                     Qt.AlignmentFlag.AlignCenter)
        elif summary.pool(self.pool) is None:
            self.pool = summary.pools[0].pool
        self._show_pool()

    def _show_pool(self):
        """当前卡池的五星, 或者抽卡预期。"""
        button = self.pool_group.button(self.pool)
        if button is not None:
            button.setChecked(True)
        listing = self.pages.current_key() == 'stars'
        for widget in (self.list_title, self.legend, self.star_list):
            widget.setVisible(listing)
        self.forecast.setVisible(not listing)
        self._clear(self.star_rows)
        if not listing:
            return
        stats = self.summary.pool(self.pool)
        stars = stats.stars[::-1] if stats else ()
        self.list_title.setText(f'{stats.name} · 五星 {len(stars)}' if stats else '')
        ratio = screen_ratio(self)
        for index, star in enumerate(stars if self.expanded else stars[:FIRST_ROWS]):
            if index:
                self.star_rows.addWidget(line())
            self.star_rows.addWidget(StarRow(star, self.pool, star_pixmap(star, self.weapon_files, ratio)))
        if not stars:
            empty = Label('还没有五星', 'secondary')
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setMinimumHeight(76)
            self.star_rows.addWidget(empty)
        elif len(stars) > FIRST_ROWS:
            text = '收起' if self.expanded else f'展开其余 {len(stars) - FIRST_ROWS} 个'
            more = Button(text, variant='subtle')
            more.clicked.connect(self._toggle_rows)
            self.star_rows.addWidget(line())
            self.star_rows.addWidget(more)

    def _toggle_rows(self):
        self.expanded = not self.expanded
        self._show_pool()

    def _on_pool(self, pool):
        self.pool, self.expanded = pool, False
        if self.pages.current_key() == 'stars':
            self._show_pool()
        else:
            self.pages.set_current('stars')  # 会走到 _show_pool

    def _on_theme(self):
        self._show_pool()  # 没图标的那种是按主题色画的

    @staticmethod
    def _clear(layout):
        while layout.count():
            widget = layout.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

    # ---------------- 读取 ----------------

    def showEvent(self, event):
        super().showEvent(event)
        if not self._loaded:
            self._loaded = True
            self._load_local()
        else:
            self._show_remind()  # 软件可能开了好几天

    def _load_local(self):
        """本地存着的先显示出来。"""
        try:
            accounts = load_accounts()
        except (OSError, ValueError) as e:
            self._show_error(e)
            return
        if accounts:
            self._show_account(accounts[0])
        else:
            self.status_label.setText('还没读取过')
            self.forecast.prefill(self.summary)

    def _show_account(self, account):
        self.account = account
        self.summary = summarize(account)
        self.forecast.prefill(self.summary)
        self._show_remind()
        self._set_busy(False)
        self.status_label.setText(f'{account.read_at[:16]} 读取')
        names = {star.name for limited in (True, False) for star in self.summary.stars(WEAPON, limited)}
        self.weapon_files = weapon_icons(names)
        self._render()
        if names - set(self.weapon_files):
            self._run_in_background(lambda: fetch_weapon_icons(names), self._on_icons)

    def _show_remind(self):
        """官方只留 6 个月: 快断档、已经断档了提醒一句。"""
        days = days_to_gap(self.account.read_at) if self.account else REMIND_DAYS + 1
        if days <= 0:
            text = '超过 6 个月没读, 中间可能缺记录'
        else:
            text = f'{days} 天内再读一次, 不然会缺记录' if days <= REMIND_DAYS else ''
        self.remind_label.setText(text)

    def _set_busy(self, busy):
        for button in (self.read_button, self.link_button, self.import_button):
            button.setEnabled(not busy)
        for button in (self.export_button, self.manual_button):
            button.setEnabled(not busy and self.account is not None)

    def _on_icons(self, files, error):
        if files and files != self.weapon_files:
            self.weapon_files = files
            self._show_pool()

    def _read(self, _checked=False, link=None):
        self._set_busy(True)
        self.status_label.setText('读取中…')
        self._run_in_background(lambda: merge_and_save(read_pools(link)), self._on_read)

    def _read_link(self):
        dialog = LinkDialog(self)
        try:
            if dialog.exec():
                self._read(link=dialog.link)
        finally:
            dialog.deleteLater()

    def _on_read(self, account, error):
        self._set_busy(False)
        if error is None:
            self._show_account(account)
        else:
            self._show_error(error)

    def _edit_manual(self):
        dialog = ManualDialog(self, self.account, self.pool)
        try:
            if not dialog.exec():
                return
            account = save_manual(dialog.manual, dialog.gaps)
        except (OSError, ValueError) as e:
            show_toast(self.window(), str(e), title='没存上', tone='danger')
        else:
            self._show_account(account)
        finally:
            dialog.deleteLater()

    def _export(self):
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        path, _filter = QFileDialog.getSaveFileName(
            self, '导出抽卡记录', str(Path(folder) / f'抽卡记录_{date.today()}.json'), '抽卡记录 (*.json)')
        if not path:
            return
        try:
            export_account(self.account, path)
        except OSError as e:
            show_toast(self.window(), str(e), title='没导出', tone='danger')
        else:
            show_toast(self.window(), Path(path).name, title='已导出', tone='success')

    def _import(self):
        path, _filter = QFileDialog.getOpenFileName(self, '导入抽卡记录', '', '抽卡记录 (*.json)')
        if not path:
            return
        try:
            result = import_file(path, ask_same=self._ask_same)
        except (OSError, ValueError) as e:
            show_toast(self.window(), str(e), title='没导入', tone='danger')
            return
        if result is None:
            return
        accounts, unmatched = result
        self._show_account(accounts[0])
        text = '和本地的记录对不上, 当成另一个号单独存了' if unmatched else f'共 {self.summary.total} 抽'
        show_toast(self.window(), text, title='已导入', tone='warning' if unmatched else 'success')

    def _ask_same(self):
        """文件和现在这个号没有重合的记录: 是同一个号 True, 另一个号 False, 不导入 None。"""
        dialog = Dialog(self, '是现在这个号的记录吗？', '文件和本地的记录没有重合, 认不出是不是同一个号。',
                        ok_text='是', cancel_text='取消')
        dialog.add_button('other', '不是, 单独存')
        try:
            return True if dialog.exec() else False if dialog.choice == 'other' else None
        finally:
            dialog.deleteLater()

    def _show_error(self, error):
        known = isinstance(error, (GachaError, ValueError, OSError))
        text = str(error) if known else f'读取出错: {type(error).__name__}'
        if not isinstance(error, GachaError):
            logger.error(f'gacha read failed: {type(error).__name__}')
        self.status_label.setText('没读到')
        show_toast(self.window(), text, title='没读到', tone='danger')

    def _run_in_background(self, work, done):
        def runner():
            set_background_thread_priority()
            try:
                result, error = work(), None
            except Exception as e:  # noqa: BLE001 交回界面线程显示
                result, error = None, e
            self.background_done.emit(done, result, error)

        threading.Thread(target=runner, name='gacha_panel', daemon=True).start()
