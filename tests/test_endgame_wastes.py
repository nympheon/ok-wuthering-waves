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
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.char.BaseChar import Elements  # noqa: E402
from src.coco.endgame import wastes_run as run  # noqa: E402
from src.coco.endgame import wastes_tokens as tokens  # noqa: E402
from src.coco.endgame.axis_catalog import KIND_NATIVE, MODE_LABELS, MODE_WASTES, SOURCE_NATIVE, AxisEntry  # noqa: E402
from src.coco.endgame.formation import ELEMENT_HUES  # noqa: E402
from src.coco.endgame.planner import WASTES_ENDLESS, WASTES_LOWER, WASTES_UPPER, PlanOptions, plan_wastes  # noqa: E402
from src.coco.endgame.roster import Roster  # noqa: E402
from src.coco.endgame.WastesTask import WastesTask  # noqa: E402
from src.coco.team_refresh import TeamChangedException  # noqa: E402
from src.coco.endgame.wastes_model import NEUTRAL  # noqa: E402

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


def monster_frame(elements, tab=WASTES_UPPER):
    """怪物详情的假画面(2560x1440, 照 12-21 实机量的位置): 选中的页签土黄底; 每只怪「Lv.100」左边 50 见方的属性图标,
    框线是属性色(None: 灰框 = 物理), 里面深色底。"""
    frame = np.zeros((1440, 2560, 3), np.uint8)
    x, y = run.MONSTER_TAB_PROBE[tab]
    frame[y - 12:y + 12, x - 40:x + 40] = (91, 131, 163)
    for (level_x, level_y), element in zip(((625, 848), (1273, 848), (1920, 848), (625, 1022)), elements):
        left, top = level_x - 120, level_y - 23
        frame[top:top + 49, left:left + 50] = (40, 40, 46)
        if element is None:
            color = (150, 150, 150)
        else:
            color = cv2.cvtColor(np.uint8([[[ELEMENT_HUES[element], 150, 220]]]), cv2.COLOR_HSV2BGR)[0, 0].tolist()
        cv2.rectangle(frame, (left, top), (left + 49, top + 48), color, 3)
    return frame


