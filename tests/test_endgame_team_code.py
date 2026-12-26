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

    def test_snapshot_compiles_utf8_bom_like_the_regular_loader(self):
        path = self.variant / 'Hsin.py'
        path.write_text(custom_code('Hsin', 'bom'), encoding='utf-8-sig')
        chosen = entry(local_folder=str(self.variant))
        frozen = team_code.prepare_team_code([chosen])
        self.assertEqual(self.apply({KEY: str(self.variant)})[0].MARK, 'bom')
        self.assertEqual(self.apply(frozen)[0].MARK, 'bom')
        self.assertEqual(frozen[KEY].tag, team_code.code_tag(chosen))

    def test_snapshot_rejects_unknown_duplicate_or_other_team_without_live_lookup(self):
        frozen = team_code.prepare_team_code([entry(local_folder=str(self.variant))])
        task, chars = fake_task_and_chars(frozen)
        other_key, other_cls = builtin('Mortefi')
        other = other_cls(task, 2, char_name=other_key)
        for third in (None, types.SimpleNamespace(char_name='unknown'), chars[0], other):
            with self.subTest(third=third), mock.patch.object(CharFactory, 'source_preferences') as prefs, \
                    mock.patch.object(CharFactory, 'get_custom_team_folder') as folder:
                self.assertIsNone(CharFactory.apply_team_char_classes(task, [*chars[:2], third]))
                prefs.assert_not_called()
                folder.assert_not_called()

    def test_incomplete_snapshot_retries_once_before_using_the_confirmed_team(self):
        from src.task.BaseCombatTask import BaseCombatTask
        task = BaseCombatTask.__new__(BaseCombatTask)
        task._app, task.char_config = None, {}
        task.chars = make_chars(task)
        task.team_code_overrides = team_code.prepare_team_code([entry(local_folder=str(self.variant))])
        task.in_team = mock.Mock(side_effect=[(True, 0, 2), (True, 1, 3)])
        for name in ('load_hotkey', 'get_box_by_name', 'next_frame', 'info_set', 'log_info'):
            setattr(task, name, mock.Mock())
        with mock.patch('src.task.BaseCombatTask.get_char_by_pos',
                        side_effect=make_chars(task)[:2] + make_chars(task)) as identify:
            self.assertTrue(task.load_chars())
        task.next_frame.assert_called_once()
        self.assertTrue(all(call.args[-1] is None for call in identify.call_args_list))
        self.assertEqual(task.chars[0].MARK, 'variant')
        self.assertIs(task.get_current_char(), task.chars[1])

    def test_builtin_override(self):
        chars = self.apply({KEY: loader.TEAM_CODE_OVERRIDE_BUILTIN})
        for char, class_name in zip(chars, TEAM):
            self.assertIs(type(char), builtin(class_name)[1])

    def test_builtin_override_and_code_tag_ignore_default_source_preference(self):
        from src.coco.characters.defaults import COCO, NATIVE, set_source
        from src.coco.recorder.recording import _team_code_snapshot, party_snapshot
        anna_key, anna_cls = builtin('Anna')
        lupa_key, lupa_cls = builtin('Lupa')
        mornye_key, mornye_cls = builtin('Mornye')
        anna_team = loader.normalize_team(('Anna', 'Lupa', 'Mornye'))
        anna_key_str = loader.get_team_key(anna_team)
        task = mock.MagicMock(team_code_overrides={anna_key_str: loader.TEAM_CODE_OVERRIDE_BUILTIN})
        chars = [
            anna_cls(task, 0, char_name=anna_key, confidence=0.96),
            lupa_cls(task, 1, char_name=lupa_key, confidence=0.96),
            mornye_cls(task, 2, char_name=mornye_key, confidence=0.96),
        ]
        native_entry = AxisEntry(members=anna_team, source=SOURCE_NATIVE, kind=KIND_NATIVE)
        native_tag = team_code.code_tag(native_entry)
        try:
            set_source('Anna', COCO)
            resolved = CharFactory.apply_team_char_classes(task, chars)
            self.assertIs(type(resolved[0]), anna_cls)
            self.assertEqual(resolved[0]._echodesk_code_source, '原生')
            coco_tag = team_code.code_tag(native_entry)
            self.assertEqual(coco_tag, native_tag)
            with team_code.use_team_code(task, team_code.prepare_team_code([native_entry])):
                task.chars = CharFactory.apply_team_char_classes(task, chars)
                self.assertIs(type(task.chars[0]), anna_cls)
                self.assertEqual(_team_code_snapshot(task, party_snapshot(task))['code_tag'], native_tag)
        finally:
            set_source('Anna', NATIVE)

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


