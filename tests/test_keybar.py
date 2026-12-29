import ctypes
import os
import queue
import shutil
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from src.coco.keybar import PLACE, SHOW, flow as flow_module
from src.coco.keybar.flow import KeyFlow, flow_path, load_runs, save_runs
from src.coco.keybar.watch import Watch
from src.coco.recorder import hooks as rec_hooks

TEAM = [{'i': 0, 'n': 'Aemeath', 'cls': 'Aemeath'}, {'i': 1, 'n': 'Linnai', 'cls': 'Linnai'},
        {'i': 2, 'n': 'Mornye', 'cls': 'Mornye'}]
AEM, LIN, MOR = 0, 1, 2
KEYS = {'Resonance Key': 'e', 'Liberation Key': 'r', 'Echo Key': 'q', 'Jump Key': 'space'}


class Game:
    """按时间往 KeyFlow 里喂事件。"""

    def __init__(self, runs=(), keys=KEYS, on=None, late=False):
        self.t = 0.0
        self.flow = KeyFlow(runs)
        self.flow.feed({'e': 'start', 'team': TEAM, 'keys': keys, 'on': on, 'late': late})

    def key(self, k, wait=0.1, a='key'):
        self.flow.feed({'e': 'in', 't': self.t, 'a': a, 'k': k})
        self.t += wait

    def attack(self, times=5):
        for _ in range(times):
            self.key('left', a='click')

    def hold(self, seconds, k='left'):
        self.key(k, seconds, 'md')
        self.key(k, 0.05, 'mu')

    def field(self, slot, team=True, count=3):
        self.flow.feed({'e': 'field', 't': self.t, 'team': team, 'i': slot, 'cnt': count})
        self.t += 0.05

    def turn(self, slot, keys):
        """slot 上场按这些键: 大写是技能, A 普攻, Z 长按普攻。"""
        self.field(slot)
        for k in keys:
            if k == 'A':
                self.attack()
            elif k == 'Z':
                self.hold(0.6)
            else:
                self.key(k.lower(), 0.9)

    def log(self, *events, at=None):
        """游戏日志里来了一批: ('招名', 时刻, 其他字段) 或 ('swap', 时刻, 实体号)。"""
        batch = []
        for name, t, *rest in events:
            if name == 'swap':
                batch.append({'t': t, 'k': 'swap', 'w': rest[0] if rest else 7})
            else:
                batch.append({'t': t, 'k': 'skill', 'w': 7, 'n': name, 'how': 'in', **(rest[0] if rest else {})})
        self.flow.feed_log(batch, self.t if at is None else at)
        return batch

    @property
    def pressed(self):
        return ' '.join(self.flow.pressed)

    @property
    def coming(self):
        return ' '.join(self.flow.coming)


# 爱琳莫: 爱弥斯起手, 后面每圈从莫宁开始。同样是琳奈换爱弥斯, 第一次只平 A, 第二次才是爆发
OPENER = (AEM, 'A')
LAP = [(MOR, 'AZREZAQ'), (LIN, 'RE'), (AEM, 'A'), (LIN, 'QAZAEA'), (AEM, 'AQREAEZREAE')]


class PressTest(unittest.TestCase):
    def setUp(self):
        self.game = Game()
        self.game.field(LIN)

    def test_repeats_are_one_key(self):
        for _ in range(6):  # 连按 E 等它放出来, 中间夹着左键
            self.game.key('e', 0.07)
            self.game.key('left', 0.07, 'click')
        self.assertEqual(self.game.pressed, 'E')
        self.game.attack()
        self.assertEqual(self.game.pressed, 'E A')
        self.game.key('r')
        self.game.t += 5
        self.game.key('r')
        self.assertEqual(self.game.pressed, 'E A R R')

    def test_skill_alternates_with_attack(self):
        for _ in range(3):  # 左键和 E 轮着按, 等 E 放出来
            self.game.key('e', 0.3)
            self.game.attack(4)
        self.assertEqual(self.game.pressed, 'E A')
        self.game.key('f')  # 有没有处决要看日志
        self.assertEqual(self.game.pressed, 'E A')

    def test_hold_shows_before_release(self):
        self.game.key('left', 0.05, 'md')
        self.game.key('left', 0.1, 'mu')
        self.assertEqual(self.game.pressed, 'A')
        self.game.key('left', 0.0, 'md')
        self.assertFalse(self.game.flow.tick(self.game.t + 0.15))
        self.assertTrue(self.game.flow.tick(self.game.t + 0.25))
        self.assertEqual(self.game.pressed, 'A 长按A')
        self.game.t += 1
        self.game.key('left', a='mu')
        self.assertEqual(self.game.pressed, 'A 长按A')

    def test_pulsed_hold_is_one(self):
        game = Game()
        game.field(LIN)
        for _ in range(4):  # 按住 0.6 秒, 松一下又按住
            game.hold(0.6)
        self.assertEqual(game.pressed, '长按A')
        game.t += 0.4
        game.hold(0.6)
        self.assertEqual(game.pressed, '长按A 长按A')

    def test_opener_before_the_first_look(self):
        game = Game([[(AEM, ['A', 'E', 'R'], [0] * 3), (MOR, ['E'], [0])]], on=AEM)
        self.assertEqual((game.flow.cls, game.coming), ('Aemeath', 'A E R'))
        game.attack()
        game.key('e')  # 打了好几秒轴才第一次看队伍栏
        self.assertEqual((game.pressed, game.coming), ('A E', 'R'))
        game.field(AEM)
        self.assertEqual((game.pressed, len(game.flow.turns)), ('A E', 1))

    def test_opener_is_someone_else(self):
        for switched, turns in ((False, [(MOR, ['A'], [0])]), (True, [(AEM, ['A'], [0])])):
            game = Game(on=AEM)
            game.attack()
            if switched:
                game.key('3')
            game.field(MOR)
            self.assertEqual(game.flow.cls, 'Mornye')
            self.assertEqual(game.flow._history(), turns)

    def test_noise_is_dropped(self):
        self.game.key('r')
        self.game.field(-1, team=False)
        self.game.key('f')  # 大招演出里框架一直按的
        self.game.attack()
        self.game.field(LIN)
        self.game.key('middle', a='click')
        self.game.key('a')  # 走路
        self.game.key('1')
        self.game.attack(3)  # 等换人时点的
        self.game.field(MOR, count=2)  # HUD 没认全, 认的人不准
        self.assertEqual((self.game.flow.cls, self.game.pressed), ('Linnai', 'R'))
        self.game.field(AEM, count=2)  # 就是刚按的切人键, 信
        self.assertEqual((self.game.flow.cls, self.game.pressed), ('Aemeath', ''))

    def test_uses_key_settings(self):
        game = Game(keys={**KEYS, 'Resonance Key': 'x'})
        game.field(LIN)
        game.key('x')
        self.assertEqual(game.pressed, 'E')


