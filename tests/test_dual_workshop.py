"""Offline checks for manual workshop results, archives and endgame eligibility."""

import io
import json
import os
import stat
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

from tests.helpers.team_temp import TeamTempDirectory
from ok.util.config import Config
from src import user_data_transfer
from src.char import CustomCharLoader as loader, Workshop as workshop
from src.char.TeamDetails import WEAPON_ANY
from src.char.WorkshopSource import COCO, WWLIBRARY, WWLIBRARY_BASE_URL, save_settings
from src.coco import team_variants as variants
from src.coco.endgame import axis_catalog as catalog, planner, team_code


TEAM = ('Hsin', 'Lily', 'Suoming')
NAME = '_'.join(TEAM)


def code(filename='team.zip', **extra):
    return dict(name=NAME, author='Author', version='2.4.10', members=list(reversed(TEAM)),
                filename=filename, downloadUrl=f'codes/{filename}', description='Rotation notes') | extra


def payload(*codes):
    return json.dumps({'teams': [{'members': list(TEAM), 'codes': list(codes)}] if codes else []}).encode()


def archive(mark='A', **extra):
    # A module-level exception proves that inspection and browsing never execute an archive.
    manifest = dict(name=NAME, author='Author', version='2.4.10', team=', '.join(TEAM),
                    description='Rotation notes') | extra
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as z:
        z.writestr('team.json', json.dumps(manifest))
        for name in TEAM:
            z.writestr(f'{name}.py', f"raise RuntimeError('not executable')\nclass {name}:\n    value = '{mark}'\n")
    return stream.getvalue()


class WorkshopCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TeamTempDirectory()))
        self.working = self.root / 'working'
        self.working.mkdir()
        self.enterContext(patch.object(Config, 'config_folder', str(self.working / 'configs')))
        self.primary, self.secondary = workshop.workshop_sources(TEAM)
        cache_path = catalog._workshop_cache_path
        self.enterContext(patch.object(catalog, '_workshop_cache_path',
                                       lambda settings=None: self.root / cache_path(settings).name))
        self.addCleanup(loader.clear_team_char_cache)

    def query(self, request, *codes):
        with patch.object(workshop, '_urlopen_bytes', return_value=payload(*codes)):
            return workshop.fetch_workshop_source(request)

    def package(self, source, mark, filename='team.zip'):
        [item] = self.query(source, code(filename)).codes
        with patch.object(workshop, '_urlopen_bytes', return_value=archive(mark)):
            return workshop.download_workshop_archive(item)


