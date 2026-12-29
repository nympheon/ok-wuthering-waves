"""跑轴记录: 鸣潮客户端日志(Client.log)截一局、挑事件, 对到复盘页上 (2026-12-14)。

样本行照游戏日志的格式手写, 不含账号信息; 混进去的一行假令牌用来确认原文不会被存下来。
在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_recorder_gamelog
"""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from src.coco.recorder import gamelog as g

BOM = b'\xef\xbb\xbf'
ENC = bytes(g._XOR.index(b) for b in range(256))
WALL0 = g.stamp_epoch('2026.12.14-00.50.00:000')

A = '[Skill][EntityId:101:Player:BP_Alpha_C_2147400001]'
B = '[Skill][EntityId:102:Player:BP_Beta_C_2147400002]'
C = '[Skill][EntityId:103:Player:BP_Gamma_C_2147400003]'
A_BUFF = '[Buff][EntityId:101:Player:BP_Alpha_C_2147400001]'
BOSS_STATE = '[StateMachineNew][EntityId:900:Monster:BP_MB1TestBossMd10011_C_2147400900]'
BOSS = '[Skill][EntityId:900:Monster:BP_MB1TestBossMd10011_C_2147400900]'
SUMMON = '[Skill][EntityId:950:Monster:BP_Alpha_Field_C_2147400950]'
SECRET = 'SECRET-TOKEN-123'


def stamp(seconds):
    """开局(00:50:00.000)后 seconds 秒的时间戳。"""
    s, ms = divmod(round(seconds * 1000), 1000)
    m, s = divmod(s, 60)
    return f'2026.12.14-00.{50 + m:02d}.{s:02d}:{ms:03d}'


def line(seconds, message, module='CombatInfo'):
    return f'[{stamp(seconds)}][120][GameThread]Sharphereal: Display: [C#][7][Info][{module}][WCL][7] {message}'


def ask(who, sid, name, reason='CharacterInputComponent.ExecuteSkill.PostProcessInput', method='BeginSkillAsync'):
    return f'{who} BaseSkillComponent.{method} [技能Id: {sid}][技能名: {name}][技能目标: null][原因: {reason}]'


TRIGGER = '技能触发器触发'


