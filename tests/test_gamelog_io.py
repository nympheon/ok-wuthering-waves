"""Synthetic log streams only. All disk and replay fixtures use a private directory."""
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from src.coco import gamelog_hub
from src.coco.gamelog_watcher import _DirWatcher
from src.coco.recorder import gamelog as g
from src.coco.recorder.recording import Recorder
from tests.test_recorder_gamelog import A, WALL0, ask, line, write_log


def block(*lines):
    return ('\r\n'.join(lines) + '\r\n').encode()


def fixture_dir(case):
    root = Path('cache')
    root.mkdir(exist_ok=True)
    tmp = tempfile.TemporaryDirectory(dir=root, prefix='gamelog-test-')

    def cleanup():
        try:
            tmp.cleanup()
        except OSError as error:
            if getattr(error, 'winerror', None) != 145:
                raise
            time.sleep(0.03)  # A Windows delete-pending entry may briefly outlive unlink.
            tmp.cleanup()

    case.addCleanup(cleanup)
    return Path(tmp.name)


class LiveIOTest(unittest.TestCase):
    def setUp(self):
        self.root = fixture_dir(self)
        self.path = self.root / g.LOG_NAME
        self.path.touch()

    def follow(self):
        reader = g.LiveLog(self.root, WALL0, live_signals=True)
        self.addCleanup(reader.close)
        return reader

    def append(self, *lines):
        with self.path.open('ab') as writer:
            writer.write(block(*lines))

    def test_open_before_header_then_change_encoding(self):
        reader = self.follow()
        self.path.write_bytes(b'Log fi')
        self.assertEqual(reader.read(), ([], None))
        self.append('le open', line(1, 'NotifyInFight: True'))
        self.assertTrue(reader.read()[0][0]['v'])
        self.path.rename(self.root / 'Client-backup-1.log')
        self.path.touch()
        self.assertEqual(reader.read(), ([], None))
        write_log(self.path, [line(2, 'NotifyInFight: False')], xor=True)
        self.assertFalse(reader.read()[0][0]['v'])
        self.assertEqual(reader.mode, 'xor')
        self.assertGreater(reader.generation, 0)

    def test_unknown_mode_does_not_prevent_replacement(self):
        self.path.write_bytes(bytes(range(127)))
        reader = self.follow()
        self.assertEqual(reader.read(), ([], None))
        self.path.rename(self.root / 'unknown')
        self.path.write_bytes(block(line(1, 'NotifyInFight: True')))
        self.assertTrue(reader.read()[0][0]['v'])

    def test_first_timestamp_directly_after_bom(self):
        for encoded in (False, True):
            with self.subTest(encoded=encoded):
                data = b'\xef\xbb\xbf' + block(line(1, ask(A, 11, '普攻1')))
                self.path.write_bytes(data.translate(g._XOR_ENC) if encoded else data)
                reader = self.follow()
                self.assertEqual(reader.read()[0][0]['id'], 11)
                reader.close()
                self.assertEqual(len(g.read_window(self.path, '', 'z')), 1)

    def test_faster_than_poll_truncate_and_regrowth(self):
        self.path.write_bytes(block(line(1, 'NotifyInFight: True')))
        reader = self.follow()
        self.assertTrue(reader.read()[0][0]['v'])
        # The replacement is one byte longer. A size-only check misses this event.
        self.path.write_bytes(block(line(2, 'NotifyInFight: False')))
        self.assertFalse(reader.read()[0][0]['v'])
        self.assertGreater(reader.generation, 0)
        self.assertEqual(reader.read(), ([], None))

    def test_rename_drains_old_handle_and_pairs_new_file(self):
        self.append(line(1, 'NotifyInFight: True'))
        reader = self.follow()
        reader.read()
        self.append(line(2, f'{A} 开启大招时停'))
        self.path.rename(self.root / 'Client-backup-2026.12.14-00.40.00-2026.12.14-00.50.02.log')
        self.append(line(3, f'{A} 结束大招时停'))
        start = reader.read()[0][0]
        end = reader.read()[0][0]
        self.assertNotIn('t2', start)
        self.assertEqual((start['k'], end['k'], end['t0'], reader.generation), ('stop', 'stop_end', 2, 0))
        self.assertEqual(reader.read(), ([], None))

    def test_interrupted_login_reuses_id_without_old_skill(self):
        self.append(line(1, ask(A, 11, '普攻1')))
        reader = self.follow()
        reader.read()
        self.append(line(1.5, ask(A, 12, '旧会话')), line(2, 'LoginProcedure-OnSdkLogin-SDK登录成功'),
                    line(3, f'{A.replace("Alpha", "Other")} BaseSkillComponent.DoSkillEnd [技能Id: 11]'))
        events, _, lines = reader.read(include_lines=True)
        self.assertEqual(len(lines), 1)
        self.assertIn('DoSkillEnd', lines[0][1])
        self.assertEqual([e['k'] for e in events], ['login_state'])
        self.assertEqual(reader.actor_updates[101]['bp'], 'Other')
        self.assertGreater(reader.generation, 0)

    def test_rejection_split_across_reads_does_not_mutate_previous_batch(self):
        self.append(line(1, ask(A, 11, '普攻1')))
        reader = self.follow()
        first = reader.read()[0][0]
        self.append(line(1.02, f'{A} BaseSkillComponent.CheckSkillCanBegin条件不满足 [技能Id: 11]'
                               '[技能名: 普攻1][当前技能: 1][当前技能名: 技能][原因: 技能处于CD中]'))
        reject = reader.read()[0][0]
        self.assertEqual((first['k'], reject['k'], reject['t0'], reject['t']), ('skill', 'rej', 1, 1.02))
        self.assertIn('CD', reject['why'])

    def test_old_end_and_reject_cannot_consume_a_new_pair(self):
        def reject(t):
            return line(t, f'{A} BaseSkillComponent.CheckSkillCanBegin条件不满足 [技能Id: 12]'
                           '[技能名: 普攻2][当前技能: 1][当前技能名: 技能][原因: 技能处于CD中]')

        self.append(line(2, f'{A} 开启大招时停'), line(2, ask(A, 11, '普攻1')), line(2, ask(A, 12, '普攻2')))
        reader = self.follow()
        reader.read()
        self.append(line(1, f'{A} 结束大招时停'), line(1, f'{A} BaseSkillComponent.DoSkillEnd [技能Id: 11]'),
                    reject(1))
        self.assertEqual(reader.read()[0], [])
        self.append(reject(2.02), line(2.4, f'{A} BaseSkillComponent.DoSkillEnd [技能Id: 11]'),
                    line(3, f'{A} 结束大招时停'))
        events, _ = reader.read()
        self.assertEqual([(e['k'], e['t0']) for e in events], [('rej', 2), ('skill_end', 2), ('stop_end', 2)])

    def test_bad_stamp_cannot_break_next_event(self):
        good = line(2, 'NotifyInFight: True')
        self.append('Log file open', good.replace('2026.', 'abcd.'), good, good.replace('2026.', '9999.'))
        original = g.time.mktime

        def epoch(parts):
            if parts[0] == 9999:
                raise OverflowError
            return original(parts)

        # Simulate the Windows CRT refusing a syntactically valid year.
        with mock.patch.object(g.time, 'mktime', side_effect=epoch):
            reader = self.follow()
            events, at = reader.read()
            self.assertEqual([e['k'] for e in events], ['infight'])
            self.assertEqual(at, 2)
            self.append(line(3, 'NotifyInFight: False'))
            self.assertFalse(reader.read()[0][0]['v'])

    def test_bounded_chunks_carry_and_history(self):
        self.append('Log file open')
        reader = self.follow()
        reader.read()
        with mock.patch.object(g, 'LIVE_CHUNK', 256), mock.patch.object(g, 'MAX_CARRY', 256), \
                mock.patch.object(g, 'LIVE_HISTORY_LIMIT', 8):
            self.append('x' * 1400, *(line(i, f'[EntityId:{i}:Monster:BP_Test_C_{i}] 激活破弱按钮')
                                      for i in range(1, 31)))
            seen = []
            for _ in range(40):
                before = reader.total_bytes
                events, _ = reader.read()
                self.assertLessEqual(reader.total_bytes - before, 256)
                self.assertLessEqual(len(reader.actors), 8)
                self.assertLessEqual(len(reader._carry), 256)
                seen.extend(e['w'] for e in events)
                if reader.total_bytes == before:
                    break
            self.assertEqual(seen, list(range(1, 31)))
            self.assertGreater(reader.generation, 0)

    def test_disk_capture_reenumerates_if_log_renamed_during_open(self):
        write_log(self.path, [line(1, ask(A, 11, '普攻1'))])
        original = g.read_window
        backup = self.root / 'Client-backup-2026.12.14-00.40.00-2026.12.14-00.50.02.log'

        def raced(*args):
            if not backup.exists():
                self.path.rename(backup)
                write_log(self.path, [line(2, ask(A, 12, '普攻2'))])
            return original(*args)

        run_path = self.root / 'events.jsonl'
        with mock.patch.object(g, 'read_window', side_effect=raced):
            g.capture(run_path, WALL0, WALL0 + 4, log_dir=self.root)
        self.assertEqual([ev['id'] for ev in g.load_game_log(run_path).events], [11, 12])

    def capture(self):
        run_path = self.root / 'events.jsonl'
        g.capture(run_path, WALL0, WALL0 + 4, log_dir=self.root)
        return g.load_game_log(run_path)

    def test_coverage_uses_unfiltered_timestamps_and_marks_missing_edges(self):
        write_log(self.path, [line(-4, 'nothing of interest'), line(15, 'another frame')])
        game = self.capture()
        self.assertEqual((game.events, game.gaps), ([], []))
        write_log(self.path, [line(-1, 'frame'), line(0, ask(A, 11, '普攻1')), line(10, 'frame')])
        game = self.capture()
        self.assertEqual([(item['from'], item['to']) for item in game.gaps], [(-3, -1), (10, 14)])
        self.assertIn('日志覆盖未确认', game.summary())

    def test_capture_does_not_mix_logins_or_persist_login_text(self):
        write_log(self.path, [
            line(-4, 'frame'), line(-2, ask(A, 10, '普攻0')), line(-1, 'SDK登录成功'),
            line(1, ask(A, 11, '普攻1')), line(5, 'SDK登录成功'), line(6, ask(A, 12, '普攻2')), line(15, 'frame'),
        ])
        game = self.capture()
        self.assertEqual([ev['id'] for ev in game.events], [11])
        self.assertEqual([gap['reason'] for gap in game.gaps], ['session', 'session'])
        self.assertNotIn('SDK登录成功', Path(game.path).read_text(encoding='utf-8'))

    def test_unreadable_backup_or_repeated_rotation_marks_capture(self):
        write_log(self.path, [line(-4, 'frame'), line(2, ask(A, 11, '普攻1')), line(15, 'frame')])
        backup = self.root / 'Client-backup-2026.12.14-00.49.59-2026.12.14-00.50.01.log'
        with mock.patch.object(g, 'log_files', return_value=[backup, self.path]):
            game = self.capture()
            self.assertEqual(game.gaps, [{'from': -1, 'to': 1.999, 'reason': 'read'}])
        with mock.patch.object(g, '_current_identity', side_effect=[(1, 1), (2, 1), (2, 1), (3, 1)]):
            self.assertEqual(self.capture().gaps[0]['reason'], 'rotation')

    @unittest.skipUnless(os.name == 'nt', 'Win32 only')
    def test_watcher_rearms_and_cancels_before_releasing_handles(self):
        watcher = _DirWatcher(self.root)
        self.addCleanup(watcher.close)
        self.assertTrue(watcher.usable)
        self.append('Log file open')
        self.assertFalse(watcher.wait(0.3))
        watcher.signal_stop()
        self.assertTrue(watcher.wait(0.3))
        api = watcher._k32
        with mock.patch.object(watcher, '_k32', wraps=api) as calls:
            watcher.close()
            names = [call[0] for call in calls.method_calls]
            self.assertEqual(names, ['CancelIoEx', 'GetOverlappedResult'] + ['CloseHandle'] * 3)
            self.assertTrue(calls.GetOverlappedResult.call_args.args[-1])
        watcher.close()
        self.assertFalse(watcher.usable)


