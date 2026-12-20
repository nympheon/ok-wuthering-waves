"""增幅回路的说明拆成效果(src/endgame/matrix_cards.py)、角色伤害构成标签(src/endgame/damage_profile.py),
以及按伤害构成给一队算每张卡的增伤倍数。卡的原文是 nanoka.cc 上 1~20 期(稳态协议、奇点扩张两期一样, 共 10 套)的。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_endgame_matrix_cards
"""
import os
import sys
import unittest
from types import SimpleNamespace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.char.BaseChar import CharType, Elements  # noqa: E402
from src.coco.endgame import damage_profile as dp  # noqa: E402
from src.coco.endgame.characters import DUAL_MODES, ROVER, all_characters  # noqa: E402
from src.coco.endgame.matrix_buffs import texts_from_boxes  # noqa: E402
from src.coco.endgame.matrix_cards import (  # noqa: E402
    ALWAYS, APPLY_ANOMALY, APPLY_TUNE, DEALT, ECHO_CAST, ENEMY_ANOMALY, ENEMY_TUNE, SELF, SHIELD, STACK_FILL,
    SYNC_HIT, TEAM, UNKNOWN, UPTIME, card_gain, cards_for, close_second, coverage, join_lines, parse_card, rank_cards,
)

# nanoka.cc 上的原文(参数已代入; 换行照游戏里)
CORPUS = {
    'S2': {
        '异常效应强化': '角色附加异常效应时，使目标受到最终伤害提升20%，持续30秒；敌人拥有风蚀效应时，每层使其受到最终伤害提升5%，'
                  '最多提升30%。',
        '谐度破坏强化': '敌人处于震谐·偏移或集谐·偏移状态时，受到最终伤害提升20%。\n敌人受到震谐伤害提升200%。',
        '声骸技能强化': '敌人受到声骸技能最终伤害提升48%，角色每施放1次声骸技能，使队伍中的所有角色湮灭最终伤害提升5%，'
                  '最多可提升至30%，同角色的同名声骸技能无法重复触发该效果。',
        '通用强化': '敌人受到最终伤害提升20%。',
    },
    'S4': {
        '异常效应强化': '角色附加异常效应时，使目标受到最终伤害提升20%，持续30秒；敌人拥有聚爆效应时，受到最终伤害提升30%。',
        '声骸技能强化': '我方声骸技能最终伤害提升20%，热熔最终伤害提升20%，重击最终伤害提升20%。',
        '谐度破坏强化': '敌人处于震谐·偏移或震谐·干涉状态时，受到最终伤害提升20%。敌人受到震谐伤害提升200%。\n'
                  '敌人处于集谐·偏移或集谐·干涉状态时，受到最终伤害提升50%。',
        '通用强化': '敌人受到最终伤害提升20%，敌人受到普攻最终伤害提升20%。',
    },
    'S6': {
        '异常效应强化': '角色附加异常效应时，使目标受到最终伤害提升20%，持续30秒；敌人受到的光噪效应最终伤害提升50%。',
        '声骸技能强化': '我方声骸技能最终伤害提升40%，气动最终伤害提升20%。',
        '谐度破坏强化': '角色附加震谐·偏移状态时，最终伤害提升20%，造成震谐最终伤害提升200%，持续15秒。\n'
                  '角色附加集谐·偏移状态时，最终伤害提升50%，持续15秒。',
        '通用强化': '敌人受到最终伤害提升20%，敌人受到重击最终伤害提升20%。',
    },
    'S8': {
        '异常效应强化': '角色附加异常效应时，使目标受到最终伤害提升20%，受到冷凝最终伤害提升30%，持续30秒；\n'
                  '敌人受到霜渐和聚爆效应最终伤害提升80%。',
        '声骸技能强化': '我方声骸技能最终伤害提升20%，湮灭最终伤害提升20%，共鸣技能最终伤害提升20%。',
        '谐度破坏强化': '角色附加谐度·偏移状态时，全队最终伤害提升20%，持续30秒。角色附加集谐·偏移状态时，最终伤害提升30%，'
                  '持续15秒。',
        '通用强化': '敌人受到伤害最终提升20%，受到共鸣解放伤害最终提升20%。',
    },
    'S10': {
        '异常效应强化': '共鸣者附加异常效应时，使目标受到伤害最终提升20%，持续30秒；\n敌人受到霜渐效应和聚爆效应伤害最终提升80%。',
        '声骸技能强化': '我方声骸技能伤害最终提升40%，气动伤害最终提升20%。',
        '骇破强化': '共鸣者附加谐度·偏移状态时，全队伤害最终提升20%，持续30秒。\n共鸣者附加骇破·偏移状态时，造成伤害最终提升30%，'
                '持续30秒。',
        '通用强化': '敌人受到伤害最终提升20%，敌人受到普攻伤害最终提升20%。',
    },
    'S12': {
        '异常效应强化': '角色附加异常效应时，使目标受到伤害最终提升25%，持续30秒。\n角色附加虚湮效应时，自身造成伤害最终提升30%，'
                  '持续15秒。',
        '声骸技能强化': '我方声骸技能伤害最终提升30%，热熔伤害最终提升20%，重击伤害最终提升20%。',
        '谐度破坏强化': '角色震谐伤害最终提升150%。\n角色附加谐度·偏移状态时，伤害最终提升25%，持续30秒。',
        '通用强化': '敌人受到伤害最终提升20%，敌人受到共鸣技能伤害最终提升20%。',
    },
    'S14': {
        '异常效应强化': '角色附加异常效应时，使目标受到伤害最终提升25%，持续30秒；\n敌人受到霜渐效应伤害最终提升80%。',
        '声骸技能强化': '我方声骸技能伤害最终提升30%，湮灭伤害最终提升20%，共鸣技能伤害最终提升20%。',
        '谐度破坏强化': '角色附加谐度·偏移状态时，全队伤害最终提升25%，持续30秒。角色附加集谐·偏移状态时，伤害最终提升30%，'
                  '持续15秒。',
        '通用强化': '敌人受到伤害最终提升20%，敌人受到重击伤害最终提升20%。',
    },
    'S16': {
        '异常效应强化': '角色附加异常效应时，使目标受到最终伤害提升25%，受到导电最终伤害额外提升30%，持续30秒。',
        '基础伤害强化': '声骸技能伤害最终提升40%；\n角色响应同奏时，造成伤害最终提升55%，持续30秒；\n'
                  '角色获得护盾时造成的最终伤害提升11%，最大可叠加5层，持续2秒，角色下场时清空；',
        '谐度破坏强化': '角色附加谐度·偏移状态时，全队伤害最终提升25%，持续30秒。\n角色附加骇破·偏移状态时，造成伤害最终提升30%，'
                  '持续30秒。',
        '通用强化': '敌人受到伤害最终提升20%，敌人受到普攻伤害最终提升20%。',
    },
    'S18': {
        '通用强化': '敌人受到伤害最终提升20%，受到共鸣解放伤害最终提升20%。',
        '异常效应强化': '角色附加异常效应时，使目标受到伤害最终提升25%，持续30秒；\n敌人受到霜渐效应伤害最终提升80%。',
        '基础伤害强化': '角色获得护盾时，伤害最终提升25%，持续2秒；\n声骸技能伤害最终提升65%；\n'
                  '角色响应同奏时，造成伤害最终提升55%，持续30秒。',
        '谐度破坏强化': '角色附加谐度·偏移状态时，全队伤害最终提升25%，持续30秒。\n角色造成震谐伤害后，造成伤害最终提升30%，'
                  '持续30秒。',
    },
    'S20': {
        '通用强化': '敌人受到伤害最终提升20%，敌人受到共鸣技能伤害最终提升20%。',
        '谐度破坏强化': '角色附加谐度·偏移状态时，全队伤害最终提升25%，持续30秒；\n角色附加恒谐·偏移状态时，全队伤害最终提升20%，'
                  '自身伤害最终提升30%，持续30秒；\n角色附加震谐·偏移时，伤害最终提升30%，持续30秒。',
        '基础伤害强化': '角色获得护盾时，伤害最终提升25%，持续2秒；\n声骸技能伤害最终提升65%；\n'
                  '角色响应同奏时，造成伤害最终提升25%，持续30秒。',
        '异常效应强化': '角色附加异常效应时，使目标受到伤害最终提升25%，持续30秒。敌人受到的聚爆效应伤害最终提升80%。',
    },
}


