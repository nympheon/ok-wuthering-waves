"""Offline wall-time traces for the manual guide, using parsed events only."""
import unittest

from src.coco.guide.engine import Engine
from src.coco.guide.model import parse


def guide(body):
    return Engine(parse('[循环 A]\n' + body))


def cast(t, name, slot=1, skill_id=10, **fields):
    return {'k': 'skill', 't': t, 'slot': slot, 'w': 100 + slot, 'id': skill_id,
            'how': 'in', 'n': name, **fields}


def end(t, start, slot=1, skill_id=10):
    return dict(k='skill_end', t=t, t0=start, w=100 + slot, id=skill_id, d=t - start)


def switch(t, slot, kind='swap_exec'):
    return dict(k=kind, t=t, w=100 + slot, slot=slot)


class SkillRetryTest(unittest.TestCase):
    def test_spam_cannot_bridge_an_untouched_attack_group(self):
        for key in 'EQR':
            with self.subTest(key=key):
                e = guide(f'1 {key} A1 A2 {key} 跳')
                e.observe(1, .9)
                e.press(key, 1)
                e.observe(1, 1.04, frozenset(key))
                e.feed([cast(1.01, key), end(1.15, 1.01)])
                expected = e.view()
                for n in range(40):
                    t = 1.1 + .08 * n
                    e.press(key, t, False)
                    e.press(key, t + .03)
                    e.feed([cast(t + .04, key, k='rej')])
                    self.assertEqual(e.view(), expected)
                e.feed([], gap=True)
                e.press(key, 5)
                self.assertEqual(e.view().current, 'A1 A2')
                e.feed([cast(5.01, '普攻1'), cast(5.15, '普攻2')])
                e.press(key, 5.16)
                self.assertEqual(e.view().current, '跳')

    def test_late_attack_log_is_not_required_after_physical_attack(self):
        e = guide('1 E A×4 E Q')
        e.press('E', 1)
        e.press('E', 1.1)
        self.assertEqual(e.view().current, 'A×4')
        e.press('A', 1.15)
        e.press('A', 1.22, False)
        e.press('E', 1.3)
        self.assertEqual(e.view().current, 'Q')
        e.feed([cast(1.05, 'E'), cast(1.16, '普攻1'), cast(1.32, 'E')])
        self.assertEqual((e.view().step_id, e.view().status), (3, '已确认 E'))

    def test_one_cast_stays_one_step_through_retries_and_duplicate_signals(self):
        e = guide('1 E E R')
        e.observe(1, .9)
        e.press('E', 1)
        e.press('E', 1.4)
        e.observe(1, 1.5, frozenset('E'))
        e.feed([cast(1.42, 'E'), cast(1.42, 'E')])
        expected = e.view()
        self.assertEqual((expected.current, expected.step_id, expected.feedback_id), ('E', 1, 1))
        for i in range(1, 32):
            t = 1.5 + i * .08
            e.press('E', t)
            e.feed([cast(t + .01, 'E', requested=True), cast(t + .02, 'E', k='rej', t0=t + .01)])
            e.observe(1, t + .03, frozenset('E'))
            self.assertEqual(e.view(), expected)
        e.feed([end(4.03, 1.42)])
        e.press('E', 4.05)  # still cooling down
        self.assertEqual(e.view(), expected)
        e.observe(1, 4.1)
        e.press('E', 4.11)
        self.assertEqual(e.view().current, 'R')

    def test_true_double_tap_is_independent_of_log_batching_and_hud_order(self):
        for batch in (True, False):
            for hud in (True, False):
                with self.subTest(batch=batch, hud=hud):
                    e = guide('1 E E R')
                    e.observe(1, .9)
                    e.press('E', 1)
                    first = [cast(1.01, 'E', requested=True), cast(1.02, 'E', t0=1.01)]
                    if not batch:
                        e.feed(first)
                    if hud:
                        e.observe(1, 1.06, frozenset('E'))
                    e.press('E', 1.1)
                    self.assertEqual(e.view().step_id, 1)
                    second = [cast(1.11, 'E', requested=True), cast(1.12, 'E', t0=1.11, how='cache')]
                    e.feed((first if batch else []) + second + first + second + [end(1.25, 1.12)])
                    v = e.view()
                    self.assertEqual((v.step_id, v.current, v.feedback_id, v.warning), (2, 'R', 2, ''))

    def test_no_split_without_a_matching_tap_and_second_real_cast(self):
        e = guide('1 E E Q')
        e.press('E', 1)
        e.press('E', 1.02)
        e.feed([cast(1.03, 'E'), cast(1.04, 'E')])  # both taps preceded first cast
        self.assertEqual(e.view().step_id, 1)
        e.press('E', 1.1)
        e.feed([cast(1.12, 'E', 2), cast(1.13, 'E', how='trig'), cast(1.14, 'E', requested=True),
                end(1.16, 1.14)])
        self.assertEqual(e.view().step_id, 1)
        e.press('E', 1.21)
        e.feed([cast(1.22, 'E', k='rej'), cast(1.23, 'E')])
        self.assertEqual(e.view().step_id, 1)
        e.press('E', 1.31)
        e.feed([cast(1.32, 'E')])
        self.assertEqual(e.view().step_id, 2)

    def test_spare_taps_cannot_skip_an_attack_after_a_double_cast(self):
        e = guide('1 E E A3 A4 E R')
        for t in (1, 1.1, 1.2, 1.3):
            e.press('E', t)
        e.feed([cast(t, 'E') for t in (1.01, 1.11, 1.21, 1.31)])
        self.assertEqual((e.view().step_id, e.view().current), (2, 'A3 A4'))

    def test_next_inputs_survive_a_delayed_double_tap(self):
        for batch in (False, True):
            with self.subTest(batch=batch):
                e = guide('1 E E Q R 跳')
                events = []
                for i, key in enumerate('EEQR'):
                    t = 1 + .08 * i
                    e.press(key, t)
                    e.press(key, t + .02, False)
                    events.append(cast(t + .01, key))
                    if not batch:
                        e.feed([events[-1]])
                if batch:
                    self.assertEqual(e.view().step_id, 1)
                    e.feed(events)
                self.assertEqual((e.view().step_id, e.view().current, e.view().status), (4, '跳', '已确认 R'))

    def test_rejected_extra_press_does_not_cancel_open_request(self):
        e = guide('1 E Q')
        e.press('E', 1)
        e.feed([cast(1.01, '技能', requested=True)])
        e.press('E', 1.1)
        e.feed([cast(1.11, '技能', k='rej')])
        self.assertEqual((e.view().current, e.view().warning), ('Q', ''))
        e.feed([end(1.5, 1.01)])
        self.assertEqual((e.view().current, e.view().status), ('Q', '已确认 E'))

    def test_spam_before_a_hold_does_not_consume_the_release_cue(self):
        for delayed in (True, False):
            e = guide('1 E 长E(等白光) A1 E R')
            e.press('E', 1)
            e.press('E', 1.03, False)
            for t in (1.06, 1.12, 1.18):
                e.press('E', t)
                e.press('E', t + .03, False)
                self.assertEqual((e.view().current, e.view().note), ('长E', '等白光'))
            e.press('E', 1.25)
            casts = [cast(1.01, 'E'), cast(1.28, 'E')]
            if not delayed:
                e.feed(casts)
            self.assertEqual(e.view().current, '长E')
            e.press('E', 1.75, False)
            if delayed:
                e.feed(casts)
            e.press('E', 1.8)
            self.assertEqual(e.view().current, 'A1')

    def test_request_time_and_non_overlapping_ends_can_separate_casts(self):
        for first in ([cast(1.05, 'E', t0=1.01)], [end(1.03, 1.01)]):
            e = guide('1 E E Q')
            e.press('E', 1)
            e.press('E', 1.04)
            second = [cast(1.06, 'E')] if first[0]['k'] == 'skill' else [
                cast(1.06, 'E', requested=True), end(1.12, 1.06)]
            e.feed([cast(1.01, 'E', requested=True), *first, *second])
            self.assertEqual(e.view().current, 'Q')

    def test_late_end_does_not_replace_a_buffered_second_press_with_the_third(self):
        e = guide('1 E E E Q')
        e.press('E', 1)
        e.press('E', 1.07)
        e.feed([cast(1.01, 'E'), end(1.05, 1.01), cast(1.08, 'E', requested=True)])
        e.press('E', 1.14)
        e.feed([cast(1.09, 'E', t0=1.08), end(1.11, 1.09), cast(1.15, 'E')])
        self.assertEqual((e.view().current, e.view().feedback_id), ('Q', 3))

    def test_pending_double_does_not_cross_a_switch_or_gap(self):
        e = guide('1 E E Q\n2 E R')
        e.press('E', 1)
        e.press('E', 1.04)
        e.press('Q', 1.1)
        e.press('2', 1.12)
        e.press('E', 1.14)
        e.feed([cast(1.01, 'E'), cast(1.06, 'E'), cast(1.11, 'Q'), cast(1.15, 'E', 2)])
        self.assertEqual((e.view().slot, e.view().current, e.view().status), (2, 'R', '已确认 E'))
        e = guide('1 E E Q R')
        e.press('E', 1)
        e.press('E', 1.05)
        e.press('Q', 1.1)
        e.feed([cast(1.01, 'E'), cast(1.06, 'E')], gap=True)
        self.assertEqual(e.view().current, 'E')

    def test_rapid_switches_and_rejections_start_separate_attempts(self):
        e = guide('1 E\n2 E\n1 E Q')
        for key, t in [('E', 1), ('E', 1.04), ('2', 1.08), ('E', 1.1), ('1', 1.13), ('E', 1.15)]:
            e.press(key, t)
        self.assertEqual((e.view().step_id, e.view().current), (5, 'Q'))
        e.feed([cast(1.01, 'E'), cast(1.05, 'E', k='rej'), cast(1.11, 'E', 2),
                cast(1.16, 'E', k='rej')])
        self.assertEqual(e.view().current, 'E')
        e.press('E', 1.18)
        e.feed([cast(1.19, 'E')])
        self.assertEqual((e.view().step_id, e.view().current, e.view().warning), (5, 'Q', ''))


