"""「悬浮大地图」页的「导出 / 上传」窗口: 先在地图上看清楚这条路线, 填好作者和版本, 再存成文件, 或者交到路线工坊。

工坊是玩家自己登录 GitHub 交的, 这里只把文件备好、打开投稿页(见 mapoverlay.workshop)。
"""
import math
import subprocess
from itertools import pairwise
from pathlib import Path

from PySide6.QtCore import QRectF, QStandardPaths, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QPainter
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from ok import Config
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import show_toast
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.theme import theme
from src.char.TeamDetails import load_export_drafts
from src.coco.gui.MapRoutePicture import RoutePicture
from src.coco.gui.MapWorkshop import signature
from src.coco.mapoverlay import workshop
from src.coco.mapoverlay.draw import draw_set
from src.coco.mapoverlay.host import map_folder
from src.coco.mapoverlay.trails import FIRST_VERSION, MOST_AUTHOR, SIGN, clean_version, name, one_line, spread, where
from src.coco.mapoverlay.world import ALL

WIDE, PICTURE = 860, (500, 400)
JUMP = 900  # 两点隔了这么多米, 是传送过去的
FILES = '悬浮地图路线 (*.json)'


def walk_text(points):
    """跑一圈多远, 只有一个点是空的。points 见 trails.points。"""
    steps = [math.dist(start[:2], end[:2]) for start, end in pairwise(points) if start[4] == end[4]]
    far = sum(step for step in steps if step < JUMP) / 1000
    return f'约 {far:.{0 if far >= 10 else 1}f} 公里, 不算传送' if far else ''


def reveal(path):
    """在文件夹里选中这个文件。"""
    subprocess.Popen(f'explorer /select,"{path}"')


class SetIcon(QWidget):
    def __init__(self, size, parent=None):
        super().__init__(parent)
        self.set_id = ALL
        self.setFixedSize(size, size)
        theme.changed.connect(self.update)

    def show_set(self, set_id):
        self.set_id = set_id
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        draw_set(painter, self.set_id, QRectF(self.rect()), theme.color('text'))
        painter.end()


class Field(QVBoxLayout):
    """一项要填的, 填得不对在右上角说。"""

    def __init__(self, title, text, most):
        super().__init__()
        self.setSpacing(5)
        self.edit, self.wrong = QLineEdit(text), Label('', 'caption')
        self.edit.setMaxLength(most)
        self.edit.setAccessibleName(title)
        self.edit.textChanged.connect(lambda: self.wrong.setText(''))
        self.wrong.setProperty('tone', 'danger')
        head = QHBoxLayout()
        head.addWidget(Label(title, 'strong'))
        head.addStretch(1)
        head.addWidget(self.wrong)
        self.addLayout(head)
        self.addWidget(self.edit)

    def complain(self, text):
        self.wrong.setText(text)
        self.edit.setFocus()