class SourceTest(WorkshopCase):
    def test_versions_group_without_hiding_same_source_packages(self):
        rows = [code('zero.zip'), code('two_2.4.9.zip')]
        first, second = (self.query(request, *rows) for request in (self.primary, self.secondary))
        second.codes[0]['members'].reverse()
        [group] = workshop.group_workshop_codes(first.codes + second.codes)
        self.assertEqual(len(group), 4)
        self.assertEqual(len({x['package_id'] for x in group}), 4)
        self.assertEqual({x['version'] for x in group}, {'2.4.10'})
        for field in ('author', 'version'):
            self.assertEqual(len(workshop.group_workshop_codes([dict(c, **{field: ''}) for c in group])), 4)

    def test_metadata_and_slot_order(self):
        details = dict(scenes=['tower'], members=[dict(char=name, chain=0, weapon=WEAPON_ANY) for name in TEAM],
                       notes='notes')
        [old] = self.query(self.primary, code(details=details)).codes
        self.assertEqual(old['scene_ids'], ['tower'])
        self.assertEqual(old['details']['members'], details['members'])
        desc = '【场景】矩阵、海墟上半\n【难度】高容错\n\n【说明】\nShort opener'
        [new] = self.query(self.secondary, code(scenes=['矩阵', '海墟上半', '海墟下半'],
                                                difficulty='高容错', description=desc)).codes
        self.assertEqual((new['title'], new['scene_ids'], new['description']), ('Short opener', ['matrix', 'wastes'], desc))
        self.assertEqual(new['difficulty'], '高容错')
        self.assertEqual(catalog.workshop_entries([new], overrides={}), [])

    def test_independent_out_of_order_results_and_caches(self):
        slow = Event()

        def fetch(url, **_):
            if url.startswith(WWLIBRARY_BASE_URL):
                self.assertTrue(slow.wait(3))
                return payload(code('secondary.zip'))
            return payload(code('primary.zip'))

        with patch.object(workshop, '_urlopen_bytes', side_effect=fetch), ThreadPoolExecutor(2) as pool:
            late = pool.submit(workshop.fetch_workshop_source, self.secondary)
            early = pool.submit(workshop.fetch_workshop_source, self.primary).result(timeout=2)
            self.assertFalse(late.done())
            slow.set()
            self.assertEqual(late.result().status, 'online')
        self.assertEqual(early.codes[0]['source'], COCO)
        self.assertEqual(catalog.load_cached_workshop_codes()[0]['filename'], 'primary.zip')
        for request, filename in [(self.primary, 'primary.zip'), (self.secondary, 'secondary.zip')]:
            for problem in [TimeoutError(), b'{bad', b'{"teams":[null]}']:
                with patch.object(workshop, '_urlopen_bytes', side_effect=[problem]):
                    result = workshop.fetch_workshop_source(request)
                self.assertEqual(result.status, 'cached')
                self.assertGreater(result.cached_at, 0)
                self.assertEqual(result.codes[0]['filename'], filename)

    def test_empty_response_is_distinct_from_offline_and_from_filtering(self):
        self.assertEqual(self.query(self.primary).status, 'online')
        with patch.object(workshop, '_urlopen_bytes', side_effect=TimeoutError()):
            cached = workshop.fetch_workshop_source(self.primary)
            missing = workshop.fetch_workshop_source(self.secondary)
        self.assertEqual((cached.status, cached.codes), ('cached', []))
        self.assertEqual((missing.status, missing.codes), ('error', []))
        [other] = self.query(self.primary, code(members=['Hiyuki', 'Lucilla', 'Suisui'])).codes
        self.assertFalse(workshop.matches_workshop_team(other, workshop.workshop_team_members(TEAM)))

    def test_late_previous_response_cannot_replace_newer_cache(self):
        ready, release = Event(), Event()

        def fetch(*_, **__):
            if not ready.is_set():
                ready.set()
                self.assertTrue(release.wait(3))
                return payload(code('older.zip'))
            return payload(code('new.zip'))

        with patch.object(workshop, '_urlopen_bytes', side_effect=fetch), ThreadPoolExecutor(2) as pool:
            older = pool.submit(workshop.fetch_workshop_source, self.primary)
            self.assertTrue(ready.wait(2))
            workshop.fetch_workshop_source(self.primary)
            release.set()
            older.result(3)
        self.assertEqual(workshop.cached_workshop_source(self.primary).codes[0]['filename'], 'new.zip')

    def test_original_url_is_pinned_and_archive_cannot_forge_its_origin(self):
        [item] = self.query(self.primary, code(source=WWLIBRARY)).codes
        save_settings({'base_url': 'https://example.org/other'})
        with patch.object(workshop, '_urlopen_bytes', return_value=archive(workshop_source=WWLIBRARY)) as fetch:
            info = workshop.download_workshop_archive(item)
        self.assertEqual(fetch.call_args.args[0], self.primary.base_url + '/codes/team.zip')
        self.assertEqual(info['manifest']['workshop_source'], COCO)
        self.assertEqual(workshop.workshop_sources()[0].base_url, 'https://example.org/other')
        self.assertNotIn('workshop_source', loader.inspect_team_archive(archive(workshop_source=WWLIBRARY))['manifest'])

    def test_download_rejects_wrong_team_name_author_or_version(self):
        [item] = self.query(self.secondary, code()).codes
        for field in ['version', 'author', 'name', 'members']:
            value = ['Hiyuki', 'Lucilla', 'Suisui'] if field == 'members' else 'different'
            with self.subTest(field=field), patch.object(workshop, '_urlopen_bytes', return_value=archive()):
                with self.assertRaises(ValueError):
                    workshop.download_workshop_archive(dict(item, **{field: value}))

    def test_package_digests_use_downloaded_code_and_survive_saved_edits(self):
        data = archive(workshop_digests={'Hsin': 'forged'})
        self.assertNotIn('workshop_digests', loader.inspect_team_archive(data)['manifest'])
        [item] = self.query(self.secondary, code()).codes
        with patch.object(workshop, '_urlopen_bytes', return_value=data):
            info = workshop.download_workshop_archive(item)
        digests = {name: loader.code_digest(text) for name, text in info['codes'].items()}
        self.assertEqual(info['manifest']['workshop_digests'], digests)
        variants.import_active_team_variant(info)
        before = loader.read_team_manifest(TEAM)
        folder = loader.get_custom_team_folder(TEAM)
        for filename in ('Hsin.py', 'Hsin.import.py'):
            (folder / filename).write_text('class Hsin: pass', encoding='utf-8')
        saved = loader.read_team_manifest(TEAM)
        self.assertEqual(saved['workshop_digests'], before['workshop_digests'])
        self.assertNotEqual(saved['workshop_digests']['Hsin'], loader.code_digest(loader.read_team_char_code(TEAM, 'Hsin')))