class GuideFeedbackTest(unittest.TestCase):
    def check(self, engine, step, serial, result):
        v = engine.view()
        self.assertTrue(v.active)
        self.assertEqual((v.step_id, v.feedback_id, v.feedback), (step, serial, result))

    def test_each_hit_has_its_own_id_without_moving_the_group(self):
        e = guide('1 A3 A4 重击 R')
        self.check(e, 0, 0, '')
        e.press('A', 1)
        e.feed([cast(1.1, '普攻'), cast(1.2, '普攻3', requested=True)])
        self.check(e, 0, 0, '')
        e.feed([cast(1.22, '普攻3', t0=1.2), end(1.3, 1.22)])
        self.check(e, 0, 1, 'success')
        e.feed([cast(1.4, '普攻4')])
        self.check(e, 0, 2, 'success')
        e.feed([cast(1.5, '重击'), cast(1.5, '重击')])
        self.check(e, 1, 3, 'success')

    def test_immediate_controls_loop_with_distinct_step_ids(self):
        e = guide('1 F 跳 闪')
        for step, key in enumerate(('F', '跳', '闪', 'F'), 1):
            e.press(key, step)
            e.press(key, step + 0.05, False)
            self.check(e, step, step, 'success')

    def test_switch_and_skill_confirmation_only_once(self):
        e = guide('1 Q\n2 E R')
        e.press('2', 1)
        e.feed([switch(1.01, 2, 'swap')])
        self.check(e, 2, 0, '')
        e.feed([switch(1.05, 2), switch(1.06, 2, 'possess')])
        e.observe(2, 1.1)
        self.check(e, 2, 1, 'success')
        e.press('E', 1.2)
        e.press('E', 1.25)
        e.feed([cast(1.26, '共鸣技能', 2, requested=True), cast(1.27, '共鸣技能', 1)])
        self.check(e, 3, 1, 'success')
        e.observe(2, 1.3, frozenset('E'))
        e.feed([end(1.4, 1.26, 2)])
        self.check(e, 3, 2, 'success')

    def test_hold_confirmation_before_or_after_release(self):
        e = guide('1 长Q 长E R')
        e.press('Q', 1)
        self.check(e, 0, 0, '')
        e.feed([cast(1.1, '召唤幻象')])
        self.check(e, 0, 1, 'success')
        e.press('Q', 2, False)
        self.check(e, 1, 1, 'success')
        e.press('E', 3)
        e.press('E', 4, False)
        self.check(e, 2, 1, 'success')
        e.feed([cast(3.1, '技能', requested=True), end(4.1, 3.1)])
        self.check(e, 2, 2, 'success')

    def test_old_visits_are_silent_and_pending_logs_cannot_override_a_hit(self):
        e = guide('1 A1\n2 E\n1 A3 A4')
        e.press('2', 1)
        e.press('E', 1.1)
        e.press('1', 1.2)
        e.feed([cast(0.9, '普攻1'), switch(1.03, 2), cast(1.12, '技能', 2)])
        self.check(e, 4, 0, '')
        e.feed([cast(1.3, '普攻3'), switch(1.21, 1)])
        self.check(e, 4, 1, 'success')

    def test_mismatch_rejection_and_stop_each_emit_once(self):
        e = guide('1 A3 A4 E R')
        e.feed([cast(1, '普攻1'), cast(1, '普攻1')])
        self.check(e, 0, 1, 'error')
        e.press('E', 2)
        self.check(e, 2, 1, 'error')
        e.feed([cast(2.1, '技能', k='rej')])
        self.check(e, 1, 2, 'error')
        e.observe(3, 3)
        e.observe(3, 3.5)
        self.check(e, 1, 3, 'error')
        e.observe(3, 5)
        e.observe(3, 6)
        self.check(e, 1, 4, 'error')
        self.assertTrue(e.view().stopped)


