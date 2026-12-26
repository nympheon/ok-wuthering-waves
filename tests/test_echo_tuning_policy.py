import unittest
from itertools import product
from math import comb

from src.echo_tuning.policy import (
    DAMAGE_TIERS, RATE_TIERS, STATS, XP_COST, XP_REFUND, default_rules, solve, validate_rules,
)


RATE = ('暴击', 8.1)
DAMAGE = ('暴击伤害', 16.2)
ATK = ('攻击百分比', 9.4)
FLAT = ('攻击', 40)
SKILL = ('共鸣技能伤害加成', 7.9)
DEF = ('防御', 40)
HP = ('生命', 320)


class TestEchoRules(unittest.TestCase):
    def test_total_mode_explains_exact_complement_in_either_order(self):
        policy = solve(default_rules() | {'mode': 'sum', 'minimum': 3})
        self.assertIn('暴伤 ≥ 21.0%', policy.decide([('暴击', 6.9)]).reason)
        self.assertIn('暴击 ≥ 10.5%', policy.decide([('暴击伤害', 13.8)]).reason)

    def test_fresh_json_and_snapshot(self):
        rules = default_rules()
        self.assertEqual(list(rules['stats'].values()), [2, 2, 1, 1, 1] + [0] * 8)
        policy = solve(rules)
        rules['stats']['防御'] = 2
        rules['rate'] = 8
        self.assertEqual(default_rules()['stats']['防御'], 0)
        self.assertEqual(policy.decide([RATE, DAMAGE, ATK, FLAT, HP]).action, 'lock')
        self.assertEqual(solve(rules).decide([RATE, DAMAGE, ATK, FLAT, HP]).action, 'discard')

    def test_invalid_rules(self):
        for change in (dict(minimum=0), dict(minimum=6), dict(mode='both'), dict(rate=0),
                       dict(damage=9), dict(rate=True), dict(total=17.5), dict(total=float('nan')),
                       dict(pause=0), dict(stats={}), dict(stats=dict.fromkeys(STATS, 2)),
                       dict(stats=dict.fromkeys(STATS, 0)), dict(stats=dict.fromkeys(STATS, 3)),
                       dict(mode='sum', stats=dict.fromkeys(STATS, 1))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_rules(default_rules() | change)

    def test_uncertain_reading_is_never_a_discard(self):
        policy = solve(default_rules())
        for rows in ([RATE, RATE], [('未知', 8.1)], [('暴击', 8.2)], [('暴击伤害', 0)],
                     [('攻击', None)], [('生命', float('nan'))], [RATE, DAMAGE, ATK, FLAT, SKILL, HP]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                policy.decide(rows)


class TestEchoDecisions(unittest.TestCase):
    def test_each_changes_with_goal_and_only_locks_at_25(self):
        four = solve(default_rules())
        three = solve(default_rules() | dict(minimum=3))
        self.assertEqual(four.decide([DEF]).action, 'discard')
        self.assertEqual(three.decide([DEF]).action, 'continue')
        self.assertEqual(three.decide([DEF, HP]).action, 'discard')
        self.assertEqual(three.decide([ATK, FLAT, SKILL]).action, 'discard')
        self.assertEqual(four.decide([ATK, FLAT, SKILL]).action, 'continue')
        self.assertEqual(four.decide([RATE, DAMAGE, ATK, FLAT]).action, 'continue')
        self.assertEqual(four.decide([RATE, DAMAGE, ATK, FLAT, DEF]).action, 'lock')
        self.assertEqual(four.decide([ATK, FLAT, SKILL, DEF]).action, 'discard')
        self.assertEqual(four.decide([('暴击', 7.5), ('暴击伤害', 21.), ATK, FLAT, SKILL]).action, 'discard')

    def test_sum_single_crit_protection_is_only_at_five(self):
        for minimum in (3, 4):
            policy = solve(default_rules() | dict(mode='sum', minimum=minimum, rate=8, damage=8))
            for first in (('暴击', 6.9), ('暴击伤害', 13.8)):
                decision = policy.decide([first])
                self.assertEqual((decision.action, decision.valid), ('continue', 1))
                self.assertEqual(policy.decide([first, ATK]).action, 'continue')
                self.assertEqual(policy.decide([first, DEF]).action, 'discard')
            self.assertEqual(policy.decide([('暴击', 7.5), DEF]).action, 'continue')
            self.assertEqual(policy.decide([('暴击', 6.3)]).action, 'discard')
            self.assertEqual(policy.decide([('暴击伤害', 12.6)]).action, 'discard')

    def test_sum_boundaries_and_order(self):
        for threshold in range(126, 211, 6):
            policy = solve(default_rules() | dict(mode='sum', total=threshold / 10))
            for cr, cd in zip(RATE_TIERS, DAMAGE_TIERS):
                for first in (('暴击', cr), ('暴击伤害', cd)):
                    expected = 'continue' if round(cr * 10) + 105 >= threshold else 'discard'
                    self.assertEqual(policy.decide([first]).action, expected)
            for cr, cd in product(RATE_TIERS, DAMAGE_TIERS):
                rows = [('暴击', cr), ('暴击伤害', cd), ATK, SKILL, DEF]
                expected = 'lock' if round(cr * 10) + round(cd * 5) >= threshold else 'discard'
                self.assertEqual(policy.decide(rows).action, expected)
                self.assertEqual(policy.decide(rows[::-1]), policy.decide(rows))

    def test_noncrit_required_cannot_be_replaced_by_another_valid_stat(self):
        rules = default_rules()
        rules['stats']['攻击百分比'] = 2
        policy = solve(rules)
        self.assertAlmostEqual(policy.estimate['bases'], 1036.231884, places=5)
        self.assertEqual(policy.decide([RATE, DAMAGE, FLAT, SKILL, HP]).action, 'discard')
        self.assertEqual(policy.decide([RATE, DAMAGE, FLAT, ATK, HP]).action, 'lock')

    def test_optional_crit_below_threshold_uses_up_the_type(self):
        rules = default_rules()
        rules['stats']['暴击'] = 1
        policy = solve(rules)
        low = ('暴击', 7.5)
        decision = policy.decide([low, DAMAGE, ATK, SKILL, FLAT])
        self.assertEqual((decision.action, decision.valid), ('lock', 4))
        rules['stats']['攻击'] = 0
        self.assertEqual(solve(rules).decide([low]).action, 'discard')

    def test_independent_tiers_are_not_interchangeable(self):
        rules = default_rules() | dict(rate=2, damage=8, total=21.0)
        policy = solve(rules)
        self.assertEqual(policy.decide([('暴击', 6.9), ('暴击伤害', 21.), ATK, FLAT, HP]).action, 'lock')
        self.assertEqual(policy.decide([('暴击', 10.5), ('暴击伤害', 13.8), ATK, FLAT, HP]).action, 'discard')
        self.assertEqual(solve(rules | dict(total=12.6)).estimate, policy.estimate)

    def test_only_noncrit_targets_and_minimum_below_required(self):
        rules = default_rules() | dict(minimum=1, stats=dict.fromkeys(STATS, 0))
        rules['stats'].update({'攻击': 2, '攻击百分比': 2})
        policy = solve(rules)
        self.assertEqual(policy.decide([DEF, HP, RATE, FLAT, SKILL]).action, 'discard')
        self.assertEqual(policy.decide([DEF, HP, RATE, FLAT, ATK]).action, 'lock')


class TestEchoCosts(unittest.TestCase):
    def test_approved_targets_and_continuous_lower_bounds(self):
        # 未经过 UI 万位舍入的数据。保胚列为每件成品的基准。
        cases = (
            ('each', 3, 154.594595, 2712.353514, 1449107.027, 4625504.433, 131.192661, 3028.62, 2094065),
            ('each', 4, 707.920792, 8165.425743, 3658056.931, 13417251.667, 572., 10009.49, 4928406),
            ('sum', 3, 130.148553, 2534.046686, 1511298.661, 4542910.771, 104.674995, 2806.45, 2228384),
            ('sum', 4, 569.025891, 7411.215549, 3817573.836, 12695287.387, 456.382979, 9031.42, 5041545),
        )
        for mode, minimum, bases, tuners, xp, bound, b0, t0, x0 in cases:
            with self.subTest(mode=mode, minimum=minimum):
                policy = solve(default_rules() | dict(mode=mode, minimum=minimum))
                est = policy.estimate
                self.assertAlmostEqual(est['bases'], bases, places=5)
                self.assertAlmostEqual(est['tuners'], tuners, places=5)
                self.assertAlmostEqual(est['xp'], xp, places=2)
                self.assertAlmostEqual(policy.lower_bound, bound, places=2)
                self.assertLessEqual(est['bases'], 1.25 * b0)
                self.assertLessEqual(est['tuners'], t0)
                self.assertLessEqual(est['xp'], x0)
                self.assertGreaterEqual(est['xp'] + est['tuners'] * 1200, policy.lower_bound)

    def test_success_is_not_recycled(self):
        rules = default_rules() | dict(rate=1, damage=1, stats=dict.fromkeys(STATS, 1))
        est = solve(rules).estimate
        self.assertAlmostEqual(est['bases'], 1.)
        self.assertAlmostEqual(est['tuners'], 50.)
        self.assertAlmostEqual(est['xp'], XP_COST[-1])

    def test_rare_target_failures_refunded_exactly_once(self):
        rules = default_rules() | dict(minimum=5)
        est = solve(rules).estimate
        self.assertAlmostEqual(est['bases'], comb(13, 5) / .09)
        self.assertAlmostEqual(est['tuners'], 135306.8)
        self.assertAlmostEqual(est['xp'], 40189350.)
        self.assertEqual(tuple(c - r for c, r in zip(XP_COST, XP_REFUND)), (1500, 4500, 10000, 20000, 36500))
