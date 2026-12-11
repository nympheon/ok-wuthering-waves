"""自动打本用哪份队伍代码: 加载器的任务级覆盖(存档目录 / 内置代码)、下载到存档、程序按 F 的衔接。

覆盖只在内存里: configs/custom_teams 一个字节都不能变。
在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_endgame_team_code
"""
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ok.util.config import Config  # noqa: E402
from src.char import CharFactory  # noqa: E402
from src.char import CustomCharLoader as loader  # noqa: E402
from src.char.CharFactory import char_dict  # noqa: E402
from src.coco.endgame import team_code  # noqa: E402
from src.coco.endgame.axis_catalog import (  # noqa: E402
    KIND_NATIVE, KIND_WHEELCHAIR, SOURCE_LOCAL, SOURCE_NATIVE, SOURCE_WORKSHOP, AxisEntry,
)

TEAM = ('Hsin', 'Lily', 'Suoming')
KEY = loader.get_team_key(TEAM)


def builtin(class_name):
    for key, info in char_dict.items():
        if info['cls'].__name__ == class_name:
            return key, info['cls']
    raise KeyError(class_name)


def custom_code(class_name, mark):
    module = builtin(class_name)[1].__module__
    return f"from {module} import {class_name} as _Base\n\n\nclass {class_name}(_Base):\n    MARK = '{mark}'\n"


def make_chars(task):
    chars = []
    for index, class_name in enumerate(TEAM):
        key, cls = builtin(class_name)
        chars.append(cls(task, index, char_name=key, confidence=0.96))
    return chars


def fake_task_and_chars(overrides=None):
    """角色构造要读 task.char_config 之类, 用 MagicMock; 覆盖表显式给值(None = 没有覆盖)。"""
    task = mock.MagicMock(team_code_overrides=overrides)
    return task, make_chars(task)