def fight_lines():
    """一段假打斗: Alpha 放技能、声骸 CD 中没放出来、预输入大招演出 4 秒、协奏满、延奏切 Beta、再切 Gamma,
    Boss 瘫痪(两次状态只记一次)、破弱按钮、出招、倒下(两行只记一次), 召唤物和每次都开的界面不记。"""
    return [
        line(1.0, ask(A, 11, '技能1')),
        line(1.4, f'{A} BaseSkillComponent.DoSkillEnd [技能Id: 11][技能名: 技能1]'),
        line(2.0, ask(A, 12, '召唤幻象')),
        line(2.0, f'{A} BaseSkillComponent.CheckSkillCanBegin条件不满足 [技能Id: 12][技能名: 召唤幻象]'
                  f'[当前技能: 11][当前技能名: 技能1][原因: 技能处于CD中]'),
        line(3.0, ask(A, 13, '大招', 'CharacterInputComponent.ExecuteSkill.QueryInputCaches')),
        line(3.01, f'{A} 开启大招时停'),
        line(3.01, f'{A} 开启副本时停'),
        line(3.2, ask(A, 14, '协同攻击被动', TRIGGER, 'BeginSkill')),
        line(3.3, f'{A_BUFF} 本地移除buff [buffId: 5][原因: 因为tag 角色.Common.BUFF通用标识.协奏充能完成的变化触发]'),
        f'[{stamp(4.0)}][300][GameThread]LogNiagara: Warning: 特效太多了 开启大招时停',
        line(5.0, f'LoginSuccess token: {SECRET} userName: someone', module='Login'),
        line(7.01, f'{A} 结束大招时停'),
        line(7.01, f'{A} 结束副本时停'),
        line(7.5, f'{A_BUFF} 本地添加buff [buffId: 3027][原因: ClearElementEnergy消耗元素能量]'),
        line(7.5, '开始切换角色 [CreatureDataId: 102]', module='SceneTeam'),
        line(7.5, ask(B, 21, 'QTE', TRIGGER, 'BeginSkill')),
        line(9.0, '开始切换角色 [CreatureDataId: 103]', module='SceneTeam'),
        line(9.05, ask(C, 31, '共鸣技能')),
        line(10.0, f'{BOSS_STATE} 客户端先行切换状态 [from: 第三阶段狂暴状态][to: 第三阶段瘫痪状态]'),
        line(10.2, f'{BOSS_STATE} 客户端先行切换状态 [from: 无受击3_1][to: 地面受击3_1]'),
        line(12.0, f'{BOSS_STATE} 客户端先行切换状态 [from: 瘫痪开始][to: 瘫痪循环]'),
        line(12.5, f'{BOSS} 激活破弱按钮 [socket: HitCase]'),
        line(13.0, ask(BOSS, 901, '三连砍', 'AI', 'BeginSkill')),
        line(13.5, ask(SUMMON, 951, '领域开启', TRIGGER, 'BeginSkill')),
        line(14.0, 'RemoveHatredItem [Actor: BP_MB1TestBossMd10011_C_2147400900][entityId: 0][reason: Dead]',
             module='AI'),
        line(14.0, 'RemoveHatredItem [Actor: BP_MB1TestBossMd10011_C_2147400900][entityId: 0][reason: Dead]',
             module='AI'),
        line(15.0, '[OpenViewAsync]请求打开界面 [界面名称: NetWorkMaskView]', module='UiManager'),
        line(15.5, '[OpenViewAsync]请求打开界面 [界面名称: TestSettlementView]', module='UiManager'),
    ]


def outside_lines():
    early = '[2026.12.14-00.40.00:000][1][GameThread]Sharphereal: Display: [C#][1][Info][CombatInfo][WCL][1] ' \
            + ask(A, 99, '早就放过的')
    late = '[2026.12.14-00.59.00:000][1][GameThread]Sharphereal: Display: [C#][1][Info][CombatInfo][WCL][1] ' \
           + ask(A, 98, '打完以后放的')
    return early, late


def write_log(path, lines, xor=True, header='Log file open, [2026.12.14-00.40.00]'):
    text = '\r\n'.join([header] + lines) + '\r\n'
    raw = BOM + text.encode('utf-8')
    with open(path, 'wb') as f:
        f.write(raw.translate(ENC) if xor else raw)
    # 修改时间就是最后一行写进去的时候(认时区偏移拿它比)
    last = g.stamp_epoch(lines[-1][1:24]) + 1
    os.utime(path, (last, last))


def make_log_dir(folder, xor=True, split=None):
    """游戏日志文件夹: Client.log 一份; split 给了就在那一行切开, 前半截改名成备份(游戏满 20MB 轮换)。"""
    early, late = outside_lines()
    lines = [early] + fight_lines() + [late]
    logs = os.path.join(folder, 'Saved', 'Logs')
    os.makedirs(logs)
    if split is None:
        write_log(os.path.join(logs, g.LOG_NAME), lines, xor)
    else:
        cut = lines[split][1:20]
        write_log(os.path.join(logs, f'Client-backup-2026.12.14-00.40.00-{cut}.log'), lines[:split], xor)
        write_log(os.path.join(logs, g.LOG_NAME), lines[split:], xor, header=f'Log file open, [{cut}]')
        # 不相干的旧备份: 时间对不上, 不读
        write_log(os.path.join(logs, 'Client-backup-2026.12.13-10.00.00-2026.12.13-10.05.00.log'),
                  [line(0, ask(A, 97, '昨天的'))], xor)
    return logs