class RouteExport(Dialog):
    def __init__(self, parent, host, number, set_id):
        """number: 哪条路线, set_id: 它是哪一套。

        「全部标记」没分套装, 没改过的预装路线每个人都有, 工坊都不收, 只能存成文件。
        """
        whole = set_id == ALL
        super().__init__(parent, '导出' if whole else '导出 / 上传路线', ok_text='导出成文件' if whole else '上传到工坊',
                         cancel_text='取消', width=WIDE)
        self._host, self._number, self._set = host, number, set_id
        self._points = host.points(number)
        self._row = next((row for row in host.trails()[0] if row['id'] == number), {})
        self._last = Config('export', {'author': ''}, folder=str(map_folder().parent))  # 上次填的作者
        self._act = self._save if whole else self._upload
        self.save_button = self.ok_button
        if not whole:
            self.save_button = Button('导出成文件', icon='share')
            self.save_button.clicked.connect(lambda: self._save() and self._finish(True, 'file'))
            self._buttons.insertWidget(self._buttons.indexOf(self.ok_button), self.save_button)

        author = self._row.get('author') or self._last['author'] or load_export_drafts().get('author')
        self.author = Field('作者', one_line(author, MOST_AUTHOR), MOST_AUTHOR)
        self.version = Field('版本', self._row.get('version') or FIRST_VERSION, 12)
        icon = SetIcon(32)
        icon.show_set(set_id)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(icon)
        head.addWidget(Label(name(set_id), 'subtitle'))
        head.addStretch(1)
        facts = QGridLayout()
        facts.setHorizontalSpacing(14)
        facts.setVerticalSpacing(7)
        facts.setColumnStretch(1, 1)
        for line, (key, value) in enumerate((('点数', f'{len(self._points)} 个'),
                                             ('地图', where(spread([{'map': point[4]} for point in self._points])) or '大世界'),
                                             ('路程', walk_text(self._points)))):
            if value:
                facts.addWidget(Label(key, 'caption'), line, 0)
                facts.addWidget(Label(value, 'body', word_wrap=True), line, 1)
        right = QVBoxLayout()
        right.setSpacing(16)
        right.addLayout(head)
        right.addLayout(facts)
        right.addSpacing(4)
        for field in (self.author, self.version):
            right.addLayout(field)
            field.edit.textChanged.connect(self._show_title)
        right.addStretch(1)
        if not whole:
            same = host.untouched(number)
            self.ok_button.setEnabled(not same)
            self.hint = Label('预装的路线大家都有, 改过才能上传' if same else '上传要登录 GitHub: 会打开投稿页, 把文件拖进去, 审核通过后进工坊',
                              'caption', word_wrap=True)
            right.addWidget(self.hint)
        self.picture = RoutePicture()
        self.picture.setFixedSize(*PICTURE)
        body = QHBoxLayout()
        body.setSpacing(20)
        body.addWidget(self.picture)
        body.addLayout(right, 1)
        self.body.addLayout(body)
        self.picture.show_route(self._points, self._title())

    def _who(self):
        """填的 {author, version}, 不对的那项是空的。"""
        return {'author': one_line(self.author.edit.text(), MOST_AUTHOR), 'version': clean_version(self.version.edit.text())}

    def _title(self):
        return f'{name(self._set)} · {signature(self._who())} · {len(self._points)} 个点'

    def _show_title(self):
        self.picture.set_title(self._title())

    def open(self):
        super().open()
        if not self.author.edit.text():
            self.author.edit.setFocus()
        elif not self.ok_button.isEnabled():  # 点不了的接不住焦点, 会留在底下的页面上
            self.save_button.setFocus()

    def keyPressEvent(self, event):
        """填完按回车只是填完了, 不替他选导出还是上传。"""
        if event.key() not in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            super().keyPressEvent(event)

    def validate(self):
        return self._act()

    def _filled(self):
        """都填好了返回 _who, 没有就说哪儿不对, 返回 None。"""
        who = self._who()
        if not who['version']:
            self.version.complain('写成 1.0 或 1.0.1 这样')
        if not who['author']:
            self.author.complain('填个作者名字')
        return who if all(who.values()) else None

    def _write(self, path, who, failed):
        """写好文件, 填的也记住, 下次不用再填。返回成没成。"""
        try:
            self._host.export_trail(self._number, path, **who)
        except (OSError, ValueError) as error:
            show_toast(self, str(error), title=failed, tone='danger')
            return False
        if who['author'] != self._row.get('author'):  # 别人的路线照原样再导出一遍, 不算我的名字
            self._last['author'] = who['author']
        if self._row and who != {key: self._row.get(key) for key in who}:
            self._host.change_trail(SIGN, [self._number, who['author'], who['version']])
        return True

    def _file_name(self, who):
        return f"路线_{name(self._set)}_v{who['version']}.json"

    def _save(self):
        who = self._filled()
        if who is None:
            return False
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        path, _filter = QFileDialog.getSaveFileName(self, '导出路线', str(Path(folder) / self._file_name(who)), FILES)
        if not path or not self._write(path, who, '没导出'):
            return False
        show_toast(self, Path(path).name, title='已导出', tone='success')
        return True

    def _upload(self):
        who = self._filled()
        if who is None:
            return False
        folder = map_folder().parent / 'upload'
        path = folder / self._file_name(who)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for old in folder.glob('路线_*.json'):  # 只留要交的这个, 免得拖错
                old.unlink()
        except OSError as error:
            show_toast(self, str(error), title='没备好文件', tone='danger')
            return False
        if not self._write(path, who, '没备好文件'):
            return False
        if not QDesktopServices.openUrl(QUrl(workshop.upload_page(self._set))):
            show_toast(self, '没有能用的浏览器', title='投稿页没打开', tone='danger')
            return False
        reveal(path)
        show_toast(self, f'把 {path.name} 拖进去提交, 审核通过后进工坊', title='投稿页打开了', tone='success', duration=15000)
        return True