class TempConfigCase(unittest.TestCase):
    """configs 指到临时目录: 一支生效的队(三个人都有自定义代码) + 一份存档(只有心不一样)。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.saved_folder = Config.config_folder
        Config.config_folder = self.temp.name
        loader.clear_team_char_cache()
        root = Path(self.temp.name)
        self.live = root / loader.CUSTOM_TEAM_FOLDER / KEY
        self.live.mkdir(parents=True)
        for class_name in TEAM:
            (self.live / f'{class_name}.py').write_text(custom_code(class_name, 'live'), encoding='utf-8')
        self.variant = root / 'custom_team_variants' / KEY / 'wheelchair'
        self.variant.mkdir(parents=True)
        (self.variant / 'Hsin.py').write_text(custom_code('Hsin', 'variant'), encoding='utf-8')
        self.live_bytes = self.snapshot()

    def tearDown(self):
        loader.clear_team_char_cache()
        Config.config_folder = self.saved_folder
        self.temp.cleanup()

    def snapshot(self):
        return {path.name: path.read_bytes() for path in sorted(self.live.iterdir()) if path.is_file()}


class LoaderOverrideTest(TempConfigCase):
    def apply(self, overrides=None):
        return CharFactory.apply_team_char_classes(*fake_task_and_chars(overrides))

    def test_without_override_live_code_loads(self):
        chars = self.apply()
        self.assertEqual([getattr(char, 'MARK', None) for char in chars], ['live', 'live', 'live'])

    def test_variant_folder_override(self):
        chars = self.apply({KEY: str(self.variant)})
        self.assertEqual(chars[0].MARK, 'variant')
        # 存档里没有的人用内置代码, 不会回头去拿生效那份
        self.assertIs(type(chars[1]), builtin('Lily')[1])
        self.assertIs(type(chars[2]), builtin('Suoming')[1])
        self.assertTrue(loader.is_team_char_class(type(chars[0]), TEAM))
        self.assertEqual(self.snapshot(), self.live_bytes)

    def test_builtin_override(self):
        chars = self.apply({KEY: loader.TEAM_CODE_OVERRIDE_BUILTIN})
        for char, class_name in zip(chars, TEAM):
            self.assertIs(type(char), builtin(class_name)[1])

    def test_live_and_variant_do_not_share_a_cache(self):
        self.assertEqual(self.apply()[0].MARK, 'live')
        self.assertEqual(self.apply({KEY: str(self.variant)})[0].MARK, 'variant')
        self.assertEqual(self.apply()[0].MARK, 'live')
        self.assertEqual(self.apply({})[0].MARK, 'live')

    def test_other_teams_and_odd_tasks_are_ignored(self):
        self.assertEqual(self.apply({'A__B__C': str(self.variant)})[0].MARK, 'live')
        task = mock.MagicMock()  # 老单测的假任务: 属性都是 MagicMock, 不能当覆盖表
        chars = CharFactory.apply_team_char_classes(task, make_chars(task))
        self.assertEqual(chars[0].MARK, 'live')

    def test_clear_cache_for_one_member_clears_override_entries(self):
        loader.load_team_char_class(builtin('Hsin')[1], TEAM, str(self.variant))
        self.assertTrue(any(key[1] == 'Hsin' for key in loader._team_class_cache))
        loader.clear_team_char_cache(TEAM, 'Hsin')
        self.assertFalse(any(key[1] == 'Hsin' for key in loader._team_class_cache))


def entry(source=SOURCE_WORKSHOP, kind=KIND_WHEELCHAIR, **extra):
    extra.setdefault('name', 'Hsin_Lily_Suoming')
    extra.setdefault('author', '楽山')
    extra.setdefault('version', '1.0.3')
    return AxisEntry(members=TEAM, source=source, kind=kind, **extra)


class CodeStatusTest(TempConfigCase):
    def test_statuses(self):
        self.assertEqual(team_code.code_status(entry(SOURCE_NATIVE, KIND_NATIVE)), team_code.CODE_BUILTIN)
        self.assertEqual(team_code.code_status(entry(SOURCE_LOCAL, local_folder=str(self.live), is_live=True)),
                         team_code.CODE_LIVE)
        self.assertEqual(team_code.code_status(entry(local_folder=str(self.variant))), team_code.CODE_VARIANT)
        self.assertEqual(team_code.code_status(entry(code={'filename': 'x.zip'})), team_code.CODE_DOWNLOAD)
        gone = str(Path(self.temp.name) / 'gone')
        self.assertEqual(team_code.code_status(entry(local_folder=gone, code={'filename': 'x.zip'})),
                         team_code.CODE_DOWNLOAD)
        self.assertEqual(team_code.code_status(entry(SOURCE_LOCAL, local_folder=gone)), team_code.CODE_MISSING)

    def test_overrides(self):
        native = entry(SOURCE_NATIVE, KIND_NATIVE)
        live = entry(SOURCE_LOCAL, local_folder=str(self.live), is_live=True)
        variant = entry(local_folder=str(self.variant))
        self.assertEqual(team_code.override_for(native), loader.TEAM_CODE_OVERRIDE_BUILTIN)
        self.assertIsNone(team_code.override_for(live))
        self.assertEqual(team_code.override_for(variant), str(self.variant.resolve()))
        with self.assertRaises(ValueError):
            team_code.override_for(entry(code={'filename': 'x.zip'}))
        self.assertEqual(team_code.build_overrides([live]), {})
        self.assertEqual(team_code.build_overrides([variant, variant]), {KEY: str(self.variant.resolve())})
        with self.assertRaises(ValueError):
            team_code.build_overrides([variant, live])

    def test_overrides_reach_the_loader(self):
        overrides = team_code.build_overrides([entry(local_folder=str(self.variant))])
        task, _chars = fake_task_and_chars()
        with team_code.use_team_code(task, overrides):
            chars = CharFactory.apply_team_char_classes(task, make_chars(task))
            self.assertEqual(chars[0].MARK, 'variant')
        self.assertIsNone(task.team_code_overrides)
        chars = CharFactory.apply_team_char_classes(task, make_chars(task))
        self.assertEqual(chars[0].MARK, 'live')


class EnsureLocalCopyTest(TempConfigCase):
    def archive(self, hsin_mark):
        codes = {name: custom_code(name, 'live') for name in TEAM}
        codes['Hsin'] = custom_code('Hsin', hsin_mark)
        manifest = {'name': 'Hsin_Lily_Suoming', 'author': '楽山', 'version': '1.0.3', 'description': '心锁莉轮椅轴',
                    'team': 'Hsin, Lily, Suoming'}
        return {'manifest': manifest, 'team': TEAM, 'codes': codes}

    def test_download_goes_to_variants_and_live_stays(self):
        wanted = entry(code={'filename': 'Hsin_Lily_Suoming_楽山_1.0.3.zip'})
        with mock.patch('src.char.Workshop.download_workshop_archive', return_value=self.archive('downloaded')):
            local = team_code.ensure_local_copy(wanted)
        self.assertEqual(team_code.code_status(local), team_code.CODE_VARIANT)
        folder = Path(local.local_folder)
        self.assertEqual(folder.parent, Path(self.temp.name) / 'custom_team_variants' / KEY)
        self.assertIn("MARK = 'downloaded'", (folder / 'Hsin.py').read_text(encoding='utf-8'))
        self.assertEqual(self.snapshot(), self.live_bytes)
        # 本地有了就不再下载
        with mock.patch('src.char.Workshop.download_workshop_archive') as download:
            self.assertIs(team_code.ensure_local_copy(local), local)
            download.assert_not_called()

    def test_download_equal_to_live_counts_as_live(self):
        wanted = entry(code={'filename': 'Hsin_Lily_Suoming_楽山_1.0.3.zip'})
        with mock.patch('src.char.Workshop.download_workshop_archive', return_value=self.archive('live')):
            local = team_code.ensure_local_copy(wanted)
        self.assertEqual(team_code.code_status(local), team_code.CODE_LIVE)
        self.assertIsNone(team_code.override_for(local))

    def test_archive_for_another_team_is_refused(self):
        wanted = entry(code={'filename': 'x.zip'})
        other = self.archive('x')
        other['team'] = ('Aemeath', 'Linnai', 'Mornye')
        with mock.patch('src.char.Workshop.download_workshop_archive', return_value=other):
            with self.assertRaises(ValueError):
                team_code.ensure_local_copy(wanted)


class ProgramFTest(unittest.TestCase):
    def test_program_f_press_looks_like_a_physical_one(self):
        task = types.SimpleNamespace(_f_last_press=-1)
        now = team_code.note_program_f_press(task, now=123.5)
        self.assertEqual((task._f_last_press, task._f_pressed_at, now), (123.5, 123.5, 123.5))
        before = time.time()
        team_code.note_program_f_press(task)
        self.assertGreaterEqual(task._f_last_press, before)
        self.assertEqual(task._f_last_press, task._f_pressed_at)


if __name__ == '__main__':
    unittest.main()
