"""全自动分析的深塔挑队: 深境干扰拆得对不对、用户 12-17 定的先后(不逆抗性 → 链高 → 新角色, 0 链才看干扰)、疲劳一起算。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_endgame_tower_model
"""
import os
import sys
import unittest
from collections import Counter
from dataclasses import replace

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.char.BaseChar import Elements  # noqa: E402
from src.coco.endgame.axis_catalog import (  # noqa: E402
    KIND_GENERIC, KIND_NATIVE, KIND_WHEELCHAIR, MODE_TOWER, SOURCE_NATIVE, SOURCE_WORKSHOP, AxisEntry,
)
from src.coco.endgame.damage_profile import OFF_STATES, team_damage  # noqa: E402
from src.coco.endgame.matrix_cards import ENEMY_ANOMALY, SELF, SHIELD, TEAM, UNKNOWN  # noqa: E402
from src.coco.endgame.planner import (  # noqa: E402
    TOWER_FATIGUE, TOWER_LEFT, TOWER_MIDDLE, TOWER_RIGHT, PlanOptions, TowerFloor, plan_tower, release_rank, slot_id,
    tower_floors,
)
from src.coco.endgame.roster import Roster  # noqa: E402
from src.coco.endgame.tower_buffs import FloorBuffs, floor_gain, parse_buffs  # noqa: E402
from src.coco.endgame.tower_model import TeamFit, assign, buff_weight, resisted_share  # noqa: E402
from src.coco.endgame.tower_run import Enemy, FloorEffect  # noqa: E402

# 第 43 期(2026-12-07 ~ 2027-01-04)游戏里的原文
MIDDLE_LOW = ('敌方导电抗性和湮灭抗性降低10%，冷凝抗性和气动抗性提升10%。暴击伤害提升25%。'
              '角色响应同奏时，自身造成导电伤害提升30%，持续20秒。')
MIDDLE_HIGH = ('战斗开始60秒后，角色攻击命中敌人时会使敌人受到伤害最终提升5%，每经过5秒该效果值提升5%，最高提升至60%。'
               '敌方全属性抗性提升15%。敌方处于异常效应状态或谐度·偏移时移除。敌方受到伤害最终提升20%。'
               '角色造成震谐伤害最终提升100%。角色施放变奏技能时，普攻最终伤害提升50%，持续20秒。'
               '角色附加虚湮效应后，自身造成伤害最终提升45%，持续30秒。')
LEFT = '敌方气动抗性降低10%。角色造成伤害时，无视目标25%防御。敌方拥有异常效应时，受到伤害加深20%。'

HSIN = ('Hsin', 'Lily', 'Suoming')  # 导电, 同奏
HSIN_KEEPER = ('Hsin', 'ShoreKeeper', 'Suoming')
AEMEATH = ('Aemeath', 'Linnai', 'Mornye')  # 热熔, 震谐
HIYUKI = ('Hiyuki', 'Lucilla', 'Suisui')  # 冷凝, 霜渐
GALBRENA = ('Galbrena', 'Qiuyuan', 'ShoreKeeper')  # 热熔
PHROLOVA = ('Cantarella', 'Mornye', 'Phrolova')  # 湮灭
CAMELLYA = ('Camellya', 'Sanhua', 'Verina')  # 湮灭
TEAMS = (HSIN, AEMEATH, HIYUKI, GALBRENA, PHROLOVA, CAMELLYA)


def axis(members, kind=KIND_WHEELCHAIR):
    return AxisEntry(members=tuple(sorted(members, key=str.casefold)), kind=kind, name='Pack', author='楽山',
                     source=SOURCE_NATIVE if kind == KIND_NATIVE else SOURCE_WORKSHOP, version='1.0.0',
                     description='一条测试用的轴, 说明写得够长', modes=frozenset({MODE_TOWER}))


def roster_of(*teams, **chains):
    roster = Roster()
    for name in {name for team in teams for name in team} - {'Rover'}:
        roster.set_owned(name)
        roster.set_chain(name, chains.get(name, 0))
    return roster


