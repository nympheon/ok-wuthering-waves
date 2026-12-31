"""队伍切到「内置代码」以后内置代码又更新了(改了 src/char, 或者发版更新了这个角色):
队伍目录里切过去时写的内置代码副本旧了, 照样跑现在的内置类, 「全部切换」照常切; 只有手改过的才算对不上。

configs 指到临时目录, 不碰真实的 configs/custom_teams。「旧版内置代码」= 现在的内置代码末尾多一行注释:
切换那一刻让 read_builtin_char_code 返回它, 写进去的副本和记下的摘要就是旧版的; 之后清掉缓存(相当于重启),
内置代码就是现在的, 副本旧了。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_builtin_team_copies
"""
import json
import os
import re
import shutil
import subprocess
import sys
import types
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.helpers.team_temp import TeamTempDirectory
from ok.util.config import Config  # noqa: E402
from src.char import CustomCharLoader as loader  # noqa: E402
from src.char.CharFactory import char_dict  # noqa: E402

TEAM = ('Hsin', 'Lily', 'Suoming')
CLASSES = {info['cls'].__name__: info['cls'] for info in char_dict.values()}
BUILTIN = loader.TEAM_CODE_MODE_BUILTIN
IMPORT = loader.TEAM_CODE_MODE_IMPORT


def custom_code(class_name, mark):
    module = CLASSES[class_name].__module__
    return f"from {module} import {class_name} as _Base\n\n\nclass {class_name}(_Base):\n    MARK = '{mark}'\n"


def builtin_code(class_name):
    return loader.read_builtin_char_code(CLASSES[class_name])


def old_builtin(class_name, mark='旧版'):
    """一份以前的内置代码: 和现在的只差末尾一行注释。"""
    return builtin_code(class_name) + f"\n# {mark}内置代码\n"


@contextmanager
def builtin_code_was(codes):
    """这段时间里 codes 里的人(类名 -> 代码)的内置代码是那一份, 别人照常; 出来清缓存, 就是现在的内置代码了。"""
    real = loader.read_builtin_char_code
    with mock.patch.object(loader, 'read_builtin_char_code',
                           side_effect=lambda char_cls: codes.get(char_cls.__name__) or real(char_cls)):
        yield
    loader.clear_team_char_cache()


def history(*codes):
    """builtin_code_history.json 里只有这几份。"""
    return mock.patch.object(loader, 'builtin_code_history',
                             return_value=frozenset(loader.code_digest(code) for code in codes))


class TempTeamCase(unittest.TestCase):
    def setUp(self):
        self.temp = TeamTempDirectory()
        self.saved_folder = Config.config_folder
        Config.config_folder = self.temp.name
        loader.clear_team_char_cache()
        self.folder = Path(self.temp.name) / loader.CUSTOM_TEAM_FOLDER / loader.get_team_key(TEAM)

    def tearDown(self):
        loader.clear_team_char_cache()
        Config.config_folder = self.saved_folder
        self.temp.cleanup()

    def import_team(self):
        """导入一支三个人都是自定义代码的队(导入模式)。"""
        manifest = {'name': 'Hsin_Lily_Suoming', 'author': '楽山', 'version': '1.0', 'description': '心锁莉',
                    'team': 'Hsin, Lily, Suoming'}
        loader.import_custom_team({'manifest': manifest, 'team': TEAM,
                                   'codes': {name: custom_code(name, 'imported') for name in TEAM}})

    def switch_to_old_builtin(self, stale=TEAM):
        """切到内置代码, 切的时候 stale 里的人的内置代码还是旧版; 切完内置代码更新了, 他们的副本就旧了。"""
        with builtin_code_was({name: old_builtin(name) for name in stale}):
            loader.switch_team_code_mode(TEAM, BUILTIN)

    def write(self, name, code):
        (self.folder / f'{name}.py').write_text(code, encoding='utf-8')
        loader.clear_team_char_cache()

    def file(self, name, suffix='.py'):
        return (self.folder / f'{name}{suffix}').read_text(encoding='utf-8')

    def manifest(self):
        return json.loads((self.folder / loader.TEAM_MANIFEST_FILE).read_text(encoding='utf-8'))

    def loaded(self, name):
        return loader.load_team_char_class(CLASSES[name], TEAM)

    def marks(self):
        """三个人加载出来的类: 内置类给 'builtin', 自定义代码给 MARK; 从文件加载的旧副本两样都不是, 给 None。"""
        result = []
        for name in TEAM:
            cls = self.loaded(name)
            result.append('builtin' if cls is CLASSES[name] else getattr(cls, 'MARK', None))
        return result