# 游戏「阵容推荐」(近期活跃玩家)里 S18 那 5 只怪上榜的队和带的增幅(12-14 截图), 主C写在最前
PLAYED_S18 = (
    ('异常效应强化', 'Hiyuki', 'Lucilla', 'Suisui'), ('异常效应强化', 'Hiyuki', 'Lucilla', 'Chisa'),
    ('异常效应强化', 'YangYangSp', 'Chisa', 'Suisui'), ('异常效应强化', 'Cartethyia', 'Ciaccona', 'Chisa'),
    ('异常效应强化', 'Cartethyia', 'Ciaccona', ROVER), ('谐度破坏强化', 'Aemeath', 'Linnai', 'Mornye'),
    ('谐度破坏强化', 'Qingxiao', 'Denia', 'Mornye'), ('谐度破坏强化', 'Lucy', 'Rebecca', 'Mornye'),
    ('基础伤害强化', 'Hsin', 'Suoming', 'Lily'), ('基础伤害强化', 'Hsin', 'Suoming', 'ShoreKeeper'),
    ('基础伤害强化', 'Xigelika', 'Qiuyuan', 'Lily'), ('基础伤害强化', 'Phrolova', 'Cantarella', 'ShoreKeeper'),
    ('通用强化', 'Augusta', 'Iuno', 'ShoreKeeper'), ('通用强化', 'Camellya', 'Sanhua', 'Verina'),
    ('通用强化', 'Aemeath', 'Denia', 'Chisa'),  # 这期异常效应的 +80% 只给霜渐, 通用多给共鸣解放 +20%
)