class GameLogTest(unittest.TestCase):
    """按游戏日志里真打出来的标。"""

    def setUp(self):
        self.game = Game()
        self.game.field(AEM)

    def test_counts_attacks_that_came_out(self):
        self.game.log()
        self.game.attack(10)
        self.assertEqual(self.game.pressed, '')  # 点了, 还没打出来
        self.game.log(('普攻1', 0.1), ('普攻2', 0.5), ('普攻3', 0.9))
        self.assertEqual(self.game.pressed, 'A A A')
        self.game.key('e')
        self.assertEqual(self.game.pressed, 'A A A E')
        self.game.log(('共鸣技能', 1.06))
        self.assertEqual(self.game.pressed, 'A A A E')

    def test_request_and_cast_are_one_attack(self):
        self.game.attack(10)
        begin = dict(k='skill', t=0.1, w=7, id=1, how='in', n='普攻1')
        self.game.flow.feed_log([dict(begin, requested=True)], 0.1)
        self.game.flow.feed_log([dict(begin, t=0.12, t0=0.1)], 0.12)
        self.assertEqual(self.game.pressed, 'A')
        self.game.flow.feed_log([dict(k='skill_end', t0=0.12, t=0.14, w=7, id=1, d=0.02)], 0.14)
        self.assertEqual(self.game.pressed, '')

    def test_corrections_after_keybar_drain(self):
        from src.coco.gamelog_hub import GameLogHub
        from src.coco.keybar.bar import _HubKeyBarLog

        adapter = _HubKeyBarLog(GameLogHub(), 1000.0)
        self.addCleanup(adapter.close)
        self.game.attack(10)
        begin = {'t': 1000.1, 'k': 'skill', 'w': 7, 'id': 1, 'how': 'in', 'n': '普攻1'}
        other = dict(begin, t=1000.5, id=2, n='普攻2')
        adapter._sub.push([begin, other], 1000.5, [])
        self.game.flow.feed_log(*adapter.drain())
        self.assertEqual(self.game.pressed, 'A A')
        corrections = [{'k': 'rej', 't0': 1000.1, 't': 1000.12, 'w': 7, 'id': 1},
                       {'k': 'skill_end', 't0': 1000.5, 't': 1000.53, 'w': 7, 'id': 2, 'd': 0.03}]
        adapter._sub.push(corrections, 1000.53, [])
        self.game.flow.feed_log(*adapter.drain())
        self.assertEqual(self.game.pressed, '')
        self.assertEqual(begin['k'], 'skill')
        self.assertNotIn('d', other)
        adapter._sub.push([begin], 1000.6, [])
        adapter._sub.mark_gap()
        adapter._sub.push([dict(other, t=1000.8)], 1000.85, [])
        events, at = adapter.drain()
        self.assertTrue(adapter.gap)
        self.assertEqual(([e['t'] for e in events], at), ([0.8], 0.85))
        adapter.drain()
        self.assertFalse(adapter.gap)

    def test_cloud_does_not_open_local_reader(self):
        from src.coco.keybar import bar
        task = SimpleNamespace(is_browser=lambda: True)
        with mock.patch.object(bar, 'get_gamelog_hub') as get_hub, mock.patch.object(bar, '_AsyncLiveLog') as open_log:
            self.assertIsNone(bar.KeyBar._open_log(0, task))
            get_hub.assert_not_called()
            open_log.assert_not_called()

    def test_attack_that_came_out_before_the_skill(self):
        self.game.log()
        self.game.attack(3)
        for _ in range(4):  # E 一直按到放出来, 中间又挥了一刀
            self.game.key('e', 0.1)
            self.game.key('left', 0.1, 'click')
        self.game.log(('普攻1', 0.1), ('普攻2', 0.6), ('共鸣技能', 0.99))
        self.assertEqual(self.game.pressed, 'A A E')

    def test_what_is_not_an_attack(self):
        self.game.log()
        self.game.attack(20)
        self.game.log(('普攻1', 0.1, {'d': 0.03}), ('普攻1', 0.2), ('长按普攻', 0.5), ('召唤幻象', 0.7),
                      ('空中-I', 0.9), ('普攻2', 1.0, {'k': 'rej'}), ('普攻3', 1.2, {'how': 'trig'}))
        self.assertEqual(self.game.pressed, 'A A')

    def held(self, seconds, *events):
        """左键按住这么久了, 日志里来了这些。"""
        self.game.t = seconds
        self.game.flow.tick(seconds)
        self.game.log(*events)
        return self.game.pressed

    def test_heavy_attack(self):
        self.game.log()
        self.game.key('left', 0, 'md')
        first, = self.game.log(('普攻1', 0.1))
        self.assertEqual(self.game.pressed, '')  # 是点还是长按还不知道
        self.assertEqual(self.held(0.36), '')    # 是普攻还是会变成重击还不知道
        first['d'] = 0.27
        self.assertEqual(self.held(0.5, ('重击', 0.37)), '长按A')
        self.assertEqual(self.held(1.5, ('普攻1', 1.0)), '长按A A')  # 打完重击一直按着, 又接着打普攻
        self.game.key('left', 0.5, 'click')  # 没松开, 直接用点一下代替
        self.game.log(('普攻2', self.game.t - 0.4))
        self.assertEqual(self.game.pressed, '长按A A A')

    def test_attacks_while_holding(self):
        """按住左键连着打普攻: 打出来几下标几下。"""
        self.game.log()
        self.game.key('left', 0, 'md')
        self.assertEqual(self.held(0.35, ('普攻1', 0.1)), '')
        self.assertEqual(self.held(0.45), 'A')
        self.assertEqual(self.held(0.6, ('普攻2', 0.5)), 'A A')
        self.assertEqual(self.held(1.6, ('普攻3', 1.1, {'d': 0.02}), ('空中终结重击', 1.12)), 'A A 长按A')
        self.game.key('left', 0.1, 'mu')
        self.game.key('e')
        self.assertEqual(self.game.pressed, 'A A 长按A E')

    def test_other_keys_while_holding(self):
        self.game.log()
        self.game.key('left', 0, 'md')
        self.held(0.6, ('普攻1', 0.1, {'d': 0.4}))
        self.game.key('e')
        self.assertEqual(self.held(1.0, ('斩月', 0.61)), 'A E')  # E 放出来的, 不是蓄力

    def test_known_attacks_do_not_flash_as_a_hold(self):
        lap = [(AEM, ['A', 'A', 'E'], [0] * 3), (MOR, ['E'], [0])]
        for runs, waiting in (([], '长按A'), ([lap], '')):
            self.game = Game(runs)
            self.game.field(AEM)
            self.game.log()
            self.game.key('left', 0, 'md')  # 上一招还没收, 按住了一会儿才打出来
            self.assertEqual(self.held(0.9), waiting)
            self.assertEqual(self.held(1.3, ('普攻1', 0.9)), 'A')

    def test_attack_that_comes_with_the_switch(self):
        for keys, pressed in (('left', 'A A'), ('e', 'E')):
            game = Game()
            game.field(AEM)
            game.key('2', 0.1)
            game.log(('swap', 0.12), ('普攻1', 0.121, {'how': 'bp', 'd': 0.4}))
            game.field(LIN)
            for _ in range(5):
                game.key(keys, 0.1, 'click' if keys == 'left' else 'key')
            if keys == 'left':
                game.log(('普攻2', 0.6))
            self.assertEqual((game.flow.cls, game.pressed), ('Linnai', pressed))

    def test_execute_only_when_it_came_out(self):
        self.game.log()
        for _ in range(5):
            self.game.key('f', 0.1)
            self.game.key('left', 0.1, 'click')
        self.assertEqual(self.game.pressed, '')
        self.game.log(('手枪破弱', 0.3, {'how': 'trig'}), ('普攻1', 0.8))
        self.assertEqual(self.game.pressed, 'F A')

    def test_skill_retried_among_other_keys(self):
        self.game.log()
        for _ in range(6):  # 左键、F 不停, 每 0.6 秒补一下 E
            for k in ('left', 'f', 'left', 'f'):
                self.game.key(k, 0.1, 'click' if k == 'left' else 'key')
            self.game.key('e', 0.2)
        self.assertEqual(self.game.pressed, 'E')
        self.game.log(('普攻1', 0.5), ('技能', 1.66), ('普攻2', 2.3), ('普攻3', 2.9))
        self.assertEqual(self.game.pressed, 'A E A A')

    def test_several_stages(self):
        """一直按着能接着放好几段的, 放出来几段标几下。"""
        self.game.log()
        for _ in range(8):
            self.game.key('e', 0.2)
        self.game.log(('地面E', 0.06, {'d': 0.6}), ('空中E', 0.67, {'d': 0.8}), ('空中E', 1.48, {'d': 0.02}))
        self.assertEqual(self.game.pressed, 'E E')
        for _ in range(8):
            self.game.key('space', 0.2)
        self.game.log(('飞跃1', 1.7, {'d': 0.7}), ('飞跃2', 2.4, {'how': 'cache', 'd': 0.6}), ('飞跃3', 3.0))
        self.assertEqual(self.game.pressed, 'E E 跳 跳 跳')
        for _ in range(4):
            self.game.key('q', 0.12)
        # 一直没放出来, 每按一次日志里记一条
        self.game.log(*[('技能', self.game.t - at) for at in (0.48, 0.36, 0.24, 0.11)])
        self.assertEqual(self.game.pressed, 'E E 跳 跳 跳 Q')

    def test_whose_move_it_is(self):
        self.game.log()
        self.game.key('r', 0.2)  # 没反应
        self.game.key('space', 0.7)
        self.game.key('q', 0.01)
        self.game.key('r', 0.1)
        self.game.log(('飞跃1', 0.26), ('召唤幻象', 0.96, {'d': 0.0}), ('大招', 0.97))
        self.assertEqual(self.game.pressed, 'R 跳 Q R')

    def test_same_move_logged_twice(self):
        self.game.log()
        self.game.attack(3)
        self.game.log(('普攻1', 0.1), ('普攻1', 0.1, {'d': 0.4}), ('普攻2', 0.5))
        self.assertEqual(self.game.pressed, 'A A')

    def test_turn_starts_when_the_game_switched(self):
        self.game.log()
        self.game.attack(5)
        self.game.key('2', 0.2)
        self.game.field(LIN)  # 队伍栏晚一点才认出来
        self.game.attack(5)
        self.game.log(('普攻1', 0.1), ('swap', 0.57), ('普攻1', 0.62), ('普攻2', 1.0))
        self.assertEqual([keys for _, keys, _ in self.game.flow._history()], [['A'], ['A', 'A']])

    def test_switches_before_the_team_bar(self):
        """日志说换人了就换过去, 有的轴一两秒才看一次队伍栏。"""
        self.game.log()
        self.game.key('e', 0.4)
        self.game.key('2', 0.1)
        self.game.log(('swap', 0.46, 11))
        self.assertEqual((self.game.flow.cls, self.game.pressed), ('Linnai', ''))
        self.game.field(AEM)  # 看的还是换人以前的画面
        self.game.key('r', 1.5)
        self.assertEqual((self.game.flow.cls, self.game.pressed), ('Linnai', 'R'))
        self.game.field(LIN)
        self.assertEqual([turn.slot for turn in self.game.flow.turns], [AEM, LIN])

    def test_first_look_is_someone_else(self):
        game = Game(on=AEM)
        game.log(('swap', 0.01))
        game.key('2', 0.2)
        game.field(LIN)
        self.assertEqual([turn.slot for turn in game.flow.turns], [AEM, LIN])

    def test_someone_falls(self):
        """场上的人倒了, 没按切人键就换了人: 上过场的认得出是谁, 没上过的等队伍栏。"""
        self.game.log()
        for slot, who in ((LIN, 11), (AEM, 12)):
            self.game.key(str(slot + 1), 0.05)
            self.game.field(slot)
            self.game.log(('swap', self.game.t - 0.08, who))
            self.game.key('e', 1.5)
        self.game.log(('swap', self.game.t - 0.1, 11))
        self.assertEqual((self.game.flow.cls, self.game.pressed), ('Linnai', ''))
        self.game.key('e', 1.5)
        fell = self.game.t
        self.game.attack(4)
        self.game.log(('swap', fell, 13), ('普攻1', fell + 0.1))
        self.assertEqual((self.game.flow.cls, self.game.pressed), ('Linnai', 'E'))
        self.game.field(MOR)
        self.assertEqual((self.game.flow.cls, self.game.pressed), ('Mornye', 'A'))

    def test_without_log_a_string_is_one(self):
        self.game.attack(5)
        self.game.log(('普攻1', 0.06), ('普攻2', 0.3))
        self.assertEqual(self.game.pressed, 'A A')
        self.game.flow.tick(self.game.t + 3)  # 日志断了
        self.assertEqual(self.game.pressed, 'A')


