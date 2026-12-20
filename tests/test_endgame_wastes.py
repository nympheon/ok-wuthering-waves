"""自动海墟的读字和信物(不起游戏): 地图找层、海域详情读分和抗性、信物一览认格子, 信物的名字、属性、次数。

读字的数据是 12-09 2K 实机截图的 OCR 原文(tests/data/wastes_pages_2560x1440.json), 带着真实的错字和截断
(「—」认成「一」、名字被省略号截掉、「∞」认成 8)。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_endgame_wastes
"""
import datetime
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.char.BaseChar import Elements  # noqa: E402
from src.coco.endgame import wastes_run as run  # noqa: E402
from src.coco.endgame import wastes_tokens as tokens  # noqa: E402
from src.coco.endgame.axis_catalog import KIND_NATIVE, MODE_LABELS, MODE_WASTES, SOURCE_NATIVE, AxisEntry  # noqa: E402
from src.coco.endgame.planner import WASTES_ENDLESS, PlanOptions, plan_wastes  # noqa: E402
from src.coco.endgame.roster import Roster  # noqa: E402
from src.coco.endgame.WastesTask import WastesTask  # noqa: E402
from src.coco.team_refresh import TeamChangedException  # noqa: E402

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'wastes_pages_2560x1440.json')
with open(DATA, encoding='utf-8') as f:
    PAGES = json.load(f)


def roster_of(*names):
    roster = Roster()
    for name in names:
        roster.set_owned(name)
    return roster


def rows(name):
    return [run.Text(x, y, text) for text, x, y in PAGES[name]]


def title(name):
    return run.join(run.texts_in(rows(name), 0, 0, 1075, 144))


class CombatTransitionTest(unittest.TestCase):
    def test_combat_loop_reloads_the_second_half_team(self):
        task = WastesTask.__new__(WastesTask)
        first = Mock()
        first.perform.side_effect = TeamChangedException()
        second = Mock()
        task.in_combat = Mock(side_effect=[True, True, False])
        task.get_current_char = Mock(side_effect=[first, second])
        task.in_team = Mock(return_value=(False, 0, 0))
        task.log_info = Mock()
        task.reset_combat_state = Mock()
        task.load_chars = Mock(return_value=True)
        task.force_abyss_combat = Mock()
        task.lock_first_target = Mock()
        task.combat_end = Mock()

        task.combat_loop()

        task.reset_combat_state.assert_called_once_with('wastes team changed')
        task.load_chars.assert_called_once_with()
        task.force_abyss_combat.assert_called_once_with()
        task.lock_first_target.assert_called_once_with()
        second.perform.assert_called_once_with()
        self.assertIsNone(task._team_refresh)


class PageTest(unittest.TestCase):
    def test_pages(self):
        names = ('map_level9', 'map_abyss', 'map_forbidden_top', 'detail_level9', 'detail_endless', 'detail_level7',
                 'detail_level1', 'picker_top', 'picker_cut_gold')
        self.assertEqual([run.parse_page(title(name)) for name in names],
                         [run.PAGE_MAP] * 3 + [run.PAGE_DETAIL] * 4 + [run.PAGE_PICKER] * 2)
        self.assertFalse(run.parse_page('周期挑战'))  # 不是海墟的页面

    def test_zone_go(self):
        # 周期挑战页: 再生海域、禁忌海域各一张卡, 「前往」归给它上面最近的标题(左边列表里的「再生海域」不算)
        page = rows('book_wastes')
        self.assertEqual((run.zone_go(page, run.VIEW_GAP).x, run.zone_go(page, run.VIEW_GAP).y), (2260, 483))
        self.assertEqual((run.zone_go(page, run.VIEW_FORBIDDEN).x, run.zone_go(page, run.VIEW_FORBIDDEN).y),
                         (2261, 930))
        self.assertIsNone(run.zone_go(rows('map_level9'), run.VIEW_GAP))


