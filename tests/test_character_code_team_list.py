"""角色代码页左边的队伍列表: 同主C的队挨在一起、头像行、搜索框及底部仅已保存队伍兼容。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import Qt

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TEAMS = [
    ('Aemeath', 'Anna', 'Mornye'),
    ('Brant', 'Changli', 'Lupa'),
    ('Camellya', 'Sanhua', 'Verina'),
    ('Changli', 'Jinhsi', 'Verina'),
    ('Aemeath', 'Linnai', 'Mornye'),
]
NAMES = {'Aemeath': '爱弥斯', 'Anna': '安娜', 'Mornye': '莫宁', 'Brant': '布兰特', 'Changli': '长离', 'Lupa': '露帕',
         'Camellya': '椿', 'Sanhua': '散华', 'Verina': '维里奈', 'Jinhsi': '今汐', 'Linnai': '琳奈',
         'Hsin': '心', 'Lily': '莉莉', 'Suoming': '锁铭'}


class TeamListTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for team in TEAMS:
            path = self.root / '__'.join(team)
            path.mkdir()
            for name in team:
                (path / f'{name}.py').write_text('#' * (500 if name == 'Changli' else 10), encoding='utf-8')
        patcher = mock.patch('src.char.CustomCharLoader.get_custom_team_root', return_value=self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        variants_patch = mock.patch('src.gui.CharacterCodeTab.list_variant_teams', return_value=[])
        variants_patch.start()
        self.addCleanup(variants_patch.stop)

    def test_same_main_dps_stay_together(self):
        from src.gui.CharacterCodeTab import team_list_rows
        rows = team_list_rows(TEAMS, NAMES.get)
        self.assertEqual([names[0] for _team, _order, names in rows], ['爱弥斯', '爱弥斯', '长离', '长离', '椿'])
        self.assertEqual({team for team, _order, _names in rows}, set(TEAMS))

    def test_search_matches_chinese_and_english(self):
        from src.gui.CharacterCodeTab import team_matches_search
        order = ['Aemeath', 'Anna', 'Mornye']
        names = [NAMES[name] for name in order]
        for query in ('', '  ', '莫宁', 'mornye', '爱弥斯 安娜', '莫宁，爱'):
            self.assertTrue(team_matches_search(query, order, names), query)
        for query in ('长离', '莫宁 长离'):
            self.assertFalse(team_matches_search(query, order, names), query)

    def make_tab(self, saved_only=()):
        """只有队伍列表和搜索框的页面: 方法用真的, 别的都不建, 避免整页销毁拖垮后面的界面测试。"""
        from PySide6.QtWidgets import QLineEdit, QListWidget
        from src.gui.CharacterCodeTab import CharacterCodeTab, TeamListDelegate

        class Page:
            _refresh_team_list = CharacterCodeTab._refresh_team_list
            _append_saved_teams = CharacterCodeTab._append_saved_teams
            _apply_team_filter = CharacterCodeTab._apply_team_filter
            _team_row = CharacterCodeTab._team_row
            _mark_team_state = staticmethod(CharacterCodeTab._mark_team_state)
            _update_switch_all_button = _update_code_mode_button = lambda self, *args: None

            def __init__(self):
                self.current_team = None
                self._saved_only = set()
                self.team_list = QListWidget()
                self.team_list.setItemDelegate(TeamListDelegate(self.team_list))
                self.team_search = QLineEdit()
                self.team_search.textChanged.connect(self._apply_team_filter)
                self.team_list.currentRowChanged.connect(self._team_selected)

            def tr(self, text):
                return text

            def _team_selected(self, row):
                self.current_team = tuple(self.team_list.item(row).data(Qt.UserRole))

        page = Page()
        with mock.patch('src.gui.CharacterCodeTab.list_variant_teams', return_value=list(saved_only)):
            page._refresh_team_list()
        # 真的画一遍: 头像、圆点、分隔线、仅已保存项出错会在这里报
        page.team_list.resize(276, 400)
        self.assertFalse(page.team_list.grab().isNull())
        return page

    def test_filter_keeps_the_open_team(self):
        from src.gui.CharacterCodeTab import TEAM_GROUP_START_ROLE, TEAM_ORDER_ROLE
        tab = self.make_tab()
        rows = [tab.team_list.item(row) for row in range(tab.team_list.count())]
        self.assertEqual(len(rows), len(TEAMS))
        mains = [item.data(TEAM_ORDER_ROLE)[0] for item in rows]
        self.assertEqual([bool(item.data(TEAM_GROUP_START_ROLE)) for item in rows],
                         [row > 0 and mains[row] != mains[row - 1] for row in range(len(rows))])

        opened = tab.current_team
        tab.team_search.setText('verina')
        shown = [item for item in rows if not item.isHidden()]
        self.assertEqual(sorted(item.data(TEAM_ORDER_ROLE)[0] for item in shown), ['Camellya', 'Changli'])
        self.assertFalse(shown[0].data(TEAM_GROUP_START_ROLE))
        self.assertEqual(tab.current_team, opened)
        # 搜索着新建、导入一支对不上搜索词的队: 清掉搜索并选中它
        tab._refresh_team_list(('Aemeath', 'Linnai', 'Mornye'))
        self.assertEqual(tab.team_search.text(), '')
        self.assertEqual(tab.current_team, ('Aemeath', 'Linnai', 'Mornye'))
        self.assertEqual(tab._team_row(tab.current_team), tab.team_list.currentRow())

    def test_saved_only_teams_keep_portraits_and_divider(self):
        from src.gui.CharacterCodeTab import (
            TEAM_CODE_STATE_ROLE, TEAM_GROUP_START_ROLE, TEAM_ORDER_ROLE, TEAM_SAVED_ONLY_ROLE,
        )
        saved_team = ('Hsin', 'Lily', 'Suoming')
        tab = self.make_tab(saved_only=[saved_team])
        last = tab.team_list.item(tab.team_list.count() - 1)
        self.assertEqual(tuple(last.data(Qt.UserRole)), saved_team)
        self.assertTrue(last.data(TEAM_SAVED_ONLY_ROLE))
        self.assertIsNone(last.data(TEAM_CODE_STATE_ROLE))
        self.assertTrue(last.data(TEAM_GROUP_START_ROLE))
        self.assertEqual(len(last.data(TEAM_ORDER_ROLE)), 3)
        tab.team_search.setText('lily')
        self.assertFalse(last.isHidden())
        self.assertFalse(last.data(TEAM_GROUP_START_ROLE))


if __name__ == '__main__':
    unittest.main()