class ReplayCoverageTest(unittest.TestCase):
    def setUp(self):
        self.root = fixture_dir(self)
        self.events = self.root / 'events.jsonl'
        self.events.touch()
        self.recorder = Recorder(SimpleNamespace(executor=None), root=self.root)
        self.addCleanup(self.recorder.shutdown)
        self.hub = gamelog_hub.GameLogHub()

    def capture(self, *, gap=False, maxlen=8, head=-4, tail=15):
        sub = self.hub.subscribe(include_lines=True, include_events=False, maxlen=maxlen)
        sub.push([], WALL0 + head, [])
        rows = [line(1, ask(A, 11, '普攻1')), line(13, ask(A, 12, '普攻2'))]
        sub.push([], WALL0 + tail, [(row[1:24], row) for row in rows])
        if gap:
            sub.mark_gap()
        run = SimpleNamespace(live_log_sub=sub, path=self.root, wall_start=WALL0, ending={'t': 4}, error=None)
        with mock.patch.object(g, 'capture') as reread:
            self.recorder._capture_game_events(run)
        self.assertFalse(self.hub._subscribers)
        return reread.called

    def test_gaps_drops_and_missing_head_or_tail_force_reread(self):
        for kwargs in ({'gap': True}, {'maxlen': 1}, {'head': 0}, {'tail': 5}):
            with self.subTest(kwargs=kwargs):
                self.assertTrue(self.capture(**kwargs))
        self.assertFalse(self.capture())
        self.assertEqual([ev['id'] for ev in g.load_game_log(self.events).events], [11, 12])

    def test_failed_reread_only_preserves_a_single_session(self):
        for gap in (True, False):
            sub = self.hub.subscribe(include_lines=True, include_events=False, replay_only=True, maxlen=1)
            sub.source_folder = str(self.root)
            rows = [line(1, ask(A, 11, '普攻1')), line(3, ask(A, 12, '普攻2'))]
            sub.push([], WALL0 + 5, [(row[1:24], row) for row in rows])
            if gap:
                sub.mark_gap()
            run = SimpleNamespace(path=self.root, live_log_sub=sub, error=None, wall_start=WALL0, ending={'t': 4})
            with mock.patch.object(g, 'capture', side_effect=g.GameLogError('missing')):
                self.recorder._capture_game_events(run)
            game = g.load_game_log(self.events)
            if gap:
                self.assertIsNone(game)
            else:
                self.assertEqual([ev['id'] for ev in game.events], [12])
                self.assertEqual(game.gaps, [{'from': -3, 'to': 3, 'reason': 'overflow'},
                                            {'from': 5, 'to': 14, 'reason': 'unverified'}])

    def test_cancelled_timer_releases_subscription(self):
        sub = self.hub.subscribe(include_lines=True, include_events=False)
        self.recorder.run = SimpleNamespace(close=mock.Mock(), live_log_sub=sub, record_game_log=True)
        self.recorder.executor = SimpleNamespace()
        self.recorder.stop('done')
        timer, = self.recorder._game_log_timers
        self.assertEqual(timer.interval, g.CAPTURE_DELAY)
        self.recorder.shutdown()
        self.assertFalse(timer.is_alive())
        self.assertFalse(self.hub._subscribers)

    def test_complete_subscription_works_after_close_and_gap_uses_original_folder(self):
        for gap in (False, True):
            sub = self.hub.subscribe(include_lines=True, include_events=False, replay_only=True)
            sub.source_folder = str(self.root)
            row = line(1, ask(A, 11, '普攻1'))
            sub.push([], WALL0 - 4, [(row[1:24], row)])
            sub.push([], WALL0 + 15, [])
            if gap:
                sub.mark_gap()
            run = SimpleNamespace(path=self.root, live_log_sub=sub, error=None, wall_start=WALL0,
                                  ending={'t': 4}, task=SimpleNamespace(is_browser=lambda: True))
            with mock.patch.object(g, 'capture') as reread, mock.patch.object(g, 'find_log_dir') as find:
                self.recorder._capture_game_events(run)
                find.assert_not_called()
                if gap:
                    self.assertEqual(reread.call_args.kwargs['log_dir'], str(self.root))
                else:
                    reread.assert_not_called()
                    self.assertEqual(g.load_game_log(self.events).events[0]['id'], 11)

    def test_switch_to_cloud_skips_unbound_disk_fallback(self):
        sub = self.hub.subscribe(include_lines=True, include_events=False)
        run = SimpleNamespace(path=self.root, live_log_sub=sub, error=None, wall_start=WALL0,
                              ending={'t': 4}, task=SimpleNamespace(is_browser=lambda: True))
        with mock.patch.object(g, 'capture') as reread:
            self.recorder._capture_game_events(run)
            reread.assert_not_called()
        self.assertFalse(self.hub._subscribers)
