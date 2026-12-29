"""「悬浮大地图」页的「路线工坊」窗口: 左边挑套装, 右边是别人分享的路线, 选一条先在地图上看清楚, 再导入。

列表和下载在 src/coco/mapoverlay/workshop.py, 预览在 MapRoutePicture。
"""
import time
from collections import Counter

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QFont, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QButtonGroup, QFrame, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import show_toast
from ok.ui.qt.kit.theme import theme
from src.coco.gui.Background import Background
from src.coco.gui.MapRoutePicture import RoutePicture
from src.coco.mapoverlay import workshop
from src.coco.mapoverlay.draw import draw_set
from src.coco.mapoverlay.trails import SETS, name, where

WIDE, SETS_WIDE = 920, 200
SHORTEST, TALLEST, AROUND = 400, 620, 220  # 中间那块多高; 窗口比它高多少
ROW_TALL, SET_TALL, GAP, MOST_ROWS = 62, 40, 8, 2.6  # 超过几条就滚动, 露出半条看得出下面还有


def day(seconds):
    """今年的不写年。"""
    when = time.localtime(seconds)
    return time.strftime('%m-%d' if when.tm_year == time.localtime().tm_year else '%Y-%m-%d', when)


def signature(row):
    """谁做的、第几版。"""
    return ' '.join(filter(None, (row['author'] or '没署名', row['version'] and f"v{row['version']}")))


def _font(painter, pixels, bold=False):
    font = painter.font()
    font.setPixelSize(pixels)
    font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
    painter.setFont(font)


