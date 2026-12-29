"""Tests for GameLogHub, LiveCombatState 4.0 signals, KeyBar/Recorder live streaming, and rotation."""

import os
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from src.coco import gamelog_accel, gamelog_hub
from src.coco.gamelog_hub import GameLogHub, LiveCombatState, _SwitchAliases, normalize_bp
from src.coco.keybar.bar import _HubKeyBarLog
from src.coco.recorder import gamelog as g
from src.coco.recorder.diagnostics import timing_environment
from src.coco.recorder.recording import Recorder


def _stamp(epoch):
    return g.epoch_stamp(epoch)


def _cs_line(epoch, module, body):
    return f'[{_stamp(epoch)}][120][GameThread]Sharphereal: Display: [C#][7][Info][{module}][WCL][7] {body}\r\n'


def _wait_until(pred, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.015)
    return pred()


class LiveCombatStateTest(unittest.TestCase):
    def test_4_0_signals_lifecycle(self):
        t0 = time.time() - 4.5
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as cleanup:
            log_path = Path(tmp) / g.LOG_NAME
            header = 'Log file open, [2026.12.28-18.00.00]\r\n'
            log_path.write_bytes(gamelog_accel.encrypt_bytes(header.encode('utf-8')))

            hub = GameLogHub(folder=tmp)
            hub.set_combat_active(True)
            hub.start()
            cleanup.callback(hub.stop)
            sub_kb = _HubKeyBarLog(hub, t0)
            cleanup.callback(sub_kb.close)
            sub_rec = hub.subscribe(include_lines=True)
            cleanup.callback(sub_rec.close)

            # Wait for hub to open the log
            self.assertTrue(_wait_until(lambda: hub.status()['ready']))

            def append_lines(*lines):
                blob = ''.join(lines).encode('utf-8')
                with open(log_path, 'ab') as f:
                    f.write(gamelog_accel.encrypt_bytes(blob))

            # Batch 1: enter combat, player cast, liberation start, concerto full, break active, airborne
            append_lines(
                _cs_line(t0 + 1.0, 'Battle', 'NotifyInFight: True'),
                _cs_line(t0 + 1.1, 'CombatInfo', '[Skill][EntityId:101:Player:BP_Aimisi_C_1] BaseSkillComponent.BeginSkillAsync [技能Id: 11][技能名: 普攻1][原因: PostProcessInput]'),
                _cs_line(t0 + 1.2, 'CombatInfo', '[Skill][EntityId:101:Player:BP_Aimisi_C_1] 开启大招时停'),
                _cs_line(t0 + 1.3, 'CombatInfo', '[Buff][EntityId:101:Player:BP_Aimisi_C_1] 本地移除buff [buffId: 5][原因: 协奏充能完成的变化触发]'),
                _cs_line(t0 + 1.4, 'CombatInfo', '[Skill][EntityId:900:Monster:BP_MB1Boss_C_9] 激活破弱按钮 [socket: HitCase]'),
                _cs_line(t0 + 1.5, 'CombatInfo', '[UnifiedState][EntityId:101:Player:BP_Aimisi_C_1] 设置位置状态 [old: Ground][new: Air]'),
                _cs_line(t0 + 1.6, 'Camera', '[CameraMode]CameraManager.SwitchCameraMode:切换镜头模式 [mode: LockOn]'),
            )
            self.assertTrue(_wait_until(lambda: hub.snapshot().in_liberation and hub.snapshot().break_active))
            s = hub.snapshot()
            self.assertTrue(s.is_fresh())
            self.assertTrue(s.in_fight)
            self.assertTrue(s.in_liberation)
            self.assertTrue(s.break_active)
            self.assertTrue(s.char_concerto_full('Aemeath'))
            self.assertTrue(s.char_is_airborne('Aemeath'))
            self.assertEqual(s.camera_mode, 'LockOn')

            # Batch 2 (separate chunk!): liberation end, break press, switch possess, grounded, player death
            append_lines(
                _cs_line(t0 + 3.2, 'CombatInfo', '[Skill][EntityId:101:Player:BP_Aimisi_C_1] 结束大招时停'),
                _cs_line(t0 + 3.3, 'Battle', '破弱按钮按下'),
                _cs_line(t0 + 3.4, 'CombatInfo', '[Buff][EntityId:101:Player:BP_Aimisi_C_1] 本地添加buff [buffId: 1][原因: ClearElementEnergy消耗元素能量]'),
                _cs_line(t0 + 3.4, 'SceneTeam', '执行战斗换人 [Last: 101][New: 102]'),
                _cs_line(t0 + 3.4, 'SceneTeam', '开始切换角色 [CreatureDataId: 102]'),
                _cs_line(t0 + 3.41, 'Battle', 'RoleTeam PerformPossess [roleActor: BP_Daniya_C_2][valid:: True]'),
                _cs_line(t0 + 3.5, 'CombatInfo', '[UnifiedState][EntityId:101:Player:BP_Aimisi_C_1] 设置位置状态 [old: Air][new: Ground]'),
                _cs_line(t0 + 3.6, 'Battle', '[DeathComponent]执行角色死亡逻辑 [Entity: [object WorldEntity(Id=101)][PbDataId: 1]'),
                _cs_line(t0 + 3.7, 'Battle', '[DeathComponent]执行角色死亡逻辑 [Entity: [object WorldEntity(Id=900)][PbDataId: 2]'),
            )
            self.assertTrue(_wait_until(lambda: (not hub.snapshot().in_liberation) and hub.snapshot().active_bp == 'Daniya'))
            s = hub.snapshot()
            self.assertFalse(s.in_liberation)
            self.assertAlmostEqual(s.last_liberation_duration, 2.0, places=2)
            self.assertFalse(s.break_active)
            self.assertFalse(s.char_concerto_full('Aemeath'))
            self.assertEqual(normalize_bp(s.active_bp), 'denia')
            self.assertFalse(s.char_is_airborne('Aemeath'))
            # Player 101 dead, Monster 900 NOT counted as player death!
            self.assertTrue(s.char_is_dead('Aemeath'))
            self.assertNotIn(900, s.dead_player_eids)

            # Batch 3: settlement BlockAllInputTag, MonthCard, Calabash, DungeonEnd, TeamRefresh, LoadMode, Login
            append_lines(
                _cs_line(t0 + 4.0, 'Input', '[InputDistribute]战斗结算中设置输入分发tag为 BlockAllInputTag'),
                _cs_line(t0 + 4.1, 'InstanceDungeon', '副本结束通知 [副本Id:: 2001]'),
                _cs_line(t0 + 4.2, 'UiManager', '[OpenViewAsync]请求打开界面 [界面名称: MonthCardRewardView]'),
                _cs_line(t0 + 4.3, 'UiCommon', '[RefreshTextHeight] IsSingleRow [isSingleRow: True][text: 吸收]'),
                _cs_line(t0 + 4.4, 'Calabash', '服务端推送吸收器信息'),
                _cs_line(t0 + 4.5, 'GameMode', '[LoadModeManager] UpdateLoadMode [OldLoadMode: InGame][NewLoadMode: Loading]'),
                _cs_line(t0 + 4.55, 'SceneTeam', '刷新出战编队，结束'),
            )
            self.assertTrue(_wait_until(lambda: hub.snapshot().party_refresh_seq == 1))
            s = hub.snapshot()
            self.assertTrue(s.settlement_active)
            self.assertTrue(s.month_card_open)
            self.assertEqual(s.interact_text, '吸收')
            self.assertGreater(s.last_calabash_at, t0)
            self.assertTrue(s.loading)
            self.assertEqual(s.party_refresh_seq, 1)
            # Party refresh resets fallen list
            self.assertFalse(s.char_is_dead('Aemeath'))

            # Verify KeyBar adapter received swap + skill events
            kb_events, kb_at = sub_kb.drain()
            self.assertTrue(any(e['k'] == 'skill' for e in kb_events))
            self.assertTrue(any(e['k'] == 'swap' for e in kb_events))
            self.assertIsNotNone(kb_at)

            # Verify AxisRecorder zero-disk-reread live write produces valid events.game.json
            rec_lines = sub_rec.drain_lines()
            run_dir = Path(tmp) / '20261228_180000_000000'
            run_dir.mkdir()
            ev_path = run_dir / 'events.jsonl'
            ev_path.touch()
            fake_run = SimpleNamespace(path=run_dir, wall_start=t0, ending={'t': 6.0}, error=None)
            ok = Recorder._write_live_game_events(ev_path, fake_run, rec_lines)
            self.assertTrue(ok)
            game = g.load_game_log(str(ev_path))
            self.assertIsNotNone(game)
            self.assertTrue(any(e['k'] == 'skill' for e in game.events))
            self.assertTrue(any(e['k'] == 'stop' and e.get('t2') is not None for e in game.events))

            append_lines(_cs_line(time.time(), 'Login', 'LoginProcedure-OnSdkLogin-SDK登录成功'))
            self.assertTrue(_wait_until(lambda: hub.snapshot().login_success_at > 0))
            self.assertFalse(hub.snapshot().loading)
            self.assertTrue(sub_rec.gap)

    def test_rotation_truncate_and_diagnostics_env(self):
        t0 = time.time() - 2.0
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as cleanup:
            log_path = Path(tmp) / g.LOG_NAME
            log_path.write_bytes(gamelog_accel.encrypt_bytes(
                ('Log file open, [2026.12.28-18.00.00]\r\n' + _cs_line(t0 + 0.5, 'Battle', 'NotifyInFight: True')).encode('utf-8')
            ))
            hub = GameLogHub(folder=tmp)
            hub.set_combat_active(True)
            hub.start()
            cleanup.callback(hub.stop)
            self.assertTrue(_wait_until(lambda: hub.snapshot().in_fight is True))

            # Truncate in place (20MB rotation)
            os.truncate(log_path, 0)
            time.sleep(0.06)
            with open(log_path, 'ab') as f:
                f.write(gamelog_accel.encrypt_bytes(_cs_line(t0 + 1.5, 'Battle', 'NotifyInFight: False').encode('utf-8')))
            self.assertTrue(_wait_until(lambda: hub.snapshot().in_fight is False))

            # Check timing environment formatting
            env = timing_environment({
                'runtime': {
                    'gamelog_engine': 'C-DLL (AVX2+GFNI)',
                    'gamelog_ecore': 16,
                    'gamelog_scan_us': 25.4,
                },
            }, lambda s: s)
            self.assertIn('Client.log C-DLL (AVX2+GFNI)', env)
            self.assertIn('E-Core 16', env)