class RecordCopiesTest(TempTeamCase):
    def test_switch_to_builtin_records_the_copies(self):
        self.import_team()
        loader.switch_team_code_mode(TEAM, BUILTIN)
        self.assertEqual(self.manifest()[loader.TEAM_BUILTIN_COPIES_KEY],
                         {name: loader.code_digest(builtin_code(name)) for name in TEAM})
        loader.switch_team_code_mode(TEAM, IMPORT)
        self.assertNotIn(loader.TEAM_BUILTIN_COPIES_KEY, self.manifest())

    def test_digest_ignores_line_endings(self):
        code = builtin_code('Hsin')
        self.assertEqual(loader.code_digest(code), loader.code_digest(code.replace('\n', '\r\n')))
        self.assertNotEqual(loader.code_digest(code), loader.code_digest(code + '#'))


class StaleCopyTest(TempTeamCase):
    """内置模式、副本比现在的内置代码旧(心和莉莉的内置代码切过去以后更新了)。"""

    def setUp(self):
        super().setUp()
        self.import_team()
        self.switch_to_old_builtin(stale=('Hsin', 'Lily'))

    def test_copies_are_stale(self):
        self.assertEqual(self.file('Hsin'), old_builtin('Hsin'))
        self.assertEqual(self.file('Suoming'), builtin_code('Suoming'))

    def test_runs_current_builtin(self):
        self.assertEqual(self.marks(), ['builtin'] * 3)
        self.assertEqual(loader.drifted_team_members(TEAM), [])
        self.assertFalse(loader.team_runs_custom_code(TEAM))
        # 角色代码页编辑器里显示的(也是存成导入代码时别人用的)是现在跑的内置代码
        self.assertEqual(loader.read_team_char_code(TEAM, CLASSES['Hsin']), builtin_code('Hsin'))

    def test_builtin_updated_once_more(self):
        with builtin_code_was({'Hsin': old_builtin('Hsin', '又一版')}):
            self.assertIs(self.loaded('Hsin'), CLASSES['Hsin'])
            self.assertEqual(loader.drifted_team_members(TEAM), [])

    def test_single_switch(self):
        loader.switch_team_code_mode(TEAM, IMPORT)
        self.assertEqual(self.marks(), ['imported'] * 3)
        loader.switch_team_code_mode(TEAM, BUILTIN)
        self.assertEqual(self.file('Hsin'), builtin_code('Hsin'))
        self.assertEqual(self.marks(), ['builtin'] * 3)

    def test_switch_all_to_import(self):
        summary = loader.switch_all_teams_code_mode(IMPORT)
        self.assertEqual((summary['switched'], summary['drifted'], summary['failed']), ([TEAM], [], []))
        self.assertEqual(self.marks(), ['imported'] * 3)
        for name in TEAM:  # 导入的轴还在, 没被旧的内置代码顶掉
            self.assertEqual(self.file(name, loader.TEAM_IMPORT_SUFFIX), custom_code(name, 'imported'))

    def test_switch_all_back_to_builtin(self):
        loader.switch_all_teams_code_mode(IMPORT)
        summary = loader.switch_all_teams_code_mode(BUILTIN)
        self.assertEqual(summary['switched'], [TEAM])
        self.assertEqual(self.file('Hsin'), builtin_code('Hsin'))
        self.assertEqual(self.marks(), ['builtin'] * 3)

    def test_builtin_mode_variant_folder(self):
        # 常规加载仍使用内置代码，只有打本明确选择的快照会读取导入轴。
        variant = Path(self.temp.name) / 'custom_team_variants' / loader.get_team_key(TEAM) / 'stashed'
        shutil.copytree(self.folder, variant)
        for name in TEAM:
            self.assertIs(loader.load_team_char_class(CLASSES[name], TEAM, str(variant)), CLASSES[name])

    def test_endgame_selects_saved_import_without_switching_live_mode(self):
        from src.coco.endgame import axis_catalog, team_code
        [axis] = axis_catalog.local_entries()
        self.assertFalse(axis.is_live)
        self.assertEqual(team_code.code_status(axis), team_code.CODE_VARIANT)
        snapshot = team_code.prepare_team_code([axis])[axis.team_key]
        self.assertEqual(snapshot.tag, team_code.code_tag(axis))
        self.assertEqual([snapshot.classes[name].MARK for name in TEAM], ['imported'] * 3)
        self.assertEqual(self.marks(), ['builtin'] * 3)
        self.assertEqual(loader.get_team_code_mode(TEAM), BUILTIN)

    def test_incomplete_import_never_overrides_the_team(self):
        (self.folder / ('Lily' + loader.TEAM_IMPORT_SUFFIX)).unlink()
        self.assertIsNone(loader.saved_axis_sources(TEAM, self.folder))


