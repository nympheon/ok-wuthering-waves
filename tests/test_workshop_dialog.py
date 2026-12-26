"""Exercise the workshop with synthetic catalogues and an isolated local archive."""
import os
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PySide6.QtGui import QFont, QFontDatabase, QKeyEvent
from PySide6.QtWidgets import QApplication
from tests.helpers.team_temp import TeamTempDirectory
from ok.util.config import Config
from shiboken6 import isValid

from src.char.CustomCharLoader import (
    code_digest, create_custom_team, get_custom_team_folder, list_custom_teams, read_team_manifest,
)
from src.char.Workshop import WorkshopResult
from src.coco.team_variants import import_active_team_variant, list_team_variants, store_team_variant
from src.gui.CharacterCodeTab import CharacterCodeTab, ImportTeamDialog, VariantDeleteDialog, WorkshopDialog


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
        # The offscreen platform otherwise measures missing glyphs as wide squares.
        if QFontDatabase.addApplicationFont('C:/Windows/Fonts/msyh.ttc') >= 0:
            cls.addClassCleanup(cls.app.setFont, cls.app.font())
            cls.app.setFont(QFont('Microsoft YaHei UI', 10))

    def setUp(self):
        folder = self.enterContext(TeamTempDirectory())
        self.enterContext(patch.object(Config, 'config_folder', folder))
        self.enterContext(patch('src.gui.workshop_dialog.cached_workshop_source', return_value=None))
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

    def test_cached_download_is_available_while_other_source_is_still_loading(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def stale(request):
            if request.source == 'coco':
                return WorkshopResult(request, [package('coco', 2)], 'cached', 1735689600)

        def online(request):
            release.wait(3)
            return WorkshopResult(request, [package(request.source, 2)], 'online')

        self.enterContext(patch('src.gui.workshop_dialog.cached_workshop_source', side_effect=stale))
        self.enterContext(patch('src.gui.CharacterCodeTab.fetch_workshop_source', side_effect=online))
        dialog = WorkshopDialog(parent=self.tab, team=TEAM)
        self.addCleanup(dialog.reject)
        dialog.open()
        self.wait(lambda: len(dialog.all_codes) == 1)
        self.assertIn('Cached', dialog.source_status['coco'].text())
        self.assertTrue(dialog.download_team_button.isEnabled())
        self.assertTrue(dialog.save_only_button.isEnabled())
        release.set()
        self.wait(lambda: not dialog._pending)
        self.assertEqual(dialog.selected_code()['package_id'], 'coco-2')
        dialog.source_filter_combo.setCurrentIndex(2)
        self.assertEqual(dialog.batch_codes(), (package('wwlibrary', 2),))
        dialog.search_edit.setText('not present')
        dialog._apply_filter()
        self.assertTrue(dialog.save_only_button.isHidden())
        self.assertTrue(dialog.activate_button.isHidden())
        self.assertTrue(dialog.details.isHidden())

    def test_stale_editor_can_save_a_separate_draft_or_reload(self):
        create_custom_team(TEAM)
        self.tab._refresh_team_list(TEAM)
        name = self.tab.current_char_cls.__name__
        live = get_custom_team_folder(TEAM) / f'{name}.py'
        modified = live.read_text(encoding='utf8') + '\n# external edit\n'
        draft = self.tab.editor.toPlainText() + '\n# unsaved\n'
        self.tab.editor.setPlainText(draft)
        live.write_text(modified, encoding='utf8')
        path = Path(Config.config_folder) / 'saved-draft.py'
        with patch('src.gui.CharacterCodeTab.resolve_editor_conflict', side_effect=['draft', 'reload']), \
                patch('src.gui.CharacterCodeTab.QFileDialog.getSaveFileName', return_value=(str(path), '')):
            self.assertFalse(self.tab._save_current())
            self.assertEqual(path.read_text(encoding='utf8'), draft)
            self.assertTrue(self.tab._has_unsaved_changes())
            self.assertEqual(live.read_text(encoding='utf8'), modified)
            self.assertFalse(self.tab._save_current())
            self.assertFalse(self.tab._has_unsaved_changes())
            self.assertEqual(self.tab.editor.toPlainText(), modified)

    def test_member_diff_omits_unchanged_code(self):
        from src.gui.team_code_details import code_differences
        diff = code_differences({'A': 'old', 'B': 'keep'}, {'A': 'new', 'B': 'keep'})
        self.assertIn('a/A.py', diff)
        self.assertIn('-old\n+new', diff)
        self.assertNotIn('B.py', diff)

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

    def test_version_action_stays_beside_selector_when_editor_wraps(self):
        import_active_team_variant(archive(package('coco', 0)))
        store_team_variant(archive(package('wwlibrary', 1)))
        tab = self.tab
        tab._refresh_team_list(TEAM)
        button = tab.delete_variant_button
        combo = tab.variant_combo
        self.assertFalse(tab.manage_menu.isAncestorOf(button))
        self.assertTrue(tab.manage_menu.isAncestorOf(tab.delete_team_button))
        for width in (980, 700, 980):
            tab.resize(width, 620)
            self.app.processEvents()
            self.assertTrue(button.isVisible())
            self.assertTrue(tab.rect().contains(button.mapTo(tab, button.rect().bottomRight())))
            center = button.mapTo(tab, button.rect().center())
            self.assertLessEqual(abs(center.y() - combo.mapTo(tab, combo.rect().center()).y()), 1)
            self.assertLess(combo.mapTo(tab, combo.rect().topRight()).x(),
                            button.mapTo(tab, button.rect().topLeft()).x())
            self.assertEqual(combo.currentIndex(), 0)

    def test_management_menu_opens_above_anchor_and_closes_before_action(self):
        tab = self.tab
        menu = tab.manage_menu
        self.app.processEvents()
        tab.manage_button.click()
        self.app.processEvents()
        self.assertTrue(menu.isVisible())
        self.assertTrue(tab.rect().contains(menu.geometry()))
        self.assertLess(menu.geometry().bottom(), tab.manage_button.mapTo(tab, tab.manage_button.rect().topLeft()).y())
        self.assertTrue(tab.import_team_button.isVisible())
        self.assertFalse(tab.delete_team_button.isVisible())
        self.app.sendEvent(menu, QKeyEvent(QEvent.KeyPress, Qt.Key_Down, Qt.NoModifier))
        self.assertIs(menu.focusWidget(), tab.import_team_button)
        self.app.sendEvent(menu.focusWidget(), QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier))
        self.assertFalse(menu.isVisible())
        create_custom_team(TEAM)
        tab._refresh_team_list(TEAM)
        tab.manage_button.click()
        self.app.processEvents()
        self.assertTrue(tab.delete_team_button.isVisible())
        def cancel_import(*args):
            self.assertFalse(menu.isVisible())
            return '', ''

        with patch('src.gui.CharacterCodeTab.QFileDialog.getOpenFileName', side_effect=cancel_import) as select:
            tab.import_team_button.click()
            select.assert_called_once()
        self.assertFalse(menu.isVisible())

    def _delete_version(self, version_id, *, cancel=False):
        button = self.tab.delete_variant_button
        self.app.processEvents()
        self.assertTrue(button.isVisible() and button.isEnabled())
        self.assertFalse(self.tab.manage_menu.isVisible())
        offered = []

        def check_one():
            dialog = next(d for d in self.tab.findChildren(VariantDeleteDialog) if d.isVisible())
            try:
                for i in range(dialog.version_list.count()):
                    item = dialog.version_list.item(i)
                    offered.append(item.data(Qt.UserRole))
                    if item.data(Qt.UserRole) == version_id:
                        item.setCheckState(Qt.Checked)
                (dialog.cancel_button if cancel else dialog.ok_button).click()
            finally:
                if dialog.isVisible():
                    dialog.reject()

        QTimer.singleShot(0, check_one)
        button.click()
        return offered

    def test_delete_saved_version_directly_keeps_active_team_other_copy_and_draft(self):
        import_active_team_variant(archive(package('coco', 0)))
        self.tab._refresh_team_list(TEAM)
        button = self.tab.delete_variant_button
        self.assertFalse(button.isVisible() and button.isEnabled())
        self.assertTrue(store_team_variant(archive(package('coco', 1))))
        self.assertTrue(store_team_variant(archive(package('wwlibrary', 2))))
        self.tab._refresh_variants()
        versions = {data['workshop_package_id']: key for key, data in list_team_variants(TEAM, include_pending=True)}
        self.tab.editor.insertPlainText('# unsaved\n')
        draft = self.tab.editor.toPlainText()
        offered = self._delete_version(versions['wwlibrary-2'])
        self.assertCountEqual(offered, versions.values())
        self.assertEqual(read_team_manifest(TEAM)['workshop_package_id'], 'coco-0')
        remaining = list_team_variants(TEAM, include_pending=True)
        self.assertEqual([key for key, _ in remaining], [versions['coco-1']])
        self.assertEqual(self.tab.variant_combo.count(), 2)
        self.assertEqual(self.tab.variant_combo.itemData(1), versions['coco-1'])
        self.assertEqual(self.tab.editor.toPlainText(), draft)
        self.assertTrue(self.tab._has_unsaved_changes())

    def test_cancel_then_delete_last_pending_version_from_saved_only_team(self):
        self.assertTrue(store_team_variant(archive(package('wwlibrary', 1))))
        self.tab._refresh_team_list(TEAM)
        version_id = self.tab.variant_combo.itemData(1)
        self.assertEqual(self._delete_version(version_id, cancel=True), [version_id])
        self.assertEqual(list_team_variants(TEAM, include_pending=True)[0][0], version_id)
        self.assertEqual(self._delete_version(version_id), [version_id])
        self.assertFalse(list_team_variants(TEAM, include_pending=True))
        self.assertEqual(self.tab.team_list.count(), 0)
        self.assertIsNone(self.tab.current_team)
        self.assertFalse(list_custom_teams())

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