class MapTest(unittest.TestCase):
    """地图上一层 = 层号 + 下面的海域名; 点层号右边的船身进详情。名字从上到下就是连着的层号, 读到的层号投票定是哪几层;
    这层不在这段就点右边箭头跳(禁忌海域顶上 ⇄ 再生海域 7、8 层 ⇄ 无尽湍渊), 在这段没露出来就滚。"""

    def test_click_visible_level(self):
        view = run.parse_map(rows('map_level9'))
        self.assertEqual((view.view, view.names), (run.VIEW_GAP, {8: '涡流', 9: '急潮', 10: '狂澜'}))
        self.assertEqual(view.refresh, datetime.timedelta(days=11, hours=17))
        action, point = run.map_move(view, 9)
        self.assertEqual(action, 'click')
        self.assertEqual(point, (1682 + run.HULL_OFFSET[0], 1124 + run.HULL_OFFSET[1]))
        self.assertTrue(run.safe_to_click(point))
        self.assertEqual(run.map_move(view, 10), ('wheel', -run.MAP_NUDGE))  # 10 层的名字在左下按钮旁边、船在底边上
        self.assertEqual(run.map_move(view, 11), ('wheel', -run.MAP_SEARCH_NOTCHES))  # 11 层还在下面
        self.assertEqual(run.map_move(view, 2), ('up', ''))  # 禁忌海域: 跳上去
        self.assertEqual(run.map_move(view, run.WASTES_ENDLESS), ('down', ''))

    def test_edge_levels_nudge_and_lost(self):
        view = run.parse_map(rows('map_level8_only'))
        self.assertEqual(view.names, {7: '险滩', 8: '涡流', 9: '急潮'})
        self.assertEqual(run.map_move(view, 9), ('wheel', -run.MAP_NUDGE))  # 9 层在底边上: 往下挪一点再点
        self.assertEqual(run.map_move(view, 7), ('wheel', run.MAP_NUDGE))  # 7 层在顶上
        self.assertEqual(run.map_move(run.parse_map(rows('map_lost')), 9), ('lost', ''))

    def test_small_window_misreads(self):
        # 1080p 下(12-09 拿 2K 截图缩到 1920 读的): 左下「信物」认成「言物」, 不能混进层的名字把下面的层号排错
        page = [run.Text(x, y, '言物' if text == '信物' else text) for x, y, text in rows('map_level8_only')]
        self.assertEqual(run.parse_map(page).names, {7: '险滩', 8: '涡流', 9: '急潮'})
        # 层的名字滚到按钮旁边照样认(12-09 打完 7 层回地图时「涡流」在 (632, 1084)), 按钮那块以外不按按钮的字排除
        self.assertEqual([row.text for row in run.map_names([run.Text(632, 1084, '涡流'), run.Text(366, 1058, '无尽记')])],
                         ['涡流'])
        self.assertEqual([row.text for row in run.map_names([run.Text(1200, 600, '言物')])], ['言物'])
        # 离刷新的天数多认出一个「1」: 不信(存抗性、金色信物的过期时间用它)
        self.assertEqual(run.parse_refresh('再生海域刷新时间：11天17小时'), datetime.timedelta(days=11, hours=17))
        self.assertIsNone(run.parse_refresh('再生海域刷新时间：111天17小时'))

    def test_level_name_check(self):
        # 进了海域详情核对是不是这层: 1080p 下「涡流」常认成「呙流」, 差一个字也算; 正好是地图上别的层的名字不算
        self.assertTrue(run.same_level_name('涡流', '涡流'))
        self.assertTrue(run.same_level_name('呙流', '涡流', ['险滩', '急潮']))
        self.assertTrue(run.same_level_name('涡流', '涡流—', ['险滩']))
        self.assertFalse(run.same_level_name('险滩', '急潮', ['涡流']))
        self.assertFalse(run.same_level_name('涡流', '急流', ['急流', '险滩']))
        self.assertTrue(run.same_level_name('海妖葬地', '海妖葬他'))
        self.assertFalse(run.same_level_name('海妖葬地', '无光祸墟'))
        self.assertFalse(run.same_level_name('涡流', '涡'))

    def test_gap_start(self):
        # 从湍渊点向上箭头到的再生海域开头: 7、8 层
        view = run.parse_map(rows('map_gap_start') + rows('map_gap_start_digits'))
        self.assertEqual((view.view, view.names), (run.VIEW_GAP, {7: '险滩', 8: '涡流'}))
        self.assertEqual(run.map_move(view, 7)[0], 'click')
        self.assertEqual(run.map_move(view, 10), ('wheel', -run.MAP_SEARCH_NOTCHES))

    def test_back_from_result(self):
        # 12-09 打完 7 层点「返回海墟」回来: 副标题还写禁忌海域, 画面上是 7、8 层(8 层名字在左下按钮旁边);
        # 找 9 层直接往下滚, 不跳箭头
        view = run.parse_map(rows('map_after_result') + rows('map_after_result_digits'))
        self.assertEqual((view.view, view.names), (run.VIEW_FORBIDDEN, {7: '险滩', 8: '涡流'}))
        self.assertEqual(run.map_move(view, 9), ('wheel', -run.MAP_SEARCH_NOTCHES))
        self.assertEqual(run.map_move(view, 2), ('wheel', run.MAP_SEARCH_NOTCHES))
        action, point = run.map_move(view, 8)
        self.assertEqual(action, 'click')
        self.assertTrue(run.safe_to_click(point))

    def test_forbidden_levels(self):
        # 禁忌海域顶上: 层号压在锚的图上, 整屏读字一个都没读到, 放大单读的补上; 名字是固定的, 一个层号都没有也认得出
        top = run.parse_map(rows('map_forbidden_top') + rows('map_forbidden_top_digits'))
        self.assertEqual((top.view, top.names), (run.VIEW_FORBIDDEN, {1: '海妖葬地', 2: '无光祸墟', 3: '湮雾深巢'}))
        self.assertEqual(run.map_move(top, 1), ('click', (1395 + run.HULL_OFFSET[0], 317 + run.HULL_OFFSET[1])))
        self.assertEqual(run.map_move(top, 4), ('wheel', -run.MAP_SEARCH_NOTCHES))
        self.assertEqual(run.map_move(top, 9), ('down', ''))
        self.assertEqual(run.parse_map(rows('map_forbidden_top')).names, top.names)
        # 读错的层号(「1」认成「7」)投出来超出这段看得到的范围, 不算
        wrong = run.parse_map(rows('map_forbidden_top') + [run.Text(1395, 317, '7')])
        self.assertEqual(wrong.names, top.names)
        mid = run.parse_map(rows('map_forbidden_mid') + rows('map_forbidden_mid_digits'))
        self.assertEqual((mid.view, mid.names), (run.VIEW_FORBIDDEN, {4: '哀潮雾廊', 5: '陨星流海'}))
        self.assertEqual(run.map_move(mid, 1), ('wheel', run.MAP_SEARCH_NOTCHES))
        self.assertEqual(run.map_move(mid, 5)[0], 'click')
        low = run.parse_map(rows('map_forbidden_low') + rows('map_forbidden_low_digits'))
        self.assertEqual((low.view, low.names), (run.VIEW_FORBIDDEN, {6: '沉骨回湾', 7: '险滩'}))
        self.assertEqual(run.map_move(low, 6)[0], 'click')
        self.assertEqual(run.map_move(low, 9), ('wheel', -run.MAP_SEARCH_NOTCHES))  # 7 层露着: 再生海域就在下面

    def test_zones(self):
        self.assertEqual([run.level_zone(level) for level in (1, 6, 7, 11, run.WASTES_ENDLESS)],
                         [run.VIEW_FORBIDDEN, run.VIEW_FORBIDDEN, run.VIEW_GAP, run.VIEW_GAP, run.VIEW_ABYSS])
        self.assertEqual(run.map_move(run.MapView(), 9), ('lost', ''))  # 哪段都没认出

    def test_abyss(self):
        view = run.parse_map(rows('map_abyss'))
        self.assertEqual((view.view, view.endless, view.levels), (run.VIEW_ABYSS, (1106, 790), {}))
        self.assertEqual(run.endless_point(view), run.ENDLESS_HULL)
        self.assertEqual(run.map_move(view, run.WASTES_ENDLESS), ('click', run.ENDLESS_HULL))
        self.assertEqual(run.map_move(view, 3), ('up', ''))


