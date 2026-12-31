"""终焉矩阵出分模型(src/endgame/matrix_model.py): 读编队页的怪和进度、模拟一队打到哪、倒推实力、
解这期每只怪满血值多少分、排出场顺序、按体系选增幅、记录存取, 以及挑队时接进去(matrix_run.choose_team)。
用的是 12-14 这期奇点扩张(飞廉之猩 / 达妮娅 / 无冠者 / 辛吉勒姆 / 矩阵奇藏)实机挑战记录里的 14 队。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_endgame_matrix_model
"""
import os
import random
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.char.BaseChar import CharType, Elements  # noqa: E402
from src.coco.endgame import matrix_model as mm  # noqa: E402
from src.coco.endgame.axis_catalog import (  # noqa: E402
    KIND_FILL, KIND_NATIVE, KIND_NORMAL, KIND_WHEELCHAIR, SOURCE_NATIVE, SOURCE_WORKSHOP, AxisEntry,
)
from src.coco.endgame.characters import CHEAP_CHAINS, ROVER, all_characters  # noqa: E402
from src.coco.endgame.damage_profile import TEAM_CHAINS  # noqa: E402
from src.coco.endgame.matrix_cards import parse_card  # noqa: E402
from src.coco.endgame.matrix_model import (  # noqa: E402
    SYS_ANOMALY, SYS_BREAK, SYS_ECHO, SYS_GENERAL, SYS_TUNE, Enemy, FightRecord, MatrixState, MatrixStore, Progress,
    UNPROVEN_FACTOR, Season, TeamProfile, advance, candidate_profiles, card_for, fight, find_enemy, infer_strength, misread, order_candidates, parse_enemy,
    parse_strip, plan_order, team_systems, walk,
)
from src.coco.endgame.matrix_run import (  # noqa: E402
    LineupCheck, MatrixResult, choose_team, compare_lineups, parse_result, planned_now, portrait_x,
)
from src.coco.endgame.planner import (  # noqa: E402
    MATRIX_SINGULARITY, MATRIX_STABLE, Candidate, PlanOptions, Pools, matrix_order, member_profile,
)
from src.coco.endgame.roster import Roster  # noqa: E402

ENEMIES = (
    Enemy('飞廉之猩', (Elements.WIND,), SYS_BREAK),
    Enemy('达妮娅', (Elements.FIRE,), SYS_ANOMALY),
    Enemy('无冠者', (Elements.HAVOC,), SYS_TUNE),
    Enemy('辛吉勒姆', (Elements.SPECTRO,), SYS_ECHO),
    Enemy('矩阵奇藏', (), SYS_GENERAL, True),
)
P = Progress
# 12-14 挑战记录: (队员, 漂泊者形态, 模板角色, 类别, 主C几链, 增幅, 开打时, 打完时, 得分)
ROWS = [
    (('Carlotta', 'Zhezhi', 'Douling'), None, (), KIND_NORMAL, 0, '通用强化', P(1, 0, 1.0), P(1, 1, 0.6421), 6355),
    (('Augusta', 'Iuno', 'ShoreKeeper'), None, (), KIND_NORMAL, 2, '基础伤害强化', P(1, 1, 0.6421), P(1, 3, 0.8683),
     8301),
    (('Galbrena', 'Qiuyuan', 'ShoreKeeper'), None, (), KIND_NORMAL, 0, '通用强化', P(1, 3, 0.8683), P(1, 4, 0.3276),
     7874),
    (('Aemeath', 'Linnai', 'Mornye'), None, (), KIND_NORMAL, 6, '谐度破坏强化', P(1, 4, 0.3276), P(2, 3, 1.0), 30334),
    (('Cartethyia', 'Ciaccona', 'Rover'), Elements.WIND, (), KIND_NORMAL, 3, '通用强化', P(2, 3, 1.0),
     P(2, 4, 0.6895), 13336),
    (('Camellya', 'Sanhua', 'Verina'), None, (), KIND_NORMAL, 0, '通用强化', P(2, 4, 0.6895), P(2, 4, 0.2147), 6389),
    (('Phrolova', 'Cantarella', 'Mornye'), None, (), KIND_NORMAL, 2, '通用强化', P(2, 4, 0.2147), P(3, 0, 0.4288),
     15440),
    (('Changli', 'Lupa', 'Brant'), None, (), KIND_NORMAL, 0, '基础伤害强化', P(3, 0, 0.4288), P(3, 0, 0.0616), 7425),
    (('Chixia', 'Mortefi', 'Baizhi'), None, ('Chixia', 'Mortefi', 'Baizhi'), KIND_FILL, 0, '通用强化',
     P(3, 0, 0.0616), P(3, 1, 0.9991), 1265),
    (('Suisui', 'Lucilla', 'Hiyuki'), None, (), KIND_NORMAL, 6, '异常效应强化', P(3, 1, 0.9991), P(3, 2, 0.3616),
     33113),
    (('Hsin', 'Suoming', 'Lily'), None, (), KIND_NORMAL, 6, '基础伤害强化', P(3, 2, 0.3616), P(3, 4, 0.1374), 46718),
    (('Zani', 'Phoebe', 'Verina'), None, (), KIND_NORMAL, 0, '通用强化', P(3, 4, 0.1374), P(4, 0, 0.896), 6264),
    (('Douling', 'Lumi', 'Xiangliyao'), None, (), KIND_FILL, 0, '通用强化', P(4, 0, 0.896), P(4, 0, 0.8658), 641),
    (('Youhu', 'Yuanwu', 'Calcharo'), None, ('Youhu', 'Yuanwu', 'Calcharo'), KIND_FILL, 0, '通用强化',
     P(4, 0, 0.8658), P(4, 0, 0.8073), 1240),
]
SOLVED = {(1, False): 4680, (2, False): 9159, (3, False): 20221, (1, True): 5667, (2, True): 13456, (3, True): 22241}


def season_records(key, when=None, ends=True):
    out = []
    for members, form, templates, kind, chain, buff, start, end, points in ROWS:
        out.append(FightRecord(season=key, members=members, start=start, points=points, end=end if ends else None,
                               rover_form=form, templates=templates, kind=kind, chain=chain, buff=buff,
                               time=time.time() if when is None else when))
    return out


def learned_store(path='nul'):
    season = Season(enemies=ENEMIES)
    store = MatrixStore([season], path=path)
    for record in season_records(season.key):
        store.add(record)
    return store, season


def profile(name, strength, element=None, systems=((SYS_GENERAL, 1.0),)):
    return TeamProfile(name, (name,), element=element, systems=systems, strength=strength)


def candidate(*members, kind=KIND_WHEELCHAIR, rover_form=None):
    entry = AxisEntry(members=tuple(sorted(members, key=str.casefold)), source=SOURCE_WORKSHOP, kind=kind,
                      rover_form=rover_form)
    return Candidate(entry=entry, score=50.0, order=tuple(members))


class ParseTest(unittest.TestCase):
    def test_enemy_panel(self):
        boss = parse_enemy('Lv.120 辛吉勒姆衍射抗性',
                           '危机演进 基础特性 危机应对·乘胜追击 危机演进·壁垒协议 推荐特性 声骸技能体系')
        self.assertEqual(boss, Enemy('辛吉勒姆', (Elements.SPECTRO,), SYS_ECHO, False))
        ape = parse_enemy('Lv.120 飞廉之猩气动抗性', '推荐特性谐度破坏体系')
        self.assertEqual(ape, Enemy('飞廉之猩', (Elements.WIND,), SYS_BREAK))
        chest = parse_enemy('Lv.120 矩阵奇藏', '危机演进 危机应对·乘胜追击 危机演进·矩阵奇藏 推荐特性 通用体系')
        self.assertEqual(chest, Enemy('矩阵奇藏', (), SYS_GENERAL, True))
        self.assertEqual(parse_enemy('Lv.120 达妮娅热熔抗性', '').system, '')
        # 12-14 实机 OCR 原样: 体系前面的图标读成「父」、后面带「车三」、「异」读成繁体
        self.assertEqual(parse_enemy('Lv.120 达妮娅热熔抗性', '推荐特性異常效应体系').system, SYS_ANOMALY)
        self.assertEqual(parse_enemy('LV.120 无冠者湮灭抗性', '推荐特性父同奏体系').system, SYS_TUNE)
        self.assertEqual(parse_enemy('Lv.120 飞廉之猩气动抗性', '推荐特性谐度破坏体系车三').system, SYS_BREAK)
        self.assertEqual(parse_enemy('Lv.120 矩阵奇藏', '推荐特性父通用体系'), Enemy('矩阵奇藏', (), SYS_GENERAL, True))
        self.assertEqual(parse_enemy('Lv.120 達妮婭熱熔抗性', ''), Enemy('达妮娅', (Elements.FIRE,), ''))
        self.assertIsNone(parse_enemy('Lv.120', '推荐特性 通用体系'))
        self.assertIsNone(parse_enemy('', ''))
        self.assertEqual(parse_enemy('无冠者', '推荐特性 新机制体系').system, '新机制')  # 认不出的体系照原样

    def test_strip(self):
        self.assertEqual(parse_strip('R4 80.73%'), (4, 0.8073))
        self.assertEqual(parse_strip('R480.73%'), (4, 0.8073))  # 两块字连着读出来
        self.assertEqual(parse_strip('R4100%'), (4, 1.0))
        self.assertEqual(parse_strip('R10 55.5%'), (10, 0.555))
        self.assertEqual(parse_strip('80.73%'), (None, 0.8073))
        self.assertEqual(parse_strip('8073%'), (None, 0.8073))  # 点没读出来
        self.assertEqual(parse_strip('R2'), (2, None))
        self.assertEqual(parse_strip(''), (None, None))

    def test_find_enemy(self):
        self.assertEqual(find_enemy(ENEMIES, '无冠者'), 2)
        self.assertEqual(find_enemy(ENEMIES, '辛吉勒母'), 3)  # OCR 差一个字
        self.assertIsNone(find_enemy(ENEMIES, '鸣钟之龟'))

    def test_result_progress_is_the_current_enemy(self):
        result = parse_result('队伍得分6355当前总积分6355挑战进度第1轮（2/5）')
        self.assertEqual(result, MatrixResult(6355, 6355, 1, 2, 5))
        self.assertEqual(result.current, 2)  # 第 2 只(达妮娅)还活着

    def test_portraits(self):
        # 12-14 实机(1280 宽截图量的 x2): 选中第 1 只时后面四只在 530 / 678 / 826 / 974, 选中第 4 只时第 5 只在 974
        self.assertEqual([portrait_x(index, 0) for index in range(5)], [318, 530, 678, 826, 974])
        self.assertEqual(portrait_x(0, None), 234)
        self.assertEqual([portrait_x(index, 3) for index in (0, 1, 2, 4)], [234, 382, 530, 974])


