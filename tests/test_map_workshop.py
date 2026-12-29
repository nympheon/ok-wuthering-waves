import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QWidget

from ok import Config
from src.char import Workshop
from src.char.WorkshopSource import DEFAULT_BASE_URL, save_settings
from src.coco.gui import MapExport, MapTrails
from src.coco.gui.MapRoutePicture import FOOT, fit
from src.coco.gui.MapWorkshop import RouteWorkshop
from src.coco.mapoverlay import trails, workshop
from src.coco.mapoverlay.host import MapOverlay
from src.coco.mapoverlay.world import ALL, Atlas, new_mark

ROW = {'file': '1-7.json', 'set': '凝夜白霜', 'author': '某人', 'version': '1.0', 'note': '一圈十分钟', 'time': 100, 'count': 2, 'maps': [[8, 2]]}
FILE = {'coco_map_route': 1, 'set': '凝夜白霜', 'author': '某人', 'version': '1.0', 'note': '', 'by': 'x', 'time': 100,
        'points': [{'x': 1.5, 'y': -2, 'kind': 1, 'level': 0, 'map': 8}, {'x': 9, 'y': 8, 'kind': 2, 'level': 1, 'map': 8}]}


def serve(files, base_url=DEFAULT_BASE_URL):
    """用假响应保留工坊 URL 组装、读大小限制和错误处理。"""
    asked = []

    def open_url(request, timeout):
        path = request.full_url.removeprefix(base_url + '/')
        asked.append(path)
        if path not in files:
            raise HTTPError(request.full_url, 404, 'Not Found', {}, None)
        response = mock.MagicMock()
        response.__enter__.return_value.read = lambda size: files[path][:size]
        return response

    return mock.patch.object(Workshop, 'urlopen', open_url), asked


def packed(data):
    return json.dumps(data, ensure_ascii=False).encode()


class RouteWorkshopTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.object(Config, 'config_folder', folder))

    def test_browse_and_download(self):
        newer = {**ROW, 'file': '2-9.json', 'set': '熔山裂谷', 'time': 200}
        patch, asked = serve({'routes.json': packed({'version': 1, 'routes': [ROW, newer]}), 'routes/1-7.json': packed(FILE)})
        with patch:
            rows = workshop.fetch_routes()
            self.assertEqual([(row['file'], row['set']) for row in rows], [('2-9.json', 2), ('1-7.json', 1)])
            data = workshop.download(rows[1])
            self.assertEqual(data, {'set': 1, 'points': [[1.5, -2, 1, 0, 8], [9, 8, 2, 1, 8]], 'author': '某人', 'version': '1.0'})
            with self.assertRaisesRegex(ValueError, '删掉'):
                workshop.download(rows[0])
        self.assertEqual(asked, ['routes.json', 'routes/1-7.json', 'routes/2-9.json'])
        atlas = Atlas()
        self.assertTrue(trails.change(atlas, trails.IMPORT, data))
        self.assertEqual((atlas.walking['set'], atlas.walking['imported'], len(atlas.marks)), (1, True, 2))

    def test_no_index_yet(self):
        patch, _ = serve({})
        with patch:
            self.assertEqual(workshop.fetch_routes(), [])

    def test_custom_source_for_index_and_file(self):
        base = 'https://example.org/coco/'
        save_settings({'base_url': base})
        patch, asked = serve({'routes.json': packed({'routes': [ROW]}), 'routes/1-7.json': packed(FILE)},
                             base.rstrip('/'))
        with patch:
            [row] = workshop.fetch_routes()
            self.assertEqual(workshop.download(row)['set'], 1)
        self.assertEqual(asked, ['routes.json', 'routes/1-7.json'])
        self.assertEqual(urlsplit(workshop.upload_page(1)).netloc, 'github.com')

    def test_request_failure_is_not_an_empty_index(self):
        for error, message in [(HTTPError('', 403, 'Forbidden', {}, None), '403'), (TimeoutError(), '连接')]:
            with self.subTest(error=error), mock.patch.object(Workshop, '_urlopen_bytes', side_effect=error):
                with self.assertRaisesRegex(ValueError, message):
                    workshop.fetch_routes()

    def test_bad_index(self):
        for bad in (b'', b'[]', b'{"routes": 1}', b'\xff', b'[' * 200000):
            patch, _ = serve({'routes.json': bad})
            with self.subTest(bad[:20]), patch, self.assertRaisesRegex(ValueError, '列表坏了'):
                workshop.fetch_routes()

    def test_bad_rows_are_skipped(self):
        bad = [None, 'x', {}, *({**ROW, **change} for change in (
            {'file': '../teams.json'}, {'file': 'a/b.json'}, {'file': 'x.zip'}, {'file': None}, {'set': '以后的新套装'}, {'set': []},
            {'count': 0}, {'count': 1001}, {'count': '2'}, {'time': 'x'}, {'time': True}, {'maps': [[5, 2]]}, {'maps': [8]},
            {'maps': None}))]
        rows = workshop.parse_index({'routes': [*bad, {**ROW, 'author': '<img src=x>\n\u202e甲', 'note': '长' * 99}]})
        self.assertEqual([(row['author'], len(row['note'])) for row in rows], [('img src=x 甲', 60)])

    def test_rows_without_author_or_version(self):
        old = {key: value for key, value in ROW.items() if key not in ('author', 'version', 'note')}
        rows = workshop.parse_index({'routes': [old, {**ROW, 'author': 5, 'version': '<b>', 'note': ['x']}]})
        self.assertEqual([(row['author'], row['version'], row['note']) for row in rows], [('', '', '')] * 2)

    def test_bad_files(self):
        [row] = workshop.parse_index({'routes': [ROW]})
        for content, why in ((b'{}', '不是导出的路线'), (packed({**FILE, 'set': '熔山裂谷'}), '刚改过'),
                             (packed(FILE) + b' ' * trails.MOST_BYTES, '过大')):
            patch, _ = serve({'routes/1-7.json': content})
            with patch, self.assertRaisesRegex(ValueError, why):
                workshop.download(row)

    def test_upload_page(self):
        url = urlsplit(workshop.upload_page(39))
        self.assertEqual((url.netloc, url.path), ('github.com', '/wk321425/coco-ww-char-code/issues/new'))
        self.assertEqual(parse_qs(url.query), {'template': ['route.yml'], 'title': ['刷声骸路线: 血棘权欲之路']})


