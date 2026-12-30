"""奇点扩张怪的词条(src/endgame/matrix_affixes.py): 拆说明、每队打每只怪的系数, 以及接进出分模型(matrix_model)。
说明原文是 12-20 在游戏编队页点开读的这期 5 只怪(OCR 读出来的样子: 「異常」繁体、句号读成点)。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_endgame_matrix_affixes
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.char.BaseChar import Elements  # noqa: E402
from src.coco.endgame.damage_profile import team_damage  # noqa: E402
from src.coco.endgame.matrix_affixes import affix_gain, chip_titles, parse_affix  # noqa: E402
from src.coco.endgame.matrix_model import (  # noqa: E402
    RESIST_FACTOR, SYS_ANOMALY, SYS_BREAK, SYS_ECHO, SYS_GENERAL, SYS_TUNE, SYSTEM_FACTOR, Enemy, MatrixStore,
    Progress, Season, TeamProfile, affinity, fight, team_systems,
)

AFFIXES = {
    '飞廉之猩': {'危机演进破枷之怒': '飞廉之猩受到伤害降低20%。被谐度破坏时，飞廉之猩受到伤害提升12.5%，持续至本场战斗结束，'
                                 '可叠加4层。'},
    '达妮娅': {'基础特性': '达妮娅受到所有类型的異常效应伤害最终提升25%。受到【霜结】后，受到的最终伤害提升30%，持续15秒。'},
    '无冠者': {'危机演进战争艺术': '共鸣者响应同奏时，该共鸣者在30秒内对无冠者造成的伤害最终提升40%。'},
    '辛吉勒姆': {'基础特性': '声骸技能命中辛吉勒姆时，将为其附加一层【迷航】，最多叠加5层，同名声骸仅可触发一次。每层【迷航】'
                         '使辛吉勒姆受到的最终伤害提升10%。【迷航】达到5层时，辛吉勒姆受到的最终伤害额外提升30%。',
              '危机演进壁垒协议': '辛吉勒姆受到伤害最终降低25%.'},
    '矩阵奇藏': {'危机演进矩阵奇藏': '矩阵奇藏的全属性抗性相同，且对它造成伤害时将获得1.1倍积分。【S2限定】击败矩阵奇藏额外获得'
                                 '1000积分。'},
}
ENEMIES = (
    Enemy('飞廉之猩', (Elements.WIND,), SYS_BREAK),
    Enemy('达妮娅', (Elements.FIRE,), SYS_ANOMALY),
    Enemy('无冠者', (Elements.HAVOC,), SYS_TUNE),
    Enemy('辛吉勒姆', (Elements.SPECTRO,), SYS_ECHO),
    Enemy('矩阵奇藏', (), SYS_GENERAL, chest=True),
)
BREAK = ('Aemeath', 'Linnai', 'Mornye')  # 爱弥斯 / 琳奈 / 莫宁: 附加偏移
FROST = ('Suisui', 'Lucilla', 'Hiyuki')  # 穗穗 / 洛瑟菈 / 绯雪: 上霜渐
SYNC = ('Lily', 'Suoming', 'Hsin')  # 莉莉 / 锁暝 / 心: 同奏、响应同奏
PLAIN = ('Changli', 'Lupa', 'Brant')  # 长离 / 露帕 / 布兰特: 都不沾


def gain(name, members):
    return affix_gain(parse_affix(AFFIXES[name].values()), team_damage(members))


def profile(members, strength=10000.0):
    return TeamProfile('+'.join(members), members, None, None, team_systems(members), strength)


class ParseTest(unittest.TestCase):
    def test_this_season(self):
        affix = parse_affix(AFFIXES['飞廉之猩'].values())
        self.assertAlmostEqual(affix.taken, 0.8)
        self.assertEqual(len(affix.effects), 1)  # 被谐度破坏: 12.5% x 4 层 x 平均叠到 6 成
        self.assertAlmostEqual(affix.effects[0].amount, 0.3)
        affix = parse_affix(AFFIXES['达妮娅'].values())
        self.assertEqual((affix.taken, len(affix.effects)), (1.0, 2))  # 异常效应伤害 +25%, 霜结后 +30%
        self.assertEqual(affix.effects[1].kinds, ('霜渐',))
        affix = parse_affix(AFFIXES['辛吉勒姆'].values())  # 句号读成点也认
        self.assertAlmostEqual(affix.taken, 0.75)
        self.assertAlmostEqual(affix.stacked, 0.3)  # 同名声骸只算一次: 三个人叠到 3 层, 满 5 层的 +30% 够不着
        self.assertEqual(affix.effects, ())
        affix = parse_affix(AFFIXES['矩阵奇藏'].values())  # 1.1 倍积分、击败 +1000 不在这里算
        self.assertEqual((affix.taken, affix.stacked, affix.effects, affix.unknown), (1.0, 0.0, (), ()))
        self.assertEqual(parse_affix(()).describe(), '不加减伤害')

    def test_s3_wording(self):
        """12-29 实机读的 S3 第一阶段: 条件要对得上才加, 不能当成谁打都加。"""
        haiwei = parse_affix(['海维夏受到的震谐伤害最终提高100%，其处于震谐·偏移状态下，被谐度破坏命中时，受到的伤害最终提升15%，'
                              '持续15秒。'])
        self.assertEqual((haiwei.unknown, len(haiwei.effects)), ((), 2))
        self.assertAlmostEqual(affix_gain(haiwei, team_damage(PLAIN)), 1.0)
        self.assertGreater(affix_gain(haiwei, team_damage(BREAK)), 1.15)
        tianyan = parse_affix(['附近角色响应同奏时，天演溯心获得一层【悖谬】，最多可叠加2层：每层【悖谬】使得天演溯心受到的最终伤害'
                               '提升15%，最多提升30%。【悖谬】达到2层时，天演溯心全属性抗性为0。'])
        self.assertEqual((tianyan.taken, tianyan.stacked, len(tianyan.effects)), (1.0, 0.0, 1))
        self.assertAlmostEqual(affix_gain(tianyan, team_damage(PLAIN)), 1.0)
        self.assertGreater(affix_gain(tianyan, team_damage(SYNC)), 1.2)

    def test_stack_without_same_echo_limit(self):
        affix = parse_affix(['声骸技能命中它时，附加一层【印记】，最多叠加4层。每层【印记】使它受到的伤害提升5%。'
                             '【印记】达到4层时，它受到的伤害额外提升20%。'])
        self.assertAlmostEqual(affix.stacked, 0.4)

    def test_chip_titles(self):
        """编队页那排: 图标读成「、」「父」去掉; 乘胜追击(击败后免伤)和上下的小标题不点。"""
        self.assertEqual(chip_titles(['、危机演进·破枷之怒', '基础特性', '危机应对·乘胜追击', '父危机演进・战争艺术',
                                      '推荐特性', '危机演进', '12']),
                         ['危机演进破枷之怒', '基础特性', '危机演进战争艺术'])


class GainTest(unittest.TestCase):
    def test_each_enemy_favours_its_teams(self):
        self.assertAlmostEqual(gain('飞廉之猩', PLAIN), 0.8)  # 谁打都打八折
        self.assertGreater(gain('飞廉之猩', BREAK), 0.95)  # 会破谐度的补回来
        self.assertAlmostEqual(gain('达妮娅', PLAIN), 1.0)
        self.assertGreater(gain('达妮娅', FROST), 1.3)  # 上霜渐: 霜结 +30%, 异常效应伤害再 +25%
        self.assertAlmostEqual(gain('无冠者', PLAIN), 1.0)
        self.assertGreater(gain('无冠者', SYNC), 1.25)  # 锁暝、心响应同奏 +40%
        self.assertAlmostEqual(gain('辛吉勒姆', PLAIN), 0.75 * 1.3)  # 叠 3 层迷航, 受伤再降 25%
        self.assertAlmostEqual(gain('矩阵奇藏', PLAIN), 1.0)


class ModelTest(unittest.TestCase):
    def setUp(self):
        self.season = Season(enemies=ENEMIES)

    def test_affinity_uses_affixes_once_read(self):
        plain, sync = profile(PLAIN), profile(SYNC)
        tune = ENEMIES[2]
        # 没读到词条: 推荐体系对上 x SYSTEM_FACTOR
        self.assertIsNone(self.season.affix_of(tune))
        self.assertAlmostEqual(affinity(sync, tune, season=self.season), SYSTEM_FACTOR)
        self.assertAlmostEqual(affinity(plain, tune, season=self.season), 1.0)
        self.season.affixes = AFFIXES
        self.assertAlmostEqual(affinity(sync, tune, season=self.season), gain('无冠者', SYNC))
        self.assertAlmostEqual(affinity(plain, ENEMIES[0], season=self.season), 0.8)
        # 抗性照样打折
        wind = TeamProfile('风', PLAIN, None, Elements.WIND, team_systems(PLAIN))
        self.assertAlmostEqual(affinity(wind, ENEMIES[0], season=self.season), 0.8 * RESIST_FACTOR)
        # 这期读过词条, 但这只怪没读到: 照推荐体系
        self.season.affixes = {name: texts for name, texts in AFFIXES.items() if name != '无冠者'}
        self.assertAlmostEqual(affinity(sync, tune, season=self.season), SYSTEM_FACTOR)

    def test_fight_slower_on_tougher_enemies(self):
        """同样实力, 读到词条以后打飞廉之猩(受伤 -20%)打得少。"""
        team = profile(PLAIN, strength=3000)
        before = fight(team.strength, team, Progress(1, 0, 1.0), self.season)
        self.season.affixes = AFFIXES
        after = fight(team.strength, profile(PLAIN, strength=3000), Progress(1, 0, 1.0), self.season)
        self.assertLess(after.points, before.points)
        self.assertAlmostEqual(after.points / before.points, 0.8, places=2)

    def test_store_keeps_affixes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'learn.json'
            store = MatrixStore([self.season], path=path)
            self.assertTrue(store.set_affixes(self.season, {'飞廉之猩': AFFIXES['飞廉之猩']}))
            self.assertFalse(store.set_affixes(self.season, {'飞廉之猩': AFFIXES['飞廉之猩']}))
            self.assertTrue(store.set_affixes(self.season, {'达妮娅': AFFIXES['达妮娅']}))  # 和存过的合并
            store.save()
            again = MatrixStore.load(path).seasons[self.season.key]
            self.assertEqual(again.affixes, {'飞廉之猩': AFFIXES['飞廉之猩'], '达妮娅': AFFIXES['达妮娅']})
            self.assertAlmostEqual(again.affix_of(ENEMIES[0]).taken, 0.8)
            self.assertIsNone(again.affix_of(ENEMIES[2]))
            # 以前存的学习文件没有词条: None(下次开打读)
            store = MatrixStore([Season(enemies=ENEMIES)], path=path)
            store.save()
            self.assertIsNone(MatrixStore.load(path).seasons[self.season.key].affixes)


if __name__ == '__main__':
    unittest.main()