class ComingTest(unittest.TestCase):
    def play(self, game, laps=1):
        game.turn(*OPENER)
        for _ in range(laps):
            for slot, keys in LAP:
                game.turn(slot, keys)

    def test_second_lap_knows_the_rest(self):
        game = Game()
        self.play(game)
        for slot, keys in LAP[:3]:
            game.turn(slot, keys)
        self.assertEqual((game.flow.cls, game.coming), ('Aemeath', ''))
        game.turn(LIN, '')
        self.assertEqual(game.coming, 'Q A 长按A A E A')
        game.key('q')
        game.attack()
        self.assertEqual((game.pressed, game.coming), ('Q A', '长按A A E A'))
        game.turn(AEM, '')
        self.assertEqual(game.coming, 'A Q R E A E 长按A R E A E')

    def test_does_not_guess_from_another_place(self):
        game = Game()
        game.turn(*OPENER)
        game.turn(MOR, 'AZ')
        game.turn(AEM, '')  # 上次是起手, 这次是莫宁换来的
        self.assertEqual(game.coming, '')

    def test_skipped_and_extra_keys(self):
        game = Game()
        self.play(game, 2)
        for slot, keys in LAP[:4]:
            game.turn(slot, keys)
        game.turn(AEM, 'AR')  # 这圈没按 Q
        self.assertEqual(game.coming, 'E A E 长按A R E A E')
        game.key('space', 0.9)  # 多跳了一下
        self.assertEqual((game.pressed, game.coming), ('A R 跳', 'E A E 长按A R E A E'))

    def test_next_fight_starts_with_the_flow(self):
        game = Game()
        self.play(game)
        game.turn(MOR, 'AZ')  # 打到一半结束的这段不能拿来当整段
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder)
        path = os.path.join(folder, '还没有的文件夹', '一队.json')
        self.assertEqual(load_runs(path), [])
        save_runs(path, game.flow.runs())
        self.assertEqual(load_runs(path), game.flow.runs())
        again = Game(load_runs(path))
        again.turn(*OPENER)
        again.turn(MOR, '')
        self.assertEqual(again.coming, 'A 长按A R E 长按A A Q')

    def test_starts_halfway(self):
        game = Game()
        self.play(game)
        runs = game.flow.runs()
        late = Game(runs, on=AEM, late=True)
        self.assertEqual(late.coming, '')  # 不是开局那一段
        late.turn(AEM, 'A')
        late.turn(MOR, 'A')
        self.assertEqual(late.coming, '长按A R E 长按A A Q')
        late.turn(LIN, 'R')
        self.assertEqual(late.flow.runs(), runs)  # 前面少一截, 不拿来当下一局的