class MonsterDetailTest(unittest.TestCase):
    """无尽湍渊「怪物特性」写「无」, 放大镜里每只怪有属性(12-21 实机: 上下半各 3 只冷凝、1 只湮灭; 怪抗自己的属性)。
    字是实机截图的 OCR(monsters_upper / monsters_lower), 画面是照实机位置画的假图标。"""
    UPPER = (Elements.ICE, Elements.HAVOC, Elements.ICE, Elements.ICE)

    def test_page_and_magnifier(self):
        panel = run.join(run.texts_in(rows('monsters_upper'), 140, 130, 700, 200))  # 标题在共鸣模态面板标题那块
        self.assertEqual(run.parse_page(panel), run.PAGE_MONSTERS)
        detail = run.parse_detail(rows('detail_endless'))
        self.assertEqual(run.monster_halves(detail), [WASTES_UPPER, WASTES_LOWER])
        # 放大镜在「怪物特性」那行右头(实机 上半 336、下半 788; 这份 OCR 里「怪物特性无」在 796)
        self.assertEqual([run.magnifier_point(detail.halves[half]) for half in run.monster_halves(detail)],
                         [(2366, 336), (2366, 796)])
        self.assertEqual(run.magnifier_point(run.Half(name='无尽湍渊', score=None, y=271)), (2366, 333))  # 没读到那行字
        self.assertEqual(run.monster_halves(run.parse_detail(rows('detail_level9'))), [])  # 写了导电抗性: 不用看

    def test_read_monsters(self):
        frame = monster_frame(self.UPPER)
        self.assertEqual(run.monster_tab(frame), WASTES_UPPER)
        monsters = run.read_monsters(rows('monsters_upper'), frame)
        self.assertEqual([monster.name for monster in monsters], ['破霜猎手', '刺玫菇', '釉变幼岩', '持刃贵族'])
        self.assertEqual(tuple(monster.element for monster in monsters), self.UPPER)
        self.assertEqual(run.monsters_text(monsters), '冷凝 3/4、湮灭 1/4')
        small = cv2.resize(frame, (1920, 1080), interpolation=cv2.INTER_AREA)  # 1080p 一样认
        self.assertEqual((run.monster_tab(small), run.read_monsters(rows('monsters_upper'), small)),
                         (WASTES_UPPER, monsters))
        # 下半(「LV.100」也认); 灰框(物理)不算抗什么, 但算在总数里
        lower = monster_frame((Elements.HAVOC, None, Elements.ICE, Elements.ICE), tab=WASTES_LOWER)
        self.assertEqual(run.monster_tab(lower), WASTES_LOWER)
        found = run.read_monsters(rows('monsters_lower'), lower)
        self.assertEqual([(monster.name, monster.element) for monster in found],
                         [('矿岩熊蜂', Elements.HAVOC), ('雪鬃狼', None), ('釉变幼岩', Elements.ICE),
                          ('持刃贵族', Elements.ICE)])
        self.assertEqual(run.monsters_text(found), '冷凝 2/4、湮灭 1/4')
        self.assertEqual((run.monsters_text(()), run.monsters_text(found[1:2])), ('没读到', '1 只都不抗'))
        self.assertIsNone(run.monster_tab(np.zeros((1440, 2560, 3), np.uint8)))  # 两个页签都没亮: 还没开好

    def test_monster_cache(self):
        monsters = run.monster_slots(WASTES_ENDLESS, {WASTES_UPPER: (run.Monster('破霜猎手', Elements.ICE),
                                                                     run.Monster('某怪', None)), WASTES_LOWER: ()})
        self.assertEqual(list(monsters), [f'wastes|{WASTES_ENDLESS}|upper'])  # 没读到的半场不放
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'wastes_levels.json'
            now = datetime.datetime(2026, 12, 21, 6, 0)
            run.save_resist({}, datetime.timedelta(days=13), path, now, monsters=monsters)
            run.save_resist({'wastes|9|upper': (Elements.WIND,)}, path=path, now=now)  # 合并, 读到的怪留着
            self.assertEqual(run.load_monsters(path, now), monsters)
            self.assertEqual(run.load_resist(path, now), {'wastes|9|upper': (Elements.WIND,)})
            self.assertEqual(run.load_monsters(path, now + datetime.timedelta(days=14)), {})  # 换期了
            self.assertEqual(run.load_monsters(Path(folder) / 'none.json'), {})


PURPLE_NAMES = ['眷属-珍奇契约', '狂欢者—船长印章', '镌刻者—长夜孤灯', '希冀者—长夜孤灯', '编造者—长夜孤灯', '慰藉者—长夜孤灯']
GOLD_12_09 = tokens.GOLD_DEFAULT  # 12-09 实机读的那期: 明镜(虚湮)、巧技(电磁/导电)、炬火(气动)
GOLD_12_21 = tokens.GOLD_PERIODS[1][2]  # 下一期: 幽寂(偏移)、回声(热熔/普攻)、咏赞(声骸)
CAPTAIN = '狂欢者—船长印章'


def damage_of(*members, form=None):
    """一支队的伤害构成(挑信物按这个算)。"""
    from src.coco.endgame.characters import team_modes
    from src.coco.endgame.damage_profile import team_damage
    return team_damage(members, form, team_modes(members, None, form))


def gains(team, catalog):
    return {token.name: round(tokens.token_gain(token, team), 3) for token in catalog}