def card(season, title):
    return parse_card(title, CORPUS[season][title])


def effects(season, title):
    """[(提升, 加哪类, 给谁, 条件, 条件点名的)]"""
    return [(round(effect.amount, 3), effect.targets, effect.who, effect.when, effect.kinds)
            for effect in card(season, title).effects]


def team(*members, rover_form=None, modes=None):
    return dp.team_damage(members, rover_form, modes)


def best(season, *members, rover_form=None, modes=None):
    cards = [parse_card(title, text) for title, text in CORPUS[season].items()]
    return rank_cards(cards, team(*members, rover_form=rover_form, modes=modes))[0][0]


class ParseCardTest(unittest.TestCase):
    def test_every_card_parses(self):
        """10 套 40 张都拆得出效果, 没有认不出的条件。"""
        for season, cards in CORPUS.items():
            for title, text in cards.items():
                parsed = parse_card(title, text)
                self.assertTrue(parsed.effects, (season, title))
                self.assertEqual(parsed.unknown, (), (season, title))

    def test_this_season(self):
        self.assertEqual(effects('S18', '通用强化'), [(0.2, (), TEAM, ALWAYS, ()), (0.2, ('共鸣解放',), TEAM, ALWAYS, ())])
        self.assertEqual(effects('S18', '异常效应强化'), [(0.25, (), TEAM, APPLY_ANOMALY, ()),
                                                    (0.8, ('霜渐效应',), TEAM, ALWAYS, ())])
        self.assertEqual(effects('S18', '基础伤害强化'), [(0.25, (), SELF, SHIELD, ()), (0.65, ('声骸技能',), TEAM, ALWAYS, ()),
                                                    (0.55, (), SELF, SYNC_HIT, ())])
        self.assertEqual(effects('S18', '谐度破坏强化'), [(0.25, (), TEAM, APPLY_TUNE, ()),
                                                    (0.3, (), SELF, DEALT, ('震谐',))])

    def test_older_wordings(self):
        # 敌人身上有某种异常 + 每层叠加(按满层 x STACK_FILL)
        self.assertEqual(effects('S2', '异常效应强化')[1], (round(0.3 * STACK_FILL, 3), (), TEAM, ENEMY_ANOMALY, ('风蚀',)))
        self.assertEqual(effects('S4', '异常效应强化')[1], (0.3, (), TEAM, ENEMY_ANOMALY, ('聚爆',)))
        # 每施放一次声骸技能叠一层湮灭伤害
        self.assertEqual(effects('S2', '声骸技能强化'), [(0.48, ('声骸技能',), TEAM, ALWAYS, ()),
                                                   (round(0.3 * STACK_FILL, 3), ('湮灭',), TEAM, ECHO_CAST, ())])
        # 两种异常的效应伤害、属性伤害、几个伤害类型并列
        self.assertEqual(effects('S8', '异常效应强化'), [(0.2, (), TEAM, APPLY_ANOMALY, ()), (0.3, ('冷凝',), TEAM, APPLY_ANOMALY, ()),
                                                   (0.8, ('霜渐效应', '聚爆效应'), TEAM, ALWAYS, ())])
        self.assertEqual(effects('S4', '声骸技能强化'), [(0.2, ('声骸技能',), TEAM, ALWAYS, ()), (0.2, ('热熔',), TEAM, ALWAYS, ()),
                                                   (0.2, ('重击',), TEAM, ALWAYS, ())])
        # 敌人处于某种偏移/干涉; 震谐伤害本身
        self.assertEqual(effects('S4', '谐度破坏强化'), [(0.2, (), TEAM, ENEMY_TUNE, ('震谐偏移', '震谐干涉')),
                                                   (2.0, ('震谐',), TEAM, ALWAYS, ()),
                                                   (0.5, (), TEAM, ENEMY_TUNE, ('集谐偏移', '集谐干涉'))])
        self.assertEqual(effects('S6', '谐度破坏强化'), [(0.2, (), SELF, APPLY_TUNE, ('震谐偏移',)),
                                                   (2.0, ('震谐',), SELF, APPLY_TUNE, ('震谐偏移',)),
                                                   (0.5, (), SELF, APPLY_TUNE, ('集谐偏移',))])
        # 附加某种异常时自身; 护盾叠 5 层
        self.assertEqual(effects('S12', '异常效应强化')[1], (0.3, (), SELF, APPLY_ANOMALY, ('虚湮',)))
        self.assertEqual(effects('S16', '基础伤害强化')[2], (round(0.11 * 5 * STACK_FILL, 3), (), SELF, SHIELD, ()))
        # 恒谐·偏移: 全队一条、自身一条
        self.assertEqual(effects('S20', '谐度破坏强化')[1:3], [(0.2, (), TEAM, APPLY_TUNE, ('恒谐偏移',)),
                                                         (0.3, (), SELF, APPLY_TUNE, ('恒谐偏移',))])

    def test_ocr_noise(self):
        """OCR 读出来的样子: 繁体、「·」读成「.」、括号、句末标点没读出来(按行接起来时补)。"""
        lines = ['角色附加異常效應時，使目标受到伤害最終提升25%，持续30秒', '敌人受到【霜漸】效应伤害最终提升80%']
        parsed = parse_card('异常效应强化', join_lines(lines))
        self.assertEqual([(round(e.amount, 2), e.targets, e.when) for e in parsed.effects],
                         [(0.25, (), APPLY_ANOMALY), (0.8, ('霜渐效应',), ALWAYS)])  # 第二句没带上第一句的条件
        parsed = parse_card('谐度破坏强化', '角色附加谐度.偏移状态时，全队伤害最终提升25%，持续30秒')
        self.assertEqual(parsed.effects[0].when, APPLY_TUNE)

    def test_unknown_condition(self):
        """没见过的条件: 记下来, 按一半时间生效算。"""
        parsed = parse_card('新强化', '角色施放共鸣解放后，伤害最终提升40%，持续10秒。')
        self.assertEqual(parsed.unknown, ('角色施放共鸣解放后',))
        self.assertEqual(parsed.effects[0].when, UNKNOWN)
        self.assertAlmostEqual(coverage(parsed.effects[0], team('Changli', 'Mortefi', 'Verina')), UPTIME[UNKNOWN])

    def test_cards_for(self):
        texts = CORPUS['S18']
        self.assertEqual([c.title for c in cards_for(('通用强化', '', '异常效应强化'), texts)], ['通用强化', '异常效应强化'])
        self.assertIsNone(cards_for(('通用强化', '新卡'), texts))
        self.assertIsNone(cards_for((), texts))