class DetailTest(unittest.TestCase):
    def test_level_detail(self):
        detail = run.parse_detail(rows('detail_level9'))
        self.assertEqual(detail.name, '急潮')
        self.assertEqual([(half, info.score, info.resisted) for half, info in detail.halves.items()],
                         [('upper', 2220, (Elements.ELECTRIC,)), ('lower', 2220, (Elements.ELECTRIC,))])
        self.assertEqual((detail.total, detail.targets, detail.top_target), (4440, (1500, 2500, 3500), 3500))
        self.assertEqual((detail.started, detail.maxed, detail.endless), (True, True, False))
        self.assertEqual(run.resist_slots(9, detail), {'wastes|9|upper': (Elements.ELECTRIC,),
                                                       'wastes|9|lower': (Elements.ELECTRIC,)})

    def test_never_fought_level(self):
        # 7 层没打过: 0 分, 右下是「开启挑战」(没有「重置」)
        detail = run.parse_detail(rows('detail_level7'))
        self.assertEqual((detail.name, detail.total, detail.targets), ('险滩', 0, (1500, 2000, 2500)))
        self.assertEqual([info.score for info in detail.halves.values()], [0, 0])
        self.assertEqual((detail.started, detail.maxed, detail.endless), (False, False, False))

    def test_forbidden_level(self):
        # 禁忌海域的海域详情和再生海域一样
        detail = run.parse_detail(rows('detail_level1'))
        self.assertEqual((detail.name, detail.total, detail.targets), ('海妖葬地', 1700, (800, 1200, 1600)))
        self.assertEqual([info.score for info in detail.halves.values()], [710, 990])
        self.assertEqual((detail.started, detail.maxed), (True, True))

    def test_endless_detail(self):
        detail = run.parse_detail(rows('detail_endless'))
        self.assertEqual((detail.name, detail.endless), ('无尽湍渊', True))
        self.assertEqual([info.score for info in detail.halves.values()], [2590, 5600])
        self.assertEqual((detail.total, detail.targets, detail.maxed), (8190, (3500, 4000, 4500), True))

    def test_team_rows_follow_the_layout(self):
        # 「怪物特性」有抗性标签(9 层导电抗性)那行高一截, 下面整页往下挪: 队伍一 +13、队伍二 +29;
        # 怪物特性「无」的(7 层、1 层、无尽湍渊)就是量坐标的版式。12-09 9~11 层下半编队全失败就是没挪(队伍二认不出人)
        shifts = {name: run.row_shift(run.parse_detail(rows(name)))
                  for name in ('detail_level9', 'detail_level7', 'detail_level1', 'detail_endless')}
        self.assertEqual(shifts, {'detail_level9': {'upper': 13, 'lower': 29},
                                  'detail_level7': {'upper': 0, 'lower': 0},
                                  'detail_level1': {'upper': -3, 'lower': 0},
                                  'detail_endless': {'upper': 0, 'lower': 0}})
        spots = run.team_spots('lower', shifts['detail_level9']['lower'])
        self.assertEqual((spots.row, spots.token), ((1150, 1047), (2183, 1049)))
        self.assertEqual(spots.circles, ((1505, 1047), (1655, 1047), (1803, 1047)))
        self.assertEqual(run.team_spots('upper'), run.TeamSpots((1150, 560), (2180, 560), run.TEAM_CIRCLES['upper']))

    def test_team_rows_without_labels(self):
        # 「队伍一/二」字没读到: 按半场标题的位置估, 有抗性标签的再多挪 14
        def without_labels(name):
            return [row for row in rows(name) if not row.text.startswith('队伍')]
        self.assertEqual(run.row_shift(run.parse_detail(without_labels('detail_level9'))), {'upper': 13, 'lower': 28})
        self.assertEqual(run.row_shift(run.parse_detail(without_labels('detail_level7'))), {'upper': 0, 'lower': 0})
        # 「一」认成破折号也认; 不在半场标题下面那一段的「队伍X」不算
        page = [run.Text(row.x, row.y, '队伍—') if row.text == '队伍一' else row for row in rows('detail_level9')]
        page.append(run.Text(1090, 300, '队伍二'))
        detail = run.parse_detail(page)
        self.assertEqual((detail.halves['upper'].team_y, detail.halves['lower'].team_y), (548, 1019))

    def test_result_page(self):
        # 12-09 实打 7 层的结算: 「挑战结束」, 点「返回海墟」回去(esc 没用, 「继续挑战」不点)
        result = run.parse_result(rows('result_level7'))
        self.assertEqual((result.total, result.halves, result.record, result.back),
                         (2900, {'upper': 1410, 'lower': 1490}, True, (911, 1258)))
        self.assertEqual(run.result_text(result), '2900 分(上半 1410 / 下半 1490), 新纪录')
        self.assertIsNone(run.parse_result(rows('detail_level7')))  # 不是结算页
        self.assertEqual(run.parse_result([run.Text(1279, 444, '挑战结束')]).back, run.RESULT_BACK)  # 按钮字没认到
        self.assertEqual(run.result_text(None), '')

    def test_resist_cache_expires_with_the_period(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'wastes_levels.json'
            now = datetime.datetime(2026, 12, 9, 15, 0)
            run.save_resist({'wastes|9|upper': (Elements.ELECTRIC,)}, datetime.timedelta(days=11, hours=17), path, now)
            run.save_resist({'wastes|10|lower': (Elements.FIRE, Elements.ICE)}, path=path, now=now)  # 合并, 过期时间留着
            expected = {'wastes|9|upper': (Elements.ELECTRIC,), 'wastes|10|lower': (Elements.FIRE, Elements.ICE)}
            self.assertEqual(run.load_resist(path, now + datetime.timedelta(days=11)), expected)
            self.assertEqual(run.load_resist(path, now + datetime.timedelta(days=12)), {})  # 换期了
            self.assertEqual(run.load_resist(Path(folder) / 'none.json'), {})


PURPLE_NAMES = ['眷属-珍奇契约', '狂欢者—船长印章', '镌刻者—长夜孤灯', '希冀者—长夜孤灯', '编造者—长夜孤灯', '慰藉者—长夜孤灯']


class PickerTest(unittest.TestCase):
    """信物一览: 四排(金紫蓝绿), 每格名字被截断、横线认成「一」; 右上是现在选中的那个, 右下按钮能不能带。"""

    def test_cells_map_to_tokens(self):
        catalog = tokens.catalog(tokens.GOLD_DEFAULT)
        picker = run.parse_picker(rows('picker_top'))
        self.assertEqual(tokens.find_token(picker.title, catalog).name, '狂欢者—船长印章')
        self.assertEqual((picker.unlimited, picker.button, picker.usable), (False, '携带', True))
        names = {(cell.tier, cell.column): run.cell_token(cell, catalog).name for cell in picker.cells}
        self.assertEqual([names[(tokens.GOLD, column)] for column in range(3)], ['黄金信物1', '黄金信物2', '黄金信物3'])
        self.assertEqual([names[(tokens.PURPLE, column)] for column in range(6)], PURPLE_NAMES)
        self.assertEqual([names[(tokens.BLUE, column)] for column in range(3)],
                         ['审判-遗落令旗', '布道-遗落令旗', '游猎-遗落令旗'])
        cell = picker.cell(tokens.PURPLE, 4)
        self.assertEqual(run.find_cell(picker, tokens.find_token('编造者', catalog), catalog), cell)
        x1, y1, x2, y2 = cell.count_box  # 次数那一小块(放大了单独读)
        self.assertTrue(x1 < cell.point[0] + 61 < x2 and y1 < cell.point[1] + 43 < y2)

    def test_gold_by_position(self):
        # 金色按位置认; 格子下面的名字和记着的这期名字对不上(换期了 / 没读过)就得挨个点开重读
        picker = run.parse_picker(rows('picker_top'))
        self.assertFalse(run.gold_stale(picker, tokens.catalog(tokens.GOLD_DEFAULT)))
        self.assertTrue(run.gold_stale(picker, tokens.catalog()))
        new_period = [('那熔铸万象的熔炉', Elements.FIRE)] + list(tokens.GOLD_DEFAULT[1:])
        self.assertTrue(run.gold_stale(picker, tokens.catalog(new_period)))
        unknown = tokens.catalog()
        self.assertEqual(run.cell_token(picker.cell(tokens.GOLD, 2), unknown).name, '黄金信物3')

    def test_green_row_by_column(self):
        catalog = tokens.catalog()
        picker = run.parse_picker(rows('picker_scrolled'))  # 无尽湍渊里打开的: 都是 ∞
        self.assertTrue(picker.unlimited)
        greens = [run.cell_token(picker.cell(tokens.GREEN, column), catalog) for column in range(6)]
        self.assertEqual([token.element for token in greens], list(tokens.GREEN_ORDER))
        self.assertEqual([token.name for token in greens[:2]], ['冷凝-锈蚀古币', '衍射-锈蚀古币'])
        self.assertEqual(tokens.find_token(picker.title, catalog).name, '游猎-遗落令旗')

    def test_gold_row_cut_off(self):
        # 打开时停在现在带的(衍射)上, 金色那排被标题挡了一半: 不算露出来(任务先点滚动条上头)
        catalog = tokens.catalog(tokens.GOLD_DEFAULT)
        picker = run.parse_picker(rows('picker_cut_gold'))
        self.assertEqual(tokens.find_token(picker.title, catalog).name, '衍射-锈蚀古币')
        self.assertFalse(any(cell.tier == tokens.GOLD for cell in picker.cells))
        self.assertIsNone(run.find_cell(picker, catalog[0], catalog))
        self.assertFalse(run.gold_stale(picker, tokens.catalog()))  # 没露出来的不算对不上
        self.assertEqual([picker.cell(tokens.PURPLE, column).count for column in (3, 4)], [0, 2])

    def test_carry_button(self):
        self.assertEqual([run.Picker(button=text).usable for text in ('携带', '数量不足', '未解锁', '')],
                         [True, False, False, True])

    def test_counts(self):
        self.assertEqual([run.parse_count(text) for text in ('0', '1', '2', ' 2 ', '∞', '8', 'oo', '3', '', None)],
                         [0, 1, 2, 2, run.UNLIMITED, run.UNLIMITED, run.UNLIMITED, None, None, None])


class TokenTest(unittest.TestCase):
    def test_names(self):
        catalog = tokens.catalog(tokens.GOLD_DEFAULT)
        self.assertEqual([token.name for token in catalog[:4]], ['黄金信物1', '黄金信物2', '黄金信物3', '眷属-珍奇契约'])
        self.assertEqual(tokens.find_token('慰藉者一', catalog).name, '慰藉者—长夜孤灯')
        self.assertEqual(tokens.find_token('那灵感涌...', catalog).name, '黄金信物2')  # 这期的名字也认
        self.assertEqual(tokens.find_token('黄金信物3', catalog).title, '那点燃永夜的炬火')
        self.assertEqual(tokens.find_token('冷凝-锈蚀...', catalog).element, Elements.ICE)
        self.assertIsNone(tokens.find_token('那', catalog))  # 太短: 三个金色都对得上
        self.assertIsNone(tokens.find_token('', catalog))
        self.assertEqual([token.limited for token in catalog[:5]], [True, True, True, False, True])  # 眷属不限次数
        self.assertFalse(tokens.find_token('审判', catalog).limited)
        self.assertIn('黄金信物1(这期: 那倒映彼方的明镜)', tokens.token_tip(catalog[0]))

    def test_gold_from_description(self):
        self.assertEqual(tokens.gold_element('角色造成虚湮效应伤害时……'), Elements.HAVOC)
        self.assertEqual(tokens.gold_element('聚爆效应的伤害提升'), Elements.FIRE)
        self.assertIsNone(tokens.gold_element('所有属性伤害加深25%'))
        gold = [('那熔铸万象的熔炉', Elements.FIRE)]
        self.assertEqual([(token.name, token.title, token.element) for token in tokens.gold_tokens(gold)],
                         [('黄金信物1', '那熔铸万象的熔炉', Elements.FIRE), ('黄金信物2', '', None), ('黄金信物3', '', None)])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'wastes_tokens.json'
            now = datetime.datetime(2026, 12, 22)
            self.assertEqual(tokens.load_gold(path, datetime.datetime(2026, 12, 9)), list(tokens.GOLD_DEFAULT))
            self.assertEqual(tokens.load_gold(path, now), [])  # 内置的那期过了, 还没读过
            tokens.save_gold(gold, datetime.timedelta(days=11), path, now)
            self.assertEqual(tokens.load_gold(path, now), gold)
            self.assertEqual(tokens.load_gold(path, now + datetime.timedelta(days=12)), [])  # 换期了

    def test_choose_counts_uses(self):
        catalog = tokens.catalog(tokens.GOLD_DEFAULT)
        captain = '狂欢者—船长印章'
        supply = {}
        picked = []
        for _ in range(3):
            token, note = tokens.choose(Elements.ELECTRIC, supply, catalog)
            tokens.spend(token, supply)
            picked.append((token.name, note))
        self.assertEqual(picked, [('黄金信物2', ''), ('黄金信物2', ''), (captain, '')])
        token, note = tokens.choose(Elements.ELECTRIC, supply, catalog, wanted='黄金信物2')
        self.assertEqual((token.name, note), (captain, f'黄金信物2两次用完了, 改带{captain}'))
        token, note = tokens.choose(Elements.ELECTRIC, supply, catalog, wanted='黄金信物2', endless=True)
        self.assertEqual((token.name, note), ('黄金信物2', ''))  # 无尽湍渊不限次数
        token, _note = tokens.choose(Elements.FIRE, {}, catalog)
        self.assertEqual(token.name, captain)  # 没有对得上热熔的金色
        token, _note = tokens.choose(None, {}, catalog)
        self.assertEqual(token.name, captain)  # 认不出主C 属性: 只挑不看属性的
        token, _note = tokens.choose(Elements.ELECTRIC, {}, tokens.catalog())
        self.assertEqual(token.name, captain)  # 这期金色还没读过: 不挑金色


class LevelJobTest(unittest.TestCase):
    def test_jobs_in_level_order(self):
        teams = [('Hsin', 'Lily', 'Suoming'), ('Aemeath', 'Linnai', 'Mornye')]
        entries = [AxisEntry(members=tuple(sorted(team, key=str.casefold)), source=SOURCE_NATIVE, kind=KIND_NATIVE,
                             name='内置代码', modes=frozenset(MODE_LABELS)) for team in teams]
        roster = roster_of(*(name for team in teams for name in team))
        plan = plan_wastes(entries, roster, PlanOptions(allow_generic=False))
        jobs, notes = run.level_jobs(plan)
        self.assertEqual(([job.level for job in jobs], notes), ([9, 10, 11, WASTES_ENDLESS], []))
        self.assertEqual((jobs[-1].label, jobs[-1].endless, jobs[-1].zone), ('无尽湍渊', True, run.VIEW_ABYSS))
        self.assertEqual(set(jobs[0].picks), {'upper', 'lower'})
        plan = plan_wastes(entries, roster, PlanOptions(allow_generic=False, wastes_levels=(3, 11)))
        jobs, _notes = run.level_jobs(plan)
        self.assertEqual([(job.level, job.zone) for job in jobs], [(3, run.VIEW_FORBIDDEN), (11, run.VIEW_GAP)])
        # 人不够两队: 这层不打, 写原因
        plan = plan_wastes(entries[:1], roster_of(*teams[0]), PlanOptions(allow_generic=False))
        jobs, notes = run.level_jobs(plan)
        self.assertEqual(jobs, [])
        self.assertTrue(notes and all('上下半没都排上队' in note for note in notes))


if __name__ == '__main__':
    unittest.main()