def floor_of(*elements, text=''):
    return FloorEffect(enemies=tuple(Enemy('怪', element, 100) for element in elements), text=text)


def damage(members, modes=None):
    return team_damage(members, None, modes or {})


class ParseBuffsTest(unittest.TestCase):
    def test_resistance_changes(self):
        buffs = parse_buffs('敌方冷凝抗性和热熔抗性降低10%，湮灭抗性和导电抗性提升10%.')
        self.assertEqual(dict(buffs.res), {Elements.ICE: -0.1, Elements.FIRE: -0.1, Elements.HAVOC: 0.1,
                                           Elements.ELECTRIC: 0.1})
        self.assertEqual((buffs.ward, buffs.effects), (0.0, ()))

    def test_current_period(self):
        low = parse_buffs(MIDDLE_LOW)
        self.assertEqual(dict(low.res), {Elements.ELECTRIC: -0.1, Elements.HAVOC: -0.1, Elements.ICE: 0.1,
                                         Elements.WIND: 0.1})
        crit, sync = low.effects
        self.assertEqual((crit.who, crit.targets), (TEAM, ()))
        self.assertAlmostEqual(crit.amount, 0.25 * 0.35)  # 暴击伤害折成最终伤害
        self.assertEqual((sync.who, sync.targets), (SELF, ('导电',)))
        high = parse_buffs(MIDDLE_HIGH)
        self.assertEqual(high.ward, 0.15)
        self.assertLessEqual({'霜渐', '风蚀', *OFF_STATES}, set(high.ward_off))
        self.assertEqual([round(effect.amount, 2) for effect in high.effects], [0.2, 1.0, 0.5, 0.45])

    def test_same_for_everyone_is_ignored(self):
        for text in ('战斗开始60秒后，角色攻击命中敌人时会使敌人受到伤害最终提升5%，每经过5秒该效果值提升5%，最高提升至60%。',
                     '角色造成伤害时，无视目标25%防御。', '角色受到治疗时，暴击伤害提升30%，持续4秒。', ''):
            with self.subTest(text=text):
                self.assertEqual(parse_buffs(text), FloorBuffs())

    def test_resistance_other_words(self):
        """抗性变化也有写「减少」「增加」的(深塔这块以前只认降低/提升; 怪和干扰那块 tower_run 早就认)。"""
        buffs = parse_buffs('敌方导电抗性减少10%，冷凝抗性增加10%。')
        self.assertEqual(dict(buffs.res), {Elements.ELECTRIC: -0.1, Elements.ICE: 0.1})
        self.assertEqual(buffs.effects, ())

    def test_later_sentences_are_not_the_ward(self):
        """全抗提升后面隔了别的加成再出现「移除」「不受」, 说的是那句自己的事, 不当全抗的(以前一律吞掉, 那条加成就丢了)。"""
        text = ('敌方全属性抗性提升15%。敌方处于异常效应状态或谐度·偏移时移除。敌方受到伤害最终提升20%。'
                '角色施放变奏技能时，普攻最终伤害提升50%，持续20秒，受到伤害时移除。'
                '敌方受到的导电伤害不受控制效果影响。')
        buffs = parse_buffs(text)
        self.assertEqual(buffs.ward, 0.15)
        self.assertLessEqual({'霜渐', *OFF_STATES}, set(buffs.ward_off))
        self.assertEqual(buffs.ward_free, ())
        self.assertEqual([round(effect.amount, 2) for effect in buffs.effects][:2], [0.2, 0.5])

    def test_ward_not_affected(self):
        buffs = parse_buffs('敌方全属性抗性提升15%。敌方受到的导电伤害和声骸技能伤害不受该效果影响。')
        self.assertEqual((buffs.ward, buffs.ward_off), (0.15, ()))
        self.assertEqual(set(buffs.ward_free), {'导电', '声骸技能'})

    def test_old_wordings(self):
        # 早几期的写法: 「加深」「提高」「可叠加N层」「X时，自身…」「造成普攻伤害时」「拥有护盾时」
        cases = [
            ('敌方拥有异常效应时，受到伤害加深20%。', ENEMY_ANOMALY, TEAM, 0.2 * 0.75),
            ('角色获得护盾时，角色热熔伤害加成提升5%，持续3秒，可叠加6层。', SHIELD, SELF, 0.05 * 0.45 * 6 * 0.6),
            ('角色造成普攻伤害时，全属性伤害加成提升5%，持续6秒，可叠加8层。', '打普攻伤害', SELF, 0.05 * 0.45 * 8 * 0.6),
            ('角色施放变奏技能时，攻击提升20%，持续15秒', '施放变奏技能', TEAM, 0.2 * 0.45),
            ('角色释放声骸技能时，自身伤害加成提升15%，最多叠加2层。', '施放声骸技能', SELF, 0.15 * 0.45 * 2 * 0.6),
        ]
        for text, when, who, amount in cases:
            with self.subTest(text=text):
                effect, = parse_buffs(text).effects
                self.assertEqual((effect.when, effect.who), (when, who))
                self.assertAlmostEqual(effect.amount, amount)

    def test_unknown_condition_is_kept_as_unknown(self):
        effect, = parse_buffs('协同攻击命中时，全队攻击提升2%。').effects
        self.assertEqual(effect.when, UNKNOWN)