class CodeTagTest(TempConfigCase):
    """代码指纹(出分模型分「换没换过代码」): 几个人实际加载的代码; 改一个字就变, 换行符不算; 不知道的 ''。"""

    def test_tags(self):
        native = team_code.code_tag(entry(SOURCE_NATIVE, KIND_NATIVE))
        live = team_code.code_tag(entry(SOURCE_LOCAL, local_folder=str(self.live), is_live=True))
        variant = team_code.code_tag(entry(local_folder=str(self.variant)))
        self.assertEqual(len({native, live, variant}), 3)
        self.assertTrue(all(len(tag) == 10 for tag in (native, live, variant)))
        self.assertEqual(team_code.code_tag(entry(SOURCE_NATIVE, KIND_NATIVE)), native)
        self.assertEqual(team_code.code_tag(entry(code={'filename': 'x.zip'})), '')  # 还没下到本地
        self.assertEqual(team_code.code_tag(entry(SOURCE_LOCAL, local_folder=str(Path(self.temp.name) / 'gone'))), '')
        path = self.variant / 'Hsin.py'
        data = path.read_bytes()  # 换行符换成另一种(write_text 在 Windows 上写的是 CRLF)
        path.write_bytes(data.replace(b'\r\n', b'\n') if b'\r\n' in data else data.replace(b'\n', b'\r\n'))
        self.assertEqual(team_code.code_tag(entry(local_folder=str(self.variant))), variant)
        path.write_text(custom_code('Hsin', 'variant2'), encoding='utf-8')
        self.assertNotEqual(team_code.code_tag(entry(local_folder=str(self.variant))), variant)
        # 存档里没有的人按内置代码: 和整队内置的只差心那一份
        (self.variant / 'Hsin.py').unlink()
        self.assertEqual(team_code.code_tag(entry(local_folder=str(self.variant))), native)

    def test_both_halves_and_restart_keep_the_prepared_classes_and_version(self):
        from src.coco.recorder.recording import _team_code_snapshot, party_snapshot
        upper = entry(SOURCE_LOCAL, local_folder=str(self.live), is_live=True)
        other = ('Chixia', 'Mortefi', 'Verina')
        folder = Path(self.temp.name) / 'lower'
        folder.mkdir()
        (folder / 'Chixia.py').write_text(custom_code('Chixia', 'before'), encoding='utf-8')
        manifest = folder / 'team.json'
        manifest.write_text('{"name":"bottom","version":"1"}', encoding='utf-8')
        lower = AxisEntry(members=other, source=SOURCE_LOCAL, kind=KIND_WHEELCHAIR, local_folder=str(folder))
        frozen = team_code.prepare_team_code([upper, lower])
        task, _ = fake_task_and_chars()
        old_tag = team_code.code_tag(lower)
        with self.assertRaisesRegex(RuntimeError, 'cancel'), team_code.use_team_code(task, frozen):
            first = CharFactory.apply_team_char_classes(task, make_chars(task))
            self.assertEqual(first[0].MARK, 'live')
            self.assertEqual(first[0]._echodesk_code_source, '队伍代码')
            (self.live / 'Hsin.py').write_text(custom_code('Hsin', 'updated'), encoding='utf-8')
            (folder / 'Chixia.py').write_text(custom_code('Chixia', 'after'), encoding='utf-8')
            manifest.write_text('{"name":"bottom","version":"2"}', encoding='utf-8')
            loader.clear_team_char_cache()
            again = CharFactory.apply_team_char_classes(task, make_chars(task))
            self.assertIs(type(again[0]), type(first[0]))
            chars = [builtin(name)[1](task, i, char_name=builtin(name)[0]) for i, name in enumerate(other)]
            task.chars = CharFactory.apply_team_char_classes(task, chars)
            self.assertEqual(task.chars[0].MARK, 'before')
            self.assertEqual(task.chars[0]._echodesk_code_source, '打本变体')
            self.assertEqual(_team_code_snapshot(task, party_snapshot(task)),
                             {'team_dir': 'bottom', 'team_ver': '1', 'code_tag': old_tag})
            raise RuntimeError('cancel')
        self.assertIsNone(task.team_code_overrides)
        new = team_code.prepare_team_code([upper, lower])
        self.assertEqual(new[KEY].classes['Hsin'].MARK, 'updated')
        self.assertEqual(new[lower.team_key].classes['Chixia'].MARK, 'after')
        self.assertNotEqual(new[lower.team_key].tag, old_tag)
        self.assertEqual(new[lower.team_key].tag, team_code.code_tag(lower))

    def test_matrix_learns_with_actual_fight_code_even_if_planning_was_cached(self):
        from src.coco.endgame.MatrixTask import MatrixTask
        from src.coco.endgame.matrix_run import MatrixResult
        chosen = entry(SOURCE_LOCAL, local_folder=str(self.live), is_live=True)
        job = types.SimpleNamespace(label='test', number=1, entry=chosen)
        task = mock.MagicMock(team_code_overrides=None)
        task.code_of.return_value = 'stale'
        tag = team_code.code_tag(chosen)

        def fight(_job):
            self.assertEqual(task.fight_code, '')
            self.assertEqual(task.team_code_overrides[KEY].tag, tag)
            (self.live / 'Hsin.py').write_text(custom_code('Hsin', 'new'), encoding='utf-8')
            return MatrixResult(team_score=100)

        task.fight_once.side_effect = fight
        self.assertEqual(MatrixTask.fight_team(task, job).team_score, 100)
        self.assertEqual(task.fight_code, tag)
        self.assertNotEqual(team_code.code_tag(chosen), tag)
        self.assertIsNone(task.team_code_overrides)

    def test_unrecognized_matrix_team_never_starts_or_claims_a_code_tag(self):
        from src.coco.endgame.MatrixTask import ARENA_MARKER, MatrixTask
        task = MatrixTask.__new__(MatrixTask)
        task.name, task.char_config, task.code_tags, task.fight_code = 'matrix', {}, {}, 'previous'
        task.in_team = mock.Mock(return_value=(True, 0, 2))
        task.wait_arena = mock.Mock(return_value=ARENA_MARKER)
        for name in ('info_set', 'click_go', 'reset_combat_state', 'walk_to_box', 'load_hotkey', 'get_box_by_name',
                     'next_frame', 'press_start', 'combat_loop', 'capture', 'leave_after_failure', 'record'):
            setattr(task, name, mock.Mock())
        job = types.SimpleNamespace(label='test', number=1, entry=entry(local_folder=str(self.variant)))
        with mock.patch('src.task.BaseCombatTask.get_char_by_pos', side_effect=make_chars(task)[:2] * 2):
            self.assertIsNone(task.fight_team(job))
        task.record.assert_called_once_with(job, '失败', '认不出场上的队伍')
        task.press_start.assert_not_called()
        task.combat_loop.assert_not_called()
        task.next_frame.assert_called_once()
        self.assertEqual(task.fight_code, '')
        self.assertIsNone(task.team_code_overrides)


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


