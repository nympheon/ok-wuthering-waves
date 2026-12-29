"""「悬浮大地图」页的「按套装分路线」: 一面图标墙, 有路线的亮、没有的暗, 点一套就换, 开了「多选」就几条一起走; 整批套用全部标记、导入、导出、删除、把预装的恢复原样也在这里。

路线怎么存、怎么换在 src/coco/mapoverlay/trails.py; 导出和上传的窗口见 MapExport, 别人分享的在「路线工坊」, 见 MapWorkshop。
"""
from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QFileDialog, QHBoxLayout, QVBoxLayout, QWidget

from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import show_toast
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.switch import Switch
from ok.ui.qt.kit.theme import theme
from src.coco.gui.Background import Background
from src.coco.gui.MapExport import FILES, RouteExport, SetIcon
from src.coco.gui.MapWorkshop import RouteWorkshop
from src.coco.mapoverlay import LOCAL_ONLY, ON, workshop
from src.coco.mapoverlay.draw import draw_set
from src.coco.mapoverlay.trails import ADD, FILL, IMPORT, PICK, REMOVE, RESET, SETS, USE, name, read_file, source, where
from src.coco.mapoverlay.world import ALL

CELL_WIDE, CELL_TALL, MOST_COLUMNS = 78, 88, 20  # 一格最窄多少, 正好放下 7 个字
ICON = 36
DIM = .38  # 没有路线的
ONE_HINT, MANY_HINT = '点一套就换成它的路线', '点几套就一起走, 再点一下去掉'


def entries(trails, marks):
    """墙上的格子 [(点了做什么, 哪一套, 哪来的, 几个点)]: 每套都有一格, 同一套有几条就挨着放几格。marks: 一共几个标记。"""
    found = [((USE, ALL), ALL, '', marks)]
    for set_id in (ALL, *SETS):
        mine = [((USE, row['id']), set_id, source(row), row['count']) for row in trails if row['set'] == set_id]
        found += mine or [((ADD, set_id), set_id, '', 0)] * (set_id != ALL)
    return found


def points_text(origin, count):
    """origin: 哪来的, 见 trails.source。"""
    return f'{count} 个点' + f' · {origin}' * bool(origin)


class Cell(QAbstractButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.entry = (USE, ALL), ALL, '', 0
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.changed.connect(self.update)

    def nextCheckState(self):
        """点了先不变, 等换好了再照着显示。"""

    def show_entry(self, entry, chosen):
        self.entry = entry
        _, set_id, origin, count = entry
        self.setText(f'{name(set_id)} {points_text(origin, count)}')  # 只给读屏, 画的在下面
        self.setChecked(chosen)
        self.update()

    def paintEvent(self, _event):
        _, set_id, origin, count = self.entry
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        accent = theme.color('accent')
        if self.isChecked() or self.underMouse() or self.hasFocus():
            painter.setPen(QPen(accent if self.isChecked() else theme.color('border_strong'), 1.6))
            accent.setAlpha(34 if self.isChecked() else 0)
            painter.setBrush(accent)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 8, 8)
        painter.setOpacity(1 if count or self.isChecked() else DIM)
        draw_set(painter, set_id, QRectF((self.width() - ICON) / 2, 8, ICON, ICON), theme.color('text'))
        painter.setOpacity(1)
        font = painter.font()
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(theme.color('text' if count or self.isChecked() else 'text_disabled'))
        painter.drawText(QRectF(0, 47, self.width(), 16), Qt.AlignmentFlag.AlignCenter, name(set_id))
        if count:
            painter.setPen(theme.color('accent'))
            painter.drawText(QRectF(0, 64, self.width(), 16), Qt.AlignmentFlag.AlignCenter, points_text(origin, count))
        painter.end()