class HeldTest(unittest.TestCase):
    """长按按住了多久、这次大概要按多久"""

    def setUp(self):
        self.game = Game([[(LIN, ['A', '长按A', 'E'], [0, 1.5, 0]), (MOR, ['E'], [0])]], on=LIN)
        self.game.attack()

    def held(self, passed=0.0):
        self.game.t += passed
        self.game.flow.tick(self.game.t)
        return self.game.flow.held and tuple(round(value, 2) for value in self.game.flow.held)

    def test_as_long_as_last_time(self):
        self.assertIsNone(self.held())
        self.game.key('left', a='md', wait=0)
        self.assertEqual(self.held(0.3), (0.5, 1.5))
        self.game.t += 0.6
        self.game.key('left', a='mu', wait=0)
        self.assertEqual(self.held(0.1), (0.5, 1.5))  # 可能马上又按住, 先不算按完
        self.assertEqual(self.held(0.15), (0.5, 0.9))
        self.game.key('e')
        self.assertIsNone(self.held())

    def test_first_time_is_unknown(self):
        self.game.key('r')
        self.game.key('e', a='kd', wait=0)
        self.assertEqual((self.held(0.3), self.game.pressed), ((0.6, 0), 'A R 长按E'))
        self.game.key('e', a='ku', wait=0)
        self.assertEqual(self.held(0.3), (0.6, 0.3))

    def test_length_written_in_the_code(self):
        self.game.flow.feed({'e': 'in', 't': 0.5, 'a': 'key', 'k': 'e', 'dt': 1.2})  # send_key('e', down_time=1.2)
        self.assertEqual((self.held(), self.game.pressed), ((0.5, 1.2), 'A 长按E'))
        self.assertEqual(self.held(1.0), (0.5, 1.2))
        self.assertEqual(self.held(0.5), (0.5, 1.2))

    def test_pulses_are_one_hold(self):
        self.game.hold(0.6)
        self.assertEqual(self.held(), (0.5, 1.5))
        self.game.hold(0.6)
        self.assertEqual(self.held(0.3), (0.5, 1.25))

    def test_attacks_before_the_charge(self):
        self.game.log(('普攻1', 0.1))
        self.game.key('left', a='md', wait=1.4)
        self.game.log(('普攻2', 0.6), ('普攻3', 1.1), ('重击', 1.6))
        self.assertEqual((self.held(), self.game.pressed), ((1.6, 1.5), 'A A A 长按A'))

    def test_switches_away_while_holding(self):
        self.game.key('left', a='md', wait=0.8)
        self.game.key('3', 0.05)
        self.game.field(MOR)
        self.game.key('left', a='mu')
        self.game.key('e')
        self.assertEqual(self.game.flow._history(), [(LIN, ['A', '长按A'], [0, 0.85]), (MOR, ['E'], [0])])