def f_start_card(delay):
    """执行器里那张「F 开始战斗」兼容卡片: 队伍代码和 AxisWatch.f_settings 都按类名找它, 读「F 之后等待(秒)」。"""
    card = type('FStartCombatTask', (), {})()
    card.enabled = True
    card.f_start_delay = delay
    return card


def gate_open(task, now, delay, last_opener=-1.0):
    """照持宏队伍 opener_blocked_by 里按 F 的那一段: 按过 F、而且离按键够 delay 秒, 启动轴才放行。"""
    f_press = task._f_last_press
    return f_press > last_opener and now - f_press >= delay


class ProgramFTest(unittest.TestCase):
    def test_opener_and_program_share_effective_f_delay(self):
        from src.coco.f_key_start import FStartCombatTask
        auto = types.SimpleNamespace(f_start_enabled=False, f_start_delay=0.3)
        card = FStartCombatTask.__new__(FStartCombatTask)
        card._auto_combat = lambda: auto
        task, clock, slept, patch = self.clocked(0.3)
        task.executor.trigger_tasks = [card]
        with patch:
            team_code.note_program_f_press(task)
            self.assertEqual([], slept)
            self.assertTrue(gate_open(task, clock[0], card.f_start_delay))
            auto.f_start_enabled = True
            team_code.note_program_f_press(task)
            self.assertEqual([0.35], slept)
            self.assertTrue(gate_open(task, clock[0], card.f_start_delay))

    def test_program_f_press_looks_like_a_physical_one(self):
        task = types.SimpleNamespace(_f_last_press=-1)
        now = team_code.note_program_f_press(task, now=123.5)
        self.assertEqual((task._f_last_press, task._f_pressed_at, now), (123.5, 123.5, 123.5))
        before = time.time()
        team_code.note_program_f_press(task)
        self.assertGreaterEqual(task._f_last_press, before)
        self.assertEqual(task._f_last_press, task._f_pressed_at)

    def clocked(self, delay, on_sleep=None):
        """假钟, sleep 让它往前走。返回 (task, clock, slept, 换掉 team_code.time 的 patch)。"""
        clock = [1000.0]
        slept = []

        def sleep(seconds):
            slept.append(round(seconds, 3))
            clock[0] += seconds
            if on_sleep:
                on_sleep(task)

        executor = types.SimpleNamespace(trigger_tasks=[f_start_card(delay)], onetime_tasks=[])
        task = types.SimpleNamespace(_f_last_press=-1, executor=executor, sleep=sleep)
        fake_time = types.SimpleNamespace(time=lambda: clock[0], sleep=sleep)
        return task, clock, slept, mock.patch.object(team_code, 'time', fake_time)

    def test_pressed_waits_out_the_f_delay(self):
        # 12-14 矩阵实机: 按完 F 立刻开打, 第一下离 F 0.00 秒, 门说「还在等怪」, 赞菲维这些队先跑了一整圈循环轴
        task, clock, slept, patch = self.clocked(0.3)
        with patch:
            pressed_at = team_code.note_program_f_press(task)
        self.assertEqual((pressed_at, task._f_last_press, task._f_pressed_at), (1000.0, 1000.0, 1000.0))
        self.assertFalse(gate_open(task, 1000.0, 0.3))  # 不等就开打: 第一下被挡
        self.assertEqual(slept, [0.35])  # 跟手动一样等够(多等一点余量)
        self.assertTrue(gate_open(task, clock[0], 0.3, last_opener=900.0))  # 第一下就跑启动轴

        task, clock, slept, patch = self.clocked(0.0)
        with patch:
            team_code.note_program_f_press(task)
        self.assertEqual((slept, task._f_last_press), ([], 1000.0))  # 设成 0 = 按下就开打

    def test_not_pressed_opens_the_gate_at_once(self):
        # 没按 F(矩阵计时已经在走就直接打、海墟过图换下半): 不用等怪, 按键时刻往前记, 第一下就放行
        task, clock, slept, patch = self.clocked(0.3)
        with patch:
            pressed_at = team_code.note_program_f_press(task, pressed=False)
        self.assertEqual(slept, [])
        self.assertEqual(clock[0], 1000.0)
        self.assertAlmostEqual(pressed_at, 999.65)
        self.assertEqual(task._f_last_press, task._f_pressed_at)
        self.assertTrue(gate_open(task, clock[0], 0.3, last_opener=900.0))

    def test_wait_follows_a_later_press(self):
        # 前台发键时物理 F 监视也会记一次, 时刻比程序记的晚一点: 以晚的为准, 不然第一下还是差那一点被挡
        def watcher(task):
            if task._f_last_press == 1000.0:
                task._f_last_press = task._f_pressed_at = 1000.04

        task, clock, slept, patch = self.clocked(0.3, on_sleep=watcher)
        with patch:
            team_code.note_program_f_press(task)
        self.assertEqual(slept, [0.35, 0.04])
        self.assertTrue(gate_open(task, clock[0], 0.3))

    def test_sleep_that_does_not_sleep_does_not_hang(self):
        task, clock, slept, patch = self.clocked(0.3)
        task.sleep = lambda seconds: slept.append(seconds)  # 钟不走
        with patch:
            team_code.note_program_f_press(task)
        self.assertEqual(len(slept), team_code.F_DELAY_TRIES)