class HandEditedTest(TempTeamCase):
    """内置模式下莉莉的副本被手改过: 还是对不上, 跑改过的代码, 切换前拦着。"""

    def setUp(self):
        super().setUp()
        self.import_team()
        self.switch_to_old_builtin()
        self.write('Lily', custom_code('Lily', 'edited'))

    def test_edited_copy_is_drifted_and_runs(self):
        self.assertEqual(loader.drifted_team_members(TEAM), ['Lily'])
        self.assertEqual(self.marks(), ['builtin', 'edited', 'builtin'])
        self.assertTrue(loader.team_runs_custom_code(TEAM))
        from src.coco.endgame import axis_catalog, team_code
        [axis] = axis_catalog.local_entries()
        self.assertTrue(axis.is_live)
        snapshot = team_code.prepare_team_code([axis])[axis.team_key]
        self.assertEqual(snapshot.classes['Lily'].MARK, 'edited')
        self.assertIs(snapshot.classes['Hsin'], CLASSES['Hsin'])

    def test_switch_all_skips_it(self):
        summary = loader.switch_all_teams_code_mode(IMPORT)
        self.assertEqual((summary['switched'], summary['drifted']), ([], [TEAM]))
        self.assertEqual(self.file('Lily'), custom_code('Lily', 'edited'))

    def test_edited_into_an_old_builtin_version(self):
        # 记了摘要就只认摘要: 手改成内置代码以前出过的某一版也算改过
        older = old_builtin('Hsin', '更早一版')
        self.write('Hsin', older)
        with history(older):
            self.assertEqual(loader.drifted_team_members(TEAM), ['Hsin', 'Lily'])

    def test_keep_edited_code_as_import(self):
        self.assertEqual(loader.keep_drifted_code_as_import(TEAM), ['Lily'])
        self.assertEqual(loader.team_code_state(TEAM), IMPORT)
        self.assertEqual(self.file('Lily', loader.TEAM_IMPORT_SUFFIX), custom_code('Lily', 'edited'))
        for name in ('Hsin', 'Suoming'):  # 别人的导入轴还在, 不会被内置代码顶掉
            self.assertEqual(self.file(name, loader.TEAM_IMPORT_SUFFIX), custom_code(name, 'imported'))
        self.assertEqual(self.marks(), ['imported', 'edited', 'imported'])