def make_backend():
    """一个交互后端(每次一个新的类, 套了层也不影响别的测试)。点一下是拿按下加松开拼的。"""
    class Backend:
        def __init__(self):
            self.sent = []

        def send_key(self, key, down_time=0.01):
            self.send_key_down(key)
            self.send_key_up(key)
            return '按了'

        def send_key_down(self, key, activate=True):
            self.sent.append(('按', key))

        def send_key_up(self, key):
            self.sent.append(('松', key))

        def click(self, x=-1, y=-1, move_back=False, name=None, down_time=0.01, move=False, key='left'):
            self.mouse_down(x, y, name, key)
            self.mouse_up(key)

        def right_click(self, x=-1, y=-1, move_back=False, name=None):
            self.click(x, y, key='right')

        def mouse_down(self, x=-1, y=-1, name=None, key='left'):
            self.sent.append(('按', key))

        def mouse_up(self, key='left'):
            self.sent.append(('松', key))
    return Backend()


class FightTask:
    """战斗任务里会被看的那几样。look() 是轴判了一次战斗。"""

    def __init__(self):
        self.enabled = self.running = True
        self.paused = False
        self.keys = make_backend()
        self.executor = SimpleNamespace(interaction=self.keys, paused=False, debug_mode=False)
        self.scene = SimpleNamespace(_in_team=None)
        self.key_config = KEYS
        self.chars = [type(char['cls'], (), {'index': char['i'], 'is_current_char': char['i'] == LIN})() for char in TEAM]
        self._in_combat = False

    def look(self, inside):
        from src.combat.CombatCheck import CombatCheck
        self._in_combat = inside
        return CombatCheck.in_combat(self)

    def team(self, *result):
        from src.task.BaseWWTask import BaseWWTask
        return BaseWWTask.in_team(self, result)


class WatchCase(unittest.TestCase):
    def setUp(self):
        from src.combat.CombatCheck import CombatCheck
        from src.task.BaseWWTask import BaseWWTask
        self.raw = []
        self.send_input = lambda *args: self.raw.append(args) or args[0]
        for owner, name, plain in ((CombatCheck, 'in_combat', lambda task: task._in_combat),
                                   (CombatCheck, 'reset_to_false', lambda task, reason='': False),
                                   (BaseWWTask, 'in_team', lambda task, result: result),
                                   (ctypes.windll.user32, 'SendInput', self.send_input)):
            patch = mock.patch.object(owner, name, plain)
            patch.start()
            self.addCleanup(patch.stop)
        self.task = FightTask()


