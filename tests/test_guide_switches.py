"""Offline switch traces. Event time and delivery order intentionally differ."""
import unittest

from src.coco.guide.engine import Engine
from src.coco.guide.model import parse


def guide(turns='1 Q\n2 E\n1 E\n2 R'):
    engine = Engine(parse('[循环 A]\n' + turns))
    engine.observe(1, .9)
    return engine


def possess(slot, at):
    return dict(k='possess', slot=slot, t=at)


class GuideSwitchTest(unittest.TestCase):
    def test_prefer_hud_for_100ms_without_postponing_input(self):
        e = guide()
        e.press('2', 1)
        e.prefer_image(1)
        self.assertEqual((e.view().slot, e.view().current), (2, 'E'))
        e.feed([possess(2, 1.01)])
        e.flush_switches(1.05)
        self.assertEqual(e.view().feedback_id, 0)
        e.observe_slot(2, 1.06)
        confirmed = e.view()
        self.assertEqual((confirmed.feedback_id, confirmed.feedback), (1, 'success'))
        e.flush_switches(1.14)
        e.feed([possess(2, 1.02)])
        self.assertEqual(e.view(), confirmed)

    def test_log_fallback_does_not_wait_for_the_last_retry_or_invent_failure(self):
        e = guide()
        e.press('2', 1)
        e.prefer_image(1)
        e.flush_switches(1.15)
        self.assertEqual((e.view().feedback_id, e.view().warning), (0, ''))
        e.feed([possess(2, 1.04)])
        e.press('2', 1.16)
        e.prefer_image(1.16)
        e.flush_switches(1.17)
        self.assertEqual((e.view().slot, e.view().feedback), (2, 'success'))

    def test_intermediate_slot_can_be_proved_by_image_or_deferred_log(self):
        for kind in ('image', 'log'):
            with self.subTest(kind=kind):
                e = guide()
                e.press('2', 1)
                e.prefer_image(1)
                if kind == 'log':
                    e.feed([possess(2, 1.01)])
                e.press('E', 1.02)
                e.press('1', 1.05)
                e.prefer_image(1.05)
                if kind == 'image':
                    e.observe_slot(2, 1.06)
                e.observe_slot(1, 1.09)
                e.flush_switches(1.2)
                v = e.view()
                self.assertEqual((v.slot, v.step_id, v.feedback_id, v.feedback), (1, 4, 1, 'success'))

    def test_rapid_dodge_jump_and_interact_do_not_consume_a_full_loop(self):
        for key in ('闪', '跳', 'F'):
            e = guide('1 ' + key)
            for n in range(80):
                e.press(key, 1 + n * .06)
                e.press(key, 1.02 + n * .06, False)
            self.assertEqual(e.view().step_id, 1)
            e.press(key, 6.3)
            self.assertEqual(e.view().step_id, 2)
            e = guide(f'1 {key} A1 A2 {key} E')
            for n in range(80):
                e.press(key, 1 + n * .06)
            self.assertEqual(e.view().current, 'A1 A2')
            e.press('A', 6)
            e.press(key, 6.05)
            self.assertEqual(e.view().current, 'E')

    def test_number_keys_alone_cannot_skip_a_fresh_visit(self):
        e = guide()
        e.press('2', 1)
        self.assertEqual((e.view().slot, e.view().current), (2, 'E'))
        for key, at in [('2', 1.03), ('1', 1.07), ('2', 1.1)]:
            e.press(key, at)
            self.assertEqual(e.view().step_id, 2)
        e.observe(2, 1.2)
        e.press('1', 1.25)
        self.assertEqual((e.view().slot, e.view().step_id), (2, 2))

    def test_attack_started_can_switch_without_waiting_for_log(self):
        e = guide('1 Q\n2 A1 A2\n1 R')
        e.press('2', 1)
        e.press('A', 1.03)
        e.press('1', 1.07)
        self.assertEqual((e.view().slot, e.view().current), (1, 'R'))
        self.assertEqual(e.view().feedback_id, 0)

    def test_fast_2e1e2_with_one_late_batch(self):
        e = guide()
        for key, at in [('2', 1), ('E', 1.03), ('1', 1.1), ('E', 1.13), ('2', 1.2)]:
            e.press(key, at)
        self.assertEqual((e.view().slot, e.view().step_id, e.view().current), (2, 6, 'R'))
        e.feed([possess(2, 1.01), dict(k='skill', t=1.04, n='E', how='in', id=10, w=102, slot=2),
                possess(1, 1.11), dict(k='skill', t=1.14, n='E', how='in', id=10, w=101, slot=1),
                possess(2, 1.21)])
        v = e.view()
        self.assertEqual((v.step_id, v.feedback_id, v.feedback, v.warning), (6, 1, 'success', ''))

    def test_same_number_retries_extend_failure_grace(self):
        e = guide()
        for t in (1, 1.2, 1.4, 1.6):
            e.press('2', t)
            e.observe(1, t + .04)
        e.observe(1, 1.66)  # 660 ms from the first press, only 60 ms from the last.
        self.assertEqual((e.view().slot, e.view().step_id, e.view().warning), (2, 2, ''))
        e.observe(1, 2.27)
        self.assertEqual((e.view().step_id, e.view().feedback), (1, 'error'))

    def test_failure_needs_two_frames_after_the_press(self):
        e = guide()
        e.press('2', 1)
        e.press('E', 1.04)
        e.observe(1, 1.68)
        self.assertEqual((e.view().step_id, e.view().warning), (3, ''))
        e.observe(1, 1.8)
        self.assertEqual((e.view().slot, e.view().step_id, e.view().feedback), (1, 1, 'error'))
        e.press('2', 1.9)
        self.assertEqual((e.view().slot, e.view().current, e.view().warning), (2, 'E', ''))

    def test_older_evidence_cannot_switch_after_a_newer_confirmation(self):
        for late in ('log', 'frame'):
            with self.subTest(late=late):
                e = guide()
                e.press('2', 1)
                e.press('E', 1.04)
                if late == 'log':
                    e.observe(2, 1.33)
                    e.feed([possess(1, 1.18)])
                else:
                    e.feed([possess(2, 1.72)])
                    e.observe(1, 1.68)
                self.assertEqual((e.view().slot, e.view().step_id, e.view().warning), (2, 3, ''))

    def test_late_possession_cannot_undo_a_failed_switch(self):
        e = guide()
        e.press('2', 1)
        e.observe(1, 1.04)
        e.observe(1, 1.68)
        self.assertEqual((e.view().step_id, e.view().feedback), (1, 'error'))
        before = e.view()
        e.feed([possess(2, 1.35)])
        self.assertEqual(e.view(), before)

    def test_departing_character_cannot_fake_another_switch(self):
        e = guide()
        e.press('2', 1)
        e.press('E', 1.06)
        before = e.view()
        e.feed([possess(1, 1.25)])
        self.assertEqual(e.view(), before)
        e.observe_slot(2, 1.28)
        e.observe_slot(1, 2.1)  # one contradictory image
        self.assertEqual(e.view(), before)
        e.observe_slot(2, 2.12)
        self.assertEqual(e.view(), before)

    def test_unchanged_hud_does_not_confirm_an_unseen_round_trip(self):
        e = guide()
        e.press('2', 1)
        e.press('E', 1.03)
        e.press('1', 1.1)
        e.observe(1, 1.14)
        self.assertEqual((e.view().slot, e.view().step_id, e.view().feedback_id), (1, 4, 0))

    def test_first_visit_log_cannot_confirm_second_switch_to_same_slot(self):
        e = guide()
        e.press('2', 1)
        e.observe(2, 1.01)
        e.press('E', 1.03)
        e.press('1', 1.1)
        e.observe(1, 1.12)
        e.press('E', 1.14)
        e.press('2', 1.2)
        before = e.view()
        e.feed([possess(2, 1.04)])
        self.assertEqual(e.view(), before)
        e.observe(1, 1.25)
        e.observe(1, 1.9)
        self.assertEqual((e.view().slot, e.view().step_id, e.view().feedback), (1, 5, 'error'))