class LegacyCopyTest(TempTeamCase):
    """记摘要以前切到内置的队伍: team.json 只有 code_mode, 没有摘要。"""

    def make_legacy(self, **codes):
        self.import_team()
        for name in TEAM:
            self.write(name, codes.get(name) or builtin_code(name))
        manifest = self.manifest()
        manifest['code_mode'] = BUILTIN
        (self.folder / loader.TEAM_MANIFEST_FILE).write_text(json.dumps(manifest), encoding='utf-8')

    def test_released_old_version_is_a_copy(self):
        old = old_builtin('Hsin')
        self.make_legacy(Hsin=old)
        with history(old):
            self.assertIs(self.loaded('Hsin'), CLASSES['Hsin'])
            self.assertEqual(loader.drifted_team_members(TEAM), [])
            self.assertEqual(loader.switch_all_teams_code_mode(IMPORT)['switched'], [TEAM])
        self.assertEqual(self.marks(), ['imported'] * 3)

    def test_unknown_code_is_not_trusted(self):
        self.make_legacy(Hsin=custom_code('Hsin', 'hand'))
        with history():
            self.assertEqual(loader.drifted_team_members(TEAM), ['Hsin'])
            self.assertEqual(self.marks(), ['hand', 'builtin', 'builtin'])
            self.assertEqual(loader.switch_all_teams_code_mode(IMPORT)['drifted'], [TEAM])

    def test_normalize_records_recognised_copies(self):
        old = old_builtin('Hsin')
        self.make_legacy(Hsin=old, Lily=custom_code('Lily', 'hand'))
        with history(old):
            self.assertEqual(loader.normalize_team_code(TEAM), [])
        copies = self.manifest()[loader.TEAM_BUILTIN_COPIES_KEY]
        self.assertEqual(copies, {'Hsin': loader.code_digest(old), 'Suoming': loader.code_digest(builtin_code('Suoming'))})
        with history():  # 记了摘要就不靠清单了; 和当时内置代码一样的那份, 内置代码再改也认得出
            with builtin_code_was({'Suoming': old_builtin('Suoming', '新')}):
                self.assertEqual(self.marks(), ['builtin', 'hand', 'builtin'])
                self.assertEqual(loader.drifted_team_members(TEAM), ['Lily'])

    def test_shipped_history_file(self):
        digests = loader.builtin_code_history()
        self.assertGreater(len(digests), len(CLASSES))
        self.assertTrue(all(re.fullmatch(r'[0-9a-f]{64}', digest) for digest in digests))


class CreatedTeamTest(TempTeamCase):
    """「新建队伍」写进去的也是内置代码副本: 没人改过就一直跟着现在的内置代码(心和莉莉的内置代码新建以后更新了)。"""

    def setUp(self):
        super().setUp()
        with builtin_code_was({name: old_builtin(name) for name in ('Hsin', 'Lily')}):
            loader.create_custom_team(TEAM)

    def forget_digests(self):
        """以前新建的队伍 team.json 里没有摘要。"""
        manifest = self.manifest()
        del manifest[loader.TEAM_BUILTIN_COPIES_KEY]
        (self.folder / loader.TEAM_MANIFEST_FILE).write_text(json.dumps(manifest), encoding='utf-8')

    def test_follows_updates(self):
        self.assertEqual(self.file('Hsin'), old_builtin('Hsin'))
        with history():
            self.assertEqual(self.marks(), ['builtin'] * 3)
            self.assertFalse(loader.team_runs_custom_code(TEAM))
            self.assertEqual(loader.read_team_char_code(TEAM, CLASSES['Hsin']), builtin_code('Hsin'))
            # 打开角色代码页: 没人改过就没东西可存, 不会把旧内置代码存成导入代码
            self.assertEqual(loader.normalize_team_code(TEAM), [])
        self.assertEqual(loader.team_code_state(TEAM), loader.TEAM_CODE_STATE_NONE)

    def test_workshop_compares_effective_code_without_switching(self):
        from src.coco.team_variants import prepare_team_variant
        info = {'team': TEAM, 'manifest': {'name': 'test'}, 'codes': {n: builtin_code(n) for n in TEAM}}
        self.assertEqual(prepare_team_variant(info), self.folder)
        info['codes']['Hsin'] = old_builtin('Hsin')
        self.assertNotEqual(prepare_team_variant(info), self.folder)
        self.assertEqual(self.marks(), ['builtin'] * 3)

    def test_export_uses_current_builtin_for_never_imported_team(self):
        archive = loader.export_custom_team(TEAM, self.temp.name, 'team', 'test', 'author', '1')
        info = loader.inspect_team_archive(archive)
        self.assertEqual(info['codes']['Hsin'], builtin_code('Hsin'))

    def test_edited_member_runs_its_file(self):
        self.write('Lily', custom_code('Lily', 'hand'))
        with history():
            self.assertEqual(self.marks(), ['builtin', 'hand', 'builtin'])
            self.assertTrue(loader.team_runs_custom_code(TEAM))

    def test_created_before_digests_were_recorded(self):
        self.forget_digests()
        with history(old_builtin('Hsin'), old_builtin('Lily')):
            self.assertEqual(self.marks(), ['builtin'] * 3)
            self.assertEqual(loader.normalize_team_code(TEAM), [])
        self.assertEqual(sorted(self.manifest()[loader.TEAM_BUILTIN_COPIES_KEY]), sorted(TEAM))
        with history():  # 补上摘要以后不靠清单也认得出
            self.assertEqual(self.marks(), ['builtin'] * 3)

    def test_own_code_next_to_an_old_builtin_copy(self):
        # 没记摘要、有人的代码是自己写的: 作者直接写进去的轴, 旁边那份旧内置代码照样从文件加载
        self.forget_digests()
        self.write('Lily', custom_code('Lily', 'hand'))
        with history(old_builtin('Hsin')):
            self.assertEqual(self.marks(), [None, 'hand', 'builtin'])