class SystemTest(unittest.TestCase):
    def test_team_systems(self):
        self.assertEqual(team_systems(('Hsin', 'Suoming', 'Lily')), ((SYS_TUNE, 1.0),))
        self.assertEqual(team_systems(('Phrolova', 'Cantarella', 'Mornye')), ((SYS_BREAK, 0.5),))  # 只有奶带
        self.assertEqual(team_systems(('Changli', 'Lupa', 'Brant')), ((SYS_GENERAL, 1.0),))
        self.assertEqual(dict(team_systems(('Cartethyia', 'Ciaccona', 'Rover'), Elements.WIND)), {SYS_ANOMALY: 1.0})
        self.assertEqual(team_systems(('Aemeath', 'Linnai', 'Mornye'), modes={'Aemeath': '聚爆'})[0],
                         (SYS_ANOMALY, 1.0))
        self.assertEqual(team_systems(('Aemeath', 'Linnai', 'Mornye'), modes={'Aemeath': '震谐'}), ((SYS_BREAK, 1.0),))

    def test_dual_mode_members_count_one_system(self):
        """双模态角色只算这支队用的那个模态的体系, 轴没写的按队友定: 同一个人换了队, 对得上的怪也跟着换。"""
        self.assertEqual(team_systems(('Aemeath', 'Linnai', 'Mornye')), ((SYS_BREAK, 1.0),))
        self.assertEqual(team_systems(('Aemeath', 'Chisa', 'Denia')), ((SYS_ANOMALY, 1.0),))
        self.assertEqual(team_systems(('Hsin', 'Rover', 'Suisui'), Elements.ELECTRIC), ((SYS_ANOMALY, 1.0),))
        self.assertEqual(team_systems(('Hsin', 'Lily', 'Suoming')), ((SYS_TUNE, 1.0),))
        self.assertEqual(dict(team_systems(('Galbrena', 'Lily', 'Lucilla'))), {SYS_ECHO: 1.0})
        self.assertEqual(dict(team_systems(('Denia', 'Mornye', 'Qingxiao'))), {SYS_BREAK: 1.0})
        # 定不下来的两个都算
        self.assertEqual(dict(team_systems(('Aemeath', 'Augusta', 'Baizhi'))), {SYS_BREAK: 1.0, SYS_ANOMALY: 1.0})

    def test_card_for(self):
        titles = ('通用强化', '异常效应强化', '基础伤害强化', '谐度破坏强化')
        self.assertEqual(card_for(team_systems(('Hsin', 'Suoming', 'Lily')), titles), (3, '基础伤害强化'))
        self.assertEqual(card_for(team_systems(('Galbrena', 'Qiuyuan', 'ShoreKeeper')), titles), (3, '基础伤害强化'))
        self.assertEqual(card_for(team_systems(('Hiyuki', 'Lucilla', 'Suisui')), titles), (2, '异常效应强化'))
        self.assertEqual(card_for(team_systems(('Hiyuki', 'Lucilla', 'Suisui')), ('通用强化', '異常效应強化')),
                         (2, '異常效应強化'))  # 卡名读成繁体也认
        self.assertEqual(card_for(team_systems(('Aemeath', 'Linnai', 'Mornye')), titles), (4, '谐度破坏强化'))
        # 体系只是奶带的、没有体系的: 通用(general=False 不挑)
        self.assertEqual(card_for(team_systems(('Phrolova', 'Cantarella', 'Mornye')), titles), (1, '通用强化'))
        self.assertIsNone(card_for(team_systems(('Changli', 'Lupa', 'Brant')), titles, general=False))
        self.assertEqual(card_for(team_systems(('Hsin', 'Suoming', 'Lily')), titles, general=False), (3, '基础伤害强化'))
        self.assertEqual(card_for(team_systems(('Changli', 'Lupa', 'Brant')), ('', '', '', '')), None)


class SeasonTest(unittest.TestCase):
    def test_multipliers(self):
        season = Season(enemies=ENEMIES)
        self.assertAlmostEqual(season.multiplier(1), 1.0)
        self.assertAlmostEqual(season.multiplier(2), 1.15)
        self.assertAlmostEqual(season.multiplier(3), 1.25)
        self.assertAlmostEqual(season.multiplier(6), 1.25)  # 第 3 轮以后不再涨
        season.multipliers[2] = 1.1  # 读到了按读到的
        self.assertAlmostEqual(season.multiplier(2), 1.1)
        season.multipliers[5] = 1.4  # 中间缺的照线性算, 比读到的都靠后的照最后一轮
        self.assertAlmostEqual(season.multiplier(4), 1.325)
        self.assertAlmostEqual(season.multiplier(7), 1.4)

    def test_default_points_and_scale(self):
        season = Season(enemies=ENEMIES)
        self.assertEqual(season.full_points(3), 20222)
        self.assertEqual(season.full_points(2, True), 13456)
        # 第 4 轮起每往后一只(宝箱也算)多第 3 轮的 5%: 和社区「矩阵血量分数统计表」的数对得上
        for round_, index, want in ((4, 0, 21233.8), (4, 1, 22244.9), (4, 3, 24267.2), (4, 4, 27798.9),
                                    (5, 0, 26289.5), (9, 4, 55597.8)):
            got = season.full_points(round_, ENEMIES[index].chest, index)
            self.assertAlmostEqual(got, want, delta=want * 0.0005, msg=(round_, index))
        self.assertAlmostEqual(season.full_hp(4, 0), 20222 * 1.05 / 1.25)
        self.assertAlmostEqual(season.full_hp(4, 4), 22239 * 1.25 / (1.25 * 1.1))
        season.points[(1, False)] = 4680 * 2  # 新的一期第 1 轮血量翻倍: 没解出来的轮也照这个比例
        self.assertAlmostEqual(season.full_points(3), 20222 * 2)
        self.assertAlmostEqual(season.full_points(5, False, 1), 20222 * 2 * 1.35)

    def test_walk(self):
        self.assertEqual(walk(P(1, 3, 0.8683), P(1, 4, 0.3276), 5),
                         [(1, 3, 0.8683, 0.0), (1, 4, 1.0, 0.3276)])
        self.assertEqual(walk(P(1, 4, 0.5), P(2, 1, 1.0), 5)[1:], [(2, 0, 1.0, 0.0), (2, 1, 1.0, 1.0)])
        self.assertIsNone(walk(P(2, 0, 1.0), P(1, 4, 0.5), 5))  # 读错了: 往回走
        self.assertIsNone(walk(P(2, 0, 0.5), P(2, 0, 0.9), 5))

    def test_advance_by_points(self):
        """上一队开打时的进度 + 它的得分 -> 这队开打时的进度。12-14 实打的数, 结果和下一队编队页读到的对得上。"""
        season = Season(enemies=ENEMIES, points={key: float(value) for key, value in SOLVED.items()})
        cases = [
            (P(1, 0, 0.2649), 2531, P(1, 1, 0.7241)),   # 赞菲维: 打死猩猩, 达妮娅剩 72%
            (P(1, 1, 0.7241), 2039, P(1, 1, 0.2884)),   # 下一队读到 28.88%
            (P(2, 1, 0.9864), 3433, P(2, 1, 0.6116)),   # 卡提: 编队页读成 15%
            (P(2, 1, 0.6116), 23422, P(2, 3, 0.0544)),  # 穗洛绯: 读到 5.45%
            (P(2, 3, 0.0545), 20414, P(3, 0, 0.7300)),  # 爱琳莫: 打死宝箱(+1000)进第 3 轮
            (P(3, 0, 0.7300), 5964, P(3, 0, 0.4351)),   # 下一队读到 43.51%
        ]
        for start, points, want in cases:
            got, solved = advance(start, points, season)
            self.assertTrue(solved)
            self.assertEqual(got.at(), want.at(), (start, points))
            self.assertAlmostEqual(got.hp, want.hp, delta=0.0005)
        got, solved = advance(P(1, 0, 1.0), 673, Season(enemies=ENEMIES))  # 没解出来的期: 照默认算, 但说明不可信
        self.assertFalse(solved)
        self.assertEqual(got.at(), (1, 0))
        self.assertEqual(advance(None, 673, season), (None, False))

    def test_advance_in_late_rounds(self):
        """第 4 轮起同一轮的怪血量不一样: 从第 4 轮第 1 只满血打 45000 分, 打死两只, 第 3 只掉一点。"""
        season = Season(enemies=ENEMIES, points={key: float(value) for key, value in SOLVED.items()})
        first, second, third = (season.full_points(4, False, index) for index in range(3))
        got, solved = advance(P(4, 0, 1.0), 45000, season)
        self.assertTrue(solved)  # 第 4 轮起的分值从第 3 轮来, 第 3 轮解出来了就算
        self.assertEqual(got.at(), (4, 2))
        self.assertAlmostEqual(got.hp, 1 - (45000 - first - second) / third)
        whole = sum(season.full_points(4, enemy.chest, index) for index, enemy in enumerate(ENEMIES))
        got, _solved = advance(P(4, 0, 1.0), whole + mm.CHEST_BONUS + 100, season)  # 打完第 4 轮(宝箱 +1000)
        self.assertEqual(got.at(), (5, 0))
        self.assertAlmostEqual(got.hp, 1 - 100 / season.full_points(5))

    def test_misread(self):
        count = len(ENEMIES)
        self.assertTrue(misread(P(2, 1, 0.15), P(2, 1, 0.6116), P(2, 1, 0.9864), count))  # 61% 读成 15%
        self.assertTrue(misread(P(1, 1, 0.14), P(1, 1, 0.7241), P(1, 0, 0.2649), count))  # 72% 读成 14%
        self.assertFalse(misread(P(2, 3, 0.0545), P(2, 3, 0.0544), P(2, 1, 0.6116), count))
        self.assertFalse(misread(P(2, 1, 0.9864), P(2, 0, 0.02), P(1, 4, 0.2076), count))  # 刚打死一只: 分值差一点也算对
        self.assertFalse(misread(P(3, 0, 0.40), P(3, 0, 0.55), P(2, 1, 0.6), count))  # 打得多, 容差跟着放宽

    def test_solve_points_from_the_records(self):
        store, season = learned_store()
        for key, value in SOLVED.items():
            self.assertAlmostEqual(season.points[key], value, delta=value * 0.01)
        # 最后 3 队打进了第 4 轮: 不单解, 算进第 3 轮(x1.05), 第 4 轮第 1 只和以前单解的 21220 差不多
        self.assertEqual(sorted({round_ for round_, _chest in season.points}), [1, 2, 3])
        self.assertAlmostEqual(season.full_points(4), 21220, delta=21220 * 0.01)
        self.assertEqual(season.thin, set())

    def test_a_sliver_of_hp_is_not_solved(self):
        """12-30 实机: 第 3 轮只打掉过第 1 只的 3.5%, 分值不算解出来, 不拿它改读对的血量(35% 改成过 3%); 先照这期别的轮
        比默认高多少估; 打掉够多了才算。存盘读回来还记得。"""
        season = Season(enemies=ENEMIES)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'learn.json'
            store = MatrixStore([season], path=path)
            for start, points, end in ((P(2, 0, 0.3701), 7454, P(2, 1, 0.6918)), (P(2, 1, 0.6918), 29844, P(2, 4, 0.9814)),
                                       (P(2, 4, 0.9814), 17730, P(3, 0, 0.9654))):
                store.add(FightRecord(season.key, ('Hsin', 'Lily', 'Suoming'), start, points, end=end))
            store.save()
            season = next(iter(MatrixStore.load(path).seasons.values()))
        self.assertEqual(season.thin, {(3, False)})
        self.assertTrue(season.solved(2) and season.solved(2, True))
        self.assertFalse(advance(P(3, 0, 0.9654), 39229, season)[1])
        self.assertAlmostEqual(season.full_points(3), 24270, delta=24270 * 0.03)  # 默认 20222
        store = MatrixStore([season], store.records, path='nul')
        store.add(FightRecord(season.key, ('Hsin', 'Lily', 'Suoming'), P(3, 0, 0.9654), 39229, end=P(3, 1, 0.3488)))
        self.assertTrue(season.solved(3))
        self.assertAlmostEqual(season.full_points(3), 24270, delta=24270 * 0.01)


class FightTest(unittest.TestCase):
    def setUp(self):
        self.season = Season(enemies=ENEMIES, points={key: float(value) for key, value in SOLVED.items()})

    def test_one_boss_exactly(self):
        fire = profile('fire', 4680, Elements.FIRE)
        result = fight(4680, fire, P(1, 0, 1.0), self.season)
        self.assertAlmostEqual(result.points, 4680)
        self.assertEqual(result.end, P(1, 1, 1.0))
        self.assertEqual(result.kills, 1)

    def test_resisted_and_matching(self):
        wind = profile('wind', 4680, Elements.WIND)  # 猩猩抗气动
        self.assertAlmostEqual(fight(4680, wind, P(1, 0, 1.0), self.season).points, 4680 * mm.RESIST_FACTOR)
        self.assertAlmostEqual(fight(4680, wind, P(1, 0, 1.0), self.season, resist=False).points, 4680)
        breaker = profile('break', 2340, Elements.FIRE, ((SYS_BREAK, 1.0),))  # 谐度破坏打猩猩
        result = fight(2340, breaker, P(1, 0, 1.0), self.season)
        self.assertAlmostEqual(result.points, 2340 * mm.SYSTEM_FACTOR)
        self.assertAlmostEqual(result.end.hp, 1 - 0.5 * mm.SYSTEM_FACTOR)

    def test_chest_and_round(self):
        fire = profile('fire', 100000, Elements.FIRE)
        result = fight(10000, fire, P(1, 4, 0.5), self.season)
        self.assertEqual(result.segments[0][:2], (1, 4))
        self.assertEqual(result.end.round, 2)
        self.assertGreater(result.points, 0.5 * 5667 + 1000)  # 打死宝箱 +1000, 还打进了第 2 轮

    def test_infer_strength_round_trip(self):
        hsin = profile('hsin', 0, Elements.ELECTRIC, ((SYS_TUNE, 1.0),))
        for strength, start in ((9000, P(1, 1, 0.64)), (38000, P(3, 2, 0.36)), (700, P(4, 0, 0.9))):
            points = fight(strength, hsin, start, self.season).points
            self.assertAlmostEqual(infer_strength(points, hsin, start, self.season), strength, delta=strength * 0.01)
        self.assertEqual(infer_strength(0, hsin, P(), self.season), 0.0)