class DamageProfileTest(unittest.TestCase):
    def test_every_character_tagged(self):
        """框架登记的角色都打了标签(新角色要在 damage_profile.PROFILES 补一行), 占比加起来 1、类别认得。"""
        known = set(dp.DAMAGE_TYPES) | {dp.effect_damage(name) for name in dp.ANOMALIES}
        for name in all_characters():
            if name == ROVER:
                continue
            self.assertIn(name, dp.PROFILES, name)
        profiles = list(dp.PROFILES.values()) + list(dp.MODE_PROFILES.values()) + list(dp.ROVER_PROFILES.values())
        for profile in profiles:
            self.assertAlmostEqual(sum(value for _key, value in profile.shares), 1.0)
            self.assertTrue(set(dict(profile.shares)) <= known, profile)
            self.assertTrue(set(profile.applies) <= set(dp.ANOMALIES) | set(dp.OFF_STATES)
                            | {dp.RUPTURE_INT, dp.CONVERGE_INT}, profile)

    def test_every_mode_tagged(self):
        """每个双模态角色的两个模态都有自己的伤害构成。"""
        self.assertEqual(set(dp.MODE_PROFILES), {(name, mode) for name, modes in DUAL_MODES.items() for mode in modes})

    def test_modes_by_teammates(self):
        self.assertIs(dp.char_damage('Hsin', members=('Hsin', 'Suoming', 'Lily')), dp.MODE_PROFILES[('Hsin', '同奏')])
        self.assertIs(dp.char_damage('Hsin', Elements.ELECTRIC, members=('Hsin', ROVER, 'Suisui')),
                      dp.MODE_PROFILES[('Hsin', '电磁')])
        self.assertIs(dp.char_damage('Hsin', modes={'Hsin': '电磁'}, members=('Hsin', 'Suoming')),
                      dp.MODE_PROFILES[('Hsin', '电磁')])  # 轴写了模态照轴的
        self.assertIs(dp.char_damage('Aemeath', members=('Aemeath', 'Linnai', 'Mornye')),
                      dp.MODE_PROFILES[('Aemeath', '震谐')])
        self.assertIs(dp.char_damage('Aemeath', members=('Aemeath', 'Chisa', 'Denia')), dp.MODE_PROFILES[('Aemeath', '聚爆')])
        self.assertIs(dp.char_damage('Lucilla', members=('Lucilla', 'Galbrena')), dp.MODE_PROFILES[('Lucilla', '声骸')])
        self.assertIs(dp.char_damage('Aemeath', members=('Aemeath',)), dp.PROFILES['Aemeath'])

    def test_team_weights(self):
        damage = team('Changli', 'Mortefi', 'Verina')
        weights = {member.name: round(member.weight, 3) for member in damage.members}
        self.assertEqual(weights, {'Changli': 0.7, 'Mortefi': 0.2, 'Verina': 0.1})
        self.assertAlmostEqual(damage.share(), 1.0)
        self.assertAlmostEqual(damage.share('热熔'), 0.9)  # 长离、莫特斐是热熔
        self.assertIn('共鸣技能', damage.describe())
        self.assertEqual(dp.role_of(ROVER, Elements.ELECTRIC), CharType.SUB_DPS)
        self.assertEqual(dp.missing_profiles(('Changli', 'Nobody')), ['Nobody'])
        self.assertIs(dp.char_damage('Nobody'), dp.GENERIC[CharType.MAIN_DPS])