class PickerTest(unittest.TestCase):
    """信物一览: 四排(金紫蓝绿), 每格名字被截断、横线认成「一」; 右上是现在选中的那个, 右下按钮能不能带。"""

    def test_cells_map_to_tokens(self):
        catalog = tokens.catalog(tokens.GOLD_DEFAULT)
        picker = run.parse_picker(rows('picker_top'))
        self.assertEqual(tokens.find_token(picker.title, catalog).name, '狂欢者—船长印章')
        self.assertEqual((picker.unlimited, picker.button, picker.usable), (False, '携带', True))
        names = {(cell.tier, cell.column): run.cell_token(cell, catalog).name for cell in picker.cells}
        self.assertEqual([names[(tokens.GOLD, column)] for column in range(3)], [title for title, _desc in GOLD_12_09])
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
        self.assertFalse(run.gold_stale(picker, tokens.catalog(GOLD_12_09)))
        self.assertTrue(run.gold_stale(picker, tokens.catalog()))
        self.assertTrue(run.gold_stale(picker, tokens.catalog(GOLD_12_21)))  # 换期了
        new_period = [('那熔铸万象的熔炉', Elements.FIRE)] + list(GOLD_12_09[1:])
        self.assertTrue(run.gold_stale(picker, tokens.catalog(new_period)))
        # 名字对得上、说明看不出属性: 不用重读(以前看属性认不出就每次都重读)
        unread = [(title, '看不懂的说明') for title, _desc in GOLD_12_09]
        self.assertFalse(run.gold_stale(picker, tokens.catalog(unread)))
        unknown = tokens.catalog()
        self.assertEqual(run.cell_token(picker.cell(tokens.GOLD, 2), unknown).name, '黄金信物3')

    def test_selected_description(self):
        # 右边说明栏: 标题、「信物」下面到「该信物在冥歌海墟中…」上面(再往下是故事); 两行的接起来
        self.assertEqual(run.picker_desc(rows('picker_top')), '所有属性伤害加深25%')
        self.assertEqual(run.picker_desc(rows('picker_scrolled')), '角色每次造成伤害时，使下一次重击伤害加深4%，最多叠加5层，持续15秒')
        self.assertEqual(run.picker_desc(rows('picker_cut_gold')), '衍射伤害提升20％')
        self.assertEqual(run.picker_desc([]), '')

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
        catalog = tokens.catalog(GOLD_12_09)
        self.assertEqual([token.name for token in catalog[:4]],
                         ['那倒映彼方的明镜', '那灵感涌现的巧技', '那点燃永夜的炬火', '眷属-珍奇契约'])
        self.assertEqual(tokens.find_token('慰藉者一', catalog).name, '慰藉者—长夜孤灯')
        self.assertEqual(tokens.find_token('那灵感涌...', catalog).name, '那灵感涌现的巧技')
        self.assertEqual(tokens.find_token('冷凝-锈蚀...', catalog).element, Elements.ICE)
        self.assertIsNone(tokens.find_token('那', catalog))  # 太短: 三个金色都对得上
        self.assertIsNone(tokens.find_token('', catalog))
        self.assertEqual([token.limited for token in catalog[:5]], [True, True, True, False, True])  # 眷属不限次数
        self.assertFalse(tokens.find_token('审判', catalog).limited)
        tip = tokens.token_tip(catalog[0])
        self.assertTrue(tip.startswith('金色 · 那倒映彼方的明镜') and '虚湮效应' in tip, tip)
        # 还不知道这期是哪三个: 按位置叫「黄金信物1~3」
        self.assertEqual([token.name for token in tokens.catalog()[:3]], ['黄金信物1', '黄金信物2', '黄金信物3'])

    def test_legacy_gold_picks(self):
        # 12-20 以前配队表按位置存「黄金信物N」: 指 12-09 那期第 N 个, 换期了就对不上(按自动挑)
        self.assertEqual(tokens.pick_label('黄金信物2'), '那灵感涌现的巧技')
        self.assertEqual(tokens.pick_label(CAPTAIN), CAPTAIN)
        self.assertEqual(tokens.find_token('黄金信物3', tokens.catalog(GOLD_12_09)).name, '那点燃永夜的炬火')
        self.assertIsNone(tokens.find_token('黄金信物3', tokens.catalog(GOLD_12_21)))

    def test_gold_periods(self):
        self.assertEqual(tokens.gold_period(datetime.datetime(2026, 12, 20, 23)), GOLD_12_09)
        self.assertEqual(tokens.gold_period(datetime.datetime(2026, 12, 21, 4)), GOLD_12_21)  # 早上 4 点换
        self.assertEqual(tokens.gold_period(datetime.datetime(2027, 3, 1)), ())  # 内置里没有
        self.assertEqual(tokens.period_end(datetime.datetime(2026, 12, 20)), datetime.datetime(2026, 12, 21, 4))
        self.assertEqual(tokens.period_end(datetime.datetime(2026, 12, 21, 4)), datetime.datetime(2027, 1, 18, 4))

    def test_gold_from_description(self):
        self.assertEqual(tokens.gold_element('角色造成虚湮效应伤害时……'), Elements.HAVOC)
        self.assertEqual(tokens.gold_element('聚爆效应的伤害提升'), Elements.FIRE)
        self.assertIsNone(tokens.gold_element('所有属性伤害加深25%'))
        gold = [('那熔铸万象的熔炉', '热熔伤害最终提升40%。')]  # 内置里没有的一期: 用读到的说明
        self.assertEqual([(token.name, token.title, token.element, token.desc) for token in tokens.gold_tokens(gold)],
                         [('那熔铸万象的熔炉', '那熔铸万象的熔炉', Elements.FIRE, '热熔伤害最终提升40%。'),
                          ('黄金信物2', '', None, ''), ('黄金信物3', '', None, '')])
        # 只有名字: 内置里有的补上说明; 12-20 以前存的 (名字, 属性) 也认
        known = tokens.gold_tokens([('那灵感涌现的巧技', ''), ('那熔铸万象的熔炉', Elements.FIRE)])
        self.assertEqual((known[0].desc, known[0].element), (GOLD_12_09[1][1], Elements.ELECTRIC))
        self.assertEqual((known[1].desc, known[1].element), ('', Elements.FIRE))

    def test_gold_cache(self):
        gold = [('那熔铸万象的熔炉', '热熔伤害最终提升40%。'), ('那灵感涌现的巧技', '')]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'wastes_tokens.json'
            self.assertEqual(tokens.load_gold(path, datetime.datetime(2026, 12, 9)), list(GOLD_12_09))  # 没读过: 内置的
            self.assertEqual(tokens.load_gold(path, datetime.datetime(2026, 12, 22)), list(GOLD_12_21))
            now = datetime.datetime(2027, 3, 1)
            self.assertEqual(tokens.load_gold(path, now), [])  # 内置的都过了, 还没读过
            tokens.save_gold(gold, datetime.timedelta(days=11), path, now)
            self.assertEqual(tokens.load_gold(path, now), [gold[0], ('那灵感涌现的巧技', GOLD_12_09[1][1])])
            self.assertEqual(tokens.load_gold(path, now + datetime.timedelta(days=12)), [])  # 过了刷新时间
            tokens.save_gold(gold, path=path, now=now)  # 没读到刷新时间: 按存的那天算那期哪天结束
            self.assertEqual(len(tokens.load_gold(path, tokens.period_end(now) - datetime.timedelta(hours=1))), 2)
            self.assertEqual(tokens.load_gold(path, tokens.period_end(now)), [])
            # 12-20 以前存的: [名字, 属性名], 没记存的时间, 看名字是内置哪期的
            legacy = {'gold': [[title, element] for (title, _desc), element in
                               zip(GOLD_12_09, ('HAVOC', 'ELECTRIC', 'WIND'))]}
            path.write_text(json.dumps(legacy, ensure_ascii=False), encoding='utf-8')
            self.assertEqual(tokens.load_gold(path, datetime.datetime(2026, 12, 20)), list(GOLD_12_09))
            self.assertEqual(tokens.load_gold(path, datetime.datetime(2026, 12, 21, 5)), list(GOLD_12_21))

    def test_token_gains(self):
        # 按这队的伤害构成算每个信物让伤害乘多少: 说明原文借深塔干扰、矩阵增幅卡的拆法
        hsin = gains(damage_of('Hsin', 'Lily', 'Suoming'), tokens.catalog(GOLD_12_09))
        self.assertGreater(hsin['那灵感涌现的巧技'], 1.35)  # 心: 附加电磁效应、响应同奏打导电
        self.assertEqual(hsin['那倒映彼方的明镜'], 1.0)  # 不上虚湮
        self.assertLess(hsin['那点燃永夜的炬火'], 1.05)  # 没有气动, 声骸技能只占一点
        neutral = gains(NEUTRAL, tokens.catalog(GOLD_12_09))
        self.assertEqual(max(neutral, key=neutral.get), CAPTAIN)  # 谁带都一样的里面船长印章最多
        self.assertAlmostEqual(hsin[CAPTAIN], neutral[CAPTAIN], places=3)
        rover = gains(damage_of('Sanhua', 'Verina', 'Rover', form=Elements.WIND), tokens.catalog(GOLD_12_09))
        self.assertGreater(rover['那点燃永夜的炬火'], rover[CAPTAIN])  # 气动漂泊者: 炬火
        aemeath = gains(damage_of('Aemeath', 'Linnai', 'Mornye'), tokens.catalog(GOLD_12_21))
        self.assertGreater(aemeath['那逐浪浮沉的幽寂'], aemeath[CAPTAIN])  # 上谐度偏移: 幽寂(全队攻击、暴伤)
        self.assertGreater(aemeath['希冀者—长夜孤灯'], aemeath['镌刻者—长夜孤灯'] - 0.1)
        self.assertEqual(gains(NEUTRAL, tokens.catalog(GOLD_12_21))['那逐浪浮沉的幽寂'], 1.0)
        unknown = tokens.catalog([('那熔铸万象的熔炉', Elements.FIRE)])[0]  # 只知道对哪个属性: 当那个属性伤害提升 30%
        self.assertGreater(tokens.token_gain(unknown, damage_of('Changli', 'Hiyuki', 'Jinhsi')), 1.0)

    def test_choose_counts_uses(self):
        catalog = tokens.catalog(GOLD_12_09)
        skill = '那灵感涌现的巧技'
        electric = damage_of('Hsin', 'Lily', 'Suoming')
        supply = {}
        picked = []
        for _ in range(3):
            token, note = tokens.choose(electric, supply, catalog)
            tokens.spend(token, supply)
            picked.append((token.name, note))
        self.assertEqual(picked, [(skill, ''), (skill, ''), (CAPTAIN, '')])
        token, note = tokens.choose(electric, supply, catalog, wanted=skill)
        self.assertEqual((token.name, note), (CAPTAIN, f'{skill}两次用完了, 改带{CAPTAIN}'))
        token, note = tokens.choose(electric, supply, catalog, wanted='黄金信物2', endless=True)
        self.assertEqual((token.name, note), (skill, ''))  # 无尽湍渊不限次数; 以前存的「黄金信物2」就是它
        token, note = tokens.choose(electric, {}, tokens.catalog(GOLD_12_21), wanted='黄金信物2')
        self.assertEqual(note, f'{skill}这期没有了, 改带{token.name}')  # 换期了: 按自动挑
        token, _note = tokens.choose(NEUTRAL, {}, catalog)
        self.assertEqual(token.name, CAPTAIN)  # 看不出伤害构成: 只挑谁带都一样的
        token, _note = tokens.choose(electric, {}, tokens.catalog())
        self.assertEqual(token.name, CAPTAIN)  # 这期金色还没读过: 不挑金色
        self.assertEqual(tokens.preference(electric, catalog)[0].name, skill)
        self.assertNotIn('眷属-珍奇契约', [token.name for token in tokens.preference(electric, catalog)])  # 不自动挑