class OpenerTest(unittest.TestCase):
    """开打前站场的不是 1 号位(重开、再次挑战以后是上一把最后在场的人)就按「1」切回来, 换过来为止。"""

    def task(self, field, switch_after=1, visible=True):
        keys, slept, state = [], [], {'field': field}

        def send_key(key):
            keys.append(key)
            if switch_after is not None and len(keys) >= switch_after:
                state['field'] = 0

        chars = [types.SimpleNamespace(index=index, is_current_char=index == field) for index in range(3)]
        task = types.SimpleNamespace(in_team=lambda: (visible, state['field'] if visible else -1, 3),
                                     send_key=send_key, sleep=slept.append, chars=chars)
        return task, keys, slept

    def test_switch_back(self):
        task, keys, slept = self.task(2)
        self.assertTrue(team_code.put_opener_on_field(task))
        self.assertEqual((keys, slept), (['1'], [team_code.OPENER_POLL]))
        self.assertEqual([char.is_current_char for char in task.chars], [True, False, False])
        task, keys, slept = self.task(1, switch_after=2)  # 刚进场切人还在冷却: 一秒没换过来再按
        self.assertTrue(team_code.put_opener_on_field(task))
        self.assertEqual((keys, len(slept)), (['1', '1'], team_code.OPENER_POLLS + 1))

    def test_nothing_to_do(self):
        for field, visible, expected in ((0, True, True), (1, False, False)):  # 已经是 1 号位; HUD 认不出谁在场
            task, keys, slept = self.task(field, visible=visible)
            self.assertEqual(team_code.put_opener_on_field(task), expected)
            self.assertEqual((keys, slept), ([], []))

    def test_gives_up(self):
        task, keys, slept = self.task(1, switch_after=None)
        self.assertFalse(team_code.put_opener_on_field(task))
        self.assertEqual(keys, ['1'] * team_code.OPENER_PRESSES)
        self.assertEqual(len(slept), team_code.OPENER_PRESSES * team_code.OPENER_POLLS)


if __name__ == '__main__':
    unittest.main()