class FloorGainTest(unittest.TestCase):
    def gain(self, text, members):
        return floor_gain(parse_buffs(text), damage(members))

    def test_own_element(self):
        self.assertAlmostEqual(self.gain('', HSIN), 1.0)
        self.assertGreater(self.gain('敌方导电抗性降低10%', HSIN), 1.08)
        self.assertLess(self.gain('敌方导电抗性提升10%', HSIN), 0.92)
        self.assertAlmostEqual(self.gain('敌方导电抗性降低10%', AEMEATH), 1.0)

    def test_ward_is_lifted_by_teams_that_apply_it(self):
        self.assertLess(self.gain(MIDDLE_HIGH, HSIN), self.gain(MIDDLE_HIGH, HIYUKI))  # 心锁莉上不了异常、偏移
        text = '敌方全属性抗性提升15%。敌方处于异常效应状态或谐度·偏移时移除。'
        self.assertAlmostEqual(self.gain(text, HSIN), 1 - 0.15 / 0.9, places=3)
        self.assertGreater(self.gain(text, HIYUKI), 0.98)
        self.assertGreater(self.gain(text, AEMEATH), 0.98)

    def test_this_period(self):
        self.assertGreater(self.gain(MIDDLE_LOW, HSIN), 1.25)  # 导电、同奏
        self.assertGreater(self.gain(MIDDLE_HIGH, AEMEATH), 1.4)  # 震谐翻倍
        self.assertGreater(self.gain(LEFT, HIYUKI), 1.1)  # 霜渐


