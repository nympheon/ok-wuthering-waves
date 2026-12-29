"""Regression scenarios for live, read-only Client.log attribution and publication."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ok import og
from src.coco import gamelog_hub as hub
from src.coco.recorder import diagnostics, timing
from src.task.BaseWWTask import BaseWWTask


class StateTest(unittest.TestCase):
    def setUp(self):
        self.s = hub.LiveCombatState()
        self.now = time.time()
        self.players = {1: dict(kind='Player', bp='Anna'), 2: dict(kind='Player', bp='Daniya')}
        self.s.apply([], self.now, self.players, time.monotonic())

    def emit(self, kind, delta=0, **fields):
        self.s.apply([dict(k=kind, t=self.now + delta, **fields)], self.now, {}, time.monotonic())

    def test_request_cannot_revive_or_replace_actual_cast(self):
        self.emit('skill', -0.3, w=1, id=1)
        self.emit('pdead', -0.2, w=1)
        self.emit('skill', -0.1, w=1, id=2, requested=True)
        self.emit('rej', -0.08, t0=self.now - 0.1, w=1, id=2)
        self.assertEqual(self.s.last_skill_cast[2], 1)
        self.assertEqual(self.s.last_skill_request[2], 2)
        self.assertTrue(self.s.char_is_dead('Anna'))
        self.emit('skill', w=1, id=3)
        self.assertFalse(self.s.char_is_dead('Anna'))

    def test_disable_and_source_guards_before_open(self):
        basic = {hub.FUSION_ENABLED_KEY: False}
        manager = SimpleNamespace(get_preferred_device=lambda: {'device': 'windows'}, uses_child_session=lambda: False)
        window = SimpleNamespace(hwnd=45, is_child_session=False)
        executor = SimpleNamespace(basic_options=basic, device_manager=manager,
                                   interaction=SimpleNamespace(hwnd_window=window))
        task = BaseWWTask.__new__(BaseWWTask)
        task._executor = executor
        with patch.object(og, 'executor', executor), patch.object(hub, 'get_gamelog_hub') as start:
            self.assertFalse(hub.is_live_fusion_enabled())
            self.assertIsNone(task.log_state())
            basic[hub.FUSION_ENABLED_KEY] = True
            self.assertTrue(hub.is_live_fusion_enabled())
            window.is_child_session = True
            self.assertIsNone(task.log_state())
            window.is_child_session = False
            manager.get_preferred_device = lambda: {'device': 'browser'}
            self.assertIsNone(task.log_state())
            start.assert_not_called()
            manager.get_preferred_device = lambda: {'device': 'windows'}
            start.return_value = SimpleNamespace(running=True, snapshot=self.s.copy_snapshot)
            self.assertTrue(task.log_state().is_fresh())
            with patch.object(hub, '_HUB_SINGLETON', SimpleNamespace(running=True, _source=(45, None))):
                window.hwnd = 46
                self.assertIsNone(task.log_state())
                window.hwnd = 45
                self.assertTrue(task.log_state().is_fresh())

    def test_control_checks_freshness_once_and_observes_even_expired_snapshots(self):
        task = BaseWWTask.__new__(BaseWWTask)
        clock = SimpleNamespace(time=lambda: 1000, monotonic=lambda: 100)
        for age, limit, accepted in ((0.5, 0.5, True), (0.6, 0.5, False), (3.5, 10, True), (3.6, 10, False)):
            with self.subTest(age=age, limit=limit), patch.object(hub, 'time', clock):
                snap = self.s.copy_snapshot()
                snap.last_log_wall = 1000 - age
                snap.last_chunk_mono = 100 - age
                self.assertIs(snap.for_control(), snap if age <= 3.5 else None)
                task._gamelog_hub = SimpleNamespace(snapshot=Mock(return_value=snap))
                with patch.object(snap, 'is_fresh', wraps=snap.is_fresh) as fresh, \
                        patch('src.task.BaseWWTask.observe_log_state') as observe:
                    self.assertIs(task.log_state(max_age=limit), snap if accepted else None)
                    observe.assert_called_once_with(task, snap)
                    fresh.assert_called_once()

    def test_unrelated_activity_does_not_renew_state_or_pair_two_actors(self):
        self.emit('ui', -90, n='LoadingView')
        self.emit('stop', -90, w=1, x='u')
        self.emit('brk', -60, w=8)
        self.emit('area', enter=2)
        snap = self.s.copy_snapshot().for_control()
        self.assertFalse(snap.loading or snap.in_liberation or snap.break_active)
        self.emit('stop_end', w=2, x='u', t0=None)
        self.assertEqual(self.s.last_liberation_duration, 0)

    def test_stale_end_does_not_cancel_new_action(self):
        self.emit('stop', -.4, w=1, x='u')
        self.emit('stop', -.15, w=1, x='u')
        self.emit('stop_end', -.1, w=1, x='u', t0=self.now-.4)
        self.assertTrue(self.s.in_liberation)
        self.emit('stop_end', w=1, x='u', t0=self.now-.15)
        self.assertAlmostEqual(self.s.last_liberation_duration, .15, places=4)
        self.emit('brk', -.2, w=800)
        self.emit('brk_end', -.3, w=800)
        self.emit('brk_end', -.1, w=801)
        self.assertTrue(self.s.break_active)

    def test_consumption_out_of_order_and_other_char(self):
        self.emit('use', -.12, w=1)
        self.emit('con', -.2, w=1)
        self.assertIsNone(self.s.recent_event('con', self.now-1, char='Anna'))
        self.assertFalse(self.s.char_concerto_full('Anna'))
        self.emit('con', -.08, w=1)
        self.emit('use', -.03, w=2)
        self.assertTrue(self.s.char_concerto_full('Anna'))
        self.emit('use', w=1)
        self.assertFalse(self.s.char_concerto_full('Anna'))

    def test_unknown_swap_or_superseding_possess_invalidates_old_identity(self):
        self.emit('possess', -.02, bp='Daniya')
        self.emit('swap_exec', -.01, w=999)
        self.assertFalse(self.s.active_bp)
        self.assertIsNone(self.s.recent_event('possess', self.now-.1, char='Denia'))
        self.emit('swap_exec', w=1)
        self.emit('possess', -.015, bp='Daniya')
        self.assertTrue(self.s.recent_event('swap_exec', self.now-.1, char='Anna'))
        self.assertFalse(self.s.recent_event('possess', self.now-.1, char='Denia'))

    def test_same_actor_recovered_or_replaced(self):
        self.emit('pdead', -.3, w=1)
        self.assertTrue(self.s.char_is_dead('Anna'))
        self.emit('possess', -.1, bp='Anna')
        self.emit('pdead', -.25, w=1)
        self.assertFalse(self.s.char_is_dead('Anna'))
        self.emit('pos', w=1, new='Ground')
        snap = self.s.copy_snapshot()
        new = {1: dict(kind='Player', bp='Lily'), 3: dict(kind='Player', bp='NewHero')}
        self.s.apply([], self.now, new, time.monotonic())
        new[1]['bp'] = 'changed'
        self.assertEqual(self.s.actors[1]['bp'], 'Lily')
        self.assertIsNone(self.s.char_is_airborne('Lily'))
        self.assertEqual(snap.eid_to_bp[1], 'Anna')
        self.assertNotIn(3, snap.eid_to_bp)
        self.assertFalse(snap.char_is_airborne('Anna'))
        with self.assertRaises(TypeError):
            snap.history[-1]['w'] = 33

    def test_history_is_bounded_and_records_both_edges(self):
        events = [dict(k='skill', t=self.now, w=1, id=i) for i in range(2000)]
        events.extend([dict(k='stop', t=self.now, w=1, x='u'),
                       dict(k='stop_end', t=self.now+1, w=1, x='u', t0=self.now)])
        self.s.apply(events, self.now, {}, time.monotonic())
        snap = self.s.copy_snapshot()
        self.assertLessEqual(len(snap.history), hub.HISTORY_LIMIT)
        self.assertEqual([e['k'] for e in snap.history[-2:]], ['stop', 'stop_end'])
        self.assertFalse(snap.in_liberation)
        self.assertEqual(snap.last_liberation_duration, 1.)
        self.s.apply([], self.now, {}, time.monotonic()+hub.HISTORY_SECONDS+1)
        self.assertFalse(self.s.history)

    def test_alias_votes_cannot_use_known_or_ambiguous_evidence(self):
        learner = hub._SwitchAliases()
        for start in range(10, 18):
            learner.observe(start, start+.3, 'denia', {'anna', 'denia'})
            match = dict(t=start+.1, k='possess', bp='Anna' if start % 2 else 'NewHero')
            learner.update([match] * (1 if start % 2 else 2), start+1.3)
        self.assertFalse(learner.aliases)

    def test_lines_only_pre_roll_and_gap_do_not_mix_queues(self):
        h = hub.GameLogHub()
        h._clock_shift = 3600
        h._folder = 'local'
        h._publish([], 1, [('1', 'BaseSkillComponent.test'), ('1', 'NotifyInFight: True')])
        replay = h.subscribe(include_lines=True, include_events=False, replay_only=True, maxlen=2)
        bar = h.subscribe()
        h._publish([dict(k='skill')], 2, [('2', 'BaseSkillComponent.test')])
        self.assertEqual(replay.coverage_start, 1)
        self.assertEqual(replay.coverage_end, 2)
        self.assertEqual(replay.source_shift, 3600)
        self.assertEqual(replay.source_folder, 'local')
        self.assertEqual(len(replay.drain_lines()), 2)
        self.assertFalse(replay.drain()[0])
        h._reset_session()
        self.assertTrue(replay.gap)
        self.assertEqual(bar.drain(with_gap=True), ([], None, True))
        self.assertFalse(bar.drain(with_gap=True)[2])

    def test_stop_timeout_never_starts_second_worker(self):
        with tempfile.TemporaryDirectory() as d:
            entered, released = threading.Event(), threading.Event()
            h = hub.GameLogHub(d)
            def slow_open():
                entered.set()
                released.wait(3)
                return None
            h._resolve_folder = slow_open
            try:
                h.start()
                self.assertTrue(entered.wait(2))
                old = h._thread
                with patch.object(old, 'join'):
                    self.assertFalse(h.stop())
                self.assertFalse(h.start())
                self.assertIs(h._thread, old)
                self.assertTrue(h._stop.is_set())
            finally:
                released.set()
                self.assertTrue(h.stop())

    def test_future_timestamp_cannot_poison_following_batch(self):
        from src.coco.recorder.gamelog import epoch_stamp
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'Client.log'
            path.write_bytes((f'[{epoch_stamp(self.now+3600)}] [C#] NotifyInFight: False\n'
                              f'[{epoch_stamp(self.now)}] [C#] NotifyInFight: True\n').encode())
            h = hub.GameLogHub(d)
            try:
                h.start()
                deadline = time.monotonic()+2
                while not h.snapshot().is_fresh() and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(h.snapshot().in_fight)
            finally:
                h.stop()


class SignalTimingTest(unittest.TestCase):
    def test_concerto_pairs_only_one_matching_actor_in_the_current_wait(self):
        # The wait begins at 10.0, the HUD confirms at 10.12, the next poll is at 10.15.
        def compare(*events, actor='Anna'):
            with patch.object(timing, 'time') as wall, patch.object(timing, 'monotonic') as mono:
                mono.return_value = 10.0
                stats = timing.CombatTiming()
                mono.return_value, wall.return_value = 10.12, 1010.12
                stats.log_visual('concerto', 1010.0, actor)
                mono.return_value, wall.return_value = 10.15, 1010.15
                history = [dict(k='con', bp=bp, t=1000+t, seen=seen, published=seen)
                           for bp, t, seen in events]
                stats.log_events(SimpleNamespace(history=history, aliases={}))
                return stats.summary()

        anna, denia = ('Anna', 10.06, 10.14), ('Daniya', 10.04, 10.14)
        result = compare(denia, anna)
        self.assertEqual(result['ms']['log/concerto/late']['mean'], 30)
        self.assertEqual(compare(denia)['counts']['log/concerto/conflict'], 1)
        for result in (compare(), compare(anna, anna), compare(anna, actor=None),
                       compare(('Anna', 9.9, 10.14)), compare(('Anna', 9.8, 9.9))):
            self.assertEqual(result['counts']['log/concerto/unpaired'], 1)
            self.assertNotIn('log/concerto/lead', result['ms'])
            self.assertNotIn('log/concerto/late', result['ms'])

    def test_independent_late_assisted_conflict_and_previous_battle(self):
        state = hub.LiveCombatState()
        with patch.object(timing, 'time') as wall, patch.object(timing, 'monotonic') as mono:
            def tick(t):
                mono.return_value = t
                wall.return_value = t + 1000
            def message(t, observed, bp='Anna'):
                tick(observed)
                state.apply([dict(k='possess', t=t+1000, bp=bp)], t+1000, {}, observed)
                stats.log_events(state.copy_snapshot())
            tick(10)
            stats = timing.CombatTiming()
            message(9, 9.2)
            tick(10.1)
            stats.log_visual('switch', 1010, 'Anna')
            message(10.05, 10.5)
            message(11.05, 11.07)
            tick(11.1)
            stats.log_visual('switch', 1011, 'Anna')
            message(12.05, 12.06)
            stats.log_used('switch', 1012.05)
            tick(12.2)
            stats.log_visual('switch', 1012, 'Anna')
            message(13.05, 13.06, 'Lily')
            tick(13.2)
            stats.log_visual('switch', 1013, 'Anna')
        result = stats.summary()
        self.assertEqual(result['counts']['log/switch/assisted'], 1)
        self.assertEqual(result['counts']['log/switch/conflict'], 1)
        self.assertEqual(result['ms']['log/switch/read']['count'], 4)
        self.assertEqual(result['ms']['log/switch/late']['mean'], 400)
        self.assertEqual(result['ms']['log/switch/lead']['mean'], 30)
        self.assertTrue(any('switch' in row[0] for row in diagnostics.timing_rows(result, str)))
        self.assertIn(('Client.log · Character switch · Log ahead (%)', '50.0'),
                      list(diagnostics.counter_rows(result, str)))


class OverlaySignalTest(unittest.TestCase):
    def test_location_hint_crosses_existing_message_boundary_and_expires(self):
        from src.coco.mapoverlay.app import Overlay
        from src.coco.mapoverlay.worker import Worker
        from src.coco.mapoverlay.host import MapOverlay
        worker = Worker.__new__(Worker)
        worker._wake = threading.Event()
        worker._layer_at = 42.
        worker._last_location = None
        overlay = SimpleNamespace(worker=worker)
        source = SimpleNamespace(running=True, _leaving=False, _last_location=None, _send=Mock())
        state = hub.LiveCombatState()
        state.apply([dict(k='area', enter=9, t=time.time())], time.time(), {}, time.monotonic())
        h = SimpleNamespace(snapshot=state.copy_snapshot, running=True)
        with patch.object(hub, 'get_gamelog_hub', return_value=h), patch.object(hub, 'local_log_allowed', return_value=True), \
                patch.object(hub, 'is_live_fusion_enabled', return_value=True):
            MapOverlay._send_location(source)
            MapOverlay._send_location(source)
        source._send.assert_called_once()
        Overlay._hear(overlay, source._send.call_args.kwargs)
        worker._check_location()
        self.assertEqual(worker._layer_at, 0)
        worker._layer_at = 42
        worker.location_hint([1, 8, False], time.monotonic()-1)
        worker._check_location()
        self.assertEqual(worker._layer_at, 42)