class ActivationTest(WorkshopCase):
    def all_versions(self):
        return variants.list_team_variants(TEAM, include_pending=True)

    @unittest.skipUnless(os.name == 'nt', 'Windows directory attributes')
    def test_readonly_folders_can_switch_repeatedly(self):
        variants.import_active_team_variant(self.package(self.primary, 'A'))
        variants.store_team_variant(self.package(self.primary, 'B'))
        live = loader.get_custom_team_folder(TEAM)
        [(saved, _)] = self.all_versions()
        for folder in (live, variants.get_variant_folder(TEAM, saved)):
            folder.chmod(stat.S_IREAD)
        try:
            for expected in ('B', 'A', 'B'):
                [(saved, _)] = self.all_versions()
                variants.activate_team_variant(TEAM, saved)
                self.assertIn(f"value = '{expected}'", loader.read_team_char_code(TEAM, 'Hsin'))
        finally:
            live.chmod(stat.S_IWRITE)
            for key, _ in self.all_versions():
                variants.get_variant_folder(TEAM, key).chmod(stat.S_IWRITE)

    def test_secondary_identity_tracks_the_selected_import_in_builtin_mode(self):
        variants.import_active_team_variant(self.package(self.secondary, 'B'))
        [before] = catalog.local_entries()
        loader.switch_team_code_mode(TEAM, loader.TEAM_CODE_MODE_BUILTIN)
        [axis] = catalog.local_entries()
        self.assertFalse(axis.is_live)
        self.assertEqual(axis.local_workshop_id, before.local_workshop_id)
        self.assertTrue(team_code.code_tag(axis))
        (Path(axis.local_folder) / 'Hsin.import.py').write_text('class Hsin: pass', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'changed'):
            team_code.prepare_team_code([axis])

    def test_first_activation_stashing_and_return_preserve_exact_package(self):
        a = self.package(self.primary, 'A')
        b = self.package(self.secondary, 'B')
        c = self.package(self.secondary, 'C')
        variants.import_active_team_variant(a)
        self.assertTrue(variants.store_team_variant(b))
        self.assertTrue(variants.store_team_variant(c))
        self.assertFalse(variants.store_team_variant(b))
        self.assertEqual(len(self.all_versions()), 2)
        self.assertEqual(variants.list_team_variants(TEAM), [])
        [original] = catalog.local_entries()
        self.assertTrue(original.is_live)
        variants.import_active_team_variant(b)
        entries = catalog.local_entries()
        self.assertEqual(len(entries), 2)
        active = next(entry for entry in entries if entry.is_live)
        self.assertEqual(active.workshop_source, WWLIBRARY)
        chosen = planner.axis_id(active)
        self.assertNotEqual(chosen, planner.axis_id(original))
        self.assertIsNone(planner._find_axis([planner.Candidate(active)], planner.axis_id(original)))
        with self.assertRaisesRegex(ValueError, 'changed'):
            team_code.prepare_team_code([original])
        [saved] = variants.list_team_variants(TEAM)
        variants.activate_team_variant(TEAM, saved[0])
        self.assertFalse(variants.store_team_variant(b))
        self.assertEqual(len(self.all_versions()), 2)
        entries = catalog.local_entries()
        self.assertEqual(len(entries), 2)
        selected = planner._find_axis([planner.Candidate(e) for e in entries], chosen)
        self.assertFalse(selected.entry.is_live)
        self.assertEqual(selected.entry.workshop_source, WWLIBRARY)
        self.assertEqual(len(planner._newest_versions([planner.Candidate(e) for e in entries])), 2)
        with self.assertRaisesRegex(ValueError, 'changed'):
            team_code.prepare_team_code([active])
        (Path(selected.entry.local_folder) / 'Hsin.py').write_text('class Hsin: pass', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'changed'):
            team_code.prepare_team_code([selected.entry])

    def test_first_save_no_live_team_and_failed_activation(self):
        b = self.package(self.secondary, 'B')
        variants.store_team_variant(b)
        self.assertEqual(variants.list_variant_teams(), [TEAM])
        self.assertEqual(catalog.local_entries(), [])
        [(pending, _)] = self.all_versions()
        self.assertTrue(variants.is_pending_variant(pending))
        with patch.object(Path, 'rename', side_effect=OSError('locked')), self.assertRaises(OSError):
            variants.activate_team_variant(TEAM, pending)
        self.assertEqual(catalog.local_entries(), [])
        self.assertFalse(variants.import_active_team_variant(b))
        self.assertEqual(len(catalog.local_entries()), 1)
        self.assertEqual(self.all_versions(), [])

    def test_rename_failure_restores_active_version_without_approving_the_pending_one(self):
        variants.import_active_team_variant(self.package(self.primary, 'A'))
        b = self.package(self.secondary, 'B')
        variants.store_team_variant(b)
        waiting = self.all_versions()
        pending = variants.get_variant_folder(TEAM, waiting[0][0])
        before = loader.read_team_char_code(TEAM, 'Hsin')
        rename = Path.rename

        def fail_activation(folder, target):
            if folder == pending:
                raise OSError('locked')
            return rename(folder, target)

        with patch.object(Path, 'rename', fail_activation), self.assertRaises(OSError):
            variants.import_active_team_variant(b)
        self.assertEqual(loader.read_team_char_code(TEAM, 'Hsin'), before)
        self.assertEqual(self.all_versions(), waiting)
        self.assertEqual(variants.list_team_variants(TEAM), [])

    def test_same_source_name_different_code_keeps_both_manual_choices(self):
        for mark in ('A', 'B'):
            variants.import_active_team_variant(self.package(self.secondary, mark))
        entries = catalog.local_entries()
        self.assertEqual(len({planner.axis_id(e) for e in entries}), 2)
        self.assertEqual(len(planner._newest_versions([planner.Candidate(e) for e in entries], by_title=True)), 2)
        [remote] = catalog.workshop_entries([code()], overrides={})
        merged = catalog.merge_local_into_workshop([remote], entries)
        self.assertEqual(len(merged), 3)
        self.assertIsNone(merged[0].local_folder)
        with patch.object(catalog, 'workshop_details') as lookup:
            self.assertIsNone(catalog.manifest_details(TEAM, loader.read_team_manifest(TEAM)))
        lookup.assert_not_called()

    def test_old_unmarked_variant_stays_eligible_after_restore(self):
        archive_path = self.root / 'old.zip'
        key = loader.get_team_key(TEAM)
        with zipfile.ZipFile(archive_path, 'w') as z:
            z.writestr(user_data_transfer.MANIFEST_NAME, json.dumps({'version': 2, 'dirs': ['configs']}))
            with zipfile.ZipFile(io.BytesIO(archive())) as files:
                for name in files.namelist():
                    z.writestr(f'configs/custom_team_variants/{key}/{"b" * 32}/{name}', files.read(name))
        user_data_transfer.import_config(self.working, archive_path)
        [saved] = catalog.local_entries()
        self.assertEqual(saved.variant_id, 'b' * 32)
        self.assertEqual(saved.local_workshop_id, '')
        self.assertTrue(planner.axis_id(saved).startswith('code|'))

    def test_coco_never_reuses_pending_or_activated_secondary_code(self):
        b = self.package(self.secondary, 'same')
        a = self.package(self.primary, 'same')
        variants.store_team_variant(b)
        [(pending, _)] = self.all_versions()
        old_folder = variants.prepare_team_variant(a)
        self.assertNotEqual(old_folder, variants.get_variant_folder(TEAM, pending))
        variants.activate_team_variant(TEAM, pending)
        self.assertEqual(variants.prepare_team_variant(a), old_folder)

    def test_secondary_remote_never_downloads_from_an_endgame_plan(self):
        [secondary] = self.query(self.secondary, code()).codes
        candidate = catalog.AxisEntry(TEAM, catalog.SOURCE_WORKSHOP, catalog.KIND_NORMAL, code=secondary)
        with patch.object(workshop, 'download_workshop_archive') as fetch:
            self.assertEqual(team_code.code_status(candidate), team_code.CODE_MISSING)
            team_code.ensure_local_copy(candidate)
            fetch.assert_not_called()

    def test_endgame_refresh_only_requests_primary_index(self):
        with patch.object(workshop, '_urlopen_bytes', return_value=payload(code())) as fetch:
            self.assertEqual(catalog.refresh_workshop_codes(), 1)
        fetch.assert_called_once_with(self.primary.base_url + '/teams.json', max_bytes=5_000_000, timeout=15)

    def test_pending_windows_unlink_retries_only_empty_directory_removal(self):
        error = OSError('pending delete')
        error.winerror = 145
        with patch.object(variants.os, 'rmdir', side_effect=[error, None]) as rmdir, \
                patch.object(variants.time, 'sleep'), patch.object(variants.shutil, 'rmtree') as scan:
            variants._retry_pending_directory(rmdir, 'variant', error)
            self.assertEqual(rmdir.call_count, 2)
            scan.assert_not_called()
            with self.assertRaises(OSError):
                variants._retry_pending_directory(rmdir, 'variant', OSError('unrelated failure'))

    def test_backup_keeps_active_and_pending_separate_even_if_manifest_is_missing(self):
        variants.import_active_team_variant(self.package(self.secondary, 'B'))
        variants.store_team_variant(self.package(self.secondary, 'C'))
        [(pending, _)] = self.all_versions()
        path = self.root / 'backup.zip'
        user_data_transfer.export_config(self.working, path)
        restored = self.root / 'restored'
        restored.mkdir()
        user_data_transfer.import_config(restored, path)
        with patch.object(Config, 'config_folder', str(restored / 'configs')):
            self.assertEqual(len(catalog.local_entries()), 1)
            self.assertEqual(self.all_versions()[0][0], pending)
            (variants.get_variant_folder(TEAM, pending) / 'team.json').unlink()
            self.assertEqual(len(catalog.local_entries()), 1)
            with self.assertRaises(ValueError):
                variants.activate_team_variant(TEAM, pending)
            variants.delete_team_variant(TEAM, pending)
            self.assertEqual(self.all_versions(), [])

    def test_invalid_variant_paths_rejected(self):
        for key in ['pending-../x', 'pending-123', 'pending-' + 'f' * 33, 'pending-' + '0' * 32 + '/other']:
            with self.assertRaises(ValueError):
                variants.get_variant_folder(TEAM, key)