class GuideTest(unittest.TestCase):
    def test_opening_then_both_loops_without_redundant_switches(self):
        e = Engine(parse('[开场 1]\n3 Q\n[开场 2]\n3 E\n[循环 A]\n1 长R(等白光)\n[循环 B]\n1 跳 闪 F\n2 长E'))
        self.assertEqual(e.view().lap, 0)
        self.assertEqual(e.view().upcoming, ('E', '切 1 号位', '长R', '跳'))
        self.assertEqual(e.view().future_slots, (3, 1, 1, 1))
        for t, key in enumerate(('Q', 'E', '1'), 1):
            e.press(key, t)
        v = e.view()
        self.assertEqual((v.slot, v.current, v.note, v.section, v.lap), (1, '长R', '等白光', '循环 A', 1))
        e.press('R', 4)
        self.assertEqual((e.view().current, e.view().note), ('长R', '等白光'))
        e.press('R', 4.8, False)
        self.assertEqual(e.view().section, '循环 B')
        for t, key in enumerate(('跳', '闪', 'F', '2', 'E'), 5):
            e.press(key, t)
        e.press('E', 9.8, False)
        e.press('1', 10)
        self.assertEqual((e.view().current, e.view().lap), ('长R', 2))

    def test_combo_progress_and_slot_colours(self):
        e = guide('1 A×2 重击\n2 E\n1 A3 A4 R')
        self.assertEqual(e.view().progress, (0, 3))
        self.assertEqual(e.view().upcoming, ('切 2 号位', 'E', '切 1 号位', 'A3 A4'))
        self.assertEqual(e.view().future_slots, (2, 2, 1, 1))
        e.press('A', 1)
        self.assertIn('进行中', e.view().status)
        self.assertEqual(e.view().progress, (0, 3))
        e.feed([cast(1.1, '普攻1'), cast(1.4, '普攻2')])
        e.press('A', 1.5, False)
        self.assertEqual((e.view().current, e.view().progress), ('A×2 重击', (2, 3)))
        self.assertIn('已确认 A2', e.view().status)
        e.press('A', 1.6)
        self.assertIn('重击进行中', e.view().status)
        e.feed([cast(2, '蓄力重击')])
        self.assertIsNone(e.view().progress)
        self.assertEqual(e.view().current, '切 2 号位')
        self.assertEqual(e.view().future_slots, (2, 1, 1, 1))

    def test_long_skills_keep_their_cue_until_matching_release(self):
        for key in 'EQR':
            with self.subTest(key=key):
                e = guide(f'1 长{key}(看到白光松手) A3 A4')
                e.press(key, 1)
                e.press('A', 1.1, False)
                e.feed([cast(1.2, key)])
                self.assertEqual((e.view().current, e.view().note), ('长' + key, '看到白光松手'))
                self.assertIn('进行中', e.view().status)
                e.press(key, 3, False)
                self.assertEqual(e.view().current, 'A3 A4')
                self.assertIn('已确认', e.view().status)
                self.assertEqual(e.view().progress, (0, 2))

    def test_long_skill_crosses_delayed_confirmation_and_rejection(self):
        e = guide('1 长E 长Q R')
        e.press('E', 1)
        e.press('E', 3, False)
        self.assertEqual(e.view().current, '长Q')
        self.assertIn('待确认', e.view().status)
        e.feed([cast(1.1, '共鸣技能', requested=True), end(3.2, 1.1)])
        self.assertIn('已确认 长E', e.view().status)
        e.press('Q', 4)
        e.feed([cast(4.1, '召唤幻象', k='rej')])
        e.press('Q', 4.2, False)
        self.assertTrue(e.view().warning)
        self.assertEqual(e.view().current, '长Q')
        e.press('Q', 5)
        e.press('Q', 6, False)
        self.assertEqual(e.view().current, 'R')

    def test_cooldown_and_delayed_switch_preserve_release_cue(self):
        e = guide('1 Q\n2 长E(看到圆环松手) E R')
        e.press('2', 1)
        e.press('E', 1.1)
        e.observe(2, 1.2)
        e.observe(2, 1.4, frozenset('E'))
        self.assertIn('进行中', e.view().status)
        self.assertEqual(e.view().note, '看到圆环松手')
        e.press('E', 2, False)
        self.assertEqual(e.view().current, 'E')
        self.assertIn('已确认 长E', e.view().status)
        e.press('E', 2.05)
        self.assertEqual(e.view().current, 'R')

    def test_skipped_attack_can_start_hold_and_switch_cancels_it(self):
        e = guide('1 A×4 长Q(蓄力到白光)\n2 长Q')
        e.press('Q', 1)
        self.assertEqual((e.view().current, e.view().note), ('长Q', '蓄力到白光'))
        e.press('2', 1.5)
        e.press('Q', 2, False)
        self.assertEqual((e.view().slot, e.view().current), (2, '长Q'))
        e.press('Q', 2.2)
        e.press('Q', 3, False)
        self.assertEqual(e.view().current, '切 1 号位')

    def test_two_returns_in_one_drain(self):
        e = guide('1 A1 A2(出手切)\n2 E\n1 A3 A4 R')
        self.assertEqual(e.view().note, '出手切')
        e.press('A', 1)
        e.press('2', 1.3)
        self.assertEqual((e.view().slot, e.view().current), (2, 'E'))
        e.press('E', 1.35)
        self.assertEqual(e.view().current, '切 1 号位')
        e.press('1', 1.42)
        self.assertEqual((e.view().slot, e.view().current), (1, 'A3 A4'))
        e.feed([cast(1.01, '普攻1'), cast(1.25, '普攻2'), switch(1.31, 2, 'swap'),
                switch(1.32, 2), cast(1.36, '共鸣技能', 2, requested=True),
                switch(1.44, 1), cast(1.49, '普攻3', how='cache'), end(1.5, 1.36, 2),
                cast(1.7, '普攻4', how='bp')])
        self.assertEqual((e.view().current, e.view().warning), ('R', ''))
        self.assertEqual([(p.step.slot, p.state) for p in e._past],
                         [(1, 'done'), (1, 'done'), (2, 'done'), (2, 'done'), (1, 'done')])

    def test_count_and_stage_and_charge_are_distinct(self):
        e = guide('1 A×4 重击(看到白光松手) A3 A4 Q')
        self.assertEqual((e.view().current, e.view().note), ('A×4 重击 A3 A4', '看到白光松手'))
        for i in range(10):
            e.press('A', i / 10)
            e.press('A', i / 10 + 0.05, False)
        self.assertIn('待确认', e.view().status)
        e.feed([cast(1, '普攻3'), cast(2, '普通攻击第四段'), cast(3, '普攻'), cast(4, '平A2')])
        self.assertIn('4/7', e.view().status)
        e.feed([cast(5, '空中终结重击'), cast(6, '普攻1')])
        self.assertIn('A3', e.view().warning)
        self.assertIn('A1', e.view().warning)
        e.press('A', 7)
        e.press('闪', 8)
        self.assertIn('A1', e.view().warning)
        e.feed([cast(9, '普通攻击第三段'), cast(10, '普攻_04')])
        self.assertEqual((e.view().current, e.view().warning), ('Q', ''))

    def test_mismatch_can_continue_with_next_key(self):
        e = guide('1 A3 A4 R E')
        e.feed([cast(1, '普攻1')])
        self.assertTrue(e.view().warning)
        self.assertEqual(e.view().current, 'A3 A4')
        e.press('R', 2)
        self.assertEqual((e.view().current, e.view().warning), ('E', ''))
        self.assertEqual(e._past[0].state, 'skipped')

    def test_unnumbered_hit_waits_for_next_prescribed_action(self):
        e = guide('1 A3 A4 闪 R')
        e.feed([cast(1, '普攻')])
        self.assertEqual(e.view().warning, '')
        self.assertIn('待确认', e.view().status)
        e.press('闪', 2)
        self.assertEqual(e.view().current, 'R')
        self.assertEqual(e._past[0].state, 'skipped')

    def test_extra_hits_and_dodges_do_not_skip_a_skill(self):
        e = guide('1 R A×2 Q')
        e.press('闪', 1)
        e.press('A', 2)
        e.feed([cast(2.1, '普攻1'), cast(2.25, '普攻2')])
        self.assertEqual(e.view().current, 'R')
        e.press('R', 3)
        self.assertEqual(e.view().current, 'A×2')
        e.feed([cast(2.5, '普攻1')])
        self.assertIn('待确认', e.view().status)

    def test_late_request_end_cannot_count_toward_next_visit(self):
        e = guide('1 A×2\n2 E\n1 A R')
        e.feed([cast(1.0, '普攻2', requested=True)])
        e.press('2', 1.2)
        e.press('E', 1.3)
        e.press('1', 1.4)
        e.feed([end(1.6, 1.0), cast(1.62, '普攻3', 2)])
        self.assertEqual(e.view().current, 'A')
        e.feed([cast(1.7, '普攻3')])
        self.assertEqual(e.view().current, 'R')

    def test_cast_request_begin_end_and_duplicates_only_count_once(self):
        e = guide('1 A×2 E')
        ask = cast(1, '普攻1', requested=True)
        e.feed([ask])
        self.assertEqual(e.view().status, '进行中')
        begin = cast(1.02, '普攻1', t0=1)
        e.feed([begin, end(1.15, 1.02), ask, begin, end(1.16, 1)])
        self.assertIn('1/2', e.view().status)
        e.feed([cast(2, '普攻2', requested=True)])
        e.feed([end(2.2, 2)])
        self.assertEqual(e.view().current, 'E')

    def test_passives_other_slots_and_unmatched_ends_are_ignored(self):
        e = guide('1 A Q')
        e.feed([cast(1, '普攻1', how='pass'), cast(2, '普攻2', how='trig'),
                cast(3, '协同普攻'), cast(4, '变奏普攻'), cast(5, '普攻3', 2),
                cast(6, '普攻3', requested=True), end(6.1, 6, 2), end(6.2, 6, 1, 99), end(6.3, 5.9)])
        self.assertEqual(e.view().current, 'A')
        e.feed([end(6.4, 6)])
        self.assertEqual(e.view().current, 'Q')

    def test_independent_id_spaces_and_late_handoff(self):
        e = guide('1 A\n2 E\n1 A3 A4')
        e.feed([switch(1, 1), dict(k='skill', t=1.1, w=101, id=1, how='in', n='普攻1')])
        self.assertEqual(e.view().current, 'A')
        e.press('2', 2)
        e.press('E', 2.03)
        e.press('1', 2.09)
        e.feed([switch(2.01, 2), switch(2.11, 2, 'possess'), switch(2.15, 1)])
        self.assertEqual((e.view().current, e.view().lap), ('A3 A4', 1))

    def test_gap_discards_entity_and_request_without_a_false_warning(self):
        e = guide('1 A×3\n2 E')
        e.feed([cast(1, '普攻1', requested=True)])
        e.feed([end(2, 1), dict(k='skill', t=3, w=101, id=11, n='普攻1', how='in')], gap=True)
        e.press('A', 4)
        e.press('2', 5)
        self.assertEqual(e.view().warning, '')
        self.assertIn('待确认', e.view().status)
        self.assertEqual(e._past[0].count, 0)
        self.assertEqual(e._past[0].state, 'skipped')

    def test_rejection_is_local_and_targeted(self):
        e = guide('1 E R')
        e.press('E', 1)
        e.feed([cast(1.01, '技能1', requested=True), cast(1.02, '技能1', k='rej', skill_id=11, t0=1.01),
                cast(1.03, '技能1', 2, k='rej', t0=1.01)])
        self.assertEqual(e.view().current, 'R')
        e.feed([cast(1.04, '技能1', k='rej', t0=1.01)])
        self.assertEqual(e.view().current, 'E')
        self.assertTrue(e.view().warning)
        e.press('E', 2)
        e.feed([cast(2.01, '技能1')])
        self.assertEqual(e.view().current, 'R')
        self.assertEqual(e.view().warning, '')

    def test_late_rejection_after_confirmed_switch_does_not_rewind(self):
        e = guide('1 E\n2 Q')
        e.press('E', 1)
        e.press('2', 1.2)
        e.feed([switch(1.21, 2), cast(1.01, '共鸣技能', requested=True),
                cast(1.03, '共鸣技能', k='rej', t0=1.01)])
        self.assertEqual((e.view().slot, e.view().current), (2, 'Q'))
        self.assertTrue(e.view().warning)

    def test_hud_then_log_on_single_skill_loop(self):
        e = guide('1 E')
        e.observe(1, 0)
        e.press('E', 1)
        e.press('E', 1.05, False)
        e.press('E', 1.1)
        e.observe(1, 1.2, frozenset('E'))
        self.assertIn('已确认 E', e.view().status)
        e.feed([cast(1.11, '共鸣技能'), cast(1.12, '共鸣技能', k='rej')])
        self.assertEqual(e.view().lap, 2)
        e.press('E', 2)
        e.observe(1, 2.1, frozenset('E'))
        self.assertIn('待确认', e.view().status)
        e.feed([cast(2.1, '共鸣技能')])
        self.assertEqual(e.view().lap, 3)

    def test_retry_and_repeated_same_key(self):
        e = guide('1 Q Q R')
        e.press('Q', 1)
        e.press('Q', 1.1)
        e.feed([cast(1.01, '召唤幻象', k='rej'), cast(1.11, '召唤幻象')])
        self.assertEqual(e.view().current, 'Q')
        self.assertEqual(e.view().warning, '')
        e.press('Q', 1.3)
        e.feed([cast(1.31, '召唤幻象')])
        self.assertEqual(e.view().current, 'R')

    def test_previous_press_cannot_reject_the_next_same_key(self):
        e = guide('1 E E Q')
        e.observe(1, 0)
        e.press('E', 1)
        e.observe(1, 1.2, frozenset('E'))
        e.press('E', 1.4)
        e.feed([cast(1.39, '共鸣技能', k='rej'), cast(1.41, '共鸣技能', 2, k='rej')])
        self.assertEqual(e.view().current, 'Q')
        self.assertIn('待确认', e.view().status)
        e.feed([cast(1.42, '共鸣技能', k='rej')])
        self.assertEqual(e.view().current, 'E')

    def test_switch_needs_actual_execution_or_input(self):
        e = guide('1 E\n2 Q R')
        e.press('E', 1)
        e.feed([switch(1.1, 2, 'swap')])
        self.assertEqual(e.view().current, '切 2 号位')
        e.feed([switch(1.15, 2), switch(1.2, 2, 'possess')])
        self.assertEqual(e.view().current, 'Q')
        e.feed([cast(1.3, '召唤幻象', 2)])
        self.assertEqual(e.view().current, 'Q')

    def test_old_frame_after_fast_switch_and_key(self):
        e = guide('1 A1 A2\n2 E\n1 A3 A4')
        e.observe(1, 0)
        e.press('2', 1)
        e.press('E', 1.05)
        e.observe(1, 1.1)
        self.assertEqual((e.view().slot, e.view().current), (2, '切 1 号位'))
        e.observe(1, 2.0)
        self.assertEqual((e.view().slot, e.view().current), (1, '切 2 号位'))
        self.assertTrue(e.view().warning)

    def test_conflict_only_stops_if_sustained(self):
        e = guide('1 Q\n2 E')
        e.observe(3, 1)
        e.observe(None, 2)
        self.assertFalse(e.view().stopped)
        e.observe(1, 2.5)
        self.assertEqual(e.view().warning, '')
        e.observe(3, 3)
        e.observe(3, 5)
        self.assertTrue(e.view().stopped)
        e.press('Q', 6)
        self.assertEqual(e.view().current, 'Q')