class _StubHub:
    def __init__(self, state):
        self._state = state
        self.running = True
        self.combat_active = False

    def set_combat_active(self, active):
        self.combat_active = active

    def snapshot(self):
        return self._state


class FusionIntegrationTest(unittest.TestCase):
    def _fresh_state(self, **overrides):
        now_wall = time.time()
        state = LiveCombatState()
        state.last_log_wall = now_wall
        state.last_chunk_mono = time.monotonic()
        for k, v in overrides.items():
            setattr(state, k, v)
        return state

    def test_stale_yesterday_log_is_rejected(self):
        state = LiveCombatState()
        state.last_log_wall = time.time() - 3600.0
        state.last_chunk_mono = time.monotonic()
        self.assertFalse(state.is_fresh())

    def test_combat_task_fusion_and_fallback(self):
        from src.task.BaseCombatTask import BaseCombatTask, NotInCombatException

        task = BaseCombatTask.__new__(BaseCombatTask)
        task.chars = [SimpleNamespace(name='Aemeath', index=0, is_current_char=True),
                      SimpleNamespace(name='Denia', index=1, is_current_char=False)]
        task._in_combat = True
        task._abyss_combat_active = True
        task.skip_combat_check = True
        task._in_liberation = False
        task._result_seen = False
        task.combat_start = time.time() - 5.0
        task.team_hud = (time.time(), 0.0, 0.0)
        task._over_looked = 0.0
        task.can_break = False
        task.next_monthly_card_start = 0
        task._executor = SimpleNamespace(interaction=None, next_frame=mock.Mock())
        task.logger = mock.MagicMock()
        task.fight_over = mock.Mock(return_value=True)
        task.reset_to_false = mock.Mock()
        task.find_one = mock.Mock(return_value=None)
        task.get_current_con = mock.Mock(return_value=0.2)
        task.in_team = mock.Mock(return_value=(False, -1, 0))
        task._has_f_break_prompt = mock.Mock(return_value=True)
        task.handle_monthly_card = mock.Mock(return_value=True)
        task.monthly_card_config = {'Check Monthly Card': True}
        now = time.time()
        state = self._fresh_state()
        state.apply([
            dict(t=now, k='con', w=101),
            dict(t=now, k='brk', w=500),
            dict(t=now, k='ui', n='MonthCardRewardView'),
        ], now, {101: dict(kind='Player', bp='Aimisi'), 102: dict(kind='Player', bp='Daniya')}, time.monotonic())
        task._gamelog_hub = _StubHub(state)

        self.assertFalse(task.is_con_full())  # a clear contradiction wins
        task.get_current_con.return_value = .99
        self.assertTrue(task.is_con_full())
        self.assertTrue(task.check_f_break())
        task._has_f_break_prompt.assert_called_once()
        self.assertFalse(task.should_check_monthly_card())  # no long scheduled wait
        self.assertTrue(task.check_monthly_card_hint())
        self.assertFalse(task.check_monthly_card_hint())
        task.handle_monthly_card.assert_called_once()

        state.apply([dict(t=now, k='possess', bp='Daniya')], now, {}, time.monotonic())
        self.assertTrue(task.log_switch_arrived(task.chars[1], now - .1))
        state.apply([dict(t=now + .001, k='pdead', w=102)], now, {}, time.monotonic())
        self.assertTrue(task.log_char_fallen(task.chars[1]))

        state.apply([dict(t=now, k='settle')], now, {}, time.monotonic())
        with self.assertRaises(NotInCombatException):
            task.stop_after_fight()
        task.fight_over.assert_called_once()  # early OCR, not a blind stop

    def test_echo_hunt_calabash_confirmation(self):
        from src.task.echo_hunt import EchoHunt

        class _FakeEchoTask(EchoHunt):
            def __init__(self, state):
                self._state = state
                self._collecting_echo = True
                self._in_combat = False
                self.executor = None
            def log_state(self):
                return self._state
            def check_health_bar(self):
                return False
            def send_key(self, key):
                now = time.time()
                self._state.apply([dict(t=now, k='calabash')], now, {}, time.monotonic())
            def wait_until(self, cond, time_out=1.5, settle_time=0):
                return cond()
            def _pickup_clear(self):
                return 'absent'  # one clear frame plus an attributable response

        state = self._fresh_state()
        task = _FakeEchoTask(state)
        with mock.patch('src.task.echo_hunt.prompt', return_value='absorb'):
            self.assertTrue(task.pick_echo())

    def test_delayed_flush_stale_flags_never_false_trigger(self):
        from src.task.BaseCombatTask import BaseCombatTask

        task = BaseCombatTask.__new__(BaseCombatTask)
        task._executor = SimpleNamespace(interaction=None, next_frame=mock.Mock())
        now = time.time()
        # Simulate UE4 delaying flush of previous ult end / break end / old settlement by 200ms
        state = self._fresh_state(
            in_liberation=True,
            liberation_started_at=now - 3.0,
            break_active=True,
            break_at=now - 1.0,
            settlement_active=True,
            settlement_at=now - 2.0,
            concerto_full_eid=101,
            concerto_full_bp='Aimisi',
            concerto_full_at=now - 2.0,
        )
        task._gamelog_hub = _StubHub(state)
        # Fresh R press at `now` must NOT treat 3s-old liberation as newly fired
        self.assertFalse(task.log_liberation_active(since=now, char='Aemeath'))
        # Fresh check_f_break after f_break finished at `now - 0.5` must NOT re-trigger old break
        self.assertIsNone(task.log_break_active(since=now - 0.5))
        # New fight started at `now - 1.0` must NOT inherit old settlement at `now - 2.0`
        self.assertFalse(task.log_settlement_reached(since=now - 1.0))
        # Character who switched in at `now - 0.5` must NOT inherit concerto full from 2s ago
        char = SimpleNamespace(name='Aemeath', last_switch_in_time=now - 0.5)
        self.assertFalse(task.log_concerto_full(char))

    def test_liberation_settlement_keeps_in_liberation_true_for_stop_after_fight(self):
        from src.char.BaseChar import BaseChar
        from src.task.BaseCombatTask import BaseCombatTask, NotInCombatException

        task = BaseCombatTask.__new__(BaseCombatTask)
        task._executor = SimpleNamespace(interaction=None, next_frame=mock.Mock())
        task._in_combat = True
        task._abyss_combat_active = True
        task.skip_combat_check = False  # Non-macro char!
        task._in_liberation = True
        task._result_seen = False
        task.use_liberation = True
        task.combat_start = time.time() - 5.0
        task.team_hud = (time.time(), 0.0, 0.0)
        task._over_looked = 0.0
        task.fight_over = mock.Mock(return_value=True)
        task.reset_to_false = mock.Mock()
        task.in_team = mock.Mock(return_value=(False, -1, 0))
        task.next_frame = mock.Mock()
        task.send_key = mock.Mock()
        state = self._fresh_state(settlement_active=True, settlement_at=time.time())
        task._gamelog_hub = _StubHub(state)

        char = BaseChar(task, 0)
        with self.assertRaises(NotInCombatException):
            char.click_liberation()
        task.reset_to_false.assert_called_once()

    def test_bp_normalization_dynamic_learning_and_idle_decay(self):
        # Verify real 4.0 Client.log blueprints match exact EchoDesk CharFactory class names
        self.assertEqual(normalize_bp('Daniya'), 'denia')
        self.assertEqual(normalize_bp('R2T1SuisuiMd10011'), 'suisui')
        self.assertEqual(normalize_bp('MechaMd10011'), 'aemeath')
        self.assertEqual(normalize_bp('Aimisi'), 'aemeath')
        self.assertEqual(normalize_bp('Xinyuehu'), 'hsin')
        self.assertEqual(normalize_bp('Katixiya'), 'cartethyia')
        self.assertEqual(normalize_bp('Feixue'), 'hiyuki')
        self.assertEqual(normalize_bp('Lili'), 'lily')

        aliases = _SwitchAliases()
        first = dict(k='possess', bp='R2T1FutureHeroMd10011', t=10.1)
        aliases.observe(10, 10.2, 'newchar41', {'anna'})
        aliases.observe(10, 10.3, 'newchar41', {'anna'})  # same input, not independent
        aliases.update([first], 11)
        self.assertFalse(aliases.aliases)
        aliases.observe(11, 11.2, 'newchar41', {'anna'})
        aliases.update([first, dict(first, t=11.1)], 12)
        self.assertEqual(aliases.aliases, {'futurehero': 'newchar41'})
        state = self._fresh_state(aliases=aliases.aliases, dead_player_bps={'futurehero'})
        old = state.copy_snapshot()
        self.assertTrue(old.char_is_dead('NewChar41'))
        aliases.observe(12, 12.2, 'other', {'anna'})
        aliases.update([dict(first, t=12.1)], 13)
        self.assertFalse(aliases.aliases)
        self.assertTrue(old.char_is_dead('NewChar41'))
        self.assertFalse(state.char_is_dead('NewChar41'))

        # Verify GameLogHub active poll auto-decays to idle after TTL
        hub = GameLogHub()
        hub.set_combat_active(True, ttl=0.05)
        self.assertEqual(hub._poll_interval(time.monotonic()), gamelog_hub.ACTIVE_POLL_SEC)
        self.assertEqual(hub._poll_interval(time.monotonic() + .1), gamelog_hub.IDLE_POLL_SEC)
        hub.set_combat_active(False)
        with_sub = hub.subscribe()
        self.assertEqual(hub._poll_interval(time.monotonic()), gamelog_hub.SUBSCRIBER_POLL_SEC)
        with_sub.close()
        self.assertEqual(hub._poll_interval(time.monotonic()), gamelog_hub.IDLE_POLL_SEC)

    def test_macrokit_has_no_coco_imports_for_export(self):
        src = Path('src/coco/macrokit.py').read_text(encoding='utf-8')
        self.assertNotIn('gamelog_hub', src)
        self.assertNotIn('from src.coco', src)


if __name__ == '__main__':
    unittest.main()
