"""工坊索引自动同步与 CRC32 内容校验（沿用 EchoDesk 现有 HTTPS 工坊配置）。"""
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from src.coco.endgame import axis_catalog, workshop_sync
from src.coco.endgame.workshop_sync import SYNC_FAILED, SYNC_NEW, SYNC_SAME


class WorkshopCacheStampTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'codes.json'

    def test_stamp_follows_the_content_not_mtime(self):
        self.assertIsNone(axis_catalog.workshop_cache_stamp(self.path))
        axis_catalog.save_workshop_codes([{'name': '一'}], self.path)
        first = axis_catalog.workshop_cache_stamp(self.path)
        self.assertIsNotNone(first)
        os.utime(self.path, (1, 1))
        self.assertEqual(axis_catalog.workshop_cache_stamp(self.path), first)
        # 重写相同内容: CRC32 不变
        axis_catalog.save_workshop_codes([{'name': '一'}], self.path)
        self.assertEqual(axis_catalog.workshop_cache_stamp(self.path), first)
        # 内容改变: CRC32 变化
        axis_catalog.save_workshop_codes([{'name': '二'}], self.path)
        self.assertNotEqual(axis_catalog.workshop_cache_stamp(self.path), first)


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(workshop_sync, '_next_time', 0.0))
        self.enterContext(mock.patch.object(workshop_sync, '_last_source', None))
        self.clock = 1000.0
        self.enterContext(mock.patch.object(workshop_sync.time, 'monotonic', lambda: self.clock))

    def sync(self, refresh, stamps=(1, 1)):
        refresh = mock.Mock(side_effect=refresh)
        with mock.patch.object(workshop_sync, 'refresh_workshop_codes', refresh), \
                mock.patch.object(workshop_sync, 'workshop_cache_stamp', side_effect=list(stamps)):
            return workshop_sync.sync_workshop(), refresh.call_count

    def test_sync(self):
        self.assertEqual(self.sync(lambda: 1, (1, 2)), (SYNC_NEW, 1))
        self.assertEqual(self.sync(lambda: 1), (SYNC_SAME, 0))  # 刚拉过
        self.clock += workshop_sync.SYNC_SECONDS + 1
        self.assertEqual(self.sync(lambda: 1), (SYNC_SAME, 1))

    def test_switch_source_does_not_inherit_throttle(self):
        with mock.patch.object(workshop_sync, 'index_url', return_value='https://a.example/teams.json') as source:
            self.assertEqual(self.sync(lambda: 1)[1], 1)
            source.return_value = 'https://b.example/teams.json'
            self.assertEqual(self.sync(lambda: 1)[1], 1)
            self.assertEqual(self.sync(lambda: 1)[1], 0)

    def test_failed_sync_tries_again_later(self):
        self.assertEqual(self.sync(ValueError('工坊连不上')), (SYNC_FAILED, 1))
        self.assertEqual(self.sync(lambda: 1)[1], 0)
        self.clock += workshop_sync.SYNC_RETRY + 1
        self.assertEqual(self.sync(lambda: 1, (1, 2)), (SYNC_NEW, 1))


class FollowWorkshopTest(unittest.TestCase):
    def follow(self, sync, sleep=time.sleep):
        logs = []
        with mock.patch.object(workshop_sync, 'sync_workshop', sync):
            workshop_sync.follow_workshop(SimpleNamespace(sleep=sleep, log_info=logs.append))
        return logs

    def test_logs(self):
        self.assertEqual(self.follow(lambda: SYNC_NEW), ['工坊索引有更新, 用新的'])
        self.assertEqual(self.follow(lambda: SYNC_SAME), [])
        self.assertEqual(self.follow(lambda: SYNC_FAILED), ['工坊没连上, 用上次的索引'])

    def test_does_not_wait_forever(self):
        hung = threading.Event()
        self.addCleanup(hung.set)
        with mock.patch.object(workshop_sync, 'TASK_WAIT', 0.2):
            self.assertEqual(self.follow(hung.wait), ['工坊没连上, 用上次的索引'])

    def test_stop_while_waiting(self):
        hung = threading.Event()
        self.addCleanup(hung.set)
        with self.assertRaises(KeyboardInterrupt):  # 玩家点了停止: sleep 里抛出来, 不用等拉完
            self.follow(hung.wait, sleep=mock.Mock(side_effect=KeyboardInterrupt))


if __name__ == '__main__':
    unittest.main()