class TeamFitTest(unittest.TestCase):
    """用户的规矩: 不逆抗性 → 主C命座高 → 角色新; 干扰 0 链才要紧。"""

    def best(self, effect, *teams, **chains):
        """只有一层、都排得上时挑谁。"""
        roster = roster_of(*teams, **chains)
        floor = TowerFloor(TOWER_MIDDLE, 4, 5)
        options = PlanOptions(allow_generic=False, tower_auto=True, tower_effects={slot_id(floor.key): effect})
        pick, = plan_tower([axis(team) for team in teams], roster, options, floors=[floor]).picks
        return pick.entry.members

    def test_resistance_comes_first(self):
        ice = floor_of(Elements.ICE, Elements.ICE)
        self.assertEqual(self.best(ice, HIYUKI, GALBRENA, Hiyuki=6), GALBRENA)  # 满链的也不逆抗性
        self.assertEqual(self.best(floor_of(Elements.ELECTRIC), HIYUKI, GALBRENA, Hiyuki=6), HIYUKI)
        self.assertEqual(self.best(floor_of(None), HIYUKI, GALBRENA, Hiyuki=6), HIYUKI)  # 物理怪什么都不抗

    def test_more_chains_then_newer(self):
        plain = floor_of(Elements.WIND)
        self.assertEqual(self.best(plain, GALBRENA, HIYUKI, Galbrena=3, Hiyuki=2), GALBRENA)
        self.assertGreater(release_rank()['Hsin'], release_rank()['Galbrena'])
        self.assertEqual(self.best(plain, GALBRENA, HSIN, Galbrena=6, Hsin=6), HSIN)

    def test_buffs_matter_only_without_chains(self):
        fire = floor_of(Elements.WIND, text='敌方热熔抗性降低10%。角色热熔伤害加成提升40%。')
        self.assertEqual(self.best(fire, GALBRENA, HSIN), GALBRENA)  # 都是 0 链: 干扰对得上的先上
        self.assertEqual(self.best(fire, GALBRENA, HSIN, Galbrena=6, Hsin=6), HSIN)  # 都满链: 新的先上
        self.assertEqual(self.best(fire, GALBRENA, HSIN, Hsin=6), HSIN)
        self.assertEqual(buff_weight(0), 1.0)
        self.assertGreater(buff_weight(0), buff_weight(3))
        self.assertLess(buff_weight(6), 0.2)

    def test_mixed_enemies(self):
        mixed = floor_of(Elements.ICE, Elements.ELECTRIC, None, None)
        self.assertEqual(resisted_share(mixed, Elements.ICE), 0.25)
        self.assertEqual(resisted_share(mixed, Elements.FIRE), 0.0)
        self.assertEqual(resisted_share(None, Elements.ICE), 0.0)
        self.assertEqual(self.best(mixed, HIYUKI, GALBRENA, Hiyuki=6), HIYUKI)  # 只有一只抗他: 满链的照上

    def test_lead_is_the_one_with_chains(self):
        # 两个主C一起上: 看命座高的那个逆不逆抗性
        team = ('Aemeath', 'Hsin', 'Mornye')
        candidate, = plan_tower([axis(team)], roster_of(team), PlanOptions(allow_generic=False),
                                floors=[TowerFloor(TOWER_MIDDLE, 1, 5)]).candidates
        self.assertEqual(TeamFit(candidate, roster_of(team, Aemeath=6)).element, Elements.FIRE)
        self.assertEqual(TeamFit(candidate, roster_of(team, Hsin=6)).element, Elements.ELECTRIC)

    def test_describe(self):
        roster = roster_of(HIYUKI, Hiyuki=6)
        candidate, = plan_tower([axis(HIYUKI)], roster, PlanOptions(allow_generic=False)).candidates
        fit = TeamFit(candidate, roster)
        self.assertEqual(fit.describe(None), '主C 绯雪 6 链')
        self.assertEqual(fit.describe(floor_of(Elements.ICE)), '主C 绯雪 6 链, 怪抗冷凝, 干扰让伤害 x1.00')
        self.assertIn('不逆抗性', fit.describe(floor_of(Elements.FIRE)))
        self.assertIn('有的怪抗冷凝', fit.describe(floor_of(Elements.ICE, None)))