class FormatTest(unittest.TestCase):
    def test_detects_formats(self):
        self.assertEqual(g.log_format((BOM + b'Log file open, [2026').translate(ENC)), 'xor')
        self.assertEqual(g.log_format(BOM + b'Log file open, [2026'), 'plain')
        self.assertEqual(g.log_format(b'[2026.12.14-00.50.00:000][1]'), 'plain')
        self.assertIsNone(g.log_format(bytes(range(40))))

    def test_stamps(self):
        self.assertEqual(g.epoch_stamp(WALL0 + 1.25), '2026.12.14-00.50.01:250')
        self.assertAlmostEqual(g.stamp_epoch('2026.12.14-00.50.01:250') - WALL0, 1.25)
        for ms in range(1000):
            value = f'2026.12.14-00.50.01:{ms:03d}'
            self.assertEqual(g.epoch_stamp(g.stamp_epoch(value)), value)

    def test_log_dir_from_exe(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        logs = os.path.join(folder, 'Client', 'Saved', 'Logs')
        os.makedirs(logs)
        open(os.path.join(logs, g.LOG_NAME), 'wb').close()
        exe = os.path.join(folder, 'Client', 'Binaries', 'Win64', 'Client-Win64-Shipping.exe')
        self.assertEqual(g.log_dir_from_exe(exe), logs)
        self.assertEqual(g.log_dir_from_exe(os.path.join(folder, 'launcher.exe')), logs)
        self.assertEqual(g.find_log_dir([None, os.path.join(folder, 'nowhere', 'x.exe'), exe]), logs)
        self.assertIsNone(g.log_dir_from_exe(None))


class ReadTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)

    def test_window_only_and_small_chunks(self):
        logs = make_log_dir(self.folder)
        path = os.path.join(logs, g.LOG_NAME)
        start, end = g.epoch_stamp(WALL0 - 3), g.epoch_stamp(WALL0 + 26)
        whole = g.read_window(path, start, end)
        # 二分和分块: 块小到每块只有几行, 结果一样
        with mock.patch.object(g, 'CHUNK', 300):
            chunked = g.read_window(path, start, end)
        self.assertEqual(whole, chunked)
        texts = [text for _, text in whole]
        self.assertFalse(any('早就放过的' in t or '打完以后放的' in t for t in texts))
        self.assertTrue(any('技能1' in t for t in texts))
        self.assertFalse(any('LogNiagara' in t for t in texts))  # 不是 C# 层的行
        self.assertFalse(any(SECRET in t for t in texts))  # 不是要的几种行, 解码前就丢了

    @unittest.skipUnless(os.name == 'nt', '只有 Windows 上打开着的文件不让改名')
    def test_reading_does_not_block_rotation(self):
        path = os.path.join(self.folder, g.LOG_NAME)
        with open(path, 'wb') as f:
            f.write(b'x' * 10)
        with g._open_shared(path) as f:
            f.read(1)
            os.rename(path, os.path.join(self.folder, 'Client-backup-x.log'))  # 游戏满 20MB 轮换

    def test_picks_backups_by_name(self):
        logs = make_log_dir(self.folder, split=8)
        start, end = g.epoch_stamp(WALL0 - 3), g.epoch_stamp(WALL0 + 26)
        names = [os.path.basename(p) for p in g.log_files(logs, start, end)]
        self.assertEqual(len(names), 2)
        self.assertTrue(names[0].startswith('Client-backup-2026.12.14-00.40.00-'))
        self.assertEqual(names[1], g.LOG_NAME)

    def test_clock_shift(self):
        logs = make_log_dir(self.folder)
        path = os.path.join(logs, g.LOG_NAME)
        last = g.stamp_epoch('2026.12.14-00.59.00:000')
        os.utime(path, (last + 2, last + 2))
        self.assertEqual(g.clock_shift(path), 0)
        os.utime(path, (last + 8 * 3600, last + 8 * 3600))  # 日志记的是 UTC, 本机东八区
        self.assertEqual(g.clock_shift(path), -8 * 3600)

    def test_reads_plain_log_as_well(self):
        logs = make_log_dir(self.folder, xor=False)
        path = os.path.join(logs, g.LOG_NAME)
        start, end = g.epoch_stamp(WALL0 - 3), g.epoch_stamp(WALL0 + 26)
        texts = [text for _, text in g.read_window(path, start, end)]
        self.assertTrue(any('技能1' in t for t in texts))