class Choice(QAbstractButton):
    """列表里的一行, 点了就选中它; 画的时候只当普通的字, 别人写了什么都不会当成网页。"""

    def __init__(self, tall, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedHeight(tall)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.changed.connect(self.update)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.paint_frame(painter, QRectF(self.rect()).adjusted(1, 1, -1, -1))
        self.paint_inside(painter)
        painter.end()

    def paint_frame(self, painter, rect):
        accent = theme.color('accent')
        if self.isChecked():
            painter.setPen(QPen(accent, 1.6))
            accent.setAlpha(26)
            painter.setBrush(accent)
        else:
            active = self.underMouse() or self.hasFocus()
            painter.setPen(QPen(theme.color('border_strong' if active else 'border'), 1))
        painter.drawRoundedRect(rect, 8, 8)


class SetChoice(Choice):
    def __init__(self, set_id, count, parent=None):
        super().__init__(SET_TALL, parent)
        self.set_id, self.count = set_id, count
        self.setText(f'{name(set_id)} {count} 条')  # 只给读屏

    def paint_frame(self, painter, rect):
        if self.isChecked() or self.underMouse() or self.hasFocus():
            super().paint_frame(painter, rect)

    def paint_inside(self, painter):
        draw_set(painter, self.set_id, QRectF(9, (SET_TALL - 26) / 2, 26, 26), theme.color('text'))
        line = QRectF(self.rect()).adjusted(45, 0, -12, 0)
        _font(painter, 13, self.isChecked())
        painter.setPen(theme.color('text'))
        painter.drawText(line, Qt.AlignmentFlag.AlignVCenter, name(self.set_id))
        _font(painter, 12)
        painter.setPen(theme.color('text_tertiary'))
        painter.drawText(line, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, str(self.count))


class RouteChoice(Choice):
    """一条路线; 选中了才露出「导入」。"""

    def __init__(self, row, parent=None):
        super().__init__(ROW_TALL, parent)
        self.row = row
        self.details = ' · '.join(filter(None, (f"{row['count']} 个点", where(row['maps']), day(row['time']))))
        self.setText(f"{signature(row)} {self.details} {row['note']}")
        self.button = Button('导入', icon='download', parent=self)
        self.button.hide()
        self.toggled.connect(lambda on: self.button.setVisible(on))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place()

    def _place(self):
        self.button.adjustSize()
        self.button.move(self.width() - self.button.width() - 12, (self.height() - self.button.height()) // 2)

    def show_state(self, downloaded, have):
        self.button.setText('已有' if have else '导入')
        self.button.setEnabled(downloaded and not have)
        self._place()

    def paint_inside(self, painter):
        room = (self.button.x() if self.isChecked() else self.width()) - 14 - 12
        top = 10 if self.row['note'] else 20
        _font(painter, 13, True)
        painter.setPen(theme.color('text'))
        author = painter.fontMetrics().elidedText(self.row['author'] or '没署名', Qt.TextElideMode.ElideRight, room // 2)
        painter.drawText(QRectF(14, top, room, 20), Qt.AlignmentFlag.AlignVCenter, author)
        used = painter.fontMetrics().horizontalAdvance(author) + 9
        _font(painter, 12)
        painter.setPen(theme.color('text_tertiary'))
        version = self.row['version'] and f"v{self.row['version']}"
        for text, left, wide, y in ((' · '.join(filter(None, (version, self.details))), 14 + used, room - used, top),
                                    (self.row['note'], 14, room, 32)):
            text = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(wide))
            painter.drawText(QRectF(left, y, wide, 20), Qt.AlignmentFlag.AlignVCenter, text)
            painter.setPen(theme.color('text_secondary'))


class Column(QScrollArea):
    """一列 Choice, 装不下就滚动; 一次只选一个。"""

    def __init__(self, gap, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        contents = QWidget()
        contents.setObjectName('scrollContents')
        self.setWidget(contents)
        self.column = QVBoxLayout(contents)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(gap)
        self.column.addStretch(1)
        self.group = QButtonGroup(self)
        self.choices = []

    def show_choices(self, choices):
        for choice in self.choices:
            self.group.removeButton(choice)
            self.column.removeWidget(choice)
            choice.hide()
            choice.deleteLater()
        self.choices = choices
        for index, choice in enumerate(choices):
            self.group.addButton(choice)
            self.column.insertWidget(index, choice)
        self.verticalScrollBar().setValue(0)


class RouteWorkshop(Dialog):
    def __init__(self, parent, rows, set_id, have, bring):
        """rows 见 workshop.fetch_routes, 不能是空的; set_id: 先看哪一套, 工坊里没有就看第一套。

        have(data): 这条是不是已经有了; bring(data): 导入, 返回存没存上。data 见 workshop.download。
        """
        super().__init__(parent, '路线工坊', ok_text='关闭', width=WIDE)
        self.set_cancel_visible(False)
        self.ok_button.set_variant('secondary')
        self._rows, self._have, self._bring = rows, have, bring
        self._files, self._here = {}, set()  # 下好的: 文件名 -> data; 已经有了的文件名
        self._background = Background(self)
        self._tall = min(TALLEST, max(SHORTEST, parent.window().height() - AROUND))

        self.sets = Column(4)
        self.sets.setFixedSize(SETS_WIDE, self._tall)
        self.routes, self.picture = Column(GAP), RoutePicture()
        right = QVBoxLayout()
        right.setSpacing(GAP)
        right.addWidget(self.routes)
        right.addWidget(self.picture)
        body = QHBoxLayout()
        body.setSpacing(16)
        body.addWidget(self.sets)
        body.addLayout(right, 1)
        self.body.addLayout(body)

        counts, order = Counter(row['set'] for row in rows), list(SETS)
        choices = [SetChoice(number, counts[number]) for number in sorted(counts, key=lambda number: (-counts[number], order.index(number)))]
        for choice in choices:
            choice.clicked.connect(lambda _=False, number=choice.set_id: self._show_set(number))
        self.sets.show_choices(choices)
        first = next((choice for choice in choices if choice.set_id == set_id), choices[0])
        first.setChecked(True)
        self._show_set(first.set_id)

    def _show_set(self, set_id):
        choices = [RouteChoice(row) for row in self._rows if row['set'] == set_id]
        for choice in choices:
            choice.clicked.connect(lambda _=False, choice=choice: self._show_route(choice))
            choice.button.clicked.connect(lambda _=False, choice=choice: self._import(choice.row))
        tall = round(min(len(choices), MOST_ROWS if len(choices) > 3 else 3) * (ROW_TALL + GAP)) - GAP
        self.routes.setFixedHeight(tall)
        self.picture.setFixedHeight(self._tall - tall - GAP)
        self.routes.show_choices(choices)
        choices[0].setChecked(True)
        self._show_route(choices[0])

    def _current(self):
        return next(choice for choice in self.routes.choices if choice.isChecked())

    def _show_route(self, choice):
        row = choice.row
        if row['file'] in self._files:
            self._show_data(choice)
            return
        choice.show_state(False, False)
        self.picture.show_message('正在下载…')

        def done(data, error):
            if error is None:
                self._files[row['file']] = data
                if self._have(data):
                    self._here.add(row['file'])
            now = self._current()
            if now.row is not row:  # 等的时候点了别的
                return
            if error is None:
                self._show_data(now)
            else:
                self.picture.show_message(str(error))

        self._background.run(lambda: workshop.download(row), done)

    def _show_data(self, choice):
        row = choice.row
        choice.show_state(True, row['file'] in self._here)
        self.picture.show_route(self._files[row['file']]['points'],
                                f"{name(row['set'])} · {signature(row)} · {row['count']} 个点")

    def _import(self, row):
        data = self._files[row['file']]
        if self._bring(data):
            self._here.add(row['file'])
            self._current().show_state(True, True)
            show_toast(self, f"{name(row['set'])}, {row['count']} 个点", title='已导入', tone='success')