class UnchangedTest(TempTeamCase):
    """导入模式、没有导入副本(代码直接写进队伍目录)的队伍照旧。"""

    def test_import_mode(self):
        self.import_team()
        self.assertEqual(self.marks(), ['imported'] * 3)
        self.assertTrue(loader.team_runs_custom_code(TEAM))
        self.assertEqual(loader.drifted_team_members(TEAM), [])

    def test_import_mode_edit_is_kept_when_switching_all(self):
        self.import_team()
        self.write('Lily', custom_code('Lily', 'edited'))
        summary = loader.switch_all_teams_code_mode(BUILTIN)
        self.assertEqual((summary['kept'], summary['switched']), ([TEAM], [TEAM]))
        self.assertEqual(self.file('Lily', loader.TEAM_IMPORT_SUFFIX), custom_code('Lily', 'edited'))
        self.assertEqual(self.file('Hsin', loader.TEAM_IMPORT_SUFFIX), custom_code('Hsin', 'imported'))
        self.assertEqual(self.marks(), ['builtin'] * 3)

    def test_code_written_into_the_folder(self):
        self.folder.mkdir(parents=True)
        for name in TEAM:
            self.write(name, custom_code(name, 'direct'))
        self.assertEqual(loader.team_code_state(TEAM), loader.TEAM_CODE_STATE_NONE)
        self.assertEqual(self.marks(), ['direct'] * 3)
        self.assertTrue(loader.team_runs_custom_code(TEAM))
        self.assertEqual(loader.normalize_team_code(TEAM), list(TEAM))
        self.assertEqual(loader.team_code_state(TEAM), IMPORT)
        self.assertNotIn(loader.TEAM_BUILTIN_COPIES_KEY, self.manifest())


FRESH_PROCESS = r'''
import json, os, sys
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, sys.argv[1])
from ok.util.config import Config
Config.config_folder = sys.argv[2]
from src.char import CustomCharLoader as loader
from src.char.CharFactory import char_dict
classes = {info['cls'].__name__: info['cls'] for info in char_dict.values()}
team = tuple(sys.argv[3].split('__'))
result = {
    'builtin': [loader.load_team_char_class(classes[name], team) is classes[name] for name in team],
    'drifted': loader.drifted_team_members(team),
    'custom': loader.team_runs_custom_code(team),
}
summary = loader.switch_all_teams_code_mode(loader.TEAM_CODE_MODE_IMPORT)
result['switched'] = ['__'.join(t) for t in summary['switched']]
result['skipped'] = ['__'.join(t) for t in summary['drifted']]
result['marks'] = [getattr(loader.load_team_char_class(classes[name], team), 'MARK', None) for name in team]
print('RESULT ' + json.dumps(result))
'''