class WatchTest(WatchCase):
    """挂在判战斗、认队伍栏、发按键上的那几层"""

    def setUp(self):
        super().setUp()
        self.on, self.events = True, []
        self.watch = Watch(lambda: self.on, lambda fight, event: self.events.append(event))
        self.watch.install()
        self.addCleanup(self.watch.uninstall)

    def heard(self):
        """听到了什么, 听过的不再给。"""
        out = [(e['a'], e['k'], *([e['dt']] if 'dt' in e else [])) if e['e'] == 'in' else
               (e['team'], e['i'], e['cnt']) if e['e'] == 'field' else e['e'] for e in self.events]
        self.events.clear()
        return out

    def test_one_fight(self):
        task, keys = self.task, self.task.keys
        keys.send_key('e')
        self.assertFalse(task.look(False))
        self.assertEqual(self.heard(), [])
        task.scene._in_team = True  # 自动战斗存在这里的只有「在不在队伍里」, 开打时已经锁着怪就还没清掉
        self.assertTrue(task.look(True))
        start = self.events[0]
        self.assertEqual([char['cls'] for char in start['team']], ['Aemeath', 'Linnai', 'Mornye'])
        self.assertEqual((start['on'], start['late'], start['keys']), (LIN, False, KEYS))
        self.assertEqual(self.heard(), ['start'])
        self.assertIsNotNone(self.watch.fight)
        keys.sent.clear()
        self.assertEqual(keys.send_key('E', down_time=1.2), '按了')
        self.assertEqual(keys.sent, [('按', 'E'), ('松', 'E')])
        keys.click()
        keys.right_click()
        keys.mouse_down(key='left')
        keys.mouse_up()
        self.assertEqual(self.heard(), [('key', 'e', 1.2), ('click', 'left'), ('click', 'right'), ('md', 'left'), ('mu', 'left')])
        for result in ((True, LIN, 3), (True, MOR, 3), (True, MOR, 3)):
            self.assertEqual(task.team(*result), result)
        self.assertEqual(self.heard(), [(True, LIN, 3), (True, MOR, 3)])
        self.assertFalse(task.look(False))
        self.assertIsNone(self.watch.fight)
        keys.send_key('q')
        self.assertEqual(self.heard(), [])

    def test_key_is_heard_before_it_is_released(self):
        self.task.look(True)
        self.heard()
        by_then = []
        type(self.task.keys).send_key_down = lambda *_: by_then.extend(self.heard())
        self.task.keys.send_key('e', 1.2)
        self.assertEqual(by_then, [('key', 'e', 1.2)])

    def test_switched_on_halfway(self):
        self.on = False
        self.task.look(True)
        self.on = True
        self.task.look(True)
        self.assertTrue(self.events[0]['late'])
        self.watch.stop(self.watch.fight)  # 暂停了, 接着打
        self.heard()
        self.task.look(True)
        self.assertTrue(self.events[0]['late'])
        self.task.look(False)
        self.heard()
        self.task.look(True)
        self.assertFalse(self.events[0]['late'])

    def test_fight_nobody_ended(self):
        self.task.look(True)
        fight = self.watch.fight
        self.assertFalse(fight.gone)
        for owner, name, value in ((self.task, 'enabled', False), (self.task, 'paused', True),
                                   (self.task.executor, 'paused', True)):
            with mock.patch.object(owner, name, value):
                self.assertTrue(fight.gone)
        self.task.running = False
        self.assertFalse(fight.gone)
        fight.checked -= 4
        self.assertTrue(fight.gone)
        FightTask().look(True)  # 别的任务打起来了, 等这一场收掉再说
        self.assertIs(self.watch.fight, fight)

    def test_send_input_from_team_code(self):
        from src.coco import foreground_input as fg
        self.task.look(True)
        self.heard()

        def mouse_input(flags):
            return fg._Input(0, fg._Payload(mouse=fg._MouseInput(0, 0, 0, flags, 0, 0)))

        def key_input(vk, up):
            return fg._Input(1, fg._Payload(keyboard=fg._KeyboardInput(vk, 0, 0x0002 if up else 0, 0, 0)))

        def press(*inputs):
            array = (fg._Input * len(inputs))(*inputs)
            return ctypes.windll.user32.SendInput(len(inputs), ctypes.byref(array), ctypes.sizeof(fg._Input))

        self.assertEqual(press(mouse_input(0x0002)), 1)
        self.assertEqual(press(key_input(0x45, False), key_input(0x45, True)), 2)
        self.assertEqual(self.heard(), [('md', 'left'), ('kd', 'e'), ('ku', 'e')])
        # 前台输入: send_key 里面自己走 SendInput, 只算一下
        type(self.task.keys).send_key_up = lambda *_: press(key_input(0x52, False))
        self.task.keys.send_key('r')
        self.assertEqual(self.heard(), [('key', 'r')])
        self.assertEqual(len(self.raw), 3)
        self.assertIs(vars(ctypes.windll.user32.SendInput)['_original'], self.send_input)

    def test_errors_never_reach_the_axis(self):
        self.task.look(True)
        self.watch._put = mock.Mock(side_effect=RuntimeError('坏了'))
        with self.assertLogs('ok', 'ERROR') as logs:
            self.assertEqual(self.task.keys.send_key('e'), '按了')
            self.assertEqual(self.task.keys.send_key('e'), '按了')
            self.assertTrue(self.task.look(True))
        self.assertEqual((len(logs.output), self.watch._put.call_count), (1, 1))
        self.assertIsNone(self.watch.fight)

    def test_uninstall_puts_everything_back(self):
        from src.combat.CombatCheck import CombatCheck
        from src.task.BaseWWTask import BaseWWTask
        before = {(owner, name): original for (owner, name), (original, _) in self.watch._layers.items()}
        self.task.look(True)
        self.watch.uninstall()
        self.assertEqual({key: key[0].__dict__[key[1]] for key in before}, before)
        self.assertNotIn('__wrapped__', vars(BaseWWTask.in_team))
        self.assertNotIn('__wrapped__', vars(type(self.task.keys).send_key))
        self.assertIs(ctypes.windll.user32.SendInput, self.send_input)
        self.assertTrue(CombatCheck.in_combat(self.task))

    def test_together_with_the_recorder(self):
        """跑轴记录也套了一层: 谁先谁后, 两边都各记一下, 中间不冒出悬浮按键框这一层。"""
        recorded = []
        for recorder_first in (True, False):
            recorded.clear()
            task = FightTask()
            run = SimpleNamespace(mode='Automatic', scheduled_task=task)
            executor = SimpleNamespace(current_task=task, interaction=task.keys)
            recorder = SimpleNamespace(
                run=run, executor=executor,
                event=lambda _run, kind, _at=None, **fields: recorded.append((kind, fields)),
            )
            interaction_cls = type(task.keys)
            original_send_key = interaction_cls.send_key

            def install_recorder_layer():
                interaction_cls.send_key = rec_hooks._input_call('send_key', 'key', interaction_cls.send_key)

            rec_hooks._LOCAL.input_recorder = recorder
            try:
                if recorder_first:
                    install_recorder_layer()
                self.watch.fight = None
                task.look(True)
                if not recorder_first:
                    install_recorder_layer()
                self.heard()
                task.keys.send_key('e', 0.02)
                self.assertEqual(self.heard(), [('key', 'e', 0.02)])
                self.assertEqual(len(recorded), 1)
                kind, fields = recorded[0]
                self.assertEqual((kind, fields['action'], fields['key']), ('input', 'key', 'e'))
                self.assertNotIn('keybar', fields.get('source', ''))
            finally:
                rec_hooks._LOCAL.input_recorder = None
                self.watch.uninstall()
                interaction_cls.send_key = original_send_key
                self.watch.install()
                self.watch._wanted = lambda: self.on


