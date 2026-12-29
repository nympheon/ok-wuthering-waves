"""抽取数量查看(唤取记录): 日志里找链接、并进本地历史、统计口径、页面。记录和链接都是编的。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_gacha
"""
import json
import os
import random
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from src.coco.gacha import icons, source
from src.coco.gacha.odds import Wish, expected, five_star_odds, five_star_rate, forecast, limited_odds
from src.coco.gacha.records import (CHARACTER_POOLS, WEAPON_POOLS, Account, ManualStar, Pull, days_to_gap, export_account, import_file,
                               load_accounts, load_inputs, merge_and_save, merge_pulls, save_inputs, save_manual, summarize)

# 游戏的加密反过来(同 test_recorder_gamelog)
ENC = bytes(p ^ (0xA5 if p % 2 == 0 else 0xEF) for p in range(256))
LINK = ('https://aki-gm-resources.aki-game.com/aki/gacha/index.html#/record?svr_id=SVR&player_id={}'
        '&lang=zh-Hans&gacha_id=1&gacha_type=1&svr_area=cn&record_id=RECORD&resources_id=RES')


def pull(day, name='夜归', quality=3, kind='武器'):
    return Pull(f'2026-10-{day:02d} 12:00:00', name, quality, kind)


def star(day, name, kind='角色'):
    return pull(day, name, 5, kind)


# 限定 3 抽; 歪 2 抽再 4 抽出限定; 又歪 1 抽; 垫 2
CHARACTERS = [pull(1), pull(1), star(1, '心'), pull(2), star(2, '安可'), *[pull(3)] * 3, star(3, '安娜'),
              star(4, '凌阳'), pull(5), pull(5)]
POOLS = {1: CHARACTERS, 2: [pull(6), star(6, '沉冥', '武器'), star(7, '浩境粼光', '武器')], 3: [star(8, '卡卡罗')], 4: []}


class SourceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.path = Path(self.folder, 'Client.log')
        self.cache = Path(self.folder, 'cache', 'link.json')
        self.enterContext(mock.patch.object(source, 'LINK_CACHE_PATH', self.cache))

    def test_active_log_bounded_reverse_read_preserves_split_links(self):
        for encrypted in (False, True):
            for split in (1, 13, 50, 100):
                url = LINK.format('LATEST')
                block = 256
                text = (f'Log file open\n"{LINK.format("OLD")}"\n"{url}"\n'
                        + 'x' * (block - len(url) + split - 2))
                data = text.encode()
                self.path.write_bytes(data.translate(ENC) if encrypted else data)
                with mock.patch.object(source, 'READ_BLOCK', block), \
                        mock.patch.object(source.mmap, 'mmap', side_effect=AssertionError('active file mapped')):
                    self.assertEqual(source.link_in_log(self.path).player_id, 'LATEST')

    def test_empty_or_changed_backup_mapping_falls_back_to_reads(self):
        backup = Path(self.folder, 'Client-backup-null-2026.12.29-00.00.00.log')
        backup.write_bytes(f'Log file open\n"{LINK.format("BACKUP")}"\n'.encode())
        for exc in (OSError, ValueError, BufferError):
            with mock.patch.object(source.mmap, 'mmap', side_effect=exc) as mapping:
                self.assertEqual(source.link_in_log(backup).player_id, 'BACKUP')
                mapping.assert_called_once()

    def test_rotation_during_read_retries_new_active_log(self):
        self.path.write_bytes(f'Log file open\n"{LINK.format("PREVIOUS")}"\n'.encode())
        read = source._read_backwards

        def rotate(*args):
            result = read(*args)
            if not self.path.with_suffix('.old').exists():
                self.path.rename(self.path.with_suffix('.old'))
                self.path.write_bytes(f'Log file open\n"{LINK.format("NEW")}"\n'.encode())
            return result

        with mock.patch.object(source, '_read_backwards', side_effect=rotate):
            self.assertEqual(source.find_link([self.folder]).player_id, 'NEW')

    def test_truncate_and_regrow_with_same_size_retries_latest_log(self):
        self.path.write_bytes(f'Log file open\n"{LINK.format("OLD")}"\n'.encode())
        read = source._read_backwards

        def rewrite(*args):
            result = read(*args)
            if result.player_id == 'OLD':
                self.path.write_bytes(f'Log file open\n"{LINK.format("NEW")}"\n'.encode())
            return result

        with mock.patch.object(source, '_read_backwards', side_effect=rewrite):
            self.assertEqual(source.find_link([self.folder]).player_id, 'NEW')

    def test_login_boundary_blocks_previous_account_including_cache_and_backup(self):
        data = f'Log file open\n"{LINK.format("PREVIOUS")}"\n'.encode()
        self.path.write_bytes(data.translate(ENC))
        self.assertEqual(source.find_link([self.folder], use_cache=True).player_id, 'PREVIOUS')
        self.assertTrue(self.cache.exists())
        login = '[C#] LoginProcedure-OnSdkLogin-SDK登录成功\n'.encode()
        self.path.write_bytes((data + login).translate(ENC))
        Path(self.folder, 'Client-backup-null-2026.12.29-00.00.00.log').write_bytes(data)
        with self.assertRaisesRegex(source.GachaError, '打开一次唤取记录页'):
            source.find_link([self.folder], use_cache=True)
        with self.path.open('ab') as f:
            f.write(f'"{LINK.format("CURRENT")}"\n'.encode().translate(ENC))
        self.assertEqual(source.find_link([self.folder], use_cache=True).player_id, 'CURRENT')
        self.assertEqual(json.loads(self.cache.read_text())['player_id'], 'CURRENT')

    def test_cache_rejects_unrelated_source_wrong_host_or_expired_time(self):
        self.path.write_bytes(f'Log file open\n"{LINK.format("ID")}"\n'.encode())
        found = source.find_link([self.folder], use_cache=True)
        self.path.write_bytes(b'Log file open\n')
        self.assertEqual(source.find_link([self.folder], use_cache=True), found)
        cached = json.loads(self.cache.read_text())
        with tempfile.TemporaryDirectory() as other:
            Path(other, 'Client.log').write_bytes(b'Log file open\n')
            with self.assertRaises(source.GachaError):
                source.find_link([other], use_cache=True)
        for bad in ({'host_suffix': 'example.net'}, {'saved_at': 1}, {'saved_at': float('inf')}, {'source': None}):
            self.cache.write_text(json.dumps({**cached, **bad}), encoding='utf-8')
            with self.assertRaises(source.GachaError):
                source.find_link([self.folder], use_cache=True)

    def test_last_link_in_encrypted_log(self):
        text = f'open "{LINK.format("OLD")}"\r\nopen "{LINK.format("NEW")}"\r\nend\r\n'
        Path(self.folder, 'Client.log').write_bytes((b'\xef\xbb\xbf' + text.encode()).translate(ENC))
        link = source.find_link([self.folder])
        self.assertEqual((link.player_id, link.server_id, link.record_id, link.resources_id, link.host_suffix),
                         ('NEW', 'SVR', 'RECORD', 'RES', 'com'))
        for secret in ('NEW', 'SVR', 'RECORD', 'RES'):
            self.assertNotIn(secret, repr(link).replace('RecordLink', ''))

    def test_messages_when_nothing_found(self):
        with self.assertRaisesRegex(source.GachaError, '先打开游戏'):
            source.find_link([self.folder])
        Path(self.folder, 'Client.log').write_bytes(b'nothing here')
        with self.assertRaisesRegex(source.GachaError, '打开一次唤取记录页'):
            source.find_link([self.folder])

    def test_pasted_link(self):
        plain = LINK.format('ID')
        cloud = plain.replace('#/record', '?' + plain.partition('?')[2] + '#/record')
        for text in (plain, f'  {plain}\n', cloud, '{"url":"' + plain.replace('&', '\\u0026') + '"}',
                     plain.replace('aki-game.com', 'aki-game.net').replace('gm-resources', 'gm-resources-oversea')):
            link = source.pasted_link(text)
            self.assertEqual((link.player_id, link.record_id, link.resources_id), ('ID', 'RECORD', 'RES'))
            self.assertEqual(link.host_suffix, 'net' if 'oversea' in text else 'com')
        for text in ('', 'https://[', plain.replace('.com/', '.com.example.com/'), plain.replace('&record_id=RECORD', '')):
            self.assertIsNone(source.pasted_link(text))

    def test_expired_link_leaks_nothing(self):
        link = source.pasted_link(LINK.format('SECRET'))
        self.path.write_bytes(f'Log file open\n"{LINK.format("LOCAL")}"\n'.encode())
        local = source.find_link([self.folder], use_cache=True)
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.return_value = b'{"code": -1, "message": "SECRET RECORD"}'
        with mock.patch.object(source, 'open_url', return_value=answer), mock.patch.object(source, 'find_link') as find, \
                mock.patch.object(source, 'logger') as log, self.assertRaisesRegex(source.GachaError, '过期') as raised:
            source.read_pools(link)
        find.assert_not_called()
        self.assertTrue(self.cache.exists())
        with mock.patch.object(source, 'open_url', return_value=answer), \
                mock.patch.object(source, 'find_link', return_value=local), self.assertRaises(source.GachaError):
            source.read_pools()
        self.assertFalse(self.cache.exists())
        for secret in ('SECRET', 'RECORD', 'RES', 'SVR'):
            self.assertNotIn(secret, str(raised.exception) + str(log.mock_calls))


class RecordsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'gacha' / 'records.json'

    def test_merge_keeps_identical_pulls_and_expired_ones(self):
        ten = [pull(2)] * 9 + [star(2, '安可')]
        self.assertEqual(merge_pulls([pull(1), *ten], [*ten, pull(3)]), [pull(1), *ten, pull(3)])
        self.assertEqual(merge_pulls(ten, ten[5:]), ten)  # 接口里只剩半组

    def test_save_twice_and_other_account(self):
        merge_and_save(POOLS, self.path)
        again = merge_and_save({1: CHARACTERS[3:] + [pull(9)]}, self.path).pools
        self.assertEqual(again[1], [*CHARACTERS, pull(9)])
        self.assertEqual(again[3], POOLS[3])
        other = {1: [pull(4, '别的'), star(9, '心')]}
        self.assertEqual(merge_and_save(other, self.path).pools, other)
        self.assertEqual([account.pools[1] for account in load_accounts(self.path)], [other[1], again[1]])

    def test_broken_file_is_not_overwritten(self):
        self.path.parent.mkdir()
        self.path.write_text('{', encoding='utf-8')
        with self.assertRaises(ValueError):
            merge_and_save(POOLS, self.path)
        self.assertEqual(self.path.read_text(encoding='utf-8'), '{')

    def test_lost_pulls_count_for_the_next_limited(self):
        summary = summarize(Account('', POOLS))
        self.assertEqual([(each.name, each.total, each.cost) for each in summary.stars('角色', True)],
                         [('安娜', 6, 4), ('心', 3, 3)])
        self.assertEqual([each.name for each in summary.stars('角色', False)], ['卡卡罗', '凌阳', '安可'])
        self.assertEqual([each.name for each in summary.stars('武器', False)], ['浩境粼光'])
        self.assertEqual([(stats.name, stats.pulls, stats.pity) for stats in summary.pools],
                         [('角色活动', 12, 2), ('武器活动', 3, 0), ('角色常驻', 1, 0)])
        self.assertEqual(summary.average_limited(CHARACTER_POOLS), 10 / 2)
        self.assertEqual(summary.average_limited(WEAPON_POOLS), 3 / 1)
        self.assertEqual(summary.average_limited(CHARACTER_POOLS + WEAPON_POOLS), 13 / 3)
        self.assertEqual(summary.average_all(), 14 / 7)
        self.assertEqual(summary.coin_flips(), (1, 3))
        self.assertEqual([summary.pool(pool).guaranteed for pool in (1, 3)], [True, False])

    def test_export_then_import(self):
        account = merge_and_save(POOLS, self.path, read_at='2026-10-10 12:00:00')
        exported, elsewhere = self.path.parent / 'out.json', self.path.parent / 'new' / 'records.json'
        export_account(account, exported)
        raw = json.loads(exported.read_text(encoding='utf-8'))
        self.assertEqual((set(raw), set(raw['accounts'][0])), ({'version', 'accounts'}, {'read_at', 'pools'}))
        self.assertEqual(import_file(exported, elsewhere), ([account], False))
        self.assertEqual(load_accounts(elsewhere), [account])
        # 本地后来又抽了: 并进同一个号, 读取时间不被旧文件改掉
        merge_and_save({1: CHARACTERS[3:] + [pull(9)]}, elsewhere, read_at='2026-10-20 12:00:00')
        accounts, unmatched = import_file(exported, elsewhere)
        self.assertEqual((len(accounts), unmatched, accounts[0][0]), (1, False, '2026-10-20 12:00:00'))
        self.assertEqual(accounts[0][1][1], [*CHARACTERS, pull(9)])
        # 对不上的单独存, 不混进来
        export_account(Account('2026-10-15 12:00:00', {1: [pull(12, '别人的')]}), exported)
        accounts, unmatched = import_file(exported, elsewhere)
        self.assertEqual(([each.read_at[:10] for each in accounts], unmatched), (['2026-10-20', '2026-10-15'], True))

    def test_bad_import_leaves_local_alone(self):
        merge_and_save(POOLS, self.path)
        before, bad = self.path.read_bytes(), self.path.parent / 'bad.json'
        row = ['2026-10-01 12:00:00', '心', 5, '角色']

        def content(**changes):
            account = {'read_at': '2026-10-10 12:00:00', 'pools': {'1': [row]}, **changes}
            return json.dumps({'version': 1, 'accounts': [account]})

        for text in ('{', '[]', '{"version": 1, "accounts": []}', content(read_at='昨天'), content(pools={}),
                     content(pools={'1': [row[:3]]}), content(pools={'1': [row, ['10-01', *row[1:]]]}),
                     content(pools={'1': [[*row[:2], '5', row[3]]]}),
                     content(manual=[[1, '2026-01-01', '心', '角色', 81]]), content(gaps={'1': [3, '昨天']})):
            bad.write_text(text, encoding='utf-8')
            with self.subTest(text), self.assertRaisesRegex(ValueError, '没有导入'):
                import_file(bad, self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_import_from_other_tools(self):
        # 都是从新到旧; 同一秒的十连里先后不能乱
        ten = [pull(2)] * 4 + [star(2, '安可')] + [pull(2, '异响空灵', 4)] * 5
        pools = {1: [pull(1), *ten, pull(3)], 2: [star(6, '沉冥', '武器')]}
        numbers = {'角色': 1203, '武器': 21010011}
        native = {'uid': 'SECRET', **{str(pool): [
            {'cardPoolType': '角色精准调谐', 'resourceId': numbers[each.kind], 'qualityLevel': each.quality,
             'resourceType': each.kind, 'name': each.name, 'count': 1, 'time': each.time} for each in reversed(pulls)]
            for pool, pulls in pools.items()}}
        native['1'].append({**native['1'][-1], 'time': '2026-01-01 00:00:00', 'isMock': True})
        wave = {'info': {'uid': 'SECRET', 'lang': 'zh-Hans'}, 'list': [
            {'gacha_id': f'{pool:04d}', 'item_id': str(numbers[each.kind]), 'rank_type': str(each.quality),
             'name': each.name, 'count': '1', 'time': each.time} for pool, pulls in pools.items()
            for each in reversed(pulls)]}
        for index, raw in enumerate((native, wave, {**wave, 'list': wave['list'][::-1]})):
            exported, path = self.path.parent / f'{index}.json', self.path.parent / f'local{index}.json'
            self.path.parent.mkdir(exist_ok=True)
            exported.write_text(json.dumps(raw), encoding='utf-8')
            accounts, unmatched = import_file(exported, path)
            self.assertEqual((accounts, unmatched), ([Account('2026-10-06 12:00:00', pools)], False))
            for secret in ('SECRET', '1203', '21010011'):
                self.assertNotIn(secret, path.read_text(encoding='utf-8'))

        # 和本地没有重合: 问是不是同一个号
        later = {1: [pull(20), star(21, '心')]}
        for same, count in ((None, 0), (False, 2), (True, 1)):
            path = self.path.parent / f'same{count}.json'
            merge_and_save(later, path, read_at='2026-10-22 12:00:00')
            before = path.read_bytes()
            result = import_file(exported, path, lambda answer=same: answer)
            if same is None:
                self.assertEqual((result, path.read_bytes()), (None, before))
                continue
            self.assertEqual((len(result[0]), result[1]), (count, not same))
        self.assertEqual(result[0], [Account('2026-10-22 12:00:00', {1: pools[1] + later[1], 2: pools[2]})])

        before, row = path.read_bytes(), wave['list'][0]
        for change, message in (({'gacha_id': '99'}, '这不是'), ({'rank_type': 'x'}, '这不是'), ({'time': '昨天'}, '这不是'),
                                ({'name': 'Encore'}, '中文')):
            exported.write_text(json.dumps({**wave, 'list': [row, {**row, **change}]}), encoding='utf-8')
            with self.subTest(change), self.assertRaisesRegex(ValueError, message):
                import_file(exported, path)
        self.assertEqual(path.read_bytes(), before)

    def test_manual_stars(self):
        old = {'version': 1, 'accounts': [{'read_at': '2026-10-10 12:00:00', 'pools': {'1': [
            ['2026-10-01 12:00:00', '夜归', 3, '武器'], ['2026-10-01 12:00:00', '心', 5, '角色']]}}]}
        self.path.parent.mkdir()
        self.path.write_text(json.dumps(old), encoding='utf-8')  # 旧文件没有补录
        self.assertEqual(load_accounts(self.path)[0].manual, ())

        lost = ManualStar(1, '2026-01-05', '安可', '角色', 70)
        won = ManualStar(1, '2025-12-01', '安娜', '角色', 60)
        same_day = ManualStar(1, '2026-10-01', '忌炎', '角色', 5)  # 读取记录里已有的那天: 留着, 不算
        first = '2026-10-01 12:00:00'
        account = save_manual([lost, won, same_day], {1: (10, first)}, self.path)
        self.assertEqual(account.manual, (won, lost, same_day))
        self.assertEqual((account.gap(1), account.gap_limit(1)), (10, 78))
        stats = summarize(account).pool(1)
        # 中间垫的 10 抽算在读取的第一个五星头上, 歪的也接过去
        self.assertEqual([(star.name, star.cost, star.total, star.manual) for star in stats.stars],
                         [('安娜', 60, 60, True), ('安可', 70, 70, True), ('心', 12, 82, False)])
        self.assertEqual((stats.pulls, stats.pity, summarize(account).coin_flips()), (142, 0, (1, 2)))

        # 再读取: 补录的还在
        again = merge_and_save({1: account.pools[1] + [pull(9)]}, self.path)
        self.assertEqual((again.manual, again.gap(1)), (account.manual, 10))
        self.assertEqual(summarize(again).pool(1).pulls, 143)
        # 导出、导入: 带着走, 重复导入不会变多, 本地改过的不会被改回去
        exported, elsewhere = self.path.parent / 'out.json', self.path.parent / 'new.json'
        export_account(again, exported)
        self.assertEqual(import_file(exported, elsewhere)[0], [again])
        edited = ManualStar(1, '2026-01-05', '安可', '角色', 71)
        save_manual([edited, won], {}, elsewhere)
        merged = import_file(exported, elsewhere)[0][0]
        self.assertEqual((merged.manual, merged.gap(1)), ((won, edited, same_day), 10))
        # 后来有了更早的读取记录: 被盖住的补录和垫的不再重复算
        earlier = merge_and_save({1: [Pull('2026-01-02 12:00:00', '夜归', 3, '武器'), *again.pools[1]]}, self.path)
        self.assertEqual((earlier.gap(1), summarize(earlier).pool(1).pulls), (0, 60 + 4))

    def test_forecast_inputs(self):
        self.assertEqual(load_inputs(self.path), {})
        save_inputs({'astrite': 1600}, self.path)
        self.assertEqual(load_inputs(self.path), {'astrite': 1600})
        self.path.write_text('{', encoding='utf-8')
        self.assertEqual(load_inputs(self.path), {})

    def test_days_until_records_go_missing(self):
        now = datetime(2026, 12, 27, 12)
        self.assertEqual(days_to_gap('2026-12-27 01:00:00', now), 180)
        self.assertEqual(days_to_gap('2026-07-10 12:00:00', now), 10)
        self.assertLess(days_to_gap('2026-06-01 12:00:00', now), 0)


class OddsTest(unittest.TestCase):
    # 数字另外用逐抽递推算过一遍, 一致
    def test_expected_pulls(self):
        self.assertAlmostEqual(expected(five_star_odds(0)), 54.10274, 4)
        self.assertAlmostEqual(100 / expected(five_star_odds(0)), 1.84834, 4)
        self.assertAlmostEqual(expected(limited_odds(0, False)), 81.15412, 4)
        self.assertAlmostEqual(expected(five_star_odds(40)), 27.2397, 4)
        for pity, sure in ((0, False), (0, True), (79, False), (79, True)):
            self.assertAlmostEqual(sum(limited_odds(pity, sure)), 1)

    def test_one_limited(self):
        result = forecast(9600, [Wish(1, 1, 1, True)])
        self.assertEqual((result.pulls, result.worst), (61, 79))
        self.assertAlmostEqual(result.chance, 0.387351, 5)
        self.assertEqual((result.to_expected, result.to_certain), ((0, 0), (18, 18 * 160)))
        result = forecast(9700, [Wish(1, 1, 1), Wish(0, 500, 9, always=True)])  # 不要武器, 它的波纹不算
        self.assertAlmostEqual(result.chance, 0.236659, 5)
        self.assertEqual((result.pulls, result.worst, result.to_expected), (61, 159, (20, 80 * 160 - 9700)))
        self.assertEqual([forecast(0, [Wish(1, tides)]).chance for tides in (0, 159, 160)], [0, 0.999, 1])
        self.assertAlmostEqual(forecast(23 * 160, [Wish(1, 0, 9, always=True)]).chance, 0.16868, 4)

    def test_many_limited(self):
        characters, weapons = Wish(3, 12, 40), Wish(2, 7, 9, always=True)
        result = forecast(40000, [characters, weapons])
        self.assertAlmostEqual(result.expected, expected(limited_odds(40, False)) + 2 * expected(limited_odds(0, False))
                               + expected(five_star_odds(9)) + expected(five_star_odds(0)))
        self.assertEqual(result.worst, 120 + 160 * 2 + 71 + 80)
        # 先抽哪个只影响中间过程, 不影响全部出齐
        swapped = forecast(40000, [weapons, characters])
        self.assertAlmostEqual(result.chance, swapped.chance, 9)
        self.assertGreater(result.steps[0][2], swapped.steps[1][2])
        for steps in result.steps:
            self.assertEqual(list(steps), sorted(steps, reverse=True))
        # 各用各的波纹: 角色的再多也帮不了武器
        self.assertEqual(forecast(0, [Wish(1, 160), Wish(1, 0, always=True)]).chance, 0)
        self.assertEqual(forecast(0, [Wish(1, 160), Wish(1, 80, always=True)]).chance, 1)

    def test_many_limited_against_simulation(self):
        rng, rounds, pulls = random.Random(1), 20000, 24000 // 160

        def spend(wish):
            used, pity, sure = 0, wish.pity, wish.sure or wish.always
            for _ in range(wish.count):
                while True:
                    used, pity = used + 1, pity + 1
                    if rng.random() < five_star_rate(pity):
                        pity, won = 0, sure or rng.random() < 0.5
                        sure = wish.always or not won
                        if won:
                            break
            return max(0, used - wish.tides)

        wishes = Wish(2, 10, 1, True), Wish(1, 5, 9, always=True)
        hits = sum(spend(wishes[0]) + spend(wishes[1]) <= pulls for _ in range(rounds))
        self.assertAlmostEqual(forecast(24000, wishes).chance, hits / rounds, delta=0.015)


class OtherTabTest(unittest.TestCase):
    # 上次手填的: 角色已垫 30 是最后一条记录还是 10-05 时改的(留着), 武器的是更早改的(作废)
    INPUTS = {'astrite': 800, 'lunite': 0, 'first': 1, 'pools': {
        '1': {'count': 2, 'tides': 3, 'edited': [30, False, '2026-10-05 12:00:00']},
        '2': {'count': 0, 'tides': 0, 'edited': [50, True, '2026-01-01 12:00:00']}}}

    def test_page_shows_the_numbers(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from config import config
        from ok.util.clazz import init_class_by_name
        spec = next(tab for tab in config['custom_tabs'] if tab[1] == 'GachaTab')
        with mock.patch('src.coco.gui.GachaPanel.load_accounts', return_value=[Account('2026-10-10 12:00:00', POOLS)]), \
                mock.patch('src.coco.gui.GachaForecast.load_inputs', return_value=self.INPUTS), \
                mock.patch('src.coco.gui.GachaPanel.fetch_weapon_icons', return_value={}), \
                tempfile.TemporaryDirectory() as folder, mock.patch.object(icons, 'CACHE_DIR', Path(folder)):
            tab = init_class_by_name(*spec)
            self.addCleanup(tab.deleteLater)
            tab.show()
            app.processEvents()
        self.assertEqual(tab.name, '抽卡记录')
        panel = tab.panel
        self.assertEqual({key: label.text() for key, label in panel.numbers.items()},
                         {'total': '16', 'flips': '33%', 'character': '5.0', 'weapon': '3.0',
                          'limited': '4.3'})
        self.assertEqual(panel.stars_label.text(), '7 五星 · 均 2.0')
        self.assertEqual([(count.text(), share.text()) for _row, count, share in panel.share_rows],
                         [('12', '75%'), ('3', '19%'), ('1', '6%')])
        self.assertEqual(panel.list_title.text(), '角色活动 · 五星 4')
        for days, text in ((31, ''), (10, '10 天内再读一次, 不然会缺记录'), (-1, '超过 6 个月没读, 中间可能缺记录')):
            with mock.patch('src.coco.gui.GachaPanel.days_to_gap', return_value=days):
                panel._show_remind()
            self.assertEqual(panel.remind_label.text(), text)

        view = panel.forecast
        panel.pages.set_current('forecast')
        self.assertFalse(view.isHidden())
        self.assertEqual((view.counts[1].value(), view.tides[1].value(), view.astrite.value()), (2, 3, 800))
        self.assertEqual((view.pity[1].value(), view.sure.current_key(), view.pity[2].value()), (30, '', 0))
        with mock.patch('src.coco.gui.GachaForecast.save_inputs') as save:
            view.astrite.setValue(1600)
            view.pity[1].setValue(2)
            view.sure.set_current('sure')  # 改回和记录一样: 又跟着记录走
            view.counts[2].setValue(1)
        saved = save.call_args.args[0]
        self.assertEqual((saved['astrite'], saved['pools']['1']), (1600, {'count': 2, 'tides': 3}))
        self.assertEqual([label.text() for label in view.pulls_labels.values()], ['13 抽', '10 抽'])
        self.assertEqual((view.curve.afford, view.chance_title.text()), (10, '全部出齐概率'))
        self.assertEqual([len(steps) for _pool, steps in view.steps.groups], [2, 1])
        with mock.patch('src.coco.gui.GachaForecast.save_inputs'):
            view.counts[1].setValue(0)
            view.counts[2].setValue(0)  # 都不要也照样写能抽多少
            self.assertEqual([label.text() for label in view.pulls_labels.values()], ['13 抽', '10 抽'])
        panel.pool_group.button(3).click()  # 点卡池就看它的五星
        self.assertEqual((panel.pages.current_key(), panel.list_title.text()), ('stars', '角色常驻 · 五星 1'))

        from src.coco.gui.GachaManual import ManualDialog
        dialog = ManualDialog(panel, panel.account, 1)
        self.assertEqual(dialog.date_box.maximumDate().toString('yyyy-MM-dd'), '2026-09-30')
        self.assertFalse(dialog._add())  # 没填名字
        dialog.name_box.setCurrentText('忌炎')
        dialog.cost_box.setValue(33)
        dialog.gap_box.setValue(4)
        self.assertTrue(dialog.validate())
        self.assertEqual((dialog.manual, dialog.gaps),
                         ([ManualStar(1, '2026-09-30', '忌炎', '角色', 33)], {1: (4, '2026-10-01 12:00:00')}))
        dialog._edit(0)
        dialog.cost_box.setValue(34)
        dialog._add()
        self.assertEqual([each.cost for each in dialog.manual], [34])
        dialog._delete(0)
        self.assertEqual(dialog.manual, [])

        from src.coco.gui.GachaPanel import LinkDialog, pull_shares
        by_hand = Account('', {1: [pull(5)]}, (ManualStar(8, '2026-01-01', '心', '角色', 2),))  # 补录的也算
        self.assertEqual(pull_shares(summarize(by_hand)), [(1, 33), (0, 0), (2, 67)])
        panel.summary = summarize(Account('', {}))
        panel._render()
        self.assertEqual((panel.numbers['total'].text(), panel.stars_label.text()), ('0', '还没有记录'))
        self.assertTrue(all(row.isHidden() for row, _count, _share in panel.share_rows))
        dialog = LinkDialog(panel)
        for text, good in (('https://example.com', False), (LINK.format('ID'), True)):
            dialog.link_edit.setText(text)
            self.assertNotIn(text, dialog.link_edit.displayText())
            self.assertEqual(dialog.validate(), good)
            self.assertEqual((dialog.link_edit.text(), dialog.link_edit.isUndoAvailable()), ('', False))
        self.assertEqual(dialog.link.player_id, 'ID')

    def test_standalone_gacha_tab(self):
        from src.coco.gui.GachaTab import GachaTab
        tab = GachaTab()
        self.assertEqual(tab.name, '抽卡记录')
        self.assertFalse(tab.icon.isNull())
        self.assertIsNotNone(tab.panel)


if __name__ == '__main__':
    unittest.main()