class OrderTest(unittest.TestCase):
    def setUp(self):
        self.season = Season(enemies=ENEMIES, points={key: float(value) for key, value in SOLVED.items()})

    def test_plain_teams_go_weak_first(self):
        teams = [profile(name, strength, Elements.FIRE)
                 for name, strength in (('c', 30000), ('a', 3000), ('b', 9000), ('d', 2000))]
        order, total, rule = plan_order(teams, P(1, 0, 1.0), self.season)
        self.assertEqual([team.key for team in order], ['d', 'a', 'b', 'c'])
        self.assertEqual(total, rule)

    def test_matching_team_meets_its_boss(self):
        # 辛吉勒姆(声骸技能体系)前面还剩一点达妮娅: 声骸队先上会打在达妮娅上, 换个顺序让它正好打辛吉勒姆
        start = P(1, 2, 0.3)
        echo = profile('echo', 5000, Elements.WIND, ((SYS_ECHO, 1.0),))
        plain = profile('plain', 4900, Elements.ELECTRIC)
        filler = profile('filler', 1400, Elements.ICE)
        order, total, rule = plan_order([echo, plain, filler], start, self.season)
        rule_names = ['filler', 'plain', 'echo']
        self.assertNotEqual([team.key for team in order], rule_names)
        self.assertGreater(total, rule * 1.01)
        segments = dict((profile.key, result.segments) for profile, result in mm.forecast(order, start, self.season))
        self.assertTrue(any(index == 3 for _round, index, _before, _after in segments['echo']))

    def test_window_keeps_weak_first_roughly(self):
        store, season = learned_store()
        roster = Roster(owned={'Hsin': {'chain': 6}, 'Aemeath': {'chain': 6}, 'Hiyuki': {'chain': 6}})
        teams = [store.profile(members, roster, form, None, kind, templates)
                 for members, form, templates, kind, _chain, _buff, _start, _end, _points in ROWS]
        order, total, rule = plan_order(teams, P(1, 0, 1.0), season)
        ranked = sorted(teams, key=lambda team: team.strength)
        for index, team in enumerate(order):
            self.assertLessEqual(abs(index - ranked.index(team)), mm.WINDOW)
        self.assertGreater(total, rule)
        # 同样的输入排出来一样
        again, _total, _rule = plan_order(teams, P(1, 0, 1.0), season)
        self.assertEqual([team.key for team in again], [team.key for team in order])

    def test_search_plays_like_fight(self):
        """搜先后用的快模拟(_Board)和 fight 打出来一样: 总分、停在哪、剩多少血。"""
        rng = random.Random(3)
        systems = (((SYS_GENERAL, 1.0),), ((SYS_ECHO, 1.0),), ((SYS_TUNE, 1.0), (SYS_ANOMALY, 0.5)))
        for _ in range(60):
            teams = [profile(str(index), rng.uniform(200, 60000), rng.choice(list(Elements)), rng.choice(systems))
                     for index in range(4)]
            start = P(rng.randint(1, 4), rng.randint(0, 4), rng.choice((1.0, 0.64, 0.02, 0.0)))
            resist = rng.random() < 0.5
            state = mm._Board(teams, start, self.season, resist).run(range(4))[-1]
            results = [result for _team, result in mm.forecast(teams, start, self.season, resist)]
            self.assertEqual(state[:3], (results[-1].end.round, results[-1].end.index, results[-1].end.hp))
            self.assertAlmostEqual(state[3], sum(result.points for result in results))


class LearnTest(unittest.TestCase):
    def test_store_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'matrix_learn.json'
            store, season = learned_store(path)
            store.note_multiplier(season, 3, 1.2)
            season.points[(4, False)] = 21224.8  # 12-20 以前第 4 轮单解单存过
            store.save()
            loaded = MatrixStore.load(path)
            self.assertEqual(len(loaded.records), len(ROWS))
            again = loaded.find_season(ENEMIES)
            self.assertEqual(again.enemies, ENEMIES)
            self.assertEqual(again.multipliers, {3: 1.2})
            self.assertAlmostEqual(again.points[(1, False)], 4680, delta=50)
            self.assertNotIn((4, False), again.points)  # 读进来不要了, 第 4 轮起从第 3 轮算
            self.assertEqual(loaded.records[4].rover_form, Elements.WIND)
            self.assertEqual(loaded.records[8].templates, ('Chixia', 'Mortefi', 'Baizhi'))
            self.assertEqual(MatrixStore.load(Path(folder) / 'none.json').records, [])

    def test_season_matching(self):
        store, season = learned_store()
        typo = tuple(Enemy(enemy.name.replace('辛吉勒姆', '辛吉勒母'), ()) for enemy in ENEMIES)
        self.assertIs(store.season_for(typo), season)  # 名字差一个字、这次没读出抗性: 还是这期, 存的不丢
        self.assertEqual(season.enemies, ENEMIES)
        other = tuple(Enemy(name) for name in ('甲', '乙', '丙', '丁', '戊'))
        new = store.season_for(other, today='2027-01-11')
        self.assertIsNot(new, season)
        self.assertEqual(new.seen, '2027-01-11')

    def test_profiles_learn_from_records(self):
        store, _season = learned_store()
        roster = Roster(owned={'Hsin': {'chain': 6}, 'Changli': {'chain': 0}})
        hsin = store.profile(('Hsin', 'Suoming', 'Lily'), roster)
        self.assertEqual(hsin.seen, 1)
        self.assertGreater(hsin.strength, 34000)  # 记录倒推 ≈ 4 万, 先验 ≈ 2.7 万
        self.assertGreater(hsin.strength, hsin.prior)
        # 命座变了按命座换算: 这条记录是 6 链时打的, 现在当 2 链算
        weaker = store.profile(('Hsin', 'Suoming', 'Lily'), Roster(owned={'Hsin': {'chain': 2}}))
        self.assertLess(weaker.strength, hsin.strength * 0.6)
        # 没打过的队: 先验 x 同一个主C的队比先验强多少
        other = store.profile(('Hsin', 'Lumi', 'Verina'), roster)
        self.assertEqual(other.seen, 0)
        self.assertGreater(other.strength, other.prior)
        # 模板角色算另一支队
        self.assertEqual(store.profile(('Chixia', 'Mortefi', 'Baizhi'), roster).seen, 0)
        self.assertEqual(store.profile(('Chixia', 'Mortefi', 'Baizhi'), roster,
                                       templates=('Chixia', 'Mortefi', 'Baizhi')).seen, 1)

    def test_old_records_weigh_less(self):
        season = Season(enemies=ENEMIES)
        old = FightRecord(season.key, ('Changli', 'Lupa', 'Brant'), P(1, 0, 1.0), 8000, time=time.time() - 400 * 86400)
        new = FightRecord(season.key, ('Changli', 'Lupa', 'Brant'), P(1, 0, 1.0), 9000, time=time.time())
        store = MatrixStore([season], [old, new])
        weights = [weight for _record, _strength, _prior, weight in store.observed()]
        self.assertLess(weights[0], 0.01)
        self.assertAlmostEqual(weights[1], 1.0, places=3)

    def test_marked_records(self):
        """手打的(12-14 的种子)学实力只算 MANUAL_WEIGHT; 标了 skip 的(那局代码出了毛病)不学实力, 解分值照用;
        存盘读回来标记还在。"""
        season = Season(enemies=ENEMIES)
        team = ('Changli', 'Lupa', 'Brant')
        auto = FightRecord(season.key, team, P(1, 0, 1.0), 9000, end=P(1, 2, 0.5), time=time.time())
        manual = FightRecord(season.key, team, P(1, 0, 1.0), 9000, time=time.time(), source=mm.RECORD_MANUAL)
        broken = FightRecord(season.key, team, P(1, 0, 1.0), 2000, end=P(1, 0, 0.6), time=time.time(),
                             skip='启动轴被跳过', code='abc')
        store = MatrixStore([season], [auto, manual, broken])
        weights = {id(record): weight for record, _strength, _prior, weight in store.observed()}
        self.assertEqual(set(weights), {id(auto), id(manual)})
        self.assertAlmostEqual(weights[id(manual)], mm.MANUAL_WEIGHT * weights[id(auto)], places=6)
        store.solve_points(season)
        both = dict(season.points)
        season.points.clear()
        MatrixStore([season], [auto]).solve_points(season)
        self.assertNotEqual(both, season.points)  # 标了 skip 的那局还拿来解每只怪的分值
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'learn.json'
            MatrixStore([season], [auto, manual, broken], path=path).save()
            again = MatrixStore.load(path).records
        self.assertEqual([(record.source, record.skip, record.code) for record in again],
                         [('', '', ''), (mm.RECORD_MANUAL, '', ''), ('', '启动轴被跳过', 'abc')])

    def test_old_code_weighs_less(self):
        """打的时候的代码和现在要用的不一样(换了轴、改过代码): 学这队的实力时那几条降权; 不知道代码的不分。"""
        self.assertEqual(mm.code_weight('a', 'a'), 1.0)
        self.assertEqual(mm.code_weight('', 'a'), 1.0)
        self.assertEqual(mm.code_weight('a', None), 1.0)
        self.assertEqual(mm.code_weight('a', 'b'), mm.OLD_CODE_WEIGHT)
        season = Season(enemies=ENEMIES)
        team = ('Cartethyia', 'Ciaccona', 'Rover')
        store = MatrixStore([season], [
            FightRecord(season.key, team, P(2, 3, 1.0), 10433, rover_form=Elements.WIND, time=time.time(), code='old'),
            FightRecord(season.key, team, P(2, 3, 1.0), 12024, rover_form=Elements.WIND, time=time.time(), code='new')])
        new = store.profile(team, rover_form=Elements.WIND, code='new').strength
        unknown = store.profile(team, rover_form=Elements.WIND).strength
        old = store.profile(team, rover_form=Elements.WIND, code='old').strength
        self.assertGreater(new, unknown)
        self.assertGreater(unknown, old)

    def test_broken_fights_not_learned(self):
        """打崩的局不学实力(用户 12-31: 打崩的也估进去了): 倒了人的、同一个位置比最好那局少一成五以上的、
        换了位置但实力不到这队平常六成的; 正常的浮动照学。整队都打崩的留最好那局。"""
        season = Season(enemies=ENEMIES)
        team = ('Changli', 'Lupa', 'Brant')

        def fought(points, start=P(1, 0, 1.0), **marks):
            return FightRecord(season.key, team, start, points, chains={}, time=time.time(), **marks)

        def learned(*records):
            return [record.points for record, *_rest in MatrixStore([season], records, path='nul').observed()]

        def strength(*records):
            return MatrixStore([season], records, path='nul').profile(team, owned()).strength

        steady = [fought(5000), fought(4700), fought(5200, P(1, 2, 0.5)), fought(4900, P(1, 3, 0.8))]
        usual = [record.points for record in steady]
        self.assertEqual(learned(*steady), usual)
        self.assertEqual(learned(*steady, fought(4000)), usual)  # 同一个位置比 5000 少两成
        self.assertEqual(learned(*steady, fought(4900, P(1, 1, 0.5), fallen=True)), usual)
        self.assertEqual(learned(*steady, fought(900, P(1, 1, 0.5))), usual)  # 只在这个位置打过一局, 比平常差得多
        self.assertAlmostEqual(strength(*steady, fought(900, P(1, 1, 0.5))), strength(*steady), delta=1)
        # 没打崩的还不够多, 看不出平常是多少: 换位置的不判; 只有打崩的: 留最好那局
        self.assertEqual(learned(fought(5000), fought(900, P(1, 1, 0.5))), [5000, 900])
        self.assertEqual(learned(fought(700, fallen=True)), [700])
        self.assertEqual(learned(fought(700, fallen=True), fought(1500, P(1, 1, 1.0), fallen=True)), [1500])
        # 换了命座: 折成一样的链数再比, 链数低的时候打的不算打崩
        low = [fought(points, start) for points, start in ((5000, P(1, 0, 1.0)), (5000, P(1, 2, 1.0)))]
        high = [FightRecord(season.key, team, start, 15000, chain=6, chains={'Changli': 6}, time=time.time())
                for start in (P(1, 0, 0.9), P(1, 1, 0.9), P(1, 2, 0.9))]
        self.assertEqual(len(learned(*low, *high)), 5)

    def test_replay_spread(self):
        """同一队同一张卡在同一个位置重打的浮动: 没重打过 = 默认; 只拿同一个开打位置、同一张卡、同一份代码的几局比;
        打崩的、手打的、标了 skip 的不算; 给了队就往这队自己的收。"""
        season = Season(enemies=ENEMIES)
        team, other = ('Changli', 'Lupa', 'Brant'), ('Hsin', 'Suoming', 'Lily')
        key = mm.profile_key(team)

        def records(*points, members=team, start=P(1, 0, 1.0), **kwargs):
            return [FightRecord(season.key, members, start, value, time=time.time(), **kwargs) for value in points]

        def spread(*groups, key=None):
            return MatrixStore([season], [record for group in groups for record in group]).replay_spread(key)

        self.assertAlmostEqual(spread(), mm.REPLAY_SPREAD)
        self.assertAlmostEqual(spread(records(9000), key=key), mm.REPLAY_SPREAD)  # 只打了一局
        self.assertLess(spread(records(30000, 30300, 29800, 30100, 29900), key=key), mm.REPLAY_SPREAD)
        self.assertGreater(spread(records(30000, 33000, 29000), key=key), mm.REPLAY_SPREAD)
        # 打崩的(有人倒着、不到最好那局的 85%)不算
        steady = spread(records(30000, 30300), key=key)
        self.assertAlmostEqual(spread(records(30000, 30300, 12000), key=key), steady)
        self.assertAlmostEqual(spread(records(30000, 30300) + records(30100, fallen=True), key=key), steady)
        # 不同位置、不同卡、不同代码打的不放在一起比
        apart = (records(30000) + records(24000, start=P(1, 1, 0.5)) + records(27000, buff='基础伤害强化')
                 + records(26000, code='old'))
        self.assertAlmostEqual(spread(apart, key=key), mm.REPLAY_SPREAD)
        for marks in ({'source': mm.RECORD_MANUAL}, {'skip': '坏了'}):
            self.assertAlmostEqual(spread(records(30000, 33000, 29000, **marks), key=key), mm.REPLAY_SPREAD)
        # 别的队重打得很稳: 全体的往小收, 这队没重打过就用全体的; 这队自己散得开, 比全体的大
        others = records(30000, 30100, 29900, 30050, 29950, 30000, 30020, members=other)
        self.assertLess(spread(others), mm.REPLAY_SPREAD)
        self.assertAlmostEqual(spread(others, key=key), spread(others))
        loose = records(30000, 33000, 29000)
        self.assertGreater(spread(others, loose, key=key), spread(others, loose))

    def test_broken(self):
        self.assertFalse(mm.broken(30000, 30000))
        self.assertFalse(mm.broken(26000, 30000))
        self.assertTrue(mm.broken(25000, 30000))
        self.assertTrue(mm.broken(30000, 30000, fallen=True))

    def test_prior_follows_chain_and_newness(self):
        roster = Roster(owned={'Hsin': {'chain': 6}, 'Changli': {'chain': 0}, 'Hiyuki': {'chain': 0},
                               'Augusta': {'chain': 2}})
        c6 = mm.prior_strength(('Hsin', 'Suoming', 'Lily'), roster)
        c2 = mm.prior_strength(('Augusta', 'Iuno', 'ShoreKeeper'), roster)
        new_c0 = mm.prior_strength(('Hiyuki', 'Lucilla', 'Suisui'), roster)
        old_c0 = mm.prior_strength(('Changli', 'Lupa', 'Brant'), roster)
        self.assertGreater(c6, c2)
        self.assertGreater(c2, new_c0)
        self.assertGreater(new_c0, old_c0)  # 同为 0 链, 新角色的队强
        # 用户说的: 2/3 链一周目一个半到两个 boss, 6 链三到五个(扣掉打死一只等下一只的时间)
        for strength, low, high in ((c2, 1.5, 2.2), (c6, 3.5, 5.5)):
            kills = 1 / (mm.UNIT / strength + mm.KILL_OVERHEAD)
            self.assertTrue(low <= kills <= high, kills)
        four_star = mm.prior_strength(('Chixia', 'Mortefi', 'Baizhi'), roster, kind=KIND_FILL,
                                      templates=('Chixia',))
        self.assertLess(four_star, old_c0 / 4)