class BarTest(WatchCase):
    """窗口: 跟着开关走, 打完存下来"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        from src.coco.keybar.bar import KeyBar
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder)
        for owner, name, value in ((flow_module, 'FLOW_DIR', self.folder), (KeyBar, '_open_log', lambda *_: None)):
            patch = mock.patch.object(owner, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.config = {SHOW: False, PLACE: '上方'}
        self.bar = KeyBar(self.config)
        self.addCleanup(self.bar.dispose)

    def fight(self):
        """莫宁和琳奈各上一次场, 停在还在打的时候。"""
        self.task.look(True)
        for slot in (LIN, MOR, LIN):
            self.task.team(True, slot, 3)
            self.task.keys.send_key('e')
        self.app.processEvents()

    def saved(self):
        return load_runs(flow_path(['Aemeath', 'Linnai', 'Mornye']))

    def test_off(self):
        self.fight()
        self.assertIsNone(self.bar._fight)
        self.assertFalse(self.bar._timer.isActive())
        self.task.look(False)
        self.assertEqual(self.saved(), [])

    def test_on(self):
        self.config[SHOW] = True
        self.fight()
        self.assertEqual((self.bar._row.cls, [cell.label for cell in self.bar._row.cells]), ('Linnai', ['E']))
        self.task.look(False)
        self.bar._tick()
        self.assertIsNone(self.bar._fight)
        self.assertFalse(self.bar._timer.isActive() or self.bar._motion.isActive())
        self.assertEqual([[turn[:2] for turn in run] for run in self.saved()], [[(LIN, ['E']), (MOR, ['E']), (LIN, ['E'])]])

    def test_next_fight_starts_at_once(self):
        self.config[SHOW] = True
        self.fight()
        self.task.look(False)
        self.fight()  # 界面还没来得及看, 下一场已经开打
        self.assertEqual(len(self.saved()), 1)
        self.assertEqual(len(self.bar._flow.turns), 3)

    def test_switched_off_halfway(self):
        self.config[SHOW] = True
        self.fight()
        self.config[SHOW] = False
        self.bar._tick()
        self.assertIsNone(self.bar._fight)
        self.config[SHOW] = True
        self.fight()
        self.assertIsNotNone(self.bar._fight)
        self.task.look(False)
        self.bar._tick()
        self.assertEqual(len(self.saved()), 1)  # 后半截不存


class LayerTest(unittest.TestCase):
    """游戏在后台时框排在哪一层: 拿几个不显示的真窗口排"""

    def setUp(self):
        from src.coco.keybar import bar
        self.module = bar
        # 框和真的一样建出来就置顶: 进程头一个窗口要是不置顶, 之后 Windows 不让它置顶
        self.bar, self.game, self.cover = self.window(ex_style=0x08000088), self.window(), self.window()

    def window(self, style=0x80000000, ex_style=0x08000080):  # WS_POPUP; 不激活、不上任务栏
        user32 = ctypes.WinDLL('user32')
        user32.CreateWindowExW.restype = ctypes.c_void_p
        hwnd = user32.CreateWindowExW(ex_style, 'STATIC', None, style, 0, 0, 10, 10, None, None, None, None)
        self.assertTrue(hwnd)
        self.addCleanup(user32.DestroyWindow, ctypes.c_void_p(hwnd))
        return hwnd

    def put(self, hwnd, after):
        self.module.user32.SetWindowPos(hwnd, after, 0, 0, 10, 10, self.module.SWP_NOACTIVATE)

    def settle(self, front=False):
        """像界面那样一次次摆, 摆到不用再动。"""
        for _ in range(3):
            after = self.module.layer(self.bar, self.game, front)
            if after is None:
                return
            self.put(self.bar, after)
        self.fail('一直在摆')

    def above(self, hwnd):
        return self.module.user32.GetWindow(hwnd, self.module.GW_HWNDPREV)

    def topmost(self):
        return bool(self.module.user32.GetWindowLongW(self.bar, self.module.GWL_EXSTYLE) & self.module.WS_EX_TOPMOST)

    def test_under_what_covers_the_game(self):
        self.put(self.cover, 0)  # HWND_TOP
        self.put(self.game, self.cover)
        self.settle(front=True)
        self.assertTrue(self.topmost())
        self.settle()
        self.assertFalse(self.topmost())
        self.assertEqual(self.above(self.game), self.bar)
        over = self.above(self.bar)
        while over and over != self.cover:  # 中间会夹着系统给框配的输入法窗口, 看不见的
            over = self.above(over)
        self.assertEqual(over, self.cover)
        self.settle(front=True)
        self.assertTrue(self.topmost())

    def test_only_topmost_windows_over_the_game(self):
        self.put(self.cover, self.module.HWND_TOPMOST)
        for start in (self.module.HWND_TOPMOST, self.game):  # 框原来置顶 / 压在游戏底下
            # 不用 HWND_TOP: 那样会排在正用着的窗口下面, 它要是管理员开的, 测试不是管理员就插不到它后面
            self.put(self.game, self.module.HWND_TOPMOST)
            self.put(self.game, self.module.HWND_NOTOPMOST)
            self.put(self.bar, start)
            self.settle()
            self.put(self.game, self.bar)
            self.assertEqual(self.above(self.game), self.bar)

    def test_minimized_game(self):
        self.assertTrue(self.module.on_screen(self.game))
        self.assertFalse(self.module.on_screen(self.window(style=0xA0000000)))  # 加上 WS_MINIMIZE


class RowTest(unittest.TestCase):
    """框上那一排怎么排、怎么动"""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def row(self, pressed, coming, turn=1, who='Hiyuki', row=None, held=None):
        from src.coco.keybar.row import KeyRow
        row = row or KeyRow()
        row.show(turn, who, pressed, coming, held)
        return row

    @staticmethod
    def settle(row):
        for n in range(200):
            if not row.step(0.016):
                return n
        raise AssertionError('停不下来')

    def test_only_the_current_key_is_bigger(self):
        from src.coco.keybar import row as k
        spots = k.layout(['A', 'A', 'E', '长按A', 'Q'], 2)
        self.assertEqual([width for _, width in spots], [k.KEY, k.KEY, k.KEY + k.GROW, k.HOLD_WIDTH, k.KEY])
        gaps = [b[0] - a[0] - a[1] for a, b in zip(spots, spots[1:])]
        self.assertEqual(gaps, [k.ATTACK_GAP, k.GAP + k.ROOM, k.GAP + k.ROOM, k.GAP])

    def test_long_turn_scrolls(self):
        from src.coco.keybar import row as k
        spots = k.layout(['R', 'E'] * 15, 11)
        self.assertEqual(spots[9][0], 0)  # 正在按的前面留两个
        spots = k.layout(['R', 'E'] * 15, 29)
        self.assertEqual(sum(spots[-1]), k.KEYS_WIDTH)

    def test_width_follows_the_keys_not_the_current_one(self):
        from src.coco.keybar import row as k
        row = self.row([], ['A', 'E', 'Q'])
        wide = row.want_width
        for n in range(1, 4):
            self.assertEqual(self.row(['A', 'E', 'Q'][:n], ['A', 'E', 'Q'][n:], row=row).want_width, wide)
        self.assertLess(self.row([], ['E'], turn=2, row=row).want_width, wide)
        self.assertEqual(k.row_width(['E', 'Q'] * 20), k.WIDTH)

    def test_slides_then_stops(self):
        row = self.row(['A'], ['E', 'Q'])
        self.settle(row)
        self.row(['A', 'E'], ['Q'], row=row)
        before = row.cells[1].at[2]
        self.assertTrue(row.step(0.016))
        self.assertTrue(before < row.cells[1].at[2] < 1)
        self.assertLess(self.settle(row), 40)
        self.assertEqual([cell.at for cell in row.cells], [cell.want for cell in row.cells])
        self.assertEqual([cell.at[2:] for cell in row.cells], [[0, 1], [1, 1], [0, 0]])

    def test_hold_fills_slowly(self):
        row = self.row(['A', '长按A'], ['E'], held=(0.2, 2.0))
        for _ in range(50):
            self.assertTrue(row.step(0.016))
        self.assertAlmostEqual(row.cells[1].want[3], 0.5)
        self.row(['A', '长按A'], ['R'], row=row, held=(1.0, 4.0))  # 换了一种猜法, 不能往回退
        row.step(0.016)
        self.assertAlmostEqual(row.cells[1].want[3], 0.5)
        self.row(['A', '长按A'], ['R'], row=row, held=(1.2, 1.1))  # 松开了
        self.settle(row)
        self.assertEqual([cell.at[3] for cell in row.cells], [1, 1, 0])

    def test_unknown_hold_waits_for_the_release(self):
        row = self.row(['长按E'], [], held=(0.2, 0))
        for _ in range(125):
            self.assertTrue(row.step(0.016))
        self.assertTrue(0.8 < row.cells[0].at[3] < 1)
        self.row(['长按E', 'A'], [], row=row)
        self.settle(row)
        self.assertEqual([cell.at[3] for cell in row.cells], [1, 1])

    def test_new_turn_starts_over(self):
        row = self.row(['A', 'E', 'Q'], [])
        self.settle(row)
        self.row([], ['A'], turn=2, row=row)
        self.assertEqual((len(row.cells), row.now, row.hit), (1, -1, 0))
        self.assertLess(row.fresh, 1)
        self.row(['A', 'E'], [], turn=2, row=row)  # 改主意了少一个也不能出错
        self.row(['长按A'], [], turn=2, row=row)
        self.settle(row)
        self.assertEqual([cell.label for cell in row.cells], ['长按A'])

    def test_paints_known_and_unknown_characters(self):
        from PySide6.QtGui import QImage, QPainter
        from src.coco.keybar import row as k
        for who, scale in (('Hiyuki', 1.0), ('Rover', 1.5), ('谁都不是', 0.75), (None, 0.5)):
            row = self.row(['A', '长按E'], ['闪', '跳', 'R'], who=who)
            self.settle(row)
            image = QImage(round(k.WIDTH * scale), round(k.HEIGHT * scale), QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(0)
            painter = QPainter(image)
            row.paint(painter, scale, 1.0)
            painter.end()
            for left, name in ((k.HEAD_WIDTH / 2, '头像'), (k.KEYS_LEFT + sum(row.cells[1].at[:2]) - 20, '正在按的')):
                x = ((k.WIDTH - row.width) / 2 + left) * scale
                self.assertGreater(image.pixelColor(round(x), round(k.MIDDLE * scale)).alpha(), 150, (who, name))
            self.assertEqual(image.pixelColor(1, 1).alpha(), 0)

    def test_half_filled_key(self):
        from PySide6.QtGui import QImage, QPainter
        from src.coco.keybar import row as k
        row = self.row(['长按A'], ['E'], held=(1.0, 2.0))
        for _ in range(10):
            row.step(0.0)
        row.cells[0].at = [0.0, k.HOLD_WIDTH + k.GROW, 1.0, 0.5]
        image = QImage(k.WIDTH, k.HEIGHT, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        row.paint(painter, 1.0, 1.0)
        painter.end()
        left = round((k.WIDTH - row.width) / 2) + k.KEYS_LEFT
        spot = [image.pixelColor(left + x, round(k.MIDDLE) + 24).lightness() for x in (30, 82)]
        self.assertGreater(spot[0], 150)
        self.assertLess(spot[1], 60)


if __name__ == '__main__':
    unittest.main()