class AssignTest(unittest.TestCase):
    FLOORS = [floor for floor in tower_floors() if floor.tower == TOWER_MIDDLE or floor.floor == 4]

    def setUp(self):
        self.roster = roster_of(*TEAMS, Hsin=6, Aemeath=6, Hiyuki=6, Phrolova=2)
        self.entries = [axis(team) for team in TEAMS]
        low = [floor_of(Elements.WIND, text=MIDDLE_LOW), floor_of(*[Elements.ICE] * 3, text=MIDDLE_LOW)]
        high = [floor_of(*[Elements.ICE] * 2, text=MIDDLE_HIGH), floor_of(*[Elements.SPECTRO] * 2, text=MIDDLE_HIGH)]
        self.effects = {slot_id((MODE_TOWER, TOWER_MIDDLE, number)): effect
                        for number, effect in enumerate(low + high, 1)}
        self.effects[slot_id((MODE_TOWER, TOWER_LEFT, 4))] = floor_of(*[Elements.ELECTRIC] * 2, text=LEFT)
        self.effects[slot_id((MODE_TOWER, TOWER_RIGHT, 4))] = floor_of(Elements.HAVOC, text='敌方冷凝抗性降低10%')

    def plan(self, floors=None, entries=None, fatigue=None, held=None, **options):
        options = PlanOptions(**{'allow_generic': False, 'tower_auto': True, 'tower_effects': self.effects, **options})
        return plan_tower(entries or self.entries, self.roster, options, floors=floors or self.FLOORS, fatigue=fatigue,
                          held=held)

    def teams(self, plan):
        return {(pick.key[1], pick.key[2]): pick.entry.members for pick in plan.picks}

    def test_this_period(self):
        """12-17 用户的号、第 43 期: 三支满链队各打两层, 都不逆抗性, 各去吃得到干扰的层。"""
        plan = self.plan()
        self.assertEqual(self.teams(plan), {
            (TOWER_MIDDLE, 1): HSIN, (TOWER_MIDDLE, 2): HSIN, (TOWER_MIDDLE, 3): AEMEATH, (TOWER_MIDDLE, 4): AEMEATH,
            (TOWER_LEFT, 4): HIYUKI, (TOWER_RIGHT, 4): HIYUKI})
        self.assertFalse(any(pick.hints for pick in plan.picks))

    def test_fatigue_is_shared(self):
        plan = self.plan(tower_floors())
        self.assertEqual(plan.unfilled, [])
        spent = Counter()
        for pick in plan.picks:
            spent.update(dict.fromkeys(pick.entry.members, pick.cost))
        self.assertLessEqual(max(spent.values()), TOWER_FATIGUE)
        for pick in plan.picks:  # 哪层都不逆抗性
            fit = TeamFit(pick.candidate, self.roster)
            self.assertNotIn(fit.element, getattr(self.effects.get(slot_id(pick.key)), 'resisted', ()))

    def test_fatigue_left(self):
        # 三支满链队都没疲劳了: 用剩下的里最好的, 读到 0 的人不排
        tired = dict.fromkeys(HSIN + AEMEATH + HIYUKI, 0)
        plan = self.plan(fatigue=tired)
        self.assertFalse({name for pick in plan.picks for name in pick.entry.members} & set(tired))
        teams = self.teams(plan)
        self.assertEqual(set(teams.values()), {GALBRENA, CAMELLYA})  # 弗坎莫缺莫宁
        self.assertEqual(teams[(TOWER_MIDDLE, 4)], CAMELLYA)  # 都是 0 链: 椿的普攻吃得到这层的干扰
        self.assertEqual(len(plan.picks), 4)  # 两支队各打两层深境(5 点), 残响回音没人了
        self.assertIn('疲劳', plan.unfilled[0].reason)

    def test_record_team_is_free_on_its_own_floor(self):
        """这层现在的记录就是他们打的: 疲劳用光了也能重打自己那层, 别的层照样上不了。"""
        one, two = TowerFloor(TOWER_MIDDLE, 1, 5), TowerFloor(TOWER_MIDDLE, 2, 5)
        tired = dict.fromkeys(HSIN, 0)
        self.assertNotIn(HSIN, self.teams(self.plan([one, two], fatigue=tired)).values())
        teams = self.teams(self.plan([one, two], fatigue=tired, held={two: HSIN}))
        self.assertEqual(teams[(TOWER_MIDDLE, 2)], HSIN)
        self.assertNotEqual(teams[(TOWER_MIDDLE, 1)], HSIN)
        # 还剩一层的疲劳: 自己那层不扣, 剩下的再打一层
        teams = self.teams(self.plan([one, two], fatigue=dict.fromkeys(HSIN, 5), held={two: HSIN}))
        self.assertEqual(teams, {(TOWER_MIDDLE, 1): HSIN, (TOWER_MIDDLE, 2): HSIN})
        # 只有一个人是记录队的: 另外两个照扣, 没疲劳就上不了
        plan = self.plan([two], [axis(HSIN)], fatigue=tired, held={two: HSIN[:1]})
        self.assertEqual(plan.picks, [])
        plan = self.plan([two], [axis(HSIN)], fatigue={**tired, **dict.fromkeys(HSIN[1:], 5)}, held={two: HSIN[:1]})
        self.assertEqual(self.teams(plan), {(TOWER_MIDDLE, 2): HSIN})

    def test_resisted_team_when_nothing_else(self):
        floor = TowerFloor(TOWER_MIDDLE, 3, 5)
        plan = self.plan([floor], [axis(HIYUKI)])
        self.assertEqual(self.teams(plan), {(TOWER_MIDDLE, 3): HIYUKI})  # 只有这队: 逆抗性也比空着强
        self.assertEqual(plan.picks[0].hints, ('这层的怪抗冷凝',))

    def test_generic_beats_resisted(self):
        # 现成的只有逆抗性的队: 按定位凑一支不逆抗性的
        floor = TowerFloor(TOWER_MIDDLE, 3, 5)
        plan = self.plan([floor], [axis(HIYUKI)], allow_generic=True)
        pick, = plan.picks
        self.assertEqual(pick.entry.kind, KIND_GENERIC)
        self.assertNotIn('Hiyuki', pick.entry.members)
        # 现成的够好就不换成凑的
        plan = self.plan([floor], [axis(HSIN)], allow_generic=True)
        self.assertEqual(plan.picks[0].entry.members, HSIN)

    def test_keeps_supports_others_need(self):
        # 心锁莉、心锁守一样强: 用莉莉, 守岸人留给别的队
        self.roster = roster_of(*TEAMS, HSIN_KEEPER, Hsin=6)
        entries = [axis(HSIN), axis(HSIN_KEEPER), axis(GALBRENA)]
        plan = self.plan([TowerFloor(TOWER_MIDDLE, 1, 5)], entries)
        self.assertEqual(plan.picks[0].entry.members, HSIN)

    def test_without_effects(self):
        # 一层都没读到: 照主C命座、新旧排
        plan = self.plan(tower_effects={})
        self.assertEqual({pick.entry.members for pick in plan.picks}, {HSIN, AEMEATH, HIYUKI})

    def test_does_not_touch_what_it_is_given(self):
        left = dict.fromkeys(self.roster.owned_classes(), 10)
        candidates = self.plan().candidates
        chosen = assign(candidates, self.FLOORS, left, self.effects, self.roster)
        self.assertEqual(set(left.values()), {10})
        self.assertEqual(len(chosen), len(self.FLOORS))

    def test_rover_form(self):
        wind = ('Cartethyia', 'Ciaccona', 'Rover')
        roster = roster_of(wind)
        roster.set_rover_form(Elements.WIND, True)
        entry = replace(axis(wind), rover_form=Elements.WIND)
        floors = [TowerFloor(TOWER_MIDDLE, 1, 5)]
        options = PlanOptions(allow_generic=False, tower_auto=True)
        self.assertEqual(len(plan_tower([entry], roster, options, floors=floors).picks), 1)
        same = replace(options, rover_form=Elements.WIND)
        self.assertEqual(len(plan_tower([entry], roster, same, floors=floors).picks), 1)
        plan = plan_tower([entry], roster, replace(options, rover_form=Elements.HAVOC), floors=floors)
        self.assertEqual(plan.picks, [])  # 漂泊者现在是暗主: 风主的队不排
        self.assertIn('暗主', plan.excluded[0].excluded)


if __name__ == '__main__':
    unittest.main()