class LevelCacheTest(unittest.TestCase):
    def test_feature_text(self):
        # 左边「海域特性」到「通关目标」/「挑战目标」那段, 一行行接起来(同一行左右两块按 x 排)
        level1 = run.parse_detail(rows('detail_level1')).feature
        self.assertTrue(level1.startswith('冷凝伤害提升10%，衍射伤害提升10%。处于失谐状态'), level1)
        self.assertTrue(run.parse_detail(rows('detail_level9')).feature.startswith('造成伤害或击杀目标后回复焚烬值。'))
        endless = run.parse_detail(rows('detail_endless')).feature
        self.assertTrue(endless.startswith('敌人受到伤害最终提升30%。') and '挑战目标' not in endless, endless)
        self.assertEqual(run.parse_detail([]).feature, '')
        detail = run.parse_detail(rows('detail_level9'))
        self.assertEqual(set(run.feature_slots(9, detail)), {'wastes|9|upper', 'wastes|9|lower'})
        self.assertEqual(run.feature_slots(9, run.Detail()), {})

    def test_features_cached_with_resist(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'wastes_levels.json'
            now = datetime.datetime(2026, 12, 9, 15, 0)
            run.save_resist({'wastes|1|upper': ()}, datetime.timedelta(days=11), path, now,
                            features={'wastes|1|upper': '冷凝伤害提升10%。'})
            run.save_resist({'wastes|9|upper': (Elements.WIND,)}, path=path, now=now, features={'wastes|9|upper': ''})
            self.assertEqual(run.load_features(path, now), {'wastes|1|upper': '冷凝伤害提升10%。'})
            self.assertEqual(run.load_resist(path, now)['wastes|9|upper'], (Elements.WIND,))
            self.assertEqual(run.load_features(path, now + datetime.timedelta(days=12)), {})  # 换期了
            # 换期以后再存: 上一期的不合并进来
            later = now + datetime.timedelta(days=12)
            run.save_resist({'wastes|10|upper': ()}, datetime.timedelta(days=20), path, later)
            self.assertEqual((run.load_resist(path, later), run.load_features(path, later)), ({'wastes|10|upper': ()}, {}))

    def test_result_settles(self):
        # 结算页的分有往上滚的动画: 两次读到的一样才算; 这次没读到的项用上次的补
        rolling = run.Result(total=1800, halves={'upper': 1410}, record=False, back=run.RESULT_BACK)
        final = run.Result(total=2900, halves={'upper': 1410, 'lower': 1490}, record=True, back=run.RESULT_BACK)
        self.assertFalse(run.result_settled(rolling, final))
        self.assertTrue(run.result_settled(final, run.merge_result(
            run.Result(total=2900, halves={'upper': None, 'lower': 1490}, record=False, back=run.RESULT_BACK), final)))
        merged = run.merge_result(run.Result(total=None, halves={}, record=False, back=(1, 2)), final)
        self.assertEqual((merged.total, merged.halves, merged.record, merged.back), (2900, final.halves, True, (1, 2)))
        self.assertFalse(run.result_settled(None, final))
        self.assertFalse(run.result_settled(run.Result(total=None), run.Result(total=None)))
        self.assertIs(run.merge_result(final, None), final)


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


class ProbeUnknownCardsTest(unittest.TestCase):
    def test_tells_who_it_wants(self):
        """挨个点认不出的卡找人: 告诉 unknown_cards 找的是谁(像他的卡不跳过), 点开是他就留着。"""
        from src.coco.endgame.WastesTask import WastesTask
        card = SimpleNamespace(x=592.0, y=368.0, card_left=508.0, card_top=268.0)
        asked, probed = [], []
        task = SimpleNamespace(
            width=2560, heads=None, list_layout=None, card_check=None, other_team=(), target_element=lambda *args: None,
            log_info=lambda message: None, scroll_list_to_top=lambda: None, next_frame=lambda: None,
            page_list_down=lambda frame: False,
            probe_card=lambda frame, found, slot, current, target, names: probed.append((found, slot, target)) or 'hit')

        def unknown(*args, target=None):
            asked.append(target)
            return [card]

        with mock.patch.multiple('src.coco.endgame.WastesTask', unknown_cards=unknown, selected_cards=lambda *args: [],
                                 list_cards=lambda *args: [], merge_cards=lambda *args: []):
            self.assertTrue(WastesTask.probe_unknown_cards(task, 'Lupa', ('Mornye', 'Linnai', None), []))
        self.assertEqual((asked, probed), (['Lupa'], [(card, 2, 'Lupa')]))


if __name__ == '__main__':
    unittest.main()
