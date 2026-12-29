"""Tests for native AVX2+GFNI Client.log accelerator, pure-Python fallback, and gacha cache."""

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from src.coco import gamelog_accel
from src.coco.gacha import source as gacha_source
from src.coco.recorder import gamelog as g
from src.coco.thread_priority import ecore_topology, pin_background_thread_to_ecores


class NativeDecryptTest(unittest.TestCase):
    def test_pinned_input_released_after_success_and_exception(self):
        data = bytearray(range(256))
        refs = sys.getrefcount(data)
        for _ in range(100):
            self.assertEqual(gamelog_accel.decrypt_bytes(data), bytes(data).translate(gamelog_accel._XOR_DEC))
        self.assertEqual(sys.getrefcount(data), refs)
        with self.assertRaises(RuntimeError), gamelog_accel._PinnedReadBuffer(data):
            raise RuntimeError
        data.extend(b'can resize')

    @unittest.skipUnless(os.name == 'nt', 'Windows DLL')
    def test_missing_abi_and_old_dll_fall_back_before_dispatch(self):
        old = mock.Mock()
        old.gl_abi_version.return_value = 1
        for dll in (object(), old):
            with mock.patch.object(gamelog_accel, '_LIB', None), \
                    mock.patch.object(gamelog_accel, '_LIB_CHECKED', False), \
                    mock.patch.object(gamelog_accel, '_DLL_PATH', Path(__file__)), \
                    mock.patch.object(gamelog_accel.ctypes, 'CDLL', return_value=dll):
                self.assertFalse(gamelog_accel.engine_info()['native'])
                self.assertEqual(gamelog_accel.encrypt_bytes(b'abc'), b'abc'.translate(gamelog_accel._XOR_ENC))
        old.gl_cpu_features.assert_not_called()

    def test_all_256_bytes_and_unaligned_lengths_match_reference(self):
        expected_256 = bytes(b ^ (0xA5 if b & 1 else 0xEF) for b in range(256))
        self.assertEqual(gamelog_accel.decrypt_bytes(bytes(range(256)), use_native=False), expected_256)
        for length in (0, 1, 2, 15, 16, 31, 32, 33, 63, 64, 127, 128, 129, 255, 256, 513):
            plain = bytes((i * 37 + 13) & 0xFF for i in range(length))
            enc_py = gamelog_accel.encrypt_bytes(plain, use_native=False)
            enc_nat = gamelog_accel.encrypt_bytes(plain, use_native=True)
            self.assertEqual(enc_nat, enc_py, f'encrypt mismatch at len={length}')
            for mode in (0, 1, 2, 3):
                dec = gamelog_accel.decrypt_bytes(enc_py, force_mode=mode, use_native=True)
                self.assertEqual(dec, plain, f'decrypt mismatch at len={length}, mode={mode}')

    def test_engine_info_reports_backend(self):
        info = gamelog_accel.engine_info()
        self.assertIn('native', info)
        self.assertIn('label', info)
        if os.name == 'nt' and gamelog_accel._DLL_PATH.is_file():
            self.assertTrue(info['native'])