class CardScoreTest(unittest.TestCase):
    def test_this_season_picks(self):
        """这期(S18)的四张卡: 按伤害构成挑出来的和用户配队表里手选的对得上(心锁莉 基础 / 穗洛绯 异常), 没体系的队通用。"""
        self.assertEqual(best('S18', 'Hsin', 'Suoming', 'Lily'), '基础伤害强化')  # 响应同奏
        self.assertEqual(best('S18', 'Suisui', 'Lucilla', 'Hiyuki'), '异常效应强化')  # 霜渐
        self.assertEqual(best('S18', 'Aemeath', 'Linnai', 'Mornye'), '谐度破坏强化')  # 震谐
        self.assertEqual(best('S18', 'Changli', 'Mortefi', 'Verina'), '通用强化')
        self.assertEqual(best('S18', 'Xiangliyao', 'Lumi', 'Douling'), '通用强化')  # 共鸣解放占得多
        # 别的期: 声骸技能队、导电异常队
        self.assertEqual(best('S20', 'Galbrena', 'Qiuyuan', 'ShoreKeeper'), '基础伤害强化')
        self.assertEqual(best('S16', 'Hsin', ROVER, 'Suisui', rover_form=Elements.ELECTRIC), '异常效应强化')

    def test_players_pick_the_same(self):
        """玩家实际带的那张, 算出来不比最好的低 3% 以上(12 支一样, 卡提希娅两队和清宵队是前两张差不多)。"""
        cards = [parse_card(title, text) for title, text in CORPUS['S18'].items()]
        for title, *members in PLAYED_S18:
            ranking = rank_cards(cards, team(*members, rover_form=Elements.WIND if ROVER in members else None))
            self.assertGreater(dict(ranking)[title], ranking[0][1] * 0.97, (members, ranking))

    def test_sync_needs_a_responder(self):
        """响应同奏: 能响应的人(锁暝、心)上场时别人身上有同奏才算; 今汐只给不响应。"""
        sync = card('S18', '基础伤害强化').effects[2]
        self.assertEqual(coverage(sync, team('Jinhsi', 'Changli', 'ShoreKeeper')), 0.0)
        self.assertGreater(coverage(sync, team('Jinhsi', 'Hsin', 'ShoreKeeper')), 0.0)
        self.assertAlmostEqual(coverage(sync, team('Hsin', 'Suoming', 'Lily')), UPTIME[SYNC_HIT] * (0.7 + 0.2) / 1.0)

    def test_shield(self):
        shield = card('S18', '基础伤害强化').effects[0]
        self.assertEqual(coverage(shield, team('Changli', 'Mortefi', 'Verina')), 0.0)
        self.assertGreater(coverage(shield, team('Changli', 'Lupa', 'Brant')), 0.4)  # 布兰特给全队上盾
        self.assertGreater(coverage(shield, team('JingRan', 'Mortefi', 'Verina')), 0.4)  # 景燃自己的盾

    def test_tune_states(self):
        """附加谐度·偏移看「X·偏移」, 莫宁只上干涉; 造成震谐伤害后看谁打震谐伤害。"""
        tune, dealt = card('S18', '谐度破坏强化').effects
        self.assertEqual(coverage(tune, team('Changli', 'Mortefi', 'Verina')), 0.0)
        self.assertEqual(coverage(tune, team('Mornye', 'Verina', 'ShoreKeeper')), 0.0)
        self.assertGreater(coverage(tune, team('Rebecca', 'Lily', 'Xiangliyao')), 0.8)
        self.assertEqual(coverage(dealt, team('Rebecca', 'Lily', 'Xiangliyao')), 0.0)  # 丽贝卡打的是骇破
        enemy_tune = card('S4', '谐度破坏强化').effects[0]
        self.assertGreater(coverage(enemy_tune, team('Mornye', 'Verina', 'ShoreKeeper')), 0.8)  # 干涉也算

    def test_gain_and_rank(self):
        changli = team('Changli', 'Mortefi', 'Verina')
        general = card('S18', '通用强化')
        self.assertAlmostEqual(card_gain(general, changli), 1.2 + 0.2 * changli.share('共鸣解放'))
        cards = [parse_card(title, text) for title, text in CORPUS['S18'].items()]
        ranking = rank_cards(cards, changli)
        self.assertEqual(ranking[0][0], '通用强化')
        self.assertEqual(rank_cards(cards, changli, {'异常效应强化': 2.0})[0][0], '异常效应强化')  # 学到的修正

    def test_close_second(self):
        ranking = [('通用强化', 1.25), ('异常效应强化', 1.23), ('基础伤害强化', 1.0)]
        self.assertEqual(close_second(ranking), '异常效应强化')
        self.assertIsNone(close_second(ranking, tried={'异常效应强化'}))
        self.assertIsNone(close_second([('通用强化', 1.25), ('异常效应强化', 1.1)]))
        self.assertIsNone(close_second([('通用强化', 1.25)]))


class CardTextBoxesTest(unittest.TestCase):
    def test_texts_from_boxes(self):
        """说明的 OCR 框按卡分开, 一张卡里从上到下接, 一行拆成两个框的按 x 接; 句末没读出标点的补句号。"""
        def box(name, x, y, width=0.1, height=0.02):
            return SimpleNamespace(name=name, x=x * 2560, y=y * 1440, width=width * 2560, height=height * 1440)

        centers = (0.149, 0.392, 0.636, 0.879)
        boxes = [box('敌人受到伤害最终提升20%，受到共鸣', 0.05, 0.47), box('解放伤害最终提升20%', 0.05, 0.50),
                 box('角色获得护盾时，伤害最终提升', 0.55, 0.47), box('25%，持续2秒', 0.66, 0.47, width=0.05),
                 box('声骸技能伤害最终提升65%', 0.55, 0.50)]
        texts = texts_from_boxes(boxes, 2560, centers, 0.12)
        self.assertEqual(texts, ('敌人受到伤害最终提升20%，受到共鸣解放伤害最终提升20%', '',
                                 '角色获得护盾时，伤害最终提升25%，持续2秒。声骸技能伤害最终提升65%', ''))


if __name__ == '__main__':
    unittest.main()