class SetWall(QWidget):
    """一格一个按钮, 一排放得下几个就放几个。"""

    def __init__(self, picked, parent=None):
        """picked(做什么, 哪个): 点了一格, 见 trails.change。"""
        super().__init__(parent)
        self.cells, self._picked = [], picked

    def show_entries(self, found, chosen):
        """chosen: 正在走的几条路线的 id。"""
        while len(self.cells) < len(found):
            cell = Cell(self)
            cell.clicked.connect(lambda _=False, cell=cell: self._picked(*cell.entry[0]))
            cell.show()
            self.cells.append(cell)
        while len(self.cells) > len(found):
            cell = self.cells.pop()
            cell.hide()
            cell.deleteLater()
        for cell, entry in zip(self.cells, found):
            cell.show_entry(entry, entry[0][0] == USE and entry[0][1] in chosen)
        self._arrange()

    def _arrange(self):
        columns = min(MOST_COLUMNS, max(1, self.width() // CELL_WIDE))
        for index, cell in enumerate(self.cells):
            left, right = (round(self.width() * edge / columns) for edge in (index % columns, index % columns + 1))
            cell.setGeometry(left, index // columns * CELL_TALL, right - left, CELL_TALL - 4)
        self.setFixedHeight(-(-len(self.cells) // columns) * CELL_TALL)

    def minimumSizeHint(self):
        return QSize(4 * CELL_WIDE, CELL_TALL)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._arrange()


class TrailCard(Card):
    def __init__(self, parent=None):
        super().__init__(parent, look='inset')
        self._host = None
        self._now = (USE, ALL), ALL, '', 0  # 正在走的那条, 见 entries
        self._trails, self._marks = [], 0  # 见 host.trails; 一共几个标记
        self._chosen = [ALL]  # 正在走的几条的 id
        column = QVBoxLayout(self)
        column.setContentsMargins(20, 14, 20, 14)
        column.setSpacing(10)
        self.import_button = Button('导入', icon='download')
        self.import_button.clicked.connect(self._import)
        self.workshop_button = Button('路线工坊', icon='globe')
        self.workshop_button.clicked.connect(self._open_workshop)
        self._background = Background(self)
        head = QHBoxLayout()
        head.setSpacing(10)
        self.hint = Label(ONE_HINT, 'caption')
        for widget in (Label('按套装分路线', 'strong'), self.hint):
            head.addWidget(widget)
        head.addStretch(1)
        self.many_switch = Switch()
        self.many_switch.setAccessibleName('多选')
        self.many_switch.toggled.connect(self._switch_many)
        head.addWidget(Label('多选', 'secondary'))
        head.addWidget(self.many_switch)
        head.addSpacing(8)
        head.addWidget(self.workshop_button)
        head.addWidget(self.import_button)
        column.addLayout(head)
        self.wall = SetWall(self._pick)
        column.addWidget(self.wall)
        self.icon, self.title, self.detail = SetIcon(24), Label('', 'strong'), Label('', 'caption', word_wrap=True)
        self.fill_button = Button('用全部标记', icon='grid')
        self.fill_button.clicked.connect(self._fill)
        self.export_button = Button('导出 / 上传', icon='share')
        self.export_button.clicked.connect(self._export)
        self.remove_button = Button('删掉这条路线', icon='trash', variant='danger')
        self.remove_button.clicked.connect(self._remove)
        self.reset_button = Button('恢复原样', icon='refresh')
        self.reset_button.clicked.connect(self._reset)
        summary = QHBoxLayout()
        summary.setSpacing(10)
        summary.addWidget(self.icon)
        summary.addWidget(self.title)
        summary.addWidget(self.detail, 1)
        column.addLayout(summary)
        foot = QHBoxLayout()
        foot.setSpacing(10)
        foot.addStretch(1)
        foot.addWidget(self.fill_button)
        foot.addWidget(self.export_button)
        foot.addWidget(self.reset_button)
        foot.addWidget(self.remove_button)
        column.addLayout(foot)

    def refresh(self, host):
        self._host = host
        trails, now, places = host.trails() if host else ([], ALL, [])
        mix = host.mix() if host else None
        marks = sum(count for _, count in places)
        found = entries(trails, marks)
        self._trails, self._marks = trails, marks
        self._now = next((entry for entry in found if entry[0] == (USE, now)), found[0])
        self._chosen = mix['of'] if mix else [self._now[0][1]]
        if mix:  # 在游戏里选的也算
            self.many_switch.setChecked(True)
        self.hint.setText(MANY_HINT if self.many_switch.isChecked() else ONE_HINT)
        self.wall.show_entries(found, self._chosen)
        self.setEnabled(host is not None)
        if mix:
            self._show_mix(mix)
            return
        (_, number), set_id, origin, count = self._now
        self.icon.show_set(set_id)
        self.title.setText(name(set_id))
        row = next((trail for trail in trails if trail['id'] == number), {})
        self.detail.setText(' · '.join(filter(None, (points_text(origin, count), where(row.get('maps', places)),
                                                     row.get('builtin'))))
                            if count or number == ALL else self._how_to_start())
        self.detail.setToolTip('')
        self.export_button.setVisible(True)
        self.export_button.setText('导出' if set_id == ALL else '导出 / 上传')
        self.fill_button.setVisible(set_id != ALL)
        self.fill_button.setEnabled(marks > 0)
        self.export_button.setEnabled(count > 0)
        self.remove_button.setVisible(number != ALL and count > 0)
        self.reset_button.setVisible('builtin' in row)
        self.reset_button.setEnabled(bool(row.get('edited')))

    def _show_mix(self, mix):
        """几条一起走: 说清楚是哪几条; 导出、删掉要先只选一条。"""
        sets = {trail['id']: trail['set'] for trail in self._trails}
        names = list(dict.fromkeys(name(sets[number]) for number in mix['of'] if number in sets))
        self.icon.show_set(ALL)
        self.title.setText(f"{len(mix['of'])} 条一起走")
        self.detail.setText(' · '.join(filter(None, (f"{mix['count']} 个点", where(mix['maps']),
                                                  '、'.join(names[:4]) + ' 等' * (len(names) > 4)))))
        self.detail.setToolTip('、'.join(names))
        for button in (self.fill_button, self.export_button, self.remove_button, self.reset_button):
            button.setVisible(False)

    def _how_to_start(self):
        if self._host.status.get('state') == LOCAL_ONLY:
            return '还没有点，可导入路线或切换到本机原生客户端添加标记'
        if not self._host.settings[ON]:
            return '还没有点, 先打开悬浮大地图'
        return f"还没有点, 在游戏里按 Ctrl+Alt+{self._host.status.get('edit_key') or 'E'} 去点"

    def _pick(self, what, target):
        """点了墙上一格。"""
        if self.many_switch.isChecked() and target != ALL:
            if what == ADD:
                show_toast(self, f'「{name(target)}」还没有路线, 先关掉多选, 给它点好再一起走', tone='neutral')
                return
            what = PICK
        self._change(what, target)

    def _switch_many(self, on):
        self.hint.setText(MANY_HINT if on else ONE_HINT)
        if not on and len(self._chosen) > 1:  # 关了多选: 只留最先选的那条
            self._change(USE, self._chosen[0])

    def _change(self, what, target):
        saved = self._host.change_trail(what, target)
        if not saved:
            show_toast(self, '没存上: 文件被占用, 请再试一次', tone='danger')
        return saved

    def _fill(self):
        """把「全部标记」整批给这一套; 这套已经有路线就先问。"""
        set_id = self._now[1]
        have = [trail for trail in self._trails if trail['set'] == set_id and trail['count']]
        mine = next((trail for trail in have if not trail['imported']), None)
        if have:
            if mine:
                title, ok = f'换掉「{name(set_id)}」现在的路线?', '换掉'
                message = f"现在的 {mine['count']} 个点会换成全部标记的 {self._marks} 个, 原来点的和先后找不回来。"
            else:
                title, ok = f'给「{name(set_id)}」再建一条路线?', '新建'
                message = f'用全部标记的 {self._marks} 个点, {source(have[0])}的那条留着。'
            dialog = Dialog(self, title, message, ok_text=ok, cancel_text='取消', danger=bool(mine))
            agreed = dialog.exec()
            dialog.deleteLater()
            if not agreed:
                return
        self._change(FILL, [set_id, bool(mine)])

    def _remove(self):
        (_, number), set_id, origin, _ = self._now
        message = f'{origin}时补上的标记也一起删, 别的标记都留着。' if origin else '只删路线, 标记都留着。'
        dialog = Dialog(self, f'删掉「{name(set_id)}」这条路线?', message, ok_text='删掉', cancel_text='取消', danger=True)
        if dialog.exec():
            self._change(REMOVE, number)
        dialog.deleteLater()

    def _reset(self):
        (_, number), set_id, _, _ = self._now
        dialog = Dialog(self, f'「{name(set_id)}」恢复原样?', '你改过的先后、加减的点都会变回刚装好的样子。',
                        ok_text='恢复', cancel_text='取消', danger=True)
        if dialog.exec():
            self._change(RESET, number)
        dialog.deleteLater()

    def _export(self):
        (_, number), set_id, _, _ = self._now
        try:
            dialog = RouteExport(self, self._host, number, set_id)
        except ValueError as error:
            show_toast(self, str(error), title='没导出', tone='danger')
            return
        dialog.exec()
        dialog.deleteLater()

    def _open_workshop(self):
        """要联网, 列表拉到了再开窗口。"""
        def done(rows, error):
            self.workshop_button.setEnabled(True)
            self.workshop_button.setText('路线工坊')
            if error is not None:
                show_toast(self, str(error), title='工坊没打开', tone='danger')
            elif not rows:
                show_toast(self, '工坊里还没有路线', tone='neutral')
            else:
                dialog = RouteWorkshop(self, rows, self._now[1], self._host.have, lambda data: self._change(IMPORT, data))
                dialog.exec()
                dialog.deleteLater()

        self.workshop_button.setEnabled(False)
        self.workshop_button.setText('连接中…')
        self._background.run(workshop.fetch_routes, done)

    def _import(self):
        path, _filter = QFileDialog.getOpenFileName(self, '导入路线', '', FILES)
        if not path:
            return
        try:
            data = read_file(path)
        except (OSError, ValueError) as error:
            show_toast(self, str(error), title='没导入', tone='danger')
            return
        if self._change(IMPORT, data):
            show_toast(self, f"{name(data['set'])}, {len(data['points'])} 个点", title='已导入', tone='success')