class FilterParityTest(unittest.TestCase):
    def test_reload_does_not_free_matcher_still_in_use(self):
        dll = mock.Mock()
        dll.gl_matcher_create_v2.return_value = 42

        def scan(*args):
            self.assertEqual(args[0], 42)
            gamelog_accel.reload_native()
            dll.gl_matcher_free.assert_not_called()
            return 0

        dll.gl_filter_chunk.side_effect = scan
        with mock.patch.object(gamelog_accel, '_LIB', dll), mock.patch.object(gamelog_accel, '_LIB_CHECKED', True), \
                mock.patch.object(gamelog_accel, '_load_native', return_value=dll):
            gamelog_accel.filter_chunk(b'sample', (b'needle',))
        dll.gl_matcher_free.assert_called_once_with(42)

    def test_invalid_header_cannot_hide_valid_lines_or_advance_timestamp(self):
        good = b'2024.02.29-23.59.59:999'
        for bad in (b'X' * 23, b'2023.02.29-23.59.59:999', b'2024.02.29-24.00.00:001',
                    b'2024.02.29-23.59.59:9999', b'2024.02.29-23.59.59:99', b'2024.02.29-23.59.59:9\xff9'):
            self.assertFalse(gamelog_accel.valid_stamp(bad))
            line = b'[' + good + b'][C#] NotifyInFight: True'
            wrong = b'[' + bad + b'][C#] NotifyInFight: False'
            data = b'\n'.join((wrong, line, wrong)) + b'\n'
            for is_xor in (True, False):
                raw = data.translate(gamelog_accel._XOR_ENC) if is_xor else data
                for native in (True, False):
                    self.assertEqual(gamelog_accel.filter_chunk(raw, g._LIVE_NEEDLES, is_xor=is_xor,
                                                                use_native=native), ([(good.decode(), line.decode())], good))

    def test_unaligned_teddy_and_scalar_tails(self):
        for i in range(65):
            line = b'[2026.12.28-18.00.00:100][C#]' + b'.' * i + b'NotifyInFight:'
            data = b'x' * i + b'\n' + line + (b'\r\n' if i % 2 else b'')
            for needles in (g._LIVE_NEEDLES, (b'Not',)):
                for is_xor in (True, False):
                    raw = data.translate(gamelog_accel._XOR_ENC) if is_xor else data
                    view = memoryview(b' ' * i + raw)[i:]
                    self.assertEqual(gamelog_accel.filter_chunk(view, needles, is_xor=is_xor),
                                     ([(line[1:24].decode(), line.decode())], line[1:24]))

    def _sample_lines(self):
        return [
            '[2026.12.28-18.00.00:001][1][GameThread]LogTemp: Display: noisy engine line BaseSkillComponent.BeginSkill',
            '[2026.12.28-18.00.00:100][2][GameThread]Sharphereal: Display: [C#][7][Info][CombatInfo][WCL][7] '
            '[Skill][EntityId:101:Player:BP_Aimisi_C_1] BaseSkillComponent.BeginSkillAsync [技能Id: 11][技能名: 普攻1][原因: PostProcessInput]',
            '[2026.12.28-18.00.00:200][3][GameThread]Sharphereal: Display: [C#][7][Info][Battle][WY][7] NotifyInFight: True',
            '[2026.12.28-18.00.00:300][4][GameThread]Sharphereal: Display: [C#][7][Info][Input][CFT][7] '
            '[InputDistribute]战斗结算中设置输入分发tag为 BlockAllInputTag',
            '[2026.12.28-18.00.00:400][5][GameThread]Sharphereal: Display: [C#][7][Info][Battle][WY][7] '
            'RoleTeam PerformPossess [roleActor: BP_Daniya_C_2][valid:: True]',
            '[2026.12.28-18.00.00:500][6][GameThread]Sharphereal: Display: [C#][7][Info][InstanceDungeon][LJQ][7] '
            '副本结束通知 [副本Id:: 1001]',
            '[2026.12.28-18.00.00:600][7][GameThread]Sharphereal: Display: [C#][7][Info][CombatInfo][WCL][7] '
            '[Skill][EntityId:101:Player:BP_Aimisi_C_1] 开启大招时停',
            '[2026.12.28-18.00.00:700][8][GameThread]Sharphereal: Display: [C#][7][Info][UiManager][TL][7] '
            '[OpenViewAsync]请求打开界面 [界面名称: MonthCardRewardView]',
            '[2026.12.28-18.00.00:800][9][GameThread]Sharphereal: Display: [C#][7][Info][Calabash][TL][7] 服务端推送吸收器信息',
            '[2026.12.28-18.00.00:900][10][GameThread]Sharphereal: Display: [C#][7][Info][CombatInfo][WCL][7] unrelated line',
        ]

    def test_native_and_python_filter_exact_parity_xor_and_plain(self):
        text = '\r\n'.join(self._sample_lines()) + '\r\n'
        raw_plain = text.encode('utf-8')
        raw_xor = gamelog_accel.encrypt_bytes(raw_plain, use_native=False)

        for needles in (g._WANTED_NEEDLES, g._LIVE_NEEDLES):
            for is_xor, buf in ((True, raw_xor), (False, raw_plain)):
                for start_b, end_b in (
                    (b'', b''),
                    (b'2026.12.28-18.00.00:200', b'2026.12.28-18.00.00:700'),
                    (b'2026.12.28-18.00.00:950', b'2026.12.28-18.00.01:000'),
                ):
                    nat = gamelog_accel.filter_chunk(
                        buf, needles, is_xor=is_xor, require_csharp=True,
                        start_b=start_b, end_b=end_b, use_native=True,
                    )
                    py = gamelog_accel.filter_chunk(
                        buf, needles, is_xor=is_xor, require_csharp=True,
                        start_b=start_b, end_b=end_b, use_native=False,
                    )
                    self.assertEqual(nat, py, f'mismatch xor={is_xor} range=({start_b},{end_b})')

    def test_overflow_buffer_growth(self):
        # Dense hits exceeding initial scratch buffer force retry without truncation
        line = (
            '[2026.12.28-18.00.00:100][2][GameThread]Sharphereal: Display: [C#][7][Info][CombatInfo][WCL][7] '
            '[Skill][EntityId:101:Player:BP_Aimisi_C_1] 开启大招时停\r\n'
        ).encode('utf-8')
        raw_xor = gamelog_accel.encrypt_bytes((line * 4000).rstrip(b'\r\n'), use_native=False)
        with mock.patch.object(gamelog_accel, '_TLS', threading.local()), \
                mock.patch.object(gamelog_accel, '_scratch_buffer', wraps=gamelog_accel._scratch_buffer) as scratch:
            nat_lines, nat_last = gamelog_accel.filter_chunk(raw_xor, g._WANTED_NEEDLES, is_xor=True, use_native=True)
            if gamelog_accel.engine_info()['native']:
                self.assertEqual(scratch.call_count, 2)
        py_lines, py_last = gamelog_accel.filter_chunk(raw_xor, g._WANTED_NEEDLES, is_xor=True, use_native=False)
        self.assertEqual(len(nat_lines), 4000)
        self.assertEqual(nat_lines, py_lines)
        self.assertEqual(nat_last, py_last)

    def test_missing_dll_falls_back_cleanly(self):
        text = '\r\n'.join(self._sample_lines()) + '\r\n'
        raw_xor = gamelog_accel.encrypt_bytes(text.encode('utf-8'), use_native=False)
        with mock.patch.object(gamelog_accel, '_load_native', return_value=None):
            self.assertFalse(gamelog_accel.engine_info()['native'])
            lines, last = gamelog_accel.filter_chunk(raw_xor, g._WANTED_NEEDLES, is_xor=True)
            self.assertEqual(len(lines), 3)
            self.assertEqual(last, b'2026.12.28-18.00.00:900')