def owned(**chains):
    return Roster(owned={name: {'chain': chain} for name, chain in chains.items()})


class TeammateChainTest(unittest.TestCase):
    """队友的命座也算进实力(用户 12-16 要的): 只算限定五星, 给全队的增伤多半在 2 链。"""

    def gain(self, members, modes=None, **chains):
        """这几个人这么多链, 比都 0 链强多少倍。"""
        return mm.prior_strength(members, owned(**chains), modes=modes) \
            / mm.prior_strength(members, owned(), modes=modes)

    def test_only_limited_five_stars_count(self):
        team = ('Augusta', 'Iuno', 'ShoreKeeper')
        self.assertGreater(self.gain(team, ShoreKeeper=2), 1.15)
        self.assertGreater(self.gain(team, Iuno=2), 1.25)
        # 四星、常驻五星、漂泊者几链都不算
        self.assertEqual(self.gain(('Augusta', 'Mortefi', 'Verina'), Mortefi=6, Verina=6), 1.0)
        self.assertEqual(self.gain(('Zani', 'Phoebe', ROVER)), 1.0)

    def test_second_chain_is_the_big_step(self):
        team = ('Augusta', 'Iuno', 'ShoreKeeper')
        steps = [self.gain(team, ShoreKeeper=chain) for chain in range(7)]
        self.assertEqual(steps, sorted(steps))
        self.assertGreater(steps[2] - steps[1], 5 * (steps[1] - steps[0]))
        # 队友的命座没有主C的值钱
        for chain in range(1, 7):
            self.assertGreater(self.gain(team, Augusta=chain), self.gain(team, ShoreKeeper=chain))
        # 两个队友的一起算; 主C命座高时队友自己多打的显不出来, 给全队的照样乘
        self.assertGreater(self.gain(team, Iuno=2, ShoreKeeper=2), self.gain(team, Iuno=2) * 1.15)

    def test_mode_decides_the_buff(self):
        """达妮娅 2 链: 聚爆给全队热熔加成, 集谐给谐度破坏增幅, 没那么多。"""
        burst = self.gain(('Aemeath', 'Denia', 'Chisa'), {'Denia': '聚爆'}, Denia=2)
        converge = self.gain(('Aemeath', 'Denia', 'Chisa'), {'Denia': '集谐'}, Denia=2)
        self.assertGreater(burst, converge)
        self.assertEqual(self.gain(('Aemeath', 'Denia', 'Chisa'), Denia=2), burst)  # 没给模态按队友定

    def test_table_names(self):
        """表里写的都是限定五星的副C、辅助; 限定五星的都写了(新角色没写的按 TEAM_CHAIN_DEFAULT, 记得补)。"""
        names = {key[0] if isinstance(key, tuple) else key for key in TEAM_CHAINS}
        limited = {name for name in all_characters()
                   if name not in CHEAP_CHAINS and member_profile(name)[0] in (CharType.SUB_DPS, CharType.HEALER)}
        self.assertEqual(names - {name for name in all_characters()}, set())
        self.assertEqual(limited - names, set())

    def test_records_keep_chains(self):
        record = FightRecord('期', ('Augusta', 'Iuno', 'ShoreKeeper'), P(), 8000, chain=2,
                             chains={'Augusta': 2, 'ShoreKeeper': 2})
        again = FightRecord.from_dict(record.to_dict())
        self.assertEqual(again.chains, {'Augusta': 2, 'ShoreKeeper': 2})
        self.assertEqual(FightRecord.from_dict(FightRecord('期', ('Zani',), P(), 1, chains={}).to_dict()).chains, {})
        # 12-16 以前的没写队友: 读进来是不知道, 用现在的角色库补上(主C的照当时记的)
        old = FightRecord.from_dict({key: value for key, value in record.to_dict().items() if key != 'chains'})
        self.assertIsNone(old.chains)
        store = MatrixStore([Season(enemies=ENEMIES)], [old], path='nul')
        store.fill_chains(None)
        self.assertIsNone(old.chains)
        store.fill_chains(owned(Augusta=3, ShoreKeeper=2, Iuno=0))
        self.assertEqual(old.chains, {'Augusta': 2, 'ShoreKeeper': 2})
        again.chains = {'Augusta': 2}
        store.records.append(again)
        store.fill_chains(owned(Augusta=3, ShoreKeeper=2))
        self.assertEqual(again.chains, {'Augusta': 2})  # 写了的不动

    def test_records_scale_with_chains(self):
        """打完以后队友升了命座: 学到的实力跟着涨, 涨的和先验一样多。"""
        season = Season(enemies=ENEMIES)
        team = ('Augusta', 'Iuno', 'ShoreKeeper')

        def strength(chains, **now):
            record = FightRecord(season.key, team, P(1, 0, 1.0), 9000, chain=2, chains=chains, time=time.time())
            return MatrixStore([season], [record], path='nul').profile(team, owned(**now)).strength

        before = strength({'Augusta': 2}, Augusta=2)
        after = strength({'Augusta': 2}, Augusta=2, ShoreKeeper=2)
        self.assertAlmostEqual(after / before, mm.prior_strength(team, owned(Augusta=2, ShoreKeeper=2))
                               / mm.prior_strength(team, owned(Augusta=2)))
        self.assertGreater(after, before * 1.1)
        # 打的时候就是 2 链: 现在没变, 不换算
        same = strength({'Augusta': 2, 'ShoreKeeper': 2}, Augusta=2, ShoreKeeper=2)
        self.assertAlmostEqual(same, before, delta=before * 0.1)
        # 不知道队友当时几链(老记录): 当现在的, 不换算
        self.assertAlmostEqual(strength(None, Augusta=2, ShoreKeeper=2) / strength(None, Augusta=2), 1.0, delta=0.1)

    def test_even_profile(self):
        """拿打过的队和没打过的队比(even): 学到的选卡修正不算, 自己的记录取对数平均, 打过的不平白占便宜。"""
        cards = {'通用强化': '队伍中的角色伤害提升20%。', '基础伤害强化': '队伍中的角色普攻伤害、重击伤害提升40%。'}
        season = Season(enemies=ENEMIES, cards=cards)
        played, fresh = ('Aemeath', 'Linnai', 'Mornye'), ('Aemeath', 'Denia', 'Chisa')
        records = [FightRecord(season.key, played, P(1, 0, 1.0), points, buff=buff, chains={}, time=time.time())
                   for buff, points in (('通用强化', 8200), ('通用强化', 9000), ('基础伤害强化', 6000),
                                        ('基础伤害强化', 5500), ('通用强化', 9500))]
        store = MatrixStore([season], records, path='nul')
        deck = [parse_card(title, text) for title, text in cards.items()]

        def ratio(members, even):
            team = store.profile(members, owned(), cards=deck, even=even)
            plain = MatrixStore([season], path='nul').profile(members, owned(), cards=deck)
            return team.strength / plain.strength  # 比没有记录时强多少

        self.assertGreater(ratio(played, False), ratio(fresh, False) * 1.15)
        self.assertLess(abs(ratio(played, True) / ratio(fresh, True) - 1), 0.06)
        self.assertEqual(ratio(fresh, True), ratio(fresh, False))