class RouteWorkshopDialogTest(unittest.TestCase):
    """「路线工坊」窗口: 选套装、选路线、看预览、导入。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        rows = [ROW, {**ROW, 'file': '1-8.json', 'version': '', 'author': '', 'note': '', 'time': 90},
                {**ROW, 'file': '2-9.json', 'set': '熔山裂谷', 'time': 200, 'maps': [[8, 1], [906, 1]]}]
        self.rows, self.wrong, self.asked = workshop.parse_index({'routes': rows}), {}, []
        self.here, self.brought = [], []
        patch = mock.patch.object(workshop, 'download', self.download)
        patch.start()
        self.addCleanup(patch.stop)
        self.window = QWidget()
        self.window.resize(1200, 800)
        self.window.show()
        self.addCleanup(self.window.deleteLater)

    def download(self, row):
        self.asked.append(row['file'])
        if row['file'] in self.wrong:
            raise ValueError(self.wrong[row['file']])
        other = row['maps'][-1][0]
        return {'set': row['set'], 'points': [[0, 0, 1, 0, 8], [900, 400, 1, 0, other]], 'author': '', 'version': ''}

    def open(self, set_id):
        dialog = RouteWorkshop(self.window, self.rows, set_id, lambda data: data['set'] in self.here,
                               lambda data: self.brought.append(data) or True)
        dialog.open()
        return dialog

    def wait(self, done):
        end = time.time() + 10
        while not done() and time.time() < end:
            self.app.processEvents()
            time.sleep(.002)
        self.assertTrue(done())

    def test_look_then_import(self):
        dialog = self.open(1)
        self.assertEqual([(choice.set_id, choice.count, choice.isChecked()) for choice in dialog.sets.choices],
                         [(1, 2, True), (2, 1, False)])
        first, second = dialog.routes.choices
        self.assertFalse(first.button.isEnabled())  # 还没下好
        self.wait(first.button.isEnabled)
        self.assertEqual(dialog.picture._title, '凝夜白霜 · 某人 v1.0 · 2 个点')
        second.click()
        self.wait(second.button.isEnabled)
        self.assertEqual(dialog.picture._title, '凝夜白霜 · 没署名 · 2 个点')
        self.assertEqual((first.button.isHidden(), second.button.isHidden()), (True, False))
        second.button.click()
        self.assertEqual((len(self.brought), second.button.text(), second.button.isEnabled()), (1, '已有', False))
        first.click()
        self.assertTrue(first.button.isEnabled())  # 下过的不再下
        self.assertEqual(self.asked, ['1-7.json', '1-8.json'])

    def test_several_maps(self):
        self.here = [2]
        dialog = self.open(2)
        for _ in range(2):  # 第二次是下好的, 直接换过来
            self.wait(lambda: dialog.picture.tabs.isVisible())
            self.assertEqual((dialog.picture.tabs.keys(), dialog.routes.choices[0].button.text()), (['8', '906'], '已有'))
            self.wait(lambda: dialog.picture._ground is not None)
            self.assertEqual(dialog.picture.tabs.size(), dialog.picture.tabs.sizeHint())
            self.assertGreater(dialog.picture.tabs.width(), 100)
            dialog.sets.choices[0].click()
            self.wait(dialog.routes.choices[0].button.isEnabled)
            self.assertFalse(dialog.picture.tabs.isVisible())
            dialog.sets.choices[1].click()
        dialog.picture.tabs.set_current('906')
        self.assertEqual(dialog.picture._spots(), [[900, 400]])

    def test_failed_download_can_be_tried_again(self):
        self.wrong['1-7.json'] = '工坊连不上'
        dialog = self.open(40)  # 工坊里没有这一套: 看第一套
        self.wait(lambda: dialog.picture._message == '工坊连不上')
        self.assertFalse(dialog.routes.choices[0].button.isEnabled())
        self.wrong.clear()
        dialog.routes.choices[0].click()
        self.wait(dialog.routes.choices[0].button.isEnabled)

    def test_late_download_does_not_replace_what_is_shown(self):
        dialog = self.open(1)
        dialog.sets.choices[1].click()  # 第一条还在下就换走
        self.wait(lambda: len(dialog._files) == 2)
        self.assertEqual(dialog.picture._title, '熔山裂谷 · 某人 v1.0 · 2 个点')

    def test_fit(self):
        for spots in ([(0, 0)], [(0, 0), (4000, 100)], [(-9000, 5), (0, 9000)]):
            left, top, scale = fit(spots, 640, 380)
            for x, y in spots:
                self.assertTrue(0 < (x - left) * scale < 640 and 0 < (y - top) * scale < 380 - FOOT)

    def test_button_on_the_page(self):
        card = MapTrails.TrailCard(self.window)
        host = mock.Mock(have=lambda data: False)
        card._host = host
        for result, title in (([], '工坊里还没有路线'), (ValueError('连不上'), '连不上')):
            with mock.patch.object(workshop, 'fetch_routes', side_effect=[result]), \
                    mock.patch.object(MapTrails, 'show_toast') as toast:
                card._open_workshop()
                self.assertEqual((card.workshop_button.text(), card.workshop_button.isEnabled()), ('连接中…', False))
                self.wait(lambda: toast.called)
            self.assertEqual((toast.call_args.args[1], card.workshop_button.isEnabled()), (title, True))
        with mock.patch.object(workshop, 'fetch_routes', return_value=self.rows), \
                mock.patch.object(RouteWorkshop, 'exec') as shown:
            card._open_workshop()
            self.wait(lambda: shown.called)


class RouteExportTest(unittest.TestCase):
    """「导出 / 上传」窗口: 看路线、填作者和版本、存成文件、打开投稿页。"""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp()).resolve()  # 临时目录可能是 RUNNER~1 这样的短写法, 存盘时会写全
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.opened, self.shown = [], []
        for target, name, value in ((Config, 'config_folder', str(self.folder)),
                                    (MapExport, 'load_export_drafts', lambda: {'author': '楽山'}),
                                    (MapExport, 'reveal', self.shown.append),
                                    (MapExport.QDesktopServices, 'openUrl', lambda url: self.opened.append(url) or True)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        toast, files = mock.patch.object(MapExport, 'show_toast'), mock.patch.object(MapExport, 'QFileDialog')
        self.toast, self.files = toast.start(), files.start()
        self.addCleanup(toast.stop)
        self.addCleanup(files.stop)
        atlas = Atlas()
        atlas.marks, atlas.last_id = [new_mark(1, 5000, 5000, 1, 0)], 1
        atlas.save(self.folder / 'map_overlay' / 'map')
        self.host = MapOverlay()
        self.host.change_trail(trails.IMPORT, {'set': 1, 'points': [[0, 0, 1, 0, 8], [300, 400, 1, 0, 8], [9000, 0, 1, 0, 8], [9, 9, 1, 0, 906]]})
        self.number = self.host.trails()[1]
        self.window = QWidget()
        self.window.resize(1200, 800)
        self.window.show()
        self.addCleanup(self.window.deleteLater)

    def open(self, number=None, set_id=1):
        dialog = MapExport.RouteExport(self.window, self.host, self.number if number is None else number, set_id)
        dialog.open()
        return dialog

    def filled(self, dialog):
        return dialog.author.edit.text(), dialog.version.edit.text()

    def test_save(self):
        dialog, path = self.open(), self.folder / '我的.json'
        self.assertEqual((self.filled(dialog), dialog.picture._title), (('楽山', '1.0'), '凝夜白霜 · 楽山 v1.0 · 4 个点'))
        self.files.getSaveFileName.return_value = '', ''
        dialog.save_button.click()
        self.assertTrue(dialog.isVisible())  # 不存了, 还能接着改
        dialog.author.edit.setText('某人')
        dialog.version.edit.setText('v1.1')
        self.assertEqual(dialog.picture._title, '凝夜白霜 · 某人 v1.1 · 4 个点')
        self.files.getSaveFileName.return_value = str(path), ''
        dialog.save_button.click()
        self.assertEqual(Path(self.files.getSaveFileName.call_args.args[2]).name, '路线_凝夜白霜_v1.1.json')
        data = trails.read_file(path)
        self.assertEqual((data['author'], data['version'], len(data['points'])), ('某人', '1.1', 4))
        self.assertEqual((dialog.isVisible(), self.toast.call_args.kwargs['title'], self.opened), (False, '已导出', []))
        self.assertEqual(self.filled(self.open()), ('某人', '1.1'))  # 这条记着
        self.host.change_trail(trails.FILL, [2, False])
        self.assertEqual(self.filled(self.open(self.host.trails()[1], 2)), ('某人', '1.0'))  # 别的路线从 1.0 开始

    def test_someone_elses_route_is_not_mine(self):
        self.host.change_trail(trails.SIGN, [self.number, '别人', '2.0'])
        dialog = self.open()
        self.assertEqual(self.filled(dialog), ('别人', '2.0'))
        self.files.getSaveFileName.return_value = str(self.folder / 'x.json'), ''
        dialog.save_button.click()
        self.assertEqual(self.filled(self.open(ALL, ALL)), ('楽山', '1.0'))

    def test_upload(self):
        dialog = self.open()
        folder = self.folder / 'map_overlay' / 'upload'
        folder.mkdir()
        (folder / '路线_旧的_v1.0.json').write_text('x')
        dialog.ok_button.click()
        path, = folder.iterdir()
        self.assertEqual((path.name, self.shown), ('路线_凝夜白霜_v1.0.json', [path]))
        self.assertEqual(trails.read_file(path)['author'], '楽山')
        url = urlsplit(bytes(self.opened[0].toEncoded()).decode())
        self.assertEqual((url.netloc, url.path, parse_qs(url.query)),
                         ('github.com', '/wk321425/coco-ww-char-code/issues/new', {'template': ['route.yml'], 'title': ['刷声骸路线: 凝夜白霜']}))
        self.assertFalse(dialog.isVisible())

    def test_wrong(self):
        dialog = self.open()
        for author, version, wrong in ((' <> ', '1.0', (True, False)), ('楽山', '最新', (False, True)), ('', '1', (True, True))):
            dialog.author.edit.setText(author)
            dialog.version.edit.setText(version)
            dialog.author.wrong.setText('')
            dialog.version.wrong.setText('')
            for button in (dialog.save_button, dialog.ok_button):
                button.click()
            self.assertEqual((bool(dialog.author.wrong.text()), bool(dialog.version.wrong.text())), wrong)
        self.assertEqual((self.opened, self.shown, self.files.getSaveFileName.called, dialog.isVisible()), ([], [], False, True))
        dialog.author.edit.setText('楽山')
        dialog.version.edit.setText('1.0')
        with mock.patch.object(self.host, 'export_trail', side_effect=PermissionError('被占用')):
            dialog.ok_button.click()
        with mock.patch.object(MapExport.QDesktopServices, 'openUrl', lambda url: False):
            dialog.ok_button.click()
        self.assertEqual([call.kwargs['title'] for call in self.toast.call_args_list], ['没备好文件', '投稿页没打开'])
        self.assertTrue(dialog.isVisible())
        self.host.change_trail(trails.REMOVE, self.number)
        dialog.ok_button.click()
        self.assertEqual((self.toast.call_args.args[1], dialog.isVisible()), ('这条路线刚被删掉了', True))

    def test_untouched_builtin_can_only_be_saved(self):
        points = self.host.points(self.number)
        with mock.patch.object(trails, 'builtin', lambda: {'a': {'set': 1, 'points': points, 'edition': 1, 'note': ''}}):
            dialog = self.open()  # 导出来又导入的, 也算一样
            self.assertEqual((dialog.ok_button.isEnabled(), '改过才能上传' in dialog.hint.text()), (False, True))
            self.assertIs(self.window.focusWidget(), dialog.save_button)
            dialog.ok_button.click()
            self.assertEqual((self.opened, dialog.isVisible()), ([], True))
            self.files.getSaveFileName.return_value = str(self.folder / 'x.json'), ''
            dialog.save_button.click()
            self.assertEqual((self.toast.call_args.kwargs['title'], dialog.isVisible()), ('已导出', False))
            for changed in (points[::-1], points[:-1], [[points[0][0] + 50, *points[0][1:]], *points[1:]]):  # 换先后、少一个、挪了位置
                self.host.change_trail(trails.IMPORT, {'set': 1, 'points': changed})
                dialog = self.open(self.host.trails()[1])
                self.assertEqual((dialog.ok_button.isEnabled(), 'GitHub' in dialog.hint.text()), (True, True))

    def test_no_points(self):
        self.host.change_trail(trails.ADD, 2)
        with self.assertRaisesRegex(ValueError, '还没有点'):
            self.open(self.host.trails()[1], 2)

    def test_everything_can_only_be_saved(self):
        self.host.change_trail(trails.USE, ALL)
        dialog = self.open(ALL, ALL)
        self.assertIs(dialog.save_button, dialog.ok_button)
        self.files.getSaveFileName.return_value = str(self.folder / 'x.json'), ''
        dialog.ok_button.click()
        self.assertEqual((self.opened, dialog.isVisible()), ([], False))

    def test_walk(self):
        self.assertEqual(MapExport.walk_text(self.host.points(self.number)), '约 0.5 公里, 不算传送')
        self.assertEqual(MapExport.walk_text([[x * 500, 0, 1, 0, 8] for x in range(60)]), '约 30 公里, 不算传送')
        self.assertEqual(MapExport.walk_text([[0, 0, 1, 0, 8]]), '')


if __name__ == '__main__':
    unittest.main()