class RfindAndGachaCacheTest(unittest.TestCase):
    def test_rfind_ciphertext_parity(self):
        needle = b'https://aki-gm-resources'
        blob = b'x' * 70 + needle + b'middle' * 20 + needle + b'tail'
        enc = gamelog_accel.encrypt_bytes(blob, use_native=False)
        pos_nat = gamelog_accel.rfind_ciphertext(enc, needle, is_xor=True, use_native=True)
        pos_py = gamelog_accel.rfind_ciphertext(enc, needle, is_xor=True, use_native=False)
        self.assertEqual(pos_nat, pos_py)
        self.assertEqual(pos_nat, blob.rfind(needle))
        # Second occurrence via end=pos_nat
        prev_nat = gamelog_accel.rfind_ciphertext(enc, needle, end=pos_nat, is_xor=True, use_native=True)
        self.assertEqual(prev_nat, blob.find(needle))
        # Miss
        self.assertEqual(gamelog_accel.rfind_ciphertext(enc, b'not-present-needle', is_xor=True, use_native=True), -1)

    def test_gacha_link_cache_roundtrip_and_expiry_clear(self):
        link_url = (
            'https://aki-gm-resources.aki-game.com/aki/gacha/index.html#/record?'
            'svr_id=SVR1&player_id=P1&record_id=REC1&resources_id=RES1'
        )
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / 'logs'
            log_dir.mkdir()
            cache_file = str(Path(tmp) / 'cache' / 'link_cache.json')
            log_path = log_dir / 'Client.log'
            log_path.write_bytes(gamelog_accel.encrypt_bytes(f'open "{link_url}"\r\n'.encode('utf-8')))

            found = gacha_source.find_link([str(log_dir)], use_cache=True, cache_path=cache_file)
            self.assertEqual(found.player_id, 'P1')
            self.assertTrue(os.path.isfile(cache_file))

            # Simulate log rotation wiping the link
            log_path.write_bytes(gamelog_accel.encrypt_bytes(b'no link anymore\r\n'))
            cached = gacha_source.find_link([str(log_dir)], use_cache=True, cache_path=cache_file)
            self.assertEqual(cached, found)

            # Clear cache on expiry
            gacha_source._clear_cached_link(cache_file)
            self.assertFalse(os.path.exists(cache_file))


class EcorePinTest(unittest.TestCase):
    def test_topology_and_pin_safe(self):
        topo = ecore_topology()
        self.assertIn('hybrid', topo)
        self.assertGreaterEqual(topo['total_cores'], 1)
        res = pin_background_thread_to_ecores()
        self.assertIn('pinned', res)


if __name__ == '__main__':
    unittest.main()