class LiveTest(unittest.TestCase):
    """边打边读(悬浮按键框)。"""

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = os.path.join(self.folder, g.LOG_NAME)
        write_log(self.path, [line(-1, ask(A, 10, '开打前的')), line(0.1, ask(A, 11, '普攻1'))])
        self.live = g.LiveLog(self.folder, WALL0)
        self.addCleanup(self.live.close)

    def write(self, text):
        with open(self.path, 'ab') as f:
            f.write(text.encode('utf-8').translate(ENC))

    def read(self):
        events, at = self.live.read()
        return [event.get('n', event['k']) for event in events], at

    def test_request_then_cast_across_reads_and_replay(self):
        requested, _ = self.live.read()
        self.write(line(0.12, ask(A, 11, '普攻1', method='BeginSkill')) + '\r\n')
        actual, _ = self.live.read()
        self.assertTrue(requested[-1]['requested'])
        self.assertEqual(actual[0]['t0'], 0.1)
        self.assertNotIn('requested', actual[0])
        replay = g._Parser(WALL0)
        replay._skill_line(0.1, 101, 'Player', ask(A, 11, '普攻1'))
        replay._skill_line(0.12, 101, 'Player', ask(A, 11, '普攻1', method='BeginSkill'))
        self.assertEqual(replay.events, actual)

    def test_reads_what_is_new(self):
        self.assertEqual(self.read(), (['开打前的', '普攻1'], 0.1))
        self.assertEqual(self.read(), ([], None))
        first, second = line(0.4, ask(A, 12, '普攻2')), line(0.5, '别的', module='UiManager')
        self.write(first[:60])  # 一行只写了一半
        self.assertEqual(self.read(), ([], None))
        self.write(first[60:] + '\r\n' + second + '\r\n')
        events, at = self.live.read()
        self.assertEqual(([event['n'] for event in events], at), (['普攻2'], 0.5))
        self.write(line(0.45, f'{A} BaseSkillComponent.DoSkillEnd [技能Id: 12][技能名: 普攻2]') + '\r\n')
        end, _ = self.live.read()
        self.assertNotIn('d', events[0])
        self.assertEqual(end, [{'k': 'skill_end', 't': 0.45, 't0': 0.4, 'w': 101, 'id': 12, 'd': 0.05}])

    def test_goes_on_after_rotation(self):
        self.write(line(0.6, ask(A, 12, '普攻2')) + '\r\n半行')
        self.assertEqual(self.read(), (['开打前的', '普攻1', '普攻2'], 0.6))
        os.truncate(self.path, 0)  # 写满了: 游戏抄走一份备份, 原地清空从头写
        self.assertEqual(self.read(), ([], None))
        self.write(line(0.8, ask(A, 13, '普攻3')) + '\r\n')
        self.assertEqual(self.read(), (['普攻3'], 0.8))