class FreshProcessTest(TempTeamCase):
    def test_stale_copies_in_a_fresh_process(self):
        # 12-22 那次: 换了内置代码重启以后, 内置模式的队跑的是旧副本, 「全部切换到导入」还把它当对不上跳过
        self.import_team()
        self.switch_to_old_builtin()
        key = loader.get_team_key(TEAM)
        out = subprocess.run([sys.executable, '-X', 'utf8', '-c', FRESH_PROCESS, str(ROOT), self.temp.name, key],
                             cwd=str(ROOT), capture_output=True, encoding='utf-8', errors='replace', timeout=300)
        lines = [line for line in out.stdout.splitlines() if line.startswith('RESULT ')]
        self.assertTrue(lines, out.stdout[-3000:] + out.stderr[-3000:])
        result = json.loads(lines[-1][len('RESULT '):])
        self.assertEqual(result['builtin'], [True, True, True])
        self.assertEqual((result['drifted'], result['custom']), ([], False))
        self.assertEqual((result['switched'], result['skipped']), ([key], []))
        self.assertEqual(result['marks'], ['imported'] * 3)


class CodePageTest(TempTeamCase):
    """角色代码页: 圆点和单队切换时「对不上」的提示。"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        from src.gui import CharacterCodeTab
        cls.tab = CharacterCodeTab

    def dot(self):
        return self.tab.team_dot_state(TEAM, loader.team_code_state(TEAM))

    def switch(self, drift_answer='save'):
        """点单队切换按钮。返回弹过的「对不上」提示内容, 和普通确认框弹了几次。"""
        asked = []
        page = types.SimpleNamespace(
            current_team=TEAM, current_char_cls=CLASSES['Hsin'], logger=mock.MagicMock(),
            _reset_to_builtin_code=mock.MagicMock(), _settle_unsaved_changes=lambda: True,
            _confirm_switch_changes=lambda title, content, save_text: asked.append(content) or drift_answer,
            tr=lambda text: text, window=lambda: None, _reload_live_team_code=lambda team: False,
            _load_editor_code=lambda: None, _update_code_mode_button=lambda: None,
            _refresh_team_state_marker=lambda: None)
        with mock.patch.object(self.tab, 'confirmation_dialog', return_value=mock.MagicMock()), \
                mock.patch.object(self.tab, 'run_dialog', return_value=True) as confirm, \
                mock.patch.object(self.tab, 'show_info_bar'):
            self.tab.CharacterCodeTab._switch_code_mode(page)
        return asked, confirm.call_count

    def test_stale_copies(self):
        self.import_team()
        self.assertEqual(self.dot(), IMPORT)
        self.switch_to_old_builtin()
        self.assertEqual(self.dot(), BUILTIN)
        self.assertEqual(self.switch(), ([], 1))  # 普通确认框, 不弹「对不上」
        self.assertEqual(loader.team_code_state(TEAM), IMPORT)
        self.assertEqual(self.marks(), ['imported'] * 3)

    def test_hand_edited_copy(self):
        self.import_team()
        self.switch_to_old_builtin()
        self.write('Lily', custom_code('Lily', 'edited'))
        self.assertEqual(self.dot(), self.tab.TEAM_DOT_EDITED)
        asked, confirms = self.switch('save')
        self.assertEqual((len(asked), confirms), (1, 0))
        self.assertIn('Lily', asked[0])
        self.assertNotIn('Hsin', asked[0])
        # 「保留为导入代码并切换」只保留莉莉改过的, 别人还是导入的轴
        self.assertEqual(loader.team_code_state(TEAM), IMPORT)
        self.assertEqual(self.marks(), ['imported', 'edited', 'imported'])


if __name__ == '__main__':
    unittest.main()
