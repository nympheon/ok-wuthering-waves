import tempfile
import unittest
from pathlib import Path

from src.coco.endgame.last_runs import count_done, load_last_runs, save_last_run


class LastRunsTest(unittest.TestCase):
    def test_count_done_by_mode(self):
        # 满印记跳过的层这期已经打完了, 也算
        results = [('深境之塔 1 层', '队', '成功', ''), ('深境之塔 2 层', '队', '跳过', '三个印记都拿了'),
                   ('深境之塔 3 层', '队', '失败', '打了 2 次没过')]
        self.assertEqual(count_done('tower', results), 2)
        self.assertEqual(count_done('matrix', [('第 1 队', '', '打完', ''), ('第 2 队', '', '失败', '')]), 1)
        self.assertEqual(count_done('nothing', results), 0)

    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'endgame' / 'last_runs.json'
            save_last_run('tower', [('残响之塔 4 层', '', '成功', '')], planned=6, path=path, now=100.0)
            save_last_run('wastes', [('第 9 层', '', '编好了', '')] * 2, rehearsal=True, path=path, now=200.0)
            save_last_run('matrix', [], path=path)  # 一个都没打不记
            data = load_last_runs(path)
            # 停在半路: 排了 6 层只打了 1 层
            self.assertEqual(data['tower'], {'done': 1, 'total': 6, 'time': 100.0, 'rehearsal': False})
            self.assertEqual(data['wastes'], {'done': 2, 'total': 2, 'time': 200.0, 'rehearsal': True})
            self.assertNotIn('matrix', data)

    def test_missing_or_broken_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'last_runs.json'
            self.assertEqual(load_last_runs(path), {})
            path.write_text('not json', encoding='utf-8')
            self.assertEqual(load_last_runs(path), {})
            save_last_run('tower', [('残响之塔 4 层', '', '成功', '')], path=path, now=1.0)
            self.assertEqual(load_last_runs(path)['tower']['done'], 1)


if __name__ == '__main__':
    unittest.main()