class ParseTest(unittest.TestCase):
    def setUp(self):
        lines = [(text[1:24], text) for text in fight_lines()]
        self.data = g.parse_lines(lines, WALL0)
        self.events = self.data['events']

    def kinds(self, kind):
        return [e for e in self.events if e['k'] == kind]

    def test_skills_and_rejections(self):
        skills = self.kinds('skill')
        first = skills[0]
        self.assertEqual((first['t'], first['w'], first['n'], first['how'], first['d']), (1.0, 101, '技能1', 'in', 0.4))
        rejected = self.kinds('rej')
        self.assertEqual(len(rejected), 1)  # 请求那一行变成了没放出来, 不再算一次出招
        self.assertEqual((rejected[0]['n'], rejected[0]['why'], rejected[0]['cur']), ('召唤幻象', '技能处于CD中', '技能1'))
        self.assertNotIn('召唤幻象', [s['n'] for s in skills])
        ult = next(s for s in skills if s['n'] == '大招')
        self.assertEqual(ult['how'], 'cache')
        self.assertTrue(g.is_minor(next(s for s in skills if s['n'] == '协同攻击被动')))

    def test_stops_concerto_and_swaps(self):
        stops = {e['x']: e for e in self.kinds('stop')}
        self.assertEqual((stops['u']['t'], stops['u']['t2'], stops['u']['n']), (3.01, 7.01, '大招'))
        self.assertEqual(stops['d']['t2'], 7.01)
        self.assertEqual([e['t'] for e in self.kinds('con')], [3.3])
        self.assertEqual([e['t'] for e in self.kinds('use')], [7.5])
        swaps = self.kinds('swap')
        self.assertEqual([(e['w'], e.get('out')) for e in swaps], [(102, 101), (103, None)])

    def test_monsters(self):
        self.assertEqual([(e['t'], e['s']) for e in self.kinds('mon')], [(10.0, '瘫痪')])
        self.assertEqual([(e['t'], e['w']) for e in self.kinds('dead')], [(14.0, 900)])
        self.assertEqual([e['t'] for e in self.kinds('brk')], [12.5])
        self.assertEqual([e['n'] for e in self.kinds('mskill')], ['三连砍'])
        self.assertEqual([e['n'] for e in self.kinds('ui')], ['TestSettlementView'])
        self.assertNotIn('950', self.data['actors'])  # 召唤物不算怪
        self.assertEqual(self.data['actors']['900'], {'bp': 'MB1TestBossMd10011', 'kind': 'Monster'})
        self.assertEqual(g.monster_label('MB1TestBossMd10011'), 'TestBoss')

    def test_texts(self):
        game = g.GameLog(json.loads(json.dumps(self.data)))
        game.slots = {101: 0, 102: 1, 103: 2}
        names = {0: 'Hsin', 1: 'Lily', 2: 'Suoming'}

        def name(eid):
            return game.name(eid, names.get)

        texts = [g.game_text(e, name) for e in game.events]
        self.assertIn('Hsin 召唤幻象 没放出来: 技能处于CD中  (正在 技能1)', texts)
        self.assertIn('Hsin 大招 演出 4.00s', texts)
        self.assertIn('Hsin 延奏 → Lily 变奏入场', texts)
        self.assertIn('TestBoss 瘫痪', texts)
        self.assertIn('Hsin 大招  (预输入)', texts)
        self.assertEqual(game.stop_at(5.0)['n'], '大招')
        self.assertIsNone(game.stop_at(8.0))
        self.assertIn('没放出来 1', game.summary())


class SlotTest(unittest.TestCase):
    ACTORS = {101: {'bp': 'Alpha', 'kind': 'Player'}, 102: {'bp': 'Beta', 'kind': 'Player'},
              103: {'bp': 'Suoming', 'kind': 'Player'}, 900: {'bp': 'MB1X', 'kind': 'Monster'}}

    def test_swaps_vote_with_switch_keys(self):
        events = [{'t': 2.01, 'k': 'swap', 'w': 102}, {'t': 5.012, 'k': 'swap', 'w': 101},
                  {'t': 8.0, 'k': 'swap', 'w': 102}]
        presses = [(2.0, 1), (5.0, 2), (5.035, 2), (7.99, 1)]
        # 101 那次换人前按的是 3: 101 是 3 号位; 103 一票没有, 蓝图名和队伍里的类名一样认 1 号位
        slots = g.map_slots(events, self.ACTORS, presses, names={0: 'Suoming', 1: 'Lily', 2: 'Hsin'})
        self.assertEqual(slots, {102: 1, 101: 2, 103: 0})

    def test_field_votes_and_one_slot_each(self):
        events = [{'t': t, 'k': 'skill', 'w': 101, 'how': 'in'} for t in (1.0, 1.5, 2.0)]
        events.append({'t': 3.0, 'k': 'skill', 'w': 102, 'how': 'in'})
        slots = g.map_slots(events, self.ACTORS, [], field_slot=lambda t: 0)
        self.assertEqual(slots, {101: 0})  # 102 也投了 0 号位, 但票少


class CaptureTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.run_path = os.path.join(self.folder, '20261214_005000_Hsin__Lily__Suoming.jsonl')

    def capture(self, logs):
        path = g.capture(self.run_path, WALL0, WALL0 + 16.0, log_dir=logs)
        self.assertEqual(path, g.game_log_path(self.run_path))
        with open(path, encoding='utf-8') as f:
            return f.read()

    def test_writes_events_without_raw_lines(self):
        text = self.capture(make_log_dir(self.folder))
        data = json.loads(text)
        self.assertEqual(data['files'], [g.LOG_NAME])
        self.assertEqual((data['from'], data['to']), (-g.MARGIN_BEFORE, 16.0 + g.MARGIN_AFTER))
        self.assertEqual(len([e for e in data['events'] if e['k'] == 'rej']), 1)
        for word in (SECRET, 'someone', 'Sharphereal', '2147400001', '早就放过的', '打完以后放的'):
            self.assertNotIn(word, text)
        self.assertFalse(os.path.exists(g.game_log_path(self.run_path) + '.part'))

    def test_run_across_rotation(self):
        data = json.loads(self.capture(make_log_dir(self.folder, split=8)))
        self.assertEqual(len(data['files']), 2)
        whole = g.parse_lines([(t[1:24], t) for t in fight_lines()], WALL0)
        self.assertEqual(data['events'], whole['events'])

    def test_errors(self):
        with mock.patch.object(g, 'find_log_dir', return_value=None):
            with self.assertRaises(g.GameLogError):
                g.capture(self.run_path, WALL0, WALL0 + 16)
        logs = make_log_dir(self.folder)
        with self.assertRaises(g.GameLogError):
            g.capture(self.run_path, WALL0 + 3600, WALL0 + 3700, log_dir=logs)  # 日志里没有这段
        self.assertFalse(os.path.exists(g.game_log_path(self.run_path)))


    def test_recording_to_replay(self):
        from src.coco.recorder.recording import Recorder, _prune
        from src.coco.recorder.RecorderTab import game_events
        root = Path(self.folder)
        folder = root / '20261214_005000_000000'
        folder.mkdir()
        path = folder / 'events.jsonl'
        path.touch()
        run = SimpleNamespace(path=folder, wall_start=WALL0, ending={'t': 16}, error=None)
        recorder = Recorder(SimpleNamespace(executor=None), root=root)
        with mock.patch.object(g, 'find_log_dir', return_value=make_log_dir(self.folder)):
            recorder._capture_game_events(run)
        game = g.load_game_log(path)
        events = game_events(game, [{'kind': 'field', 't': 0, 'slot': 0}], {0: 'Alpha'}, 16)
        self.assertTrue(events)
        self.assertTrue(all(0 <= event['t'] <= 16 and event['kind'] == 'game' for event in events))
        self.assertTrue(any('Alpha' in event['message'] for event in events))
        _prune(root, 0, 0)
        self.assertFalse(folder.exists())

    def test_unknown_log_format_is_skipped(self):
        path = Path(self.folder) / g.LOG_NAME
        path.write_bytes(bytes(range(128)))
        self.assertEqual([], g.read_window(str(path), '', 'z'))
