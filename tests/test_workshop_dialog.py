"""Exercise the workshop with synthetic catalogues and an isolated local archive."""
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication
from ok.util.config import Config
from shiboken6 import isValid

from src.char.CustomCharLoader import (
    code_digest, create_custom_team, get_custom_team_folder, list_custom_teams, read_team_manifest,
)
from src.char.Workshop import WorkshopResult
from src.coco.team_variants import import_active_team_variant, list_team_variants, store_team_variant
from src.gui.CharacterCodeTab import CharacterCodeTab, ImportTeamDialog, WorkshopDialog


TEAM = ('Chixia', 'Mortefi', 'Verina')
OTHER = ('Aemeath', 'Baizhi', 'Chisa')


def package(source, index, team=TEAM):
    return dict(members=list(team), author='Author', version='1.0', title=f'C{index} build',
                package_id=f'{source}-{index}', filename=f'{index}.zip', source=source,
                scene_ids=['tower'] if index else [], description='First line\nSecond line')


def archive(code):
    team = tuple(code['members'])
    manifest = dict(name=code['title'], author=code['author'], description=code['description'],
                    version=code['version'], workshop_package_id=code['package_id'], workshop_source=code['source'])
    return dict(team=team, codes={name: f'class {name}:\n    pass\n' for name in team}, manifest=manifest)


class WorkshopDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(Config, 'config_folder', folder))
        self.enterContext(patch('src.gui.CharacterCodeTab.show_info_bar'))
        self.enterContext(patch('src.char.Workshop.urlopen', side_effect=AssertionError('Unexpected network')))
        self.tab = CharacterCodeTab()
        self.tab.resize(1200, 800)
        self.tab.show()
        self.addCleanup(self.tab.deleteLater)
        self.addCleanup(self.tab.close)

    def wait(self, condition):
        deadline = time.monotonic() + 3
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(condition())

    def test_late_source_keeps_selection_and_retry_is_local(self):
        slow = threading.Event()
        self.addCleanup(slow.set)
        calls = []

        def fetch(request):
            calls.append(request)
            if request.source == 'wwlibrary':
                slow.wait(2)
                if sum(r.source == request.source for r in calls) == 1:
                    return WorkshopResult(request, [], 'error', error='offline')
            return WorkshopResult(request, [package(request.source, i) for i in (0, 2)], 'online')

        self.enterContext(patch('src.gui.CharacterCodeTab.fetch_workshop_source', side_effect=fetch))
        dialog = WorkshopDialog(parent=self.tab, team=TEAM)
        dialog.open()
        self.addCleanup(dialog.reject)
        self.assertIn('Loading', dialog.source_status['coco'].text())
        self.wait(lambda: len(calls) == 2 and len(dialog.filtered_codes) == 2)
        self.assertTrue(all(request.team == TEAM for request in calls))
        dialog.table.setCurrentCell(2, 0)
        self.assertEqual(dialog.selected_code()['package_id'], 'coco-2')
        slow.set()
        self.wait(lambda: dialog.retry_buttons['wwlibrary'].isVisible())
        self.assertEqual(dialog.source_status['wwlibrary'].toolTip(), 'offline')
        dialog.retry_buttons['wwlibrary'].click()
        self.wait(lambda: len(dialog.filtered_codes) == 4)
        self.assertEqual(len(calls), 3)
        self.assertEqual(dialog.table.rowCount(), 3)
        self.assertEqual(dialog.selected_code()['package_id'], 'coco-2')
        self.assertEqual(len({code['package_id'] for code in dialog._cells.values()}), 4)
        self.assertIn('4', dialog.download_team_button.text())
        dialog.source_filter_combo.setCurrentIndex(2)
        dialog.scene_filter_combo.setCurrentIndex(dialog.scene_filter_combo.findData('tower'))
        self.assertEqual(dialog.filtered_codes, [package('wwlibrary', 2)])
        dialog.scene_filter_combo.setCurrentIndex(dialog.scene_filter_combo.findData('untagged'))
        self.assertEqual(dialog.filtered_codes, [package('wwlibrary', 0)])

    def test_narrow_details_escape_returns_to_selected_package(self):
        self.tab.resize(960, 680)
        dialog = WorkshopDialog([package('coco', i) for i in range(20)], parent=self.tab, team=TEAM)
        dialog.open()
        self.app.processEvents()
        table = dialog.table
        table.setCurrentCell(18, 0)
        selected = dialog.selected_code()
        offset = table.verticalScrollBar().value()
        dialog._open_details(18, 0)
        self.app.processEvents()
        self.assertTrue(dialog.details.isVisible())
        self.assertTrue(dialog.panel.rect().contains(dialog.ok_button.geometry()))
        self.app.sendEvent(dialog, QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        self.app.processEvents()
        self.assertTrue(table.isVisible())
        self.assertIs(dialog.selected_code(), selected)
        self.assertEqual(table.verticalScrollBar().value(), offset)
        self.app.sendEvent(dialog, QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        self.assertFalse(dialog.isVisible())

    def test_saved_only_team_can_be_activated_after_reopening(self):
        code = package('wwlibrary', 2)
        dialog = WorkshopDialog([code], parent=self.tab, team=TEAM)
        self.tab.workshop_dialog = dialog
        with patch('src.gui.CharacterCodeTab.download_workshop_archive', return_value=archive(code)):
            self.tab._import_workshop_code(code, dialog, save_only=True)
            self.wait(lambda: not self.tab.workshop_busy)
        self.assertFalse(list_custom_teams())
        self.assertFalse(list_team_variants(TEAM))
        reopened = CharacterCodeTab()
        self.addCleanup(reopened.deleteLater)
        self.assertEqual(reopened.current_team, TEAM)
        self.assertTrue(reopened.editor.isReadOnly())
        self.assertIn('wwlibrary', reopened.variant_combo.itemText(1))
        with patch('src.gui.CharacterCodeTab.run_dialog', side_effect=[False, True]):
            reopened.variant_combo.setCurrentIndex(1)
            self.assertFalse(list_custom_teams())
            reopened.variant_combo.setCurrentIndex(1)
        self.assertEqual(read_team_manifest(TEAM)['workshop_package_id'], code['package_id'])
        self.assertFalse(reopened.editor.isReadOnly())

    def test_offline_activation_has_a_separate_confirmation_and_detects_edits(self):
        code = package('wwlibrary', 2)
        info = archive(code)
        info['manifest']['workshop_digests'] = {name: code_digest(s) for name, s in info['codes'].items()}
        store_team_variant(info)
        dialog = WorkshopDialog([code], parent=self.tab, team=TEAM)
        self.tab.workshop_dialog = dialog
        dialog.open()
        dialog._open_details(1, 1)
        self.assertIn('Pending activation', dialog.local_label.text())
        self.assertTrue(dialog.local_button.isVisible())
        with (patch('src.gui.CharacterCodeTab.run_dialog', side_effect=[False, True]),
              patch('src.gui.CharacterCodeTab.download_workshop_archive') as download):
            self.tab._activate_local_copy(dialog)
            self.assertFalse(list_custom_teams())
            self.tab._activate_local_copy(dialog)
            download.assert_not_called()
        current = WorkshopDialog([code], parent=self.tab, team=TEAM)
        self.assertIn('Active version', current.local_label.text())
        for filename in ('Chixia.py', 'Chixia.import.py'):
            (get_custom_team_folder(TEAM) / filename).write_text(info['codes']['Chixia'] + '# new\n', encoding='utf-8')
        current.refresh_local()
        self.assertIn('Local changes', current.local_label.text())
        self.assertTrue(current.local_button.isHidden())
        self.assertTrue(current.activate_button.isEnabled())

    def test_late_chain_requirement_is_prominent_for_two_long_titles(self):
        codes = [dict(package('wwlibrary', index), title='Shared title ' * 10 + f'{index} 链') for index in (0, 2)]
        dialog = WorkshopDialog(codes, parent=self.tab)
        for row, index in enumerate((0, 2), 1):
            item = dialog.table.item(row, 1)
            self.assertTrue(item.text().startswith(f'{index} 链'))
            self.assertIn('Shared title', item.toolTip())

    def test_latest_zip_is_bound_to_the_exact_team_author_and_version(self):
        original = dict(package('wwlibrary', 0), filename='latest.zip')
        new_release = dict(original, version='2.0', title='New release')
        another_team = dict(original, members=list(reversed(OTHER)), title='Another party')
        another_author = dict(original, author='Another author')
        import_active_team_variant(archive(original))
        store_team_variant(archive(new_release))
        store_team_variant(archive(another_team))
        dialog = WorkshopDialog([original, new_release, another_team, another_author], parent=self.tab)
        self.tab.workshop_dialog = dialog
        self.assertEqual(dialog.local_copy(original)[0], 'Active version')
        self.assertEqual(dialog.local_copy(new_release)[0], 'Pending activation')
        self.assertEqual(dialog.local_copy(another_team)[1], OTHER)
        self.assertIsNone(dialog.local_copy(another_author))
        for code in (another_team, new_release):
            cell = next(pos for pos, item in dialog._cells.items() if item is code)
            dialog.table.setCurrentCell(*cell)
            dialog._update_table()
            self.assertIs(dialog.selected_code(), code)
            with patch('src.gui.CharacterCodeTab.run_dialog', return_value=True):
                self.tab._activate_local_copy(dialog)
            if code is another_team:
                self.assertEqual(read_team_manifest(OTHER)['name'], 'Another party')
                self.assertEqual(read_team_manifest(TEAM)['version'], '1.0')
        self.assertEqual(read_team_manifest(TEAM)['version'], '2.0')

    def test_cancel_or_failed_import_keeps_editor_contents_and_original_team(self):
        create_custom_team(TEAM)
        self.tab._refresh_team_list(TEAM)
        self.tab.editor.insertPlainText('# unsaved\n')
        draft = self.tab.editor.toPlainText()
        info = archive(package('wwlibrary', 2))
        with (patch.object(ImportTeamDialog, 'exec', side_effect=[False, True]),
              patch.object(self.tab, '_confirm_switch_changes', return_value='discard') as settle,
              patch('src.gui.CharacterCodeTab.import_active_team_variant', side_effect=OSError('busy')) as activate):
            self.assertFalse(self.tab._confirm_and_import(info))
            settle.assert_not_called()
            activate.assert_not_called()
            self.assertFalse(self.tab._confirm_and_import(info))
            activate.assert_called_once()
        self.assertTrue(self.tab._has_unsaved_changes())
        self.assertEqual(self.tab.editor.toPlainText(), draft)
        self.assertEqual(self.tab.current_team, TEAM)

    def test_home_entry_uses_snapshot_and_rejects_late_download(self):
        from src.coco.gui.HomeTab import HomeTab
        from types import SimpleNamespace

        create_custom_team(TEAM)
        self.tab._refresh_team_list(TEAM)
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)
        teams = []

        def download(code):
            started.set()
            release.wait(2)
            finished.set()
            return archive(code)

        def dismiss():
            dialog = self.tab.workshop_dialog
            teams.append(dialog.team)
            self.tab._import_workshop_code(package('wwlibrary', 0, OTHER), dialog)
            dialog.reject()

        home = SimpleNamespace(_party=list(OTHER))
        window = SimpleNamespace(findChild=lambda _: self.tab)
        with (patch('src.coco.gui.HomeTab.og.main_window', window),
              patch('src.gui.CharacterCodeTab.fetch_workshop_source',
                    side_effect=lambda request: WorkshopResult(request, [], 'online')),
              patch('src.gui.CharacterCodeTab.download_workshop_archive', side_effect=download),
              patch.object(self.tab, '_confirm_and_import') as activate):
            QTimer.singleShot(30, dismiss)
            HomeTab._open_workshop(home)
            self.assertEqual(teams, [OTHER])
            self.assertTrue(started.wait(1))
            self.assertFalse(self.tab.workshop_busy)
            self.assertIsNone(self.tab.workshop_dialog)
            release.set()
            self.wait(finished.is_set)
            self.app.processEvents()
            activate.assert_not_called()
        self.assertEqual(self.tab.current_team, TEAM)

    def test_library_daily_is_not_a_general_4c_package(self):
        codes = [dict(package(source, 2), scene_ids=['general']) for source in WorkshopDialog.SOURCES]
        dialog = WorkshopDialog(codes, parent=self.tab)
        dialog.scene_filter_combo.setCurrentIndex(dialog.scene_filter_combo.findData('farm4c'))
        self.assertEqual(dialog.filtered_codes, codes[:1])

    def test_close_while_loading_does_not_discard_or_reactivate(self):
        create_custom_team(TEAM)
        self.tab._refresh_team_list(TEAM)
        self.tab.editor.insertPlainText('# draft\n')
        self.tab.editor.setFocus()
        self.app.processEvents()
        draft = self.tab.editor.toPlainText()
        release = threading.Event()
        self.addCleanup(release.set)
        windows = []

        def fetch(request):
            if request.team == TEAM:
                release.wait(2)
            return WorkshopResult(request, [package(request.source, 0, request.team)], 'online')

        def close():
            windows.append(self.tab.workshop_dialog)
            self.tab.workshop_dialog.reject()

        self.enterContext(patch('src.gui.CharacterCodeTab.fetch_workshop_source', side_effect=fetch))
        with patch.object(self.tab, '_confirm_discard_changes') as discard:
            QTimer.singleShot(50, close)
            self.tab.open_workshop_for_team(TEAM)
            QTimer.singleShot(20, release.set)
            QTimer.singleShot(150, close)
            self.tab.open_workshop_for_team(OTHER)
            discard.assert_not_called()
        self.assertEqual(windows[-1].team, OTHER)
        self.assertEqual(len(windows[-1].filtered_codes), 2)
        self.assertEqual(self.tab.editor.toPlainText(), draft)
        self.assertTrue(self.tab.editor.hasFocus())
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertFalse(any(isValid(dialog) for dialog in windows))
