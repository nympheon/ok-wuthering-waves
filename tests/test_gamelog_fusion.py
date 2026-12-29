"""Consumer decisions with synthetic Client.log events and independent HUD readings."""
import time
import unittest
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from src.coco.endgame.MatrixTask import MatrixTask
from src.coco.gamelog_hub import LiveCombatState
from src.coco.macro_export import inline_macrokit
from src.coco.macrokit import MacroKit
from src.coco.recorder import timing
from src.task.BaseCombatTask import BaseCombatTask
from src.task.DomainTask import DomainTask
from src.task.MergeEchoTask import MergeEchoTask
from src.task.echo_hunt import EchoHunt


class FusionTest(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.state = LiveCombatState()
        self.state.apply([], self.now, {
            1: dict(kind='Player', bp='Anna'),
            2: dict(kind='Player', bp='Daniya'),
        }, time.monotonic())
        self.hub = SimpleNamespace(snapshot=self.state.copy_snapshot, set_combat_active=Mock())
        self.task = self.make_task()
        self.source, self.target = self.task.chars

    def make_task(self, cls=BaseCombatTask):
        task = cls.__new__(cls)
        task._executor = SimpleNamespace(next_frame=Mock(), _last_frame_time=1)
        task.logger = Mock()
        task._gamelog_hub = self.hub
        task.combat_start = self.now - 3
        task._in_combat = True
        task._in_liberation = False
        task.chars = [SimpleNamespace(name='Anna', index=0, is_current_char=True),
                      SimpleNamespace(name='Denia', index=1, is_current_char=False)]
        task.in_team = Mock(return_value=(True, 0, 2))
        task.next_frame = Mock()
        task.sleep = Mock()
        task.send_key = Mock()
        return task

    def emit(self, kind, when=None, **fields):
        t = time.time() if when is None else when
        self.state.apply([dict(k=kind, t=t, **fields)], time.time(), {}, time.monotonic())

    def test_monthly_card_never_enters_scheduled_wait_for_a_log_hint(self):
        task = self.make_task(MergeEchoTask)
        task._in_combat = False
        task.next_monthly_card_start = 0
        task.wait_until = Mock()
        task.handle_monthly_card = Mock(return_value=False)
        self.emit('ui', n='MonthCardRewardView')
        task.monthly_card_config = {'Check Monthly Card': False}
        task.check_for_monthly_card()
        task.handle_monthly_card.assert_not_called()
        task.monthly_card_config['Check Monthly Card'] = True
        task.check_for_monthly_card()
        task.check_for_monthly_card()
        task.handle_monthly_card.assert_called_once()
        task.wait_until.assert_not_called()

    def test_loading_hint_never_blocks_world_or_sends_escape(self):
        task = self.task
        self.emit('ui', n='LoadingView')
        task.in_team_and_world = Mock(return_value=True)
        task.back = Mock()
        task.wait_until = lambda read, **kw: read() or kw['post_action']()
        self.assertTrue(task.wait_in_team_and_world(esc=True))
        task.sleep.assert_called_once_with(0.5)
        task.back.assert_not_called()

    def test_recent_actions_require_their_own_character_and_time(self):
        self.emit('stop', self.now - .5, w=1, x='u')
        self.assertFalse(self.task.log_liberation_active(since=self.now - .6, char=self.source))
        self.emit('stop', w=1, x='u')
        self.assertFalse(self.task.log_liberation_active(since=self.now, char=self.target))
        self.assertTrue(self.task.log_liberation_active(since=self.now, char=self.source))
        self.task.in_team.return_value = (True, 1, 2)
        self.assertFalse(self.task.log_liberation_active(since=self.now, char=self.source))
        self.emit('rej', w=1, n='声骸技能', why='CD', id=5)
        self.task.has_cd = Mock(return_value=True)
        self.assertFalse(self.task.log_skill_on_cd(self.now, char=self.source))
        self.task.has_cd.assert_not_called()
        self.emit('rej', w=1, n='共鸣技能', why='CD', id=7)
        self.assertTrue(self.task.log_skill_on_cd(self.now, char=self.source))
        self.task.has_cd.assert_called_once_with('resonance', 0)

    def test_previously_seen_break_cannot_press_f_over_a_pickup(self):
        task = self.task
        task.can_break = False
        task.last_break_check_time = self.now
        task.find_one = Mock(return_value=None)
        task._has_f_break_prompt = Mock(side_effect=[True, False])
        task.click = Mock()
        self.emit('brk', w=100)
        self.assertTrue(task.check_f_break())
        task.f_break()
        task.send_key.assert_not_called()

    def test_action_window_rejects_a_slow_switch_even_with_a_fresh_batch(self):
        self.task.in_team.return_value = (True, 1, 1)
        for delay, used in ((.5, False), (.2, True), (.05, True)):
            with self.subTest(delay=delay):
                self.emit('possess', self.now - delay, bp='Daniya')
                self.assertEqual(self.task.log_switch_arrived(self.target, self.now - .6), used)

    def test_no_pre_key_switch_or_learning_from_a_log_confirmation(self):
        task = self.task
        target, source = self.target, self.source
        source.char_type = target.char_type = 'test'
        source.is_sub_dps = False
        source.last_switch_time = self.now
        source.f_break = source.switch_out = Mock()
        target.intro_motion_freeze_duration = .1
        target.wait_switch = Mock(return_value=False)
        task.check_combat = task.update_lib_portrait_icon = task.click = Mock()
        task._record_switch_chain = task.add_freeze_duration = Mock()
        task._choose_switch_target = Mock(return_value=target)
        task.log_visual_switch = Mock()
        task.in_team.side_effect = [(True, 0, 2), (True, 0, 2), (True, 1, 1)]
        self.emit('possess', self.now - .01, bp='Daniya')
        task.send_key.side_effect = lambda key: self.emit('possess', bp='Daniya')
        task.switch_next_char(source, free_intro=True)
        task.send_key.assert_called_once_with(2)
        task.next_frame.assert_called_once()
        task.log_visual_switch.assert_not_called()
        self.assertTrue(target.is_current_char)

    def test_macro_never_preinputs_r_when_the_original_slot_is_visible(self):
        holder = MacroKit()
        holder.cur = self.source
        holder.task = self.task
        holder.SWITCH_TIME_OUT = 1
        holder.SWITCH_KEY_INTERVAL = holder.SWITCH_KEY_DOWN_TIME = holder.R_PREINPUT_MIN_LAG = 0
        holder.UNTRUSTED_CONFIRM = 2
        holder.macro_mark = holder.handoff = holder.logger = Mock()
        self.task.log_switch_arrived = Mock(return_value=True)
        self.task.log_visual_switch = Mock()
        self.target.send_liberation_key = Mock()
        holder._read_team_hud = Mock(side_effect=[(True, 0, 2), (True, 0, 2), (True, 1, 2)])
        self.assertTrue(holder.switch_into_lib(self.target))
        self.target.send_liberation_key.assert_not_called()
        self.task.log_switch_arrived.assert_not_called()
        self.task.log_visual_switch.assert_called_once()

    def _check_concerto_waits(self, macro):
        macro.hud_ok = Mock(return_value=True)
        macro.macro_mark = Mock()
        macro.CON_SAMPLE_MAX = 4
        macro.CON_ENOUGH = .99
        macro.CON_POLL = .1
        for wait, options in ((macro.wait_con_full, dict(poke=False)), (macro.con_wait, dict(poke_after=2))):
            for required, frames in ((2, 4), (1, 1)):
                with self.subTest(method=wait.__name__, required=required):
                    macro.CON_FULL_CONFIRM = required
                    macro.task.next_frame = Mock()
                    macro.con_now = Mock(side_effect=[1, .5, 1, 1])
                    macro.macro_wait = Mock()
                    self.assertTrue(wait('Anna', 1, 'test', **options))
                    self.assertEqual(macro.task.next_frame.call_count, frames)
                    self.assertEqual(macro.con_now.call_count, frames)
                    self.assertEqual(macro.macro_wait.call_count, frames - 1)

    def test_full_log_signal_cannot_replace_consecutive_concerto_frames(self):
        macro = MacroKit()
        macro.cur = self.source
        macro.task = SimpleNamespace(LOG_FUSION_API=2, log_concerto_full=Mock(return_value=True))
        self._check_concerto_waits(macro)
        macro.task.log_concerto_full.assert_not_called()

    def test_concerto_timing_uses_first_observation_without_changing_inputs(self):
        def replay(method, enabled):
            clock = SimpleNamespace(now=10.0)
            clock.monotonic = lambda: clock.now
            clock.time = lambda: 1000 + clock.now
            with patch('src.coco.macrokit.time', clock), patch('src.coco.gamelog_hub.time', clock), \
                    patch.object(timing, 'time', clock.time), patch.object(timing, 'monotonic', clock.monotonic):
                task = self.make_task()
                stats = timing.CombatTiming() if enabled else None
                run = SimpleNamespace(task=task, scheduled_task=task, thread_id=get_ident(), timing=stats)
                task.executor.current_task = task
                task.executor._axis_recording = SimpleNamespace(run=run)
                state = LiveCombatState()
                snapshots = Mock(side_effect=state.copy_snapshot)
                hub = SimpleNamespace(snapshot=snapshots, set_combat_active=Mock())
                task._log_hub = Mock(return_value=hub)
                actions = Mock()
                frames = iter((10.1, 10.12))

                def frame():
                    clock.now = next(frames)
                    if clock.now == 10.1:
                        state.apply([dict(k='con', t=1010.06, w=1)], clock.time(),
                                    {1: dict(kind='Player', bp='Anna')}, clock.now)

                task.next_frame = actions.frame
                actions.frame.side_effect = frame
                macro = MacroKit()
                macro.task, macro.cur = task, task.chars[0]
                macro.hud_ok = lambda: True
                macro.con_now = lambda: 1.0
                macro.click, macro.tap = actions.click, actions.tap
                macro.macro_wait, macro.macro_mark = actions.wait, actions.mark
                macro.CON_SAMPLE_MAX, macro.CON_ENOUGH, macro.CON_FULL_CONFIRM = 4, .99, 2
                macro.A_INTERVAL, macro.CON_POLL = .5, .02
                self.assertTrue(getattr(macro, method)('Anna', 1, 'test'))
                hub.set_combat_active.assert_not_called()
                if enabled:
                    self.assertEqual(task._log_hub.call_args_list, [call(auto_start=False)] * 2)
                    result = stats.summary()
                    self.assertEqual(result['ms']['log/concerto/lead']['mean'], 20)
                    self.assertEqual(result['ms']['log/concerto/visual']['count'], 1)
                    self.assertNotIn('log/concerto/used', result['counts'])
                else:
                    task._log_hub.assert_not_called()
                return actions.mock_calls

        for method in ('wait_con_full', 'con_wait'):
            with self.subTest(method=method):
                self.assertEqual(replay(method, True), replay(method, False))

    def test_exported_concerto_wait_without_cur_or_without_bridge(self):
        exported = {}
        exec(inline_macrokit('from src.combat.MacroKit import MacroKit'), exported)
        macro = exported['MacroKit']()
        macro.cur = self.source
        macro.task = SimpleNamespace()
        self._check_concerto_waits(macro)
        del macro.cur
        macro.task = SimpleNamespace(LOG_FUSION_API=2, log_concerto_full=Mock(return_value=True))
        self._check_concerto_waits(macro)
        macro.task.log_concerto_full.assert_not_called()

    def test_export_does_not_pass_actor_to_the_legacy_bridge(self):
        exported = {}
        exec(inline_macrokit('from src.combat.MacroKit import MacroKit'), exported)
        macro = exported['MacroKit']()
        legacy = Mock(side_effect=lambda *, since: True)
        macro.task = SimpleNamespace(next_frame=Mock(), log_liberation_active=legacy)
        macro.hud_ok = Mock(return_value=False)
        macro.macro_mark = macro.wait_hud_up = Mock()
        macro.LIB_READ_EVERY = macro.LIB_GONE_CONFIRM = 1
        actor = Mock()
        self.assertTrue(macro.fire_lib(actor, window=1))
        self.assertTrue(macro.fire_r(actor, 'R', window=1))
        legacy.assert_not_called()
        self.assertEqual(macro.task.next_frame.call_count, 2)

    def test_single_death_does_not_restart_matrix(self):
        task = self.make_task(MatrixTask)
        task.switch_tries = {}
        task.fallen = set()
        task.died = None
        self.emit('pdead', w=1)
        self.emit('pdead', w=2)
        task.check_switches(0)
        self.assertFalse(task.fallen)
        self.assertFalse(task.restart_due())
        self.assertFalse(task.log_char_fallen(task.chars[0]))

    def test_echo_after_stream_resume_cannot_skip_dialog_or_claim_a_stale_event(self):
        for visible in ('dialog', 'combat', 'absent', None):
            task = EchoHunt()
            task._combat_resumed = Mock(return_value=False)
            task._pickup_clear = Mock(return_value=visible)
            task.send_key = Mock()
            task.wait_until = lambda read, **kw: read()
            self.emit('calabash', self.now - 1)
            task.log_state = Mock(side_effect=[None, self.state.copy_snapshot()])
            with patch('src.task.echo_hunt.prompt', return_value='absorb'):
                self.assertFalse(task.pick_echo())
            expected = [call('f'), call('esc')] if visible == 'dialog' else [call('f')]
            self.assertEqual(task.send_key.call_args_list, expected)

    def test_interaction_text_only_requests_one_new_visual_row_check(self):
        task = EchoHunt()
        task.send_key = Mock()
        task.next_frame = Mock()
        task.log_state = self.task.log_state
        self.emit('ui', n='InteractionHintView')
        self.emit('interact', text='吸收')
        with patch('src.task.echo_hunt.prompt', side_effect=['absent', 'claim', 'absent']):
            self.assertFalse(task.pick_echo())
            self.assertFalse(task.pick_echo())
        task.next_frame.assert_called_once()
        task.send_key.assert_not_called()

    def test_half_second_late_chest_event_only_advances_visible_chest(self):
        for visible, expected in ((False, 3), (True, .5)):
            task = self.make_task(DomainTask)
            task.find_treasure_icon = Mock(return_value=visible)
            task.find_f_with_text = Mock(return_value=None)
            elapsed = 0

            def sleep(seconds):
                nonlocal elapsed
                elapsed += seconds
                if elapsed == .5:
                    self.emit('dungeon_end', self.now - .5, id=1)

            task.sleep.side_effect = sleep
            with patch('src.task.DomainTask.time', SimpleNamespace(monotonic=lambda: elapsed)):
                task._wait_for_treasure(self.now - 1)
            self.assertEqual(elapsed, expected)
            task.next_frame.assert_called_once()
            task.send_key.assert_not_called()
            self.state.history.clear()

    def test_no_log_preserves_three_second_wait(self):
        task = self.make_task(DomainTask)
        self.state.last_chunk_mono = 0
        task._wait_for_treasure(self.now)
        task.sleep.assert_called_once_with(3)
        task.next_frame.assert_not_called()

    def test_relock_hint_checks_before_a_second_middle_click(self):
        task = self.task
        task.is_browser = Mock(return_value=False)
        task.middle_click = Mock(side_effect=lambda **kw: self.emit('cam', mode='LockOn') or True)
        task.target_visible = Mock(side_effect=[False, True])
        with patch('src.task.BaseWWTask.BaseTask.sleep') as settle:
            self.assertTrue(task._retry_target(time.monotonic(), 1, False))
        settle.assert_called_once_with(.2)
        task.middle_click.assert_called_once_with(interval=.45)
        self.assertEqual(task.next_frame.call_count, 2)

    def test_initial_lock_rechecks_a_timed_camera_hint_before_toggling_again(self):
        task = self.task
        task.log_info = Mock()
        task.middle_click = Mock(side_effect=lambda: self.emit('cam', mode='LockOn'))
        task.has_target = Mock(side_effect=[False, False, True])
        times = iter((100, 100, 100, 100, 100.35, 100.35))
        clock = SimpleNamespace(time=time.time, monotonic=lambda: next(times, 100.35))
        with patch('src.task.BaseCombatTask.time', clock):
            self.assertTrue(task.lock_first_target())
        task.middle_click.assert_called_once()
        self.assertEqual(task.executor.next_frame.call_count, 2)

    def test_revive_needs_fresh_popup_and_absent_team(self):
        self.task.find_one = Mock(return_value=True)
        self.emit('ui', n='ReviveView')
        state = self.task.log_state()
        self.assertFalse(self.task._revive_hint_confirmed(state, self.task.combat_start))
        self.task.in_team.return_value = (False, -1, 0)
        self.assertFalse(self.task._revive_hint_confirmed(state, self.task.combat_start))
        self.task.next_frame.assert_called_once()
        self.emit('ui', n='ReviveView')
        self.assertTrue(self.task._revive_hint_confirmed(self.task.log_state(), self.task.combat_start))

    def test_hp_zero_cannot_impersonate_a_revive_popup(self):
        self.emit('hp_zero')
        task = self.task
        task.find_one = Mock(return_value=None)
        self.assertFalse(task._revive_hint_confirmed(task.log_state(), task.combat_start))
        task.next_frame.assert_not_called()
        task.in_team.return_value = (False, -1, 0)
        self.assertFalse(task._revive_hint_confirmed(task.log_state(), task.combat_start))
        task.find_one.assert_called_once_with('revive_confirm_hcenter_vcenter', threshold=.8)
        task.send_key.assert_not_called()

    def test_noncombat_observers_cannot_disable_active_polling(self):
        task = self.task
        task.scene = Mock()
        task.log_state()
        observer = self.make_task()
        observer._in_combat = False
        observer.scene = Mock()
        observer.log_state()
        observer.do_reset_to_false()
        self.hub.set_combat_active.assert_called_once_with(True)
        task.do_reset_to_false()
        self.assertEqual(self.hub.set_combat_active.call_args_list, [call(True), call(False)])

    def test_early_settlement_does_not_override_visible_team(self):
        task = self.task
        task._result_seen = False
        task._abyss_combat_active = task.skip_combat_check = True
        task.team_hud = (self.now, 0, 0)
        task._over_looked = 0
        task.fight_over = Mock(return_value=True)
        self.emit('settle')
        task.stop_after_fight()
        task.stop_after_fight()
        task.fight_over.assert_not_called()
        task.executor.next_frame.assert_called_once()
