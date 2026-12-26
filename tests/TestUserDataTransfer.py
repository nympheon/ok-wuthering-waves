"""Tests for user data export/import."""
import hashlib
import json
import shutil
import tempfile
import time
import unittest
import zipfile
from unittest.mock import patch
from pathlib import Path

from src import user_data_transfer as udt


def fingerprint(root, rel):
    base = root / rel
    if not base.is_dir():
        return {}
    return {p.relative_to(base).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(base.rglob('*')) if p.is_file()}


class UserDataTransferTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.working = Path(self._tmp.name) / 'working'
        self.working.mkdir()
        (self.working / 'configs').mkdir()
        (self.working / 'configs' / 'MultiAccountConfig.json').write_text(
            '{"accounts": []}', encoding='utf-8')
        (self.working / 'cache' / 'playwright').mkdir(parents=True)
        (self.working / 'cache' / 'playwright' / '.okww_account').write_text('{}', encoding='utf-8')
        (self.working / 'logs').mkdir()
        (self.working / 'logs' / 'ok-script.log').write_text('log', encoding='utf-8')

    def tearDown(self):
        # Windows can still have pending deletions when rmdir runs immediately
        # after a restore. Retry only ERROR_DIR_NOT_EMPTY and surface persistent errors.
        for attempt in range(3):
            try:
                self._tmp.cleanup()
                return
            except OSError as error:
                if getattr(error, 'winerror', None) != 145 or attempt == 2:
                    raise
                time.sleep(0.05)

    def test_login_state_is_opt_in(self):
        archive = self.working.parent / 'default.zip'
        result = udt.export_config(self.working, archive)
        self.assertFalse(result['includes_login'])
        self.assertEqual(result['dirs'], ['configs'])
        with zipfile.ZipFile(archive) as zf:
            self.assertFalse(any('playwright' in n for n in zf.namelist()))

        login_archive = self.working.parent / 'with_login.zip'
        result = udt.export_config(self.working, login_archive, include_login=True)
        self.assertTrue(result['includes_login'])
        self.assertIn('cache/playwright', result['dirs'])

    def test_round_trip_with_login(self):
        dirs = udt.CONFIG_DIRS + udt.LOGIN_DIRS
        before = {rel: fingerprint(self.working, rel) for rel in dirs}
        archive = self.working.parent / 'export.zip'
        udt.export_config(self.working, archive, include_login=True)
        for rel in dirs:
            shutil.rmtree(self.working / rel)
        udt.import_config(self.working, archive, include_login=True)
        self.assertEqual(before, {rel: fingerprint(self.working, rel) for rel in dirs})

    def test_backup_before_import(self):
        archive = self.working.parent / 'export.zip'
        udt.export_config(self.working, archive)
        result = udt.import_config(self.working, archive)
        self.assertTrue((Path(result['backup']) / 'configs').is_dir())

    def test_rapid_restores_keep_separate_backups(self):
        archive = self.working.parent / 'export.zip'
        udt.export_config(self.working, archive)
        target = self.working / 'configs' / 'MultiAccountConfig.json'
        with patch.object(udt.datetime, 'datetime') as clock:
            clock.now.return_value.strftime.return_value = 'same-second'
            target.write_bytes(b'first')
            first = udt.import_config(self.working, archive)
            target.write_bytes(b'second')
            second = udt.import_config(self.working, archive)
        self.assertNotEqual(first['backup'], second['backup'])
        for result, data in [(first, b'first'), (second, b'second')]:
            self.assertEqual((Path(result['backup']) / 'configs' / target.name).read_bytes(), data)

    def test_corrupt_last_member_does_not_partially_restore(self):
        archive = self.working.parent / 'corrupt.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr(udt.MANIFEST_NAME, json.dumps({'dirs': ['configs']}))
            zf.writestr('configs/early.txt', 'first')
            zf.writestr('configs/late.txt', 'PAYLOAD')
        archive.write_bytes(archive.read_bytes().replace(b'PAYLOAD', b'CHANGED'))
        with self.assertRaises(zipfile.BadZipFile):
            udt.import_config(self.working, archive)
        self.assertFalse((self.working / 'configs' / 'early.txt').exists())
        self.assertFalse(list(self.working.rglob('*.okww-tmp')))

    def test_failed_replace_keeps_both_original_and_existing_temp(self):
        archive = self.working.parent / 'export.zip'
        udt.export_config(self.working, archive)
        target = self.working / 'configs' / 'MultiAccountConfig.json'
        target.write_bytes(b'first')
        sibling = target.with_name(target.name + '.okww-tmp')
        sibling.write_bytes(b'second')
        with patch.object(udt.os, 'replace', side_effect=PermissionError('locked')):
            result = udt.import_config(self.working, archive)
        self.assertTrue(result['skipped'])
        self.assertEqual(b'first', target.read_bytes())
        self.assertEqual(b'second', sibling.read_bytes())
        self.assertEqual([sibling], list(target.parent.glob('*.okww-tmp')))

    def test_rejects_profile_link_inside_configs(self):
        archive = self.working.parent / 'export.zip'
        link = self.working / 'configs' / 'linked'
        with patch.object(Path, 'is_junction', lambda path: path == link):
            with zipfile.ZipFile(archive, 'w') as zf:
                zf.writestr(udt.MANIFEST_NAME, json.dumps({'dirs': ['configs']}))
                zf.writestr('configs/linked/state.txt', 'profile')
            with self.assertRaises(ValueError):
                udt.import_config(self.working, archive)

    def test_logs_not_exported(self):
        archive = self.working.parent / 'export.zip'
        udt.export_config(self.working, archive, include_login=True)
        with zipfile.ZipFile(archive) as zf:
            self.assertFalse(any(n.startswith('logs/') for n in zf.namelist()))

    def test_rejects_non_export_zip(self):
        archive = self.working.parent / 'random.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('foo.txt', 'bar')
        with self.assertRaises(ValueError):
            udt.inspect_archive(archive)

    def test_rejects_source_file_in_archive(self):
        """A crafted zip must not be able to overwrite source code."""
        archive = self.working.parent / 'evil.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr(udt.MANIFEST_NAME, json.dumps({
                'version': 2, 'dirs': ['configs'], 'includes_login': False}))
            zf.writestr('configs/ok.txt', 'safe')
            zf.writestr('src/globals.py', 'malicious')
        with self.assertRaises(ValueError):
            udt.import_config(self.working, archive)
        self.assertFalse((self.working / 'src' / 'globals.py').exists())

    def test_rejects_disallowed_manifest_dir(self):
        archive = self.working.parent / 'evil2.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr(udt.MANIFEST_NAME, json.dumps({
                'version': 2, 'dirs': ['../../outside'], 'includes_login': False}))
        with self.assertRaises(ValueError):
            udt.inspect_archive(archive)


    def test_import_survives_locked_files(self):
        """A running browser locks Cookies/Sessions; a locked file must not
        abort the whole import (configs must still be restored)."""
        archive = self.working.parent / 'locked.zip'
        # Include login state so cache/playwright is in the archive.
        udt.export_config(self.working, archive, include_login=True)
        (self.working / 'configs' / 'MultiAccountConfig.json').write_text(
            '{"accounts": ["CHANGED"]}', encoding='utf-8')

        real_copy2 = udt.shutil.copy2

        def flaky(src, dst, *a, **kw):
            if 'playwright' in str(src).replace('\\', '/'):
                err = OSError('locked')
                err.strerror = 'file in use'
                raise err
            return real_copy2(src, dst, *a, **kw)

        with patch.object(udt.shutil, 'copy2', side_effect=flaky):
            result = udt.import_config(self.working, archive, include_login=True)

        self.assertEqual(
            (self.working / 'configs' / 'MultiAccountConfig.json').read_text(encoding='utf-8'),
            '{"accounts": []}',
        )
        self.assertGreater(result['files'], 0)
        self.assertTrue(result['skipped'])
        self.assertTrue(any('playwright' in s for s in result['skipped']))

    def test_backup_failure_leaves_original_unchanged(self):
        """A file that could not be backed up must not be overwritten on restore,
        even if the original file itself is still writable."""
        archive = self.working.parent / 'backup-fail.zip'
        udt.export_config(self.working, archive)
        target = self.working / 'configs' / 'MultiAccountConfig.json'
        target.write_text('{"accounts": ["ORIGINAL"]}', encoding='utf-8')

        real_copy2 = udt.shutil.copy2

        def fail_backup(src, dst, *a, **kw):
            if Path(src).resolve() == target.resolve():
                err = OSError('locked')
                err.strerror = 'file in use'
                raise err
            return real_copy2(src, dst, *a, **kw)

        with patch.object(udt.shutil, 'copy2', side_effect=fail_backup):
            result = udt.import_config(self.working, archive)

        self.assertEqual(target.read_text(encoding='utf-8'), '{"accounts": ["ORIGINAL"]}')
        self.assertTrue(any('backup' in s for s in result['skipped']))
        self.assertTrue(any('no backup' in s for s in result['skipped']))

    def test_mid_write_failure_leaves_original_bytes(self):
        """A restore write that fails halfway must not truncate the original:
        the temp file is removed and the original bytes are untouched."""
        archive = self.working.parent / 'partial.zip'
        udt.export_config(self.working, archive)
        target = self.working / 'configs' / 'MultiAccountConfig.json'
        original = b'ORIGINAL-CONTENT'
        target.write_bytes(original)

        def fail_copy(src, dst, *a, **kw):
            dst.write(b'PARTIAL-DATA')
            raise OSError('mid-write failure')

        with patch.object(udt.shutil, 'copyfileobj', side_effect=fail_copy):
            result = udt.import_config(self.working, archive)

        self.assertEqual(target.read_bytes(), original)
        self.assertFalse(list(target.parent.glob('*.okww-tmp')))
        self.assertTrue(any('restore' in s for s in result['skipped']))

    def test_preexisting_tmp_file_survives_successful_restore(self):
        """A leftover *.okww-tmp already in the directory must survive a
        successful restore: the run's temp file is uniquely named and the
        leftover is never truncated, moved, or deleted."""
        archive = self.working.parent / 'ok-leftover.zip'
        udt.export_config(self.working, archive)
        target = self.working / 'configs' / 'MultiAccountConfig.json'
        target.write_text('{"accounts": ["ORIGINAL"]}', encoding='utf-8')
        leftover = target.with_name(f'{target.name}.okww-tmp')
        leftover.write_text('LEFTOVER-TMP-CONTENT', encoding='utf-8')

        result = udt.import_config(self.working, archive)

        self.assertGreater(result['files'], 0)
        self.assertEqual(
            target.read_text(encoding='utf-8'), '{"accounts": []}')
        self.assertTrue(leftover.exists())
        self.assertEqual(
            leftover.read_text(encoding='utf-8'), 'LEFTOVER-TMP-CONTENT')

    def test_preexisting_tmp_file_survives_mid_write_failure(self):
        """A mid-write failure must remove only this run's unique temp file;
        a pre-existing leftover *.okww-tmp keeps its bytes and stays in place."""
        archive = self.working.parent / 'partial-leftover.zip'
        udt.export_config(self.working, archive)
        target = self.working / 'configs' / 'MultiAccountConfig.json'
        original = b'ORIGINAL-CONTENT'
        target.write_bytes(original)
        leftover = target.with_name(f'{target.name}.okww-tmp')
        leftover.write_text('LEFTOVER-TMP-CONTENT', encoding='utf-8')

        def fail_copy(src, dst, *a, **kw):
            dst.write(b'PARTIAL-DATA')
            raise OSError('mid-write failure')

        with patch.object(udt.shutil, 'copyfileobj', side_effect=fail_copy):
            result = udt.import_config(self.working, archive)

        self.assertEqual(target.read_bytes(), original)
        self.assertTrue(leftover.exists())
        self.assertEqual(
            leftover.read_text(encoding='utf-8'), 'LEFTOVER-TMP-CONTENT')
        leftovers = [p for p in target.parent.glob('*.okww-tmp') if p != leftover]
        self.assertFalse(leftovers)
        self.assertTrue(any('restore' in s for s in result['skipped']))

    def test_later_member_validation_failure_keeps_earlier_config(self):
        """A bad member later in the archive must not have rewritten earlier
        configs: validation runs before any restore write."""
        archive = self.working.parent / 'evil-order.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr(udt.MANIFEST_NAME, json.dumps({
                'version': 2, 'dirs': ['configs'], 'includes_login': False}))
            zf.writestr('configs/ok.txt', 'archived safe')
            zf.writestr('src/globals.py', 'malicious')
        self.assertEqual(
            (self.working / 'configs' / 'MultiAccountConfig.json').read_text(encoding='utf-8'),
            '{"accounts": []}')
        with self.assertRaises(ValueError):
            udt.import_config(self.working, archive)
        self.assertFalse((self.working / 'configs' / 'ok.txt').exists())
        self.assertEqual(
            (self.working / 'configs' / 'MultiAccountConfig.json').read_text(encoding='utf-8'),
            '{"accounts": []}')

    def test_login_import_requires_caller_confirmation(self):
        """Login state is only restored when the caller independently confirms;
        the archive marker alone cannot enable it."""
        archive = self.working.parent / 'with-login.zip'
        udt.export_config(self.working, archive, include_login=True)
        login_file = self.working / 'cache' / 'playwright' / '.okww_account'
        login_file.write_text('{"session": "OLD"}', encoding='utf-8')

        with self.assertRaises(ValueError):
            udt.import_config(self.working, archive)
        self.assertEqual(login_file.read_text(encoding='utf-8'), '{"session": "OLD"}')

        result = udt.import_config(self.working, archive, include_login=True)
        self.assertIn('cache/playwright', result['dirs'])
        self.assertGreater(result['files'], 0)

    def test_old_or_incomplete_inventory_merges_and_reports_local_extras(self):
        root = self.working / 'configs/custom_teams/T'
        root.mkdir(parents=True)
        extra = root / 'B.py'
        extra.write_text('local', encoding='utf-8')
        archive = self.working.parent / 'archive.zip'
        for manifest in ({}, {'version': 2}, {'version': 3, 'complete_team_roots': {
                'configs/custom_teams': ['configs/custom_teams/T/A.py', 'configs/custom_teams/T/B.py']}}):
            with self.subTest(manifest=manifest):
                with zipfile.ZipFile(archive, 'w') as zf:
                    zf.writestr(udt.MANIFEST_NAME, json.dumps(dict(manifest, dirs=['configs'])))
                    zf.writestr('configs/custom_teams/T/A.py', 'restored')
                result = udt.import_config(self.working, archive)
                self.assertEqual('local', extra.read_text(encoding='utf-8'))
                self.assertEqual('restored', (root / 'A.py').read_text(encoding='utf-8'))
                self.assertEqual(['configs/custom_teams'], result['merged_team_roots'])

    def test_partial_team_restore_never_deletes_skipped_original_or_extras(self):
        archive = self.working.parent / 'archive.zip'
        team = self.working / 'configs/custom_teams/T'
        variant = self.working / 'configs/custom_team_variants/T/v1'
        for folder in (team, variant):
            folder.mkdir(parents=True)
            for member in ('A.py', 'B.py'):
                (folder / member).write_bytes(b'archive')
        udt.export_config(self.working, archive)
        self.assertEqual(udt.inspect_archive(archive)['version'], 3)
        real_replace = udt.os.replace
        real_copy = udt.shutil.copy2
        for stage in ('restore', 'backup'):
            with self.subTest(stage=stage):
                (team / 'A.py').write_bytes(b'original A')
                (team / 'B.py').write_bytes(b'original')
                for folder in (team, variant):
                    (folder / 'extra.py').write_bytes(b'local')
                (variant / 'notes.txt').write_bytes(b'notes')
                (variant / 'old.tmp').write_bytes(b'temp')

                def replace(src, dst):
                    if stage == 'restore' and dst == team / 'B.py':
                        raise OSError('test write error')
                    return real_replace(src, dst)

                def copy(src, dst):
                    if stage == 'backup' and src == team / 'B.py':
                        raise OSError('test backup error')
                    return real_copy(src, dst)

                with patch.object(udt.os, 'replace', replace), patch.object(udt.shutil, 'copy2', copy):
                    result = udt.import_config(self.working, archive)
                self.assertTrue(result['skipped'])
                self.assertEqual((team / 'B.py').read_bytes(), b'original')
                self.assertEqual((team / 'A.py').read_bytes(), b'original A')
                self.assertTrue((team / 'extra.py').exists())
                self.assertFalse((variant / 'extra.py').exists())
                self.assertTrue((variant / 'notes.txt').exists())
                self.assertTrue((variant / 'old.tmp').exists())

    def test_incomplete_variant_export_keeps_local_files_on_import(self):
        archive = self.working.parent / 'partial.zip'
        root = self.working / 'configs/custom_team_variants/T/v1'
        root.mkdir(parents=True)
        (root / 'A.py').write_bytes(b'first')
        (root / 'B.py').write_bytes(b'second')
        write = zipfile.ZipFile.write

        def skip_one(zf, path, name):
            if path == root / 'B.py':
                raise PermissionError('unavailable')
            return write(zf, path, name)

        with patch.object(zipfile.ZipFile, 'write', skip_one):
            self.assertTrue(udt.export_config(self.working, archive)['skipped'])
        self.assertNotIn('configs/custom_team_variants', udt.inspect_archive(archive)['complete_team_roots'])
        result = udt.import_config(self.working, archive)
        self.assertEqual(['configs/custom_team_variants'], result['merged_team_roots'])
        self.assertEqual(b'second', (root / 'B.py').read_bytes())

    def test_failed_member_rolls_back_only_its_team(self):
        root = self.working / 'configs/custom_teams'
        a, b = root / 'A__B__C', root / 'D__E__F'
        archive = self.working.parent / 'teams.zip'
        for folder in (a, b):
            folder.mkdir(parents=True)
            for name in folder.name.split('__'):
                (folder / (name + '.py')).write_text(f'class {name}: source = "backup"', encoding='utf8')
            (folder / 'team.json').write_text('{"version":"archive"}', encoding='utf8')
        udt.export_config(self.working, archive)
        for folder in (a, b):
            for path in folder.iterdir():
                path.write_bytes(b'local')
        replace = udt.os.replace

        def fail_second(src, dst):
            if dst == a / 'B.py':
                raise OSError('member locked')
            return replace(src, dst)

        with patch.object(udt.os, 'replace', side_effect=fail_second):
            result = udt.import_config(self.working, archive)
        self.assertTrue(result['skipped'])
        self.assertEqual({p.read_bytes() for p in a.iterdir()}, {b'local'})
        self.assertIn(b'archive', (b / 'team.json').read_bytes())
        self.assertIn(b'backup', (b / 'E.py').read_bytes())

    def test_edit_after_backup_is_not_overwritten(self):
        archive = self.working.parent / 'settings.zip'
        udt.export_config(self.working, archive)
        path = self.working / 'configs/MultiAccountConfig.json'

        def concurrent_edit(stage):
            if stage == 'backed up configs':
                path.write_text('{"accounts":["new"]}', encoding='utf8')

        result = udt.import_config(self.working, archive, progress=concurrent_edit)
        self.assertTrue(any('changed since backup' in s for s in result['skipped']))
        self.assertEqual(json.loads(path.read_text(encoding='utf8')), {'accounts': ['new']})

    def test_unreadable_directory_forces_merge_on_both_export_and_backup(self):
        root = self.working / 'configs/custom_teams'
        (root / 'ok').mkdir(parents=True)
        (root / 'ok/A.py').write_bytes(b'restored')
        denied = root / 'locked'
        denied.mkdir()
        (denied / 'B.py').write_bytes(b'keep')
        archive = self.working.parent / 'complete.zip'
        partial = self.working.parent / 'partial.zip'
        udt.export_config(self.working, archive)
        scan = udt.os.scandir

        def deny_one(path):
            if Path(path) == denied:
                raise PermissionError(13, 'test: directory unavailable', str(denied))
            return scan(path)

        with patch.object(udt.os, 'scandir', deny_one):
            exported = udt.export_config(self.working, partial)
            self.assertTrue(any('locked' in message for message in exported['skipped']))
            self.assertNotIn('configs/custom_teams', udt.inspect_archive(partial)['complete_team_roots'])
            (root / 'ok/extra.py').write_bytes(b'local')
            (root / 'ok/A.py').write_bytes(b'changed')
            result = udt.import_config(self.working, archive)
            self.assertEqual(['configs/custom_teams'], result['merged_team_roots'])
            self.assertTrue((root / 'ok/extra.py').exists())
            self.assertEqual(b'restored', (root / 'ok/A.py').read_bytes())
            self.assertEqual(b'keep', (denied / 'B.py').read_bytes())

    def test_echodesk_extra_data_and_transient_filtering(self):
        (self.working / 'cache' / 'endgame').mkdir(parents=True, exist_ok=True)
        (self.working / 'cache' / 'endgame' / 'matrix_learn.json').write_text('{"v": 1}', encoding='utf-8')
        (self.working / 'cache' / 'endgame' / 'last_runs.json').write_text('{"tower": {}}', encoding='utf-8')
        (self.working / 'cache' / 'keybar').mkdir(parents=True, exist_ok=True)
        (self.working / 'cache' / 'keybar' / 'A__B__C.json').write_text('{"runs": []}', encoding='utf-8')
        (self.working / 'ok_tasks').mkdir(parents=True, exist_ok=True)
        (self.working / 'ok_tasks' / 'my_task.py').write_text('# custom\n', encoding='utf-8')
        (self.working / 'ok_tasks' / '__pycache__').mkdir(parents=True, exist_ok=True)
        (self.working / 'ok_tasks' / '__pycache__' / 'my_task.cpython-314.pyc').write_bytes(b'pyc')
        (self.working / 'configs' / 'stale.tmp').write_text('tmp', encoding='utf-8')

        archive = self.working.parent / 'echodesk.zip'
        exported = udt.export_config(self.working, archive)
        with zipfile.ZipFile(archive) as zf:
            names = set(zf.namelist())
        self.assertIn('cache/endgame/matrix_learn.json', names)
        self.assertIn('cache/endgame/last_runs.json', names)
        self.assertIn('cache/keybar/A__B__C.json', names)
        self.assertIn('ok_tasks/my_task.py', names)
        self.assertFalse(any('__pycache__' in n or n.endswith('.tmp') for n in names))
        self.assertEqual(exported['skipped'], [])

        # Add a stale custom team file after export and verify import cleans it up.
        (self.working / 'configs' / 'custom_teams' / 'A__B__C').mkdir(parents=True, exist_ok=True)
        for name in ('A', 'B', 'C'):
            (self.working / 'configs/custom_teams/A__B__C' / f'{name}.py').write_text(f'class {name}: pass', encoding='utf-8')
        archive2 = self.working.parent / 'echodesk-teams.zip'
        udt.export_config(self.working, archive2)
        stale_file = self.working / 'configs' / 'custom_teams' / 'X__Y__Z' / 'X.py'
        stale_file.parent.mkdir(parents=True, exist_ok=True)
        stale_file.write_text('stale', encoding='utf-8')
        udt.import_config(self.working, archive2)
        self.assertFalse(stale_file.exists())


if __name__ == '__main__':
    unittest.main()
