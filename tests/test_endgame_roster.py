"""自动打本的角色库: 漂泊者四种形态分开记、用谁和命座深塔 / 矩阵 / 海墟共用、没勾的人命座也记着、
老文件迁移(第 3 版按本分开勾的合起来)、存读一圈不丢东西。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_endgame_roster
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.char.BaseChar import Elements  # noqa: E402
from src.coco.endgame.characters import ROVER, ROVER_FORMS  # noqa: E402
from src.coco.endgame.roster import Roster, RosterBook, load_book, load_roster, save_book  # noqa: E402


class RoverFormsTest(unittest.TestCase):
    def test_new_roster_has_all_four_forms(self):
        roster = Roster()
        self.assertEqual(roster.owned_rover_forms(), list(ROVER_FORMS))
        self.assertTrue(roster.has(ROVER))
        self.assertIn(ROVER, roster.owned_classes())
        self.assertIsNone(roster.chain(ROVER))  # 不说形态就不知道几链

    def test_forms_are_separate(self):
        roster = Roster()
        roster.set_rover_form(Elements.HAVOC, False)
        roster.set_chain(ROVER, 6, Elements.ELECTRIC)
        self.assertFalse(roster.has(ROVER, Elements.HAVOC))
        self.assertTrue(roster.has(ROVER, Elements.WIND))
        self.assertEqual(roster.chain(ROVER, Elements.ELECTRIC), 6)
        self.assertIsNone(roster.chain(ROVER, Elements.WIND))
        with self.assertRaises(ValueError):
            roster.set_chain(ROVER, 2)
        for form in ROVER_FORMS:
            roster.set_rover_form(form, False)
        self.assertFalse(roster.has(ROVER))
        self.assertNotIn(ROVER, roster.owned_classes())


class BookTest(unittest.TestCase):
    """用谁、命座一份(三个本共用); 不用了命座也留着。"""

    def test_new_book_uses_nobody_but_every_rover_form(self):
        roster = RosterBook().roster()
        self.assertEqual(roster.owned, {})
        self.assertEqual(roster.owned_rover_forms(), list(ROVER_FORMS))

    def test_ticking(self):
        book = RosterBook()
        book.set_used('Hsin')
        book.set_used('Yangyang')
        book.set_rover_used(Elements.HAVOC, False)
        self.assertEqual(set(book.roster().owned), {'Hsin', 'Yangyang'})
        self.assertFalse(book.uses(ROVER, Elements.HAVOC))
        self.assertTrue(book.uses(ROVER))  # 还用别的形态
        self.assertEqual(book.roster().owned_rover_forms(),
                         [form for form in ROVER_FORMS if form != Elements.HAVOC])
        book.set_used('Yangyang', False)
        self.assertFalse(book.uses('Yangyang'))
        book.set_used(ROVER, False)  # 漂泊者不给形态 = 四种一起
        self.assertFalse(book.uses(ROVER))
        self.assertNotIn(ROVER, book.roster().owned_classes())
        with self.assertRaises(ValueError):
            book.set_rover_used(Elements.FIRE)

    def test_chain_survives_unticking(self):
        book = RosterBook()
        book.set_used('Hsin')
        book.set_chain('Hsin', 2)
        book.set_chain(ROVER, 6, Elements.ELECTRIC)
        self.assertEqual(book.roster().chain('Hsin'), 2)
        self.assertEqual(book.roster().chain(ROVER, Elements.ELECTRIC), 6)
        book.set_chain('Camellya', 1)  # 填命座不等于要用
        self.assertNotIn('Camellya', book.roster().owned)
        book.set_used('Hsin', False)  # 不用了, 命座留着; 再勾上还在
        self.assertEqual(book.chain('Hsin'), 2)
        book.set_used('Hsin')
        self.assertEqual(book.roster().chain('Hsin'), 2)
        book.set_chain('Hsin', None)
        self.assertIsNone(book.chain('Hsin'))
        with self.assertRaises(ValueError):
            book.set_chain(ROVER, 2)


class FileTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'endgame_roster.json'

    def tearDown(self):
        self.temp.cleanup()

    def write(self, payload):
        self.path.write_text(json.dumps(payload), encoding='utf-8')

    def test_round_trip(self):
        book = RosterBook()
        book.set_used('Hsin')
        book.set_used('Lily')
        book.set_chain('Hsin', 6)
        book.set_chain('Camellya', 1)  # 没勾, 命座也留着
        book.set_rover_used(Elements.SPECTRO, False)
        book.set_chain(ROVER, 2, Elements.ELECTRIC)
        save_book(book, self.path)
        self.assertEqual(load_book(self.path), book)
        roster = load_roster(self.path)
        self.assertEqual(roster.owned, {'Hsin': {'chain': 6}, 'Lily': {'chain': None}})
        self.assertEqual(roster.owned_rover_forms(), [form for form in ROVER_FORMS if form != Elements.SPECTRO])
        payload = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(payload['version'], 4)
        self.assertNotIn('modes', payload)
        self.assertEqual(payload['chains'], {'Camellya': 1, 'Hsin': 6})
        # 只认 owned / rover_forms 的老版本也读得懂
        old_reader = Roster.from_json(payload)
        self.assertEqual(old_reader.owned, roster.owned)
        self.assertEqual(old_reader.owned_rover_forms(), roster.owned_rover_forms())
        self.assertEqual(old_reader.chain(ROVER, Elements.ELECTRIC), 2)

    def test_version_3_per_mode_ticks_merge(self):
        """第 3 版按本分开勾过: 三个本勾的人合起来(就是它顶层的 owned / rover_forms), 命座照 chains。"""
        self.write({'version': 3,
                    'owned': {'Hsin': {'chain': 2}, 'Lily': {'chain': None}, 'Yangyang': {'chain': None}},
                    'rover_forms': {'SPECTRO': {'chain': 6}, 'HAVOC': {'chain': None}},
                    'chains': {'Hsin': 2, 'Camellya': 1, 'Nobody': 3}, 'rover_chains': {'SPECTRO': 9, 'FIRE': 1},
                    'modes': {'tower': {'members': [], 'rover_forms': ['SPECTRO']},
                              'matrix': {'members': ['Hsin', 'Lily', 'Yangyang'], 'rover_forms': ['SPECTRO', 'HAVOC']},
                              'wastes': {'members': ['Hsin'], 'rover_forms': []}}})
        book = load_book(self.path)
        self.assertEqual(book.members, {'Hsin', 'Lily', 'Yangyang'})  # 深塔原来一个没勾, 现在也用这些人
        self.assertEqual(book.rover_forms, {Elements.SPECTRO, Elements.HAVOC})
        self.assertEqual(book.chains, {'Hsin': 2, 'Camellya': 1})  # 不认识的名字不要, 没勾的命座留着
        self.assertEqual(book.rover_chains, {Elements.SPECTRO: 6})  # 超了按 6 链算, 不是漂泊者形态的不认
        save_book(book, self.path)
        self.assertNotIn('modes', json.loads(self.path.read_text(encoding='utf-8')))
        self.assertEqual(load_book(self.path), book)

    def test_version_2_file(self):
        self.write({'version': 2, 'owned': {'Hsin': {'chain': 2}, 'Lily': {'chain': None}},
                    'rover_forms': {'ELECTRIC': {'chain': 6}, 'WIND': {'chain': None}}})
        book = load_book(self.path)
        self.assertEqual(book.members, {'Hsin', 'Lily'})
        self.assertEqual(book.rover_forms, {Elements.ELECTRIC, Elements.WIND})
        self.assertEqual(book.chains, {'Hsin': 2})
        self.assertEqual(book.rover_chains, {Elements.ELECTRIC: 6})

    def test_version_1_file_migrates(self):
        # 第 1 版: 漂泊者记在 owned 里(没分形态), 没有 rover_forms
        self.write({'version': 1, 'owned': {'Hsin': {'chain': 6}, 'Rover': {'chain': 6}, 'Nobody': {'chain': 1}},
                    'scanned_at': None})
        roster = load_roster(self.path)
        self.assertEqual(roster.owned, {'Hsin': {'chain': 6}})
        self.assertEqual(roster.owned_rover_forms(), list(ROVER_FORMS))
        for form in ROVER_FORMS:
            self.assertEqual(roster.chain(ROVER, form), 6)

    def test_no_forms_saved_means_none_used(self):
        self.write({'version': 2, 'owned': {}, 'rover_forms': {}})
        self.assertFalse(load_roster(self.path).has(ROVER))

    def test_broken_or_missing_file_starts_fresh(self):
        self.assertEqual(load_book(self.path), RosterBook())
        self.path.write_text('{not json', encoding='utf-8')
        roster = load_roster(self.path)
        self.assertEqual(roster.owned, {})
        self.assertTrue(roster.has(ROVER))
        self.write(['not', 'a', 'dict'])
        self.assertEqual(load_book(self.path), RosterBook())


if __name__ == '__main__':
    unittest.main()