class BoostTest(unittest.TestCase):
    # 12-14 这期(S2 第四阶段)共鸣者强化页的说明原文(OCR 拼起来的样子)
    TEXTS = {
        'Lucilla': '快速协奏普攻伤害声骸技能伤害霜渐声骸技能伤害加深⚡+1在本阶段挑战中初始拥有的疲劳值增加1点'
                   '强化技能记忆宫殿角色拥有额外疲劳值（限S2第4阶段）。',
        'Zhezhi': '快速协奏普攻伤害协同攻击共鸣解放充能冷凝伤害加深共鸣技能伤害加深强化技能妙笔丹青'
                  '角色最终伤害提升20%。施放共鸣解放时，队伍中的角色共鸣技能加成提升30%，持续30秒。',
        'Changli': '主力输出共鸣技能伤害热熔伤害加深共鸣解放伤害加深强化技能焚身以火角色最终伤害提升25%。',
        'Roccia': '快速协奏重击伤害牵引湮灭伤害加深普攻伤害加深强化技能道具师的自我修养'
                  '角色最终伤害提升20%。施放共鸣解放时，队伍中的角色湮灭伤害加成提升20%，持续30秒。',
        'Phoebe': '主力输出快速协奏光噪强化技能交错星辉的祝祷角色最终伤害提升20%。施放共鸣解放时，'
                  '队伍中的角色衍射伤害加成提升20%，持续30秒。',
    }

    def boosts(self):
        return {name: mm.parse_boost(text) for name, text in self.TEXTS.items()}

    def test_parse(self):
        boosts = self.boosts()
        self.assertEqual(boosts['Lucilla'], mm.Boost(fatigue=1))
        self.assertEqual(boosts['Zhezhi'], mm.Boost(0.2, 0.3, '共鸣技能'))
        self.assertEqual(boosts['Changli'], mm.Boost(0.25))
        self.assertEqual(boosts['Roccia'], mm.Boost(0.2, 0.2, '湮灭'))
        self.assertEqual(boosts['Phoebe'], mm.Boost(0.2, 0.2, '衍射'))
        self.assertEqual(mm.parse_boost('角色最终伤害提升25%').describe(), '最终伤害+25%')
        self.assertEqual(mm.parse_boost(''), mm.Boost())

    def test_card_boost(self):
        """角色编队页点开一张带箭头的卡: 只要「已获得强化」下面两行, 再下面是技能原文(12-29 实机的位置)。"""
        def box(name, y):
            return SimpleNamespace(name=name, x=1200, y=y, width=300, height=30)

        boxes = [box('霰弹射击', 512), box('洛可可已獲得强化', 582), box('角色最终伤害提升20%。施放共鸣解放时，队伍', 640),
                 box('中的角色湮灭伤害加成提升20%，持续30秒。', 690), box('常态攻击伤害提升25%', 795)]
        self.assertEqual(mm.card_boost(boxes, 1), ('洛可可已獲得强化', mm.Boost(0.2, 0.2, '湮灭')))
        self.assertIsNone(mm.card_boost(boxes[2:], 1))

    def test_factor(self):
        boosts = self.boosts()
        self.assertEqual(mm.boost_factor(('Hsin', 'Suoming', 'Lily'), boosts), 1.0)
        self.assertEqual(mm.boost_factor(('Changli', 'Lupa', 'Brant'), None), 1.0)
        changli = mm.boost_factor(('Changli', 'Lupa', 'Brant'), boosts)
        self.assertAlmostEqual(changli, 1 + mm.LEAD_SHARE * 0.25)  # 主C +25%
        # 菲比给赞妮(衍射)加: 自己是副C 最终 +20%, 全队衍射加成 +20%
        zani = mm.boost_factor(('Zani', 'Phoebe', 'Verina'), boosts)
        self.assertAlmostEqual(zani, (1 + mm.SUB_SHARE * 0.2) * (1 + mm.ELEMENT_BUFF_WEIGHT * 0.2))
        # 洛可可给非湮灭主C的队只有自己的最终伤害
        self.assertAlmostEqual(mm.boost_factor(('Changli', 'Roccia', 'Verina'), {'Roccia': boosts['Roccia']}),
                               1 + mm.SUB_SHARE * 0.2)
        self.assertEqual(mm.boost_factor(('Hiyuki', 'Lucilla', 'Suisui'), boosts), 1.0)  # 只多疲劳

    def test_learned_without_boost(self):
        """记录折掉当期的强化学; 换一期没有强化, 同一队估的实力跟着变小。"""
        store, season = learned_store()
        plain = store.profile(('Changli', 'Lupa', 'Brant'))
        store.set_boosts(season, {'Changli': mm.Boost(0.25), 'Brant': mm.Boost(0.25)})
        learned = store.profile(('Changli', 'Lupa', 'Brant'))
        boosted = store.profile(('Changli', 'Lupa', 'Brant'), boosts=season.boosts)
        self.assertLess(learned.strength, plain.strength)
        self.assertAlmostEqual(boosted.strength / learned.strength,
                               mm.boost_factor(('Changli', 'Lupa', 'Brant'), season.boosts))
        # 存盘再读回来还在
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'learn.json'
            store.save(path)
            again = MatrixStore.load(path).find_season(ENEMIES)
            self.assertEqual(again.boosts, season.boosts)
            # 没读过强化的一期存盘读回来还是「没读过」(None), 读过但没有强化的是 {}
            unread = MatrixStore([Season(enemies=ENEMIES)], path=path)
            unread.save()
            self.assertIsNone(MatrixStore.load(path).find_season(ENEMIES).boosts)
            unread.set_boosts(unread.find_season(ENEMIES), {})
            unread.save()
            self.assertEqual(MatrixStore.load(path).find_season(ENEMIES).boosts, {})


# 这期(S18)增幅回路的说明(nanoka.cc 原文)
S18_CARDS = {
    '通用强化': '敌人受到伤害最终提升20%，受到共鸣解放伤害最终提升20%。',
    '异常效应强化': '角色附加异常效应时，使目标受到伤害最终提升25%，持续30秒；\n敌人受到霜渐效应伤害最终提升80%。',
    '基础伤害强化': '角色获得护盾时，伤害最终提升25%，持续2秒；\n声骸技能伤害最终提升65%；\n角色响应同奏时，造成伤害最终提升55%，持续30秒。',
    '谐度破坏强化': '角色附加谐度·偏移状态时，全队伤害最终提升25%，持续30秒。\n角色造成震谐伤害后，造成伤害最终提升30%，持续30秒。',
}


class CardLearnTest(unittest.TestCase):
    """增幅回路: 学的实力折掉带的卡估的收益, 估分时乘上要带的卡; 同一队带不同卡打的记录互相比, 学每张卡的修正。"""

    def test_records_without_card(self):
        store, season = learned_store()
        hsin = ('Hsin', 'Suoming', 'Lily')
        before = store.profile(hsin)  # 不知道卡的说明: 记录按 DEFAULT_CARD_GAIN 折, 估分再乘回来
        store.set_cards(season, S18_CARDS)
        cards = season.card_list()
        self.assertAlmostEqual(mm.recorded_card_gain(store.records[10], season),
                               mm.card_gain(cards[2], mm.team_damage(hsin, None, None)))  # 心锁莉带的基础伤害
        self.assertEqual(mm.recorded_card_gain(FightRecord(season.key, hsin, P(1, 0, 1.0), 1, buff='旧卡'), season),
                         mm.DEFAULT_CARD_GAIN)
        plain = store.profile(hsin)
        worn = store.profile(hsin, cards=cards, card='基础伤害强化')
        general = store.profile(hsin, cards=cards, card='通用强化')
        self.assertLess(plain.strength, before.strength)  # 那条记录按 x1.48 折, 比按默认的小
        self.assertGreater(worn.strength, general.strength)
        self.assertAlmostEqual(store.profile(hsin, cards=cards).strength, worn.strength)  # 没说带哪张: 最好的那张
        self.assertEqual(store.card_choice(hsin, cards=cards)[0], '基础伤害强化')
        self.assertEqual(store.card_choice(hsin), ('', mm.DEFAULT_CARD_GAIN))

    def test_card_corrections(self):
        """卡夏风在同一个位置带两张卡各打一次: 打得多的那张往上修(排名跟着换), 只带过一张的不修; 有人倒着的不算。"""
        season = Season(enemies=ENEMIES, cards=dict(S18_CARDS))
        store = MatrixStore([season], path='nul')
        team = ('Cartethyia', 'Ciaccona', 'Rover')
        key = mm.profile_key(team, Elements.WIND)

        def add(buff, points, fallen=False):
            store.add(FightRecord(season.key, team, P(2, 3, 1.0), points, rover_form=Elements.WIND, buff=buff,
                                  time=time.time(), fallen=fallen))

        self.assertEqual(store.card_ranking(team, Elements.WIND, None, season.card_list())[0][0], '通用强化')
        add('通用强化', 13000)
        self.assertEqual(store.card_corrections(key), {})
        add('异常效应强化', 16000)
        fixes = store.card_corrections(key)
        self.assertGreater(fixes['异常效应强化'], 1.0)
        self.assertLess(fixes['通用强化'], 1.0)
        self.assertEqual(store.card_ranking(team, Elements.WIND, None, season.card_list())[0][0], '异常效应强化')
        add('通用强化', 2000, fallen=True)
        again = store.card_corrections(key)
        self.assertEqual(again.keys(), fixes.keys())
        for title, value in fixes.items():
            self.assertAlmostEqual(again[title], value, places=6)

    def test_card_corrections_need_same_card(self):
        """卡名每期一样、内容会换(S18 → S20: 通用强化从加共鸣解放改成加共鸣技能, 异常效应强化从霜渐改成聚爆):
        带卡打出来学到的修正只用在效果一样的同名卡上。"""
        old = Season(enemies=ENEMIES, cards=dict(S18_CARDS))
        team = ('Cartethyia', 'Ciaccona', 'Rover')
        store = MatrixStore([old], [FightRecord(old.key, team, P(2, 3, 1.0), points, rover_form=Elements.WIND, buff=buff,
                                                time=time.time())
                                    for buff, points in (('通用强化', 13000), ('异常效应强化', 16000))], path='nul')

        def ranking(cards, learned=True):
            return store.card_ranking(team, Elements.WIND, None, Season(enemies=ENEMIES, cards=cards).card_list(),
                                      learned=learned)

        same = ranking(dict(S18_CARDS))
        self.assertEqual(same[0][0], '异常效应强化')  # 同样的卡: 修正照用
        self.assertNotEqual(same, ranking(dict(S18_CARDS), learned=False))
        changed = dict(S18_CARDS, **{
            '通用强化': '敌人受到伤害最终提升20%，敌人受到共鸣技能伤害最终提升20%。',
            '异常效应强化': '角色附加异常效应时，使目标受到伤害最终提升25%，持续30秒。敌人受到的聚爆效应伤害最终提升80%。'})
        self.assertEqual(ranking(changed), ranking(changed, learned=False))  # 换了内容: 不套以前学的
        spaced = {title: text.replace('，', ', ').replace('\n', '') for title, text in S18_CARDS.items()}
        self.assertEqual(ranking(spaced), same)  # OCR 标点、换行不一样不算换了内容

    def test_manual_records_not_compared(self):
        """手打的记录不拿来比卡(手打会重打留好的, 和自动打一局的差别不全是卡的; 12-18 回放: 种子翻了 3 队的卡);
        换代码以前的记录比卡时降权。"""
        season = Season(enemies=ENEMIES, cards=dict(S18_CARDS))
        team = ('Cartethyia', 'Ciaccona', 'Rover')
        key = mm.profile_key(team, Elements.WIND)

        def record(buff, points, **kwargs):
            return FightRecord(season.key, team, P(2, 3, 1.0), points, rover_form=Elements.WIND, buff=buff,
                               time=time.time(), **kwargs)

        store = MatrixStore([season], [record('通用强化', 13000), record('异常效应强化', 16000, source=mm.RECORD_MANUAL)],
                            path='nul')
        self.assertEqual(store.card_corrections(key), {})
        store = MatrixStore([season], [record('通用强化', 13000, code='a'), record('异常效应强化', 16000, code='b')],
                            path='nul')
        same = store.card_corrections(key, code='a')
        self.assertEqual(same.keys(), {'通用强化', '异常效应强化'})
        plain = store.card_corrections(key)
        self.assertLess(same['异常效应强化'] - same['通用强化'], plain['异常效应强化'] - plain['通用强化'])

    def test_mode_card_first(self):
        """双模态的队先带模态对应的那张(用户 12-16 定的: 爱弥斯聚爆 → 异常效应, 震谐 → 谐度破坏), 通用估得高一点也不换;
        别的队照倍数。"""
        season = Season(enemies=ENEMIES, cards=dict(S18_CARDS))
        store = MatrixStore([season], path='nul')
        cards = season.card_list()
        denia = ('Aemeath', 'Denia', 'Chisa')
        ranking = store.card_ranking(denia, cards=cards)
        self.assertEqual([title for title, _gain in ranking[:2]], ['异常效应强化', '通用强化'])
        self.assertLess(ranking[0][1], ranking[1][1])
        self.assertEqual(store.card_choice(denia, cards=cards)[0], '异常效应强化')  # 估分也按要带的那张
        linnai = ('Aemeath', 'Linnai', 'Mornye')
        for members, form, modes, title in (
                (linnai, None, None, '谐度破坏强化'), (linnai, None, {'Aemeath': '聚爆'}, '异常效应强化'),  # 没切成, 还是聚爆
                (('Hsin', 'Suoming', 'Lily'), None, None, '基础伤害强化'),
                (('Hsin', 'Douling', 'Suisui'), None, None, '异常效应强化'),
                (('Qingxiao', 'Denia', 'Mornye'), None, None, '谐度破坏强化'),  # 集谐
                (('Hiyuki', 'Linnai', 'Suisui'), None, None, '异常效应强化'),  # 看主C的体系, 不看琳奈的震谐
                (('Cartethyia', 'Ciaccona', 'Rover'), Elements.WIND, None, '通用强化')):  # 没有双模态的人: 照倍数
            self.assertEqual(store.card_ranking(members, form, modes, cards)[0][0], title, (members, modes))
        # 这期模态对应的那张对这队没什么用: 不硬带
        weak = [('通用强化', 1.3), ('谐度破坏强化', 1.0)]
        self.assertEqual(mm.prefer_mode_card(weak, linnai), weak)
        self.assertEqual(mm.prefer_mode_card([('通用强化', 1.3), ('声骸技能强化', 1.0)], linnai)[0][0], '通用强化')
        self.assertEqual(mm.prefer_mode_card([], linnai), [])

    def test_mode_card_gives_way_to_results(self):
        """模态对应的那张和估得最好的都带过、打出来还是别的好: 照打出来的; 只带过一张还是先带模态的。"""
        season = Season(enemies=ENEMIES, cards=dict(S18_CARDS))
        store = MatrixStore([season], path='nul')
        denia = ('Aemeath', 'Denia', 'Chisa')
        for buff, points, title in (('异常效应强化', 15000, '异常效应强化'), ('通用强化', 20000, '通用强化')):
            store.add(FightRecord(season.key, denia, P(2, 3, 1.0), points, buff=buff, time=time.time()))
            self.assertEqual(store.card_ranking(denia, cards=season.card_list())[0][0], title)

    def test_results_count_for_their_mode(self):
        """爱琳莫震谐打的记录(没记模态的按队友定)不拿来修正聚爆的估算。"""
        season = Season(enemies=ENEMIES, cards=dict(S18_CARDS))
        store = MatrixStore([season], path='nul')
        linnai, burst = ('Aemeath', 'Linnai', 'Mornye'), {'Aemeath': '聚爆'}
        plain = store.card_ranking(linnai, None, burst, season.card_list())
        before = dict(store.card_ranking(linnai, cards=season.card_list()))
        for buff, points in (('谐度破坏强化', 30000), ('异常效应强化', 12000)):
            store.add(FightRecord(season.key, linnai, P(2, 3, 1.0), points, buff=buff, time=time.time()))
        self.assertGreater(dict(store.card_ranking(linnai, cards=season.card_list()))['谐度破坏强化'],
                           before['谐度破坏强化'])
        self.assertEqual(store.card_ranking(linnai, None, burst, season.card_list()), plain)
        self.assertEqual(plain[0][0], '异常效应强化')

    def test_save_cards(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'learn.json'
            season = Season(enemies=ENEMIES)
            store = MatrixStore([season], path=path)
            self.assertTrue(store.set_cards(season, {'通用强化': S18_CARDS['通用强化']}))
            self.assertFalse(store.set_cards(season, {'通用强化': S18_CARDS['通用强化']}))
            store.add(FightRecord(season.key, ('Hsin',), P(1, 0, 1.0), 100, fallen=True))
            store.save()
            again = MatrixStore.load(path)
            self.assertEqual(again.find_season(ENEMIES).cards, {'通用强化': S18_CARDS['通用强化']})
            self.assertTrue(again.records[0].fallen)
            self.assertEqual([card.title for card in again.find_season(ENEMIES).card_list(('通用强化', '新卡'))],
                             ['通用强化'])


class ChooseTest(unittest.TestCase):
    def setUp(self):
        self.store, self.season = learned_store()
        self.roster = Roster(owned={'Hsin': {'chain': 6}, 'Changli': {'chain': 0}, 'Galbrena': {'chain': 0},
                                    'Carlotta': {'chain': 0}, 'Camellya': {'chain': 0}})
        self.weak = candidate('Changli', 'Lupa', 'Brant')
        self.echo = candidate('Galbrena', 'Qiuyuan', 'ShoreKeeper')
        self.strong = candidate('Hsin', 'Suoming', 'Lily')
        self.others = [candidate('Carlotta', 'Zhezhi', 'Douling'), candidate('Camellya', 'Sanhua', 'Verina')]

    def pools(self):
        return Pools(ranked=[self.strong, self.echo, self.weak], natives=[], manual={})

    def test_order_candidates(self):
        state = MatrixState(self.season, P(1, 0, 1.0), self.store)
        teams = [self.strong, self.echo, self.weak] + self.others
        ordered, notes = order_candidates(teams, state, self.roster)
        self.assertEqual({id(team) for team in ordered}, {id(team) for team in teams})
        self.assertIn(self.strong, ordered[-1 - mm.WINDOW:])  # 强的在后面(最多往前挪 WINDOW 位)
        self.assertEqual(len(notes), 1)
        self.assertIn('现在第1轮 飞廉之猩 剩100%; 先上', notes[0])
        self.assertIn('剩下 5 队估共', notes[0])
        # 模板角色算进去: 这队里谁从模板选由 MatrixTask 告诉它
        templated = MatrixState(self.season, P(1, 0, 1.0), self.store, templates=lambda members: {'Changli'})
        _ordered, notes = order_candidates(teams, templated, self.roster)
        self.assertEqual(len(notes), 1)

    def test_strongest_first(self):
        """「到多少分停」(拿满档位就够): 从现在的进度估每队打多少分, 估分高的先上; 没模型时照配队表强的先上。"""
        state = MatrixState(self.season, P(1, 0, 1.0), self.store)
        teams = [self.weak, self.echo, self.strong] + self.others
        ordered, notes = order_candidates(teams, state, self.roster, strongest=True)
        points = [fight(profile.strength, profile, state.progress, self.season).points
                  for profile in mm.candidate_profiles(ordered, state, self.roster)]
        self.assertEqual(points, sorted(points, reverse=True))
        self.assertIs(ordered[0], self.strong)
        self.assertIn('估分最高的先上: ', notes[0])
        job, notes = choose_team(MATRIX_SINGULARITY, 1, self.pools(), {}, state=state, strong_first=True)
        self.assertIs(job.candidate, self.strong)
        self.assertTrue(any('估分最高的先上' in note for note in notes))

    def test_choose_team_uses_the_model(self):
        state = MatrixState(self.season, P(1, 0, 1.0), self.store)
        job, notes = choose_team(MATRIX_SINGULARITY, 1, self.pools(), {}, resisted=(Elements.WIND,), state=state)
        expected = order_candidates([self.strong, self.echo, self.weak], state)[0][0]
        self.assertIs(job.candidate, expected)
        self.assertTrue(any('先上' in note for note in notes))
        # 稳态协议不用模型: 强的先上
        job, _notes = choose_team(MATRIX_STABLE, 1, self.pools(), {}, state=state)
        self.assertIs(job.candidate, self.strong)
        # 没读到进度(state None): 照原来的
        job, notes = choose_team(MATRIX_SINGULARITY, 1, self.pools(), {})
        self.assertIs(job.candidate, self.strong)
        self.assertFalse(any('先上' in note for note in notes))

    def test_model_failure_falls_back(self):
        state = MatrixState(self.season, P(1, 0, 1.0), self.store)
        with mock.patch('src.coco.endgame.matrix_run.compare_lineups', side_effect=ValueError('比坏了')):
            job, notes = choose_team(MATRIX_SINGULARITY, 1, self.pools(), {}, state=state)
        self.assertIs(job.candidate, self.strong)
        self.assertIn('出分模型出错(比坏了), 照命座低的先上挑', notes)
        with mock.patch('src.coco.endgame.matrix_run.order_candidates', side_effect=ValueError('坏了')):
            job, notes = choose_team(MATRIX_SINGULARITY, 1, self.pools(), {}, state=state)
        self.assertIs(job.candidate, self.strong)
        self.assertIn('出分模型出错(坏了), 照命座低的先上挑', notes)


S3_ENEMIES = (
    Enemy('无常凶鹭', (Elements.HAVOC,), SYS_BREAK),
    Enemy('海维夏', (Elements.SPECTRO,), SYS_BREAK),
    Enemy('飞廉之猩', (Elements.WIND,), SYS_BREAK),
    Enemy('天演溯心', (Elements.ELECTRIC,), SYS_TUNE),
    Enemy('矩阵奇藏', (), SYS_GENERAL, True),
)
S3_POINTS = {(1, False): 6080.0, (1, True): 7400.0, (2, False): 10914.0, (2, True): 16685.0, (3, False): 24135.0}


class OwnRangeTest(unittest.TestCase):
    """用户 12-31: 一队不看平均看两头(较好那几局的水平、最差的两成), 每期整体偏松偏紧单独算。"""
    TEAM = ('Changli', 'Lupa', 'Brant')

    def store(self, *points, season=None, **marks):
        season = season or Season(enemies=ENEMIES)
        return MatrixStore([season], [FightRecord(season.key, self.TEAM, P(1, 0, 1.0 - index / 100), value, chains={},
                                                  time=time.time(), **marks) for index, value in enumerate(points)],
                           path='nul')

    def test_quantile(self):
        rows = [(10.0, 1.0), (20.0, 1.0), (30.0, 1.0)]
        self.assertAlmostEqual(mm._quantile(rows, 0.5), 20)
        self.assertEqual((mm._quantile(rows, 0.0), mm._quantile(rows, 1.0)), (10, 30))
        self.assertTrue(20 < mm._quantile(rows, 0.7) < 30)
        self.assertGreater(mm._quantile([(10.0, 1.0), (30.0, 5.0)], 0.5), mm._quantile([(10.0, 5.0), (30.0, 1.0)], 0.5))
        self.assertEqual((mm._quantile([(7.0, 0.3)], 0.2), mm._quantile([], 0.2)), (7.0, 0.0))

    def test_upper_and_low(self):
        steady = self.store(*[3000] * 6).profile(self.TEAM, owned())
        shaky = self.store(3000, 2000, 4000, 2100, 3900, 2950).profile(self.TEAM, owned())
        self.assertGreater(shaky.strength, steady.strength)  # 平均差不多, 忽高忽低的看它较好那几局
        self.assertLess(shaky.low, steady.low * 0.85)
        self.assertLess(shaky.low, shaky.strength * 0.8)
        season, start = Season(enemies=ENEMIES), P(1, 0, 1.0)
        self.assertLess(mm.low_points(shaky, start, season), fight(shaky.strength, shaky, start, season).points)

    def test_low_needs_own_fights(self):
        self.assertEqual(self.store(4500, 4500).profile(self.TEAM, owned()).low, 0)  # 才两局, 不知道
        self.assertIsNone(mm.low_points(self.store(4500).profile(self.TEAM, owned()), P(1, 0, 1.0), Season(enemies=ENEMIES)))
        self.assertEqual(self.store(*[4500] * 4, source=mm.RECORD_MANUAL).profile(self.TEAM, owned()).low, 0)
        old = self.store(*[4500] * 4, code='old')
        self.assertEqual(old.profile(self.TEAM, owned(), code='new').low, 0)  # 换了代码: 以前打的不代表现在
        self.assertGreater(old.profile(self.TEAM, owned(), code='old').low, 0)
        # 打崩的(没倒人)也是它平时的样子, 算进最差那两成; 估分不算
        crash = self.store(4500, 4500, 4500, 4500, 1000, 1000)
        self.assertLess(crash.profile(self.TEAM, owned()).low, 2000)
        self.assertGreater(crash.profile(self.TEAM, owned()).strength, 3500)

    def seasons(self, ratios, code='x'):
        """几支队在两期各打两局, 第二期是第一期的这么多倍。"""
        teams = (self.TEAM, ('Hsin', 'Suoming', 'Lily'), ('Augusta', 'Iuno', 'ShoreKeeper'), ('Zani', 'Phoebe', 'Verina'),
                 ('Galbrena', 'Qiuyuan', 'ShoreKeeper'))
        plain = tuple(Enemy(name) for name in '甲乙丙丁戊')
        seasons = [Season(enemies=plain), Season(enemies=plain[::-1])]
        records = [FightRecord(season.key, team, P(1, 0, 1.0), 3000 * factor, chains={}, time=time.time(), code=code)
                   for team, ratio in zip(teams, ratios) for season, factor in zip(seasons, (1.0, ratio)) for _ in range(2)]
        store = MatrixStore(seasons, records, path='nul')
        store.observed()
        return store, store.season_factor(seasons[1].key) / store.season_factor(seasons[0].key), seasons

    def test_season_factor(self):
        store, ratio, seasons = self.seasons((1.3, 1.28, 1.32, 1.3, 1.31))
        self.assertAlmostEqual(ratio, 1.3, delta=0.04)  # 每支队都多打三成: 是这期松
        levels = [strength for _record, strength, _prior, _weight in store.observed()]
        self.assertLess(max(levels) / min(levels), 1.1)  # 不当成队伍变强了
        now, before = (store.profile(self.TEAM, owned(), season=season.key).strength for season in reversed(seasons))
        self.assertAlmostEqual(now / before, ratio, places=6)
        self.assertEqual(store.season_factor('没打过的一期'), 1.0)
        # 有的多有的少: 说不准是这期的事; 作证的队太少、不知道代码: 都当不偏
        self.assertAlmostEqual(self.seasons((1.6, 0.7, 1.3, 0.8, 1.0))[1], 1.0, delta=0.03)
        self.assertEqual(self.seasons((1.3, 1.3))[1], 1.0)
        self.assertEqual(self.seasons((1.3,) * 5, code='')[1], 1.0)


class PointTierTest(unittest.TestCase):
    """用户 12-31 定的一局保守分: 看主C哪个版本出的、几链; 有现成轴的队估分不低于它。"""

    def tier(self, members, chain, kind=KIND_WHEELCHAIR, roster=True):
        lead = members[0]
        team = TeamProfile('+'.join(members), members, kind=kind)
        return mm.point_floor(team, owned(**{lead: chain}) if roster else None)

    def test_tiers(self):
        for members, low, high in ((('Jinhsi', 'Zhezhi', 'Verina'), 4000, 8000),  # 1.x
                                   (('Camellya', 'Sanhua', 'Verina'), 4000, 8000),
                                   (('Carlotta', 'Zhezhi', 'Verina'), 5000, 15000),  # 2.x
                                   (('Galbrena', 'Qiuyuan', 'ShoreKeeper'), 5000, 15000),
                                   (('Aemeath', 'Linnai', 'Mornye'), 5000, 20000),  # 3.0~3.4
                                   (('Lucy', 'Rebecca', 'Mornye'), 5000, 20000),
                                   (('YangYangSp', 'Suisui', 'Mornye'), 6000, 30000),  # 3.5 起
                                   (('Hsin', 'Suoming', 'Lily'), 6000, 30000)):
            values = [self.tier(members, chain) for chain in range(7)]
            self.assertAlmostEqual(values[0], low)
            self.assertAlmostEqual(values[6], high)
            self.assertEqual(values, sorted(values))

    def test_only_teams_with_axis(self):
        team = ('Carlotta', 'Zhezhi', 'Verina')
        self.assertGreater(self.tier(team, 0, KIND_NORMAL), 0)
        for kind in (KIND_FILL, mm.KIND_GENERIC, mm.KIND_NATIVE, ''):
            self.assertEqual(self.tier(team, 0, kind), 0)
        self.assertEqual(self.tier(team, 0, roster=False), 0)
        self.assertEqual(self.tier(('Encore', 'Sanhua', 'Verina'), 0), 0)  # 常驻五星
        self.assertEqual(self.tier(('Chixia', 'Mortefi', 'Baizhi'), 0), 0)  # 四星

    def test_estimate_not_below_tier(self):
        season = Season(enemies=ENEMIES)
        team, start = ('Camellya', 'Sanhua', 'Verina'), P(2, 1, 0.8)
        fought = [FightRecord(season.key, team, P(1, 1, hp), 700, chains={}, time=time.time()) for hp in (0.7, 0.9, 0.3)]

        def points(records):
            state = MatrixState(season, start, MatrixStore([season], records, path='nul'))
            found = candidate_profiles([candidate(*team)], state, owned(Camellya=0))[0]
            return fight(found.strength, found, start, season).points

        self.assertGreater(points([]), 4000)  # 没打过: 按命座新旧估的本来就高
        self.assertAlmostEqual(points(fought[:2]), 4000, delta=1)
        self.assertLess(points(fought), 2000)  # 正常打满 3 局都是这么多: 就是打不到, 听它自己的
        # 倒了人的不算正常打的
        self.assertAlmostEqual(points(fought[:2] + [mm.replace(fought[2], fallen=True)]), 4000, delta=1)


class HandSetTest(unittest.TestCase):
    """用户 12-31 手定的两条: 绯洛穗(6 链绯雪)的估分不低于两万五; 12-29 起这期别让它从海维夏、飞廉之猩起手。"""

    def setUp(self):
        self.season = Season(enemies=S3_ENEMIES, points=dict(S3_POINTS))
        self.store = MatrixStore([self.season], [])
        chains = {'Hiyuki': 6, 'Hsin': 6, 'Aemeath': 6}
        self.roster = Roster(owned={name: {'chain': chains.get(name, 0)} for name in (
            'Hiyuki', 'Lucilla', 'Suisui', 'Galbrena', 'Qiuyuan', 'ShoreKeeper', 'Hsin', 'Suoming', 'Lily',
            'Aemeath', 'Linnai', 'Mornye')})
        self.ice = candidate('Suisui', 'Lucilla', 'Hiyuki')
        self.teams = [self.ice, candidate('Galbrena', 'Qiuyuan', 'ShoreKeeper'), candidate('Hsin', 'Suoming', 'Lily'),
                      candidate('Aemeath', 'Linnai', 'Mornye')]
        # 12-30、12-31 第 14 队那个位置打的两局: 学到的绯洛穗在这估不到两万五
        for points in (13713, 17837):
            self.store.add(FightRecord(self.season.key, self.ice.entry.members, P(2, 2, 0.7566), points, chain=6,
                                       chains={'Hiyuki': 6}, time=time.time()))

    def state(self, start, season=None, **kwargs):
        return MatrixState(season or self.season, start, self.store, **kwargs)

    def points(self, start, roster=None, season=None, **kwargs):
        state = self.state(start, season, **kwargs)
        team = candidate_profiles([self.ice], state, roster or self.roster)[0]
        return fight(team.strength, team, start, state.season).points

    def test_point_floor(self):
        with mock.patch.object(mm, 'POINT_FLOORS', {}):
            learned = {start: self.points(start) for start in (P(2, 2, 0.7566), P(2, 3, 1.0), P(2, 4, 0.5), P(3, 0, 0.9))}
        for start, points in learned.items():
            self.assertLess(points, 25000)
            self.assertAlmostEqual(self.points(start), 25000, delta=1)
        self.assertLess(self.points(P(1, 0, 1.0)), 25000)  # 第 1 轮倍率低, 按第 2 轮折
        # 命座不够、有模板角色、没有角色库: 照学到的
        fewer = Roster(owned={**self.roster.owned, 'Hiyuki': {'chain': 5}})
        for kwargs in ({'roster': fewer}, {'templates': lambda members: {'Suisui'}}):
            with mock.patch.object(mm, 'POINT_FLOORS', {}):
                plain = self.points(P(2, 2, 0.7566), **kwargs)
            self.assertEqual(self.points(P(2, 2, 0.7566), **kwargs), plain)
        # 学到的比两万五高: 不往下压; 别的队不动
        self.store.add(FightRecord(self.season.key, self.ice.entry.members, P(3, 0, 0.9), 60000, chain=6,
                                   chains={'Hiyuki': 6}, time=time.time()))
        self.assertGreater(self.points(P(3, 0, 0.9)), 25001)
        others = self.teams[1:]
        with mock.patch.object(mm, 'POINT_FLOORS', {}):
            plain = [team.strength for team in candidate_profiles(others, self.state(P(2, 0, 1.0)), self.roster)]
        self.assertEqual([team.strength for team in candidate_profiles(others, self.state(P(2, 0, 1.0)), self.roster)],
                         plain)

    def first(self, start, teams=None, **kwargs):
        ordered, notes = order_candidates(teams or self.teams, self.state(start), self.roster, **kwargs)
        self.assertFalse(any('起手' in note or '避开' in note for note in notes))  # 不写进日志
        return ordered[0]

    def test_start_avoid(self):
        bad = [P(2, 1, 0.9), P(2, 1, 0.5), P(2, 2, 0.7566), P(3, 1, 0.6), P(3, 2, 0.4), P(2, 0, 0.02)]
        for start in bad:  # 海维夏、飞廉之猩, 还有马上打死、接着就是海维夏的无常凶鹭: 有别的队就先上别的
            self.assertIsNot(self.first(start), self.ice)
            self.assertIsNot(self.first(start, strongest=True), self.ice)
            self.assertIs(self.first(start, [self.ice]), self.ice)  # 只剩它了照上
        with mock.patch.object(mm, 'START_AVOID', ()):
            self.assertTrue(any(self.first(start) is self.ice for start in bad))
        # 整轮排下来它从该起手的怪开打, 总分还是真的估分(没把扣的算进去)
        state = self.state(P(2, 2, 0.7566))
        profiles = candidate_profiles(self.teams, state, self.roster)
        order, total, _rule = plan_order(profiles, state.progress, self.season)
        plan = mm.forecast(order, state.progress, self.season)
        self.assertAlmostEqual(total, sum(result.points for _team, result in plan))
        begin = next(result.segments[0] for team, result in plan if 'Hiyuki' in team.members)
        self.assertIn(begin[1], (0, 3, 4))

    def test_start_avoid_only_this_season(self):
        self.assertEqual(mm.avoided_starts(('Suisui', 'Lucilla', 'Hiyuki'), self.season), {1, 2})
        misread_names = (Enemy('无常凶鸳'),) + S3_ENEMIES[1:]  # 名字认差一两个字也是这期
        self.assertEqual(mm.avoided_starts(('Suisui', 'Lucilla', 'Hiyuki'), Season(enemies=misread_names)), {1, 2})
        self.assertFalse(mm.avoided_starts(('Suisui', 'Lucilla', 'Hiyuki'), Season(enemies=ENEMIES)))  # 上一期也有飞廉之猩
        self.assertFalse(mm.avoided_starts(('Chisa', 'Lucilla', 'Hiyuki'), self.season))
        self.assertFalse(mm.avoided_starts(('Hsin', 'Suoming', 'Lily'), self.season))


def standard(*members, score, chain=0):
    team = candidate(*members)
    team.standard, team.score, team.core_chain = True, score, chain
    return team


class CompareLineupsTest(unittest.TestCase):
    """同一个主C有几支标准队能上(爱弥斯: 爱琳莫、爱达千): 各排一遍, 整轮估分高 SWAP_GAIN 以上的那支上(用户 12-16 定的)。"""

    def setUp(self):
        self.season = Season(enemies=ENEMIES)
        self.state = MatrixState(self.season, P(1, 0, 1.0), MatrixStore([self.season], path='nul'))
        self.tune = standard('Mornye', 'Linnai', 'Aemeath', score=3112)
        self.burst = standard('Chisa', 'Denia', 'Aemeath', score=3110)
        self.frost = standard('Suisui', 'Lucilla', 'Hiyuki', score=3105)
        self.frost_chisa = standard('Chisa', 'Lucilla', 'Hiyuki', score=3100)

    def pools(self, *teams, **chains):
        roster = Roster(rover_forms={})
        for name in {name for team in teams for name in team.members}:
            roster.set_owned(name)
            roster.set_chain(name, chains.get(name, 0))
        ranked = sorted(teams, key=lambda team: -team.score)
        return Pools(ranked=ranked, natives=[], manual={}, roster=roster, options=PlanOptions(allow_generic=False))

    def compare(self, pools, totals=None, remaining=None, fatigue=None, fixed=(), **patches):
        """totals: {排上的几队(集合): 整轮估分}, 给了就不用模型估; fixed: 前面几队换上的。"""
        fatigue, self.state.fixed = fatigue or {}, list(fixed)
        planned, _rest = planned_now(pools, fatigue, remaining=remaining)
        if totals is not None:
            patches['estimate_total'] = lambda teams, *_args: totals[frozenset(id(team) for team in teams)]
        with mock.patch.multiple('src.coco.endgame.matrix_run', **patches) if patches else mock.MagicMock():
            return compare_lineups(planned, pools, fatigue, (), None, remaining, self.state)

    @staticmethod
    def totals(*rows):
        return {frozenset(id(team) for team in teams): total for teams, total in rows}

    def test_teammate_chains_decide(self):
        """爱弥斯两支评分差 2 分: 都 0 链时照评分上爱琳莫, 达妮娅、千咲 2 链就换成爱达千。"""
        check = self.compare(self.pools(self.tune, self.burst))
        self.assertEqual((check.after, check.before), ([self.tune], [self.tune]))
        self.assertLess(abs(check.rivals['Aemeath']['千咲/达妮娅/爱弥斯'] / check.after_total - 1), 0.02)
        check = self.compare(self.pools(self.tune, self.burst, Denia=2, Chisa=2))
        self.assertEqual((check.after, check.before), ([self.burst], [self.tune]))
        self.assertGreater(check.after_total, check.before_total * 1.02)
        # 反过来, 爱琳莫的队友命座高就不换
        check = self.compare(self.pools(self.tune, self.burst, Denia=2, Chisa=2, Linnai=6, Mornye=2))
        self.assertEqual(check.after, [self.tune])

    def test_choose_team_gives_aid(self):
        """还留着一次算力支援: 挑出的队是最值的那队才用, 说明写给谁; 没留就不提。"""
        pools = self.pools(self.tune)
        job, notes = choose_team(MATRIX_SINGULARITY, 1, pools, {}, state=self.state, aids=1)
        self.assertTrue(job.aid)
        self.assertIn('→ 这队用', notes[-1])
        job, notes = choose_team(MATRIX_SINGULARITY, 1, pools, {}, state=self.state)
        self.assertFalse(job.aid)
        self.assertFalse(any('算力支援' in note for note in notes))
        pools, used = self.pools(self.tune, self.frost), []
        for best in (self.tune, self.frost):  # 两队里只有最值的那队用, 轮到的不是它就先不用
            with mock.patch('src.coco.endgame.matrix_run.aid_targets', lambda plan, count: [
                    (profile, 5000.0) for profile, _result in plan if profile.candidate is best]):
                job, notes = choose_team(MATRIX_SINGULARITY, 1, pools, {}, state=self.state, aids=1)
            self.assertEqual(job.aid, job.candidate is best)
            self.assertIn('→ 这队用' if job.aid else '这队先不用', notes[-1])
            used.append(job.aid)
        self.assertEqual(sorted(used), [False, True])

    def test_choose_team_says_why(self):
        pools = self.pools(self.tune, self.burst, Denia=2, Chisa=2)
        job, notes = choose_team(MATRIX_SINGULARITY, 1, pools, {}, state=self.state)
        self.assertIs(job.candidate, self.burst)
        self.assertTrue(notes[1].startswith('同一个主C的几支标准队各排一遍, 换一套整轮估高 '), notes)
        self.assertIn('莫宁/琳奈/爱弥斯 → 千咲/达妮娅/爱弥斯', notes[1])
        # 没换的也写上另一支估低多少
        stays = self.pools(self.tune, self.burst, Mornye=2)
        job, notes = choose_team(MATRIX_SINGULARITY, 1, stays, {}, state=self.state)
        self.assertIs(job.candidate, self.tune)
        self.assertRegex(notes[-1], '^爱弥斯换成别的标准队, 整轮估分: 千咲/达妮娅/爱弥斯 -[0-9.]+%$')
        # 按配队表(没有 state)、稳态协议不比
        for sub, state in ((MATRIX_SINGULARITY, None), (MATRIX_STABLE, self.state)):
            job, notes = choose_team(sub, 1, pools, {}, state=state)
            self.assertIs(job.candidate, self.tune)
            self.assertEqual(notes, ())

    def test_small_gain_is_not_worth_it(self):
        pools = self.pools(self.tune, self.burst)
        for total, winner in ((10190, self.tune), (10210, self.burst), (9000, self.tune)):
            check = self.compare(pools, self.totals(([self.tune], 10000), ([self.burst], total)))
            self.assertEqual(check.after, [winner])
        check = self.compare(pools, self.totals(([self.tune], 10000), ([self.burst], 10190)))
        self.assertEqual(check.notes(self.tune, pools.roster),
                         ('爱弥斯换成别的标准队, 整轮估分: 千咲/达妮娅/爱弥斯 +1.9%(高不到 2% 不换)',))
        # 估不出分(都是 0)、没时间比: 照评分
        check = self.compare(pools, self.totals(([self.tune], 0), ([self.burst], 0)))
        self.assertEqual((check.after, check.notes(self.tune, pools.roster)), ([self.tune], ()))
        check = self.compare(pools, self.totals(([self.tune], 10000), ([self.burst], 20000)), SWAP_SECONDS=-1.0)
        self.assertEqual(check.after, [self.tune])

    def test_only_standard_teams_of_the_same_lead(self):
        self.burst.standard = False  # 下位替代队不比
        check = self.compare(self.pools(self.tune, self.burst, Denia=6, Chisa=6))
        self.assertEqual((check.after, check.rivals), ([self.tune], {}))
        check = self.compare(self.pools(self.tune, self.frost, Suisui=6))  # 两个主C各一支
        self.assertEqual(check.rivals, {})

    def test_remaining_limits_the_leads(self):
        """只剩一队要打、上的是绯雪(命座高): 爱弥斯没排上, 不拿她的队去顶; 没定队数时两个主C都比。"""
        self.frost.score = 6000
        pools = self.pools(self.tune, self.burst, self.frost, Denia=6, Chisa=6)
        self.assertEqual(self.compare(pools, remaining=1).rivals, {})
        self.assertIn('Aemeath', self.compare(pools).rivals)

    def test_others_are_planned_again(self):
        """换了一支, 别的主C跟着重排: 千咲只有一个, 爱达千上了绯雪就用绯洛穗。"""
        self.frost_chisa.score = 3108
        pools = self.pools(self.tune, self.burst, self.frost, self.frost_chisa)
        check = self.compare(pools, self.totals(([self.tune, self.frost_chisa], 10000), ([self.tune, self.frost], 9900),
                                                ([self.burst, self.frost], 11000)))
        self.assertEqual({id(team) for team in check.before}, {id(self.tune), id(self.frost_chisa)})
        self.assertEqual(check.after, matrix_order([self.burst, self.frost]))
        moves = check.notes(self.burst, pools.roster)[0]
        self.assertIn('整轮估高 10.0%', moves)
        self.assertIn('千咲/洛瑟菈/绯雪 → 穗穗/洛瑟菈/绯雪', moves)

    def test_pushed_out_team_gets_another_look(self):
        """换上爱达千以后重排把绯洛穗挤掉了(珂琳穗分高一点): 绯洛穗原来排着, 要再拿回来比一次。"""
        self.tune.score, self.frost.score, self.burst.score, self.frost_chisa.score = 3100, 3090, 3010, 3000
        ice = standard('Suisui', 'Linnai', 'Carlotta', score=3095)
        pools = self.pools(self.tune, self.burst, self.frost, self.frost_chisa, ice)
        check = self.compare(pools, self.totals(
            ([self.tune, self.frost], 10000), ([self.burst, ice], 11000), ([self.tune, self.frost_chisa], 9000),
            ([ice, self.frost_chisa], 8000), ([self.burst, self.frost], 12000)))
        self.assertEqual({id(team) for team in check.after}, {id(self.burst), id(self.frost)})
        self.assertEqual(check.after_total, 12000)
        self.assertEqual(self.state.fixed, [self.burst, self.frost])

    def test_ready_team_is_not_broken_up(self):
        """换了要少上一支现成的队(标准队而且有轴)的, 整轮估高 BREAK_GAIN 以上才换; 现成的一样多照 SWAP_GAIN。"""
        self.burst.entry.kind, self.burst.entry.source = KIND_NATIVE, SOURCE_NATIVE  # 爱达千当成只有内置代码
        pools = self.pools(self.tune, self.burst)
        for total, winner in ((10500, self.tune), (10690, self.tune), (10710, self.burst)):
            check = self.compare(pools, self.totals(([self.tune], 10000), ([self.burst], total)))
            self.assertEqual((check.after, check.breaks), ([winner], {'千咲/达妮娅/爱弥斯'}))
        check = self.compare(pools, self.totals(([self.tune], 10000), ([self.burst], 10500)))
        self.assertIn('换千咲/达妮娅/爱弥斯要少上一支现成的队, 高不到 7% 不换', check.notes(self.tune, pools.roster)[0])

    def test_unproven_team_counts_less(self):
        """比几套队时, 没有轴又一局没打过的标准队按 UNPROVEN_FACTOR 折; 有轴的、排出场顺序时不折。"""
        def strength(team, **extra):
            return candidate_profiles([team], self.state, None, **extra)[0].strength
        native = standard('Mornye', 'Linnai', 'Aemeath', score=3112)
        native.entry.kind, native.entry.source = KIND_NATIVE, SOURCE_NATIVE
        plain = strength(native)
        self.assertAlmostEqual(strength(native, even=True), plain * UNPROVEN_FACTOR)
        cache = {}
        self.assertEqual(strength(native, even=True, cache=cache), strength(native, even=True, cache=cache))  # 只折一次
        self.assertAlmostEqual(strength(self.tune, even=True), strength(self.tune))
        self.state.store.add(FightRecord(self.season.key, native.order, P(1, 0, 1.0), 3000.0, time=1.0))
        self.assertGreater(strength(native, even=True), 0)
        self.assertEqual(candidate_profiles([native], self.state, None, even=True)[0].seen, 1)

    def test_swapped_team_stays_for_the_next_slots(self):
        """第 1 队说换成爱达千, 后面几队就照它排: 差不到 2% 不悄悄换回去, 也不再写一遍; 评分那套高出 2% 才换回。"""
        pools = self.pools(self.tune, self.burst)
        check = self.compare(pools, self.totals(([self.tune], 10000), ([self.burst], 10500)))
        self.assertEqual((check.after, self.state.fixed), ([self.burst], [self.burst]))
        check = self.compare(pools, self.totals(([self.tune], 10000), ([self.burst], 9900)), fixed=[self.burst])
        self.assertEqual((check.before, check.after, self.state.fixed), ([self.burst], [self.burst], [self.burst]))
        self.assertEqual(check.notes(self.burst, pools.roster),
                         ('爱弥斯换成别的标准队, 整轮估分: 莫宁/琳奈/爱弥斯 +1.0%(高不到 2% 不换)',))
        check = self.compare(pools, self.totals(([self.tune], 10000), ([self.burst], 9700)), fixed=[self.burst])
        self.assertEqual((check.after, self.state.fixed), ([self.tune], []))
        self.assertEqual(check.notes(self.tune, pools.roster)[0],
                         '同一个主C的几支标准队各排一遍, 换一套整轮估高 3.1%: 千咲/达妮娅/爱弥斯 → 莫宁/琳奈/爱弥斯')
        # 换上的那队上不了了(千咲疲劳用光): 照评分排
        check = self.compare(pools, self.totals(([self.tune], 10000)), fatigue={'Chisa': 0}, fixed=[self.burst])
        self.assertEqual((check.after, self.state.fixed), ([self.tune], []))
        # 另一支上不了了: 没什么可比, 换上的接着用
        check = self.compare(pools, self.totals(([self.burst], 9000)), fatigue={'Mornye': 0}, fixed=[self.burst])
        self.assertEqual((check.after, check.rivals, self.state.fixed), ([self.burst], {}, [self.burst]))

    def test_same_people_are_not_a_move(self):
        """前后两套里凑数那队是各自凑出来的, 人一样就不算换。"""
        again = standard('Mornye', 'Linnai', 'Aemeath', score=1)
        check = LineupCheck([self.tune], [again], 100.0, 100.0, {'Aemeath': {}})
        self.assertEqual(check.notes(again), ())


if __name__ == '__main__':
    unittest.main()
