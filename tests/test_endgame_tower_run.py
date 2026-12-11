"""自动深塔的纯逻辑(src/endgame/tower_run.py)和任务里不碰游戏的部分: 认页面标题、认结算、配队 -> 要打的层、
「只打这些层」怎么读、开始按钮只在认对的页面上点、结算页点「返回深塔」/「再次挑战」、只有打输才重打、
列表里认不出的卡(新皮肤)挨个点看预览并记住卡面、角色列表点滚动条翻页(认不出滚动条才用滚轮)。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_endgame_tower_run
"""
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from src.char.BaseChar import Elements  # noqa: E402
from src.coco.endgame.axis_catalog import KIND_WHEELCHAIR, MODE_MATRIX, MODE_TOWER, SOURCE_WORKSHOP, AxisEntry  # noqa: E402
from src.coco.endgame.characters import ROVER, char_info  # noqa: E402
from src.coco.endgame.formation import Recognized, list_scrollbar, scrollbar_page_down  # noqa: E402
from src.coco.endgame.planner import (  # noqa: E402
    COPY_NONE, COPY_TO_2, TOWER_LEFT, TOWER_MIDDLE, TOWER_RIGHT, Candidate, CopiedRow, EmptySlot, ModePlan, TeamPick,
)
from src.coco.endgame.axis_catalog import MODE_WASTES  # noqa: E402
from src.coco.endgame.settings import OPTIONS_DEFAULT, load_settings, mode_option, plan_options, with_mode_option  # noqa: E402
from src.coco.endgame.tower_run import (  # noqa: E402
    PAGE_FLOORS, PAGE_FORMATION, PAGE_OTHER_ZONE, PAGE_PERIODIC, PAGE_SELECT, PAGE_UNKNOWN, PAGE_WORLD, RESULT_FAILED,
    RESULT_SUCCESS, Page, floor_jobs, parse_title, read_result, towers_in,
)
from src.coco.endgame.TowerTask import (  # noqa: E402
    EXIT_TEXT, LIST_SCROLLBAR_SPAN, LIST_SCROLLBAR_THUMB_XS, LIST_SCROLLBAR_TRACK_XS, LIST_SCROLLBAR_X,
    RESULT_RETURN_POINT, RETRY_TEXT, RETURN_TEXT, TowerTask,
)


def pick(tower, floor, members, order=None, rover_form=None, char_modes=None):
    entry = AxisEntry(members=tuple(sorted(members, key=str.casefold)), source=SOURCE_WORKSHOP, kind=KIND_WHEELCHAIR,
                      rover_form=rover_form, char_modes=dict(char_modes or {}))
    return TeamPick(slot=f'{tower} {floor}', key=(MODE_TOWER, tower, floor),
                    candidate=Candidate(entry=entry, order=tuple(order or members)))


class ParseTitleTest(unittest.TestCase):
    def test_pages(self):
        cases = [
            ('深境之塔·第3层', '', Page(PAGE_FORMATION, TOWER_MIDDLE, 3)),
            ('残响之塔 - 第 一 层', '', Page(PAGE_FORMATION, TOWER_LEFT, 1)),
            ('回音之塔第4层', '', Page(PAGE_FORMATION, TOWER_RIGHT, 4)),
            ('深境区·深境之塔', '', Page(PAGE_FLOORS, TOWER_MIDDLE, zone='深境区')),
            ('深境区残响之塔', '', Page(PAGE_FLOORS, TOWER_LEFT, zone='深境区')),
            ('稳定区·回音之塔', '', Page(PAGE_OTHER_ZONE, TOWER_RIGHT, zone='稳定区')),
            ('逆境深塔', '', Page(PAGE_SELECT)),
            ('', '离开深境区', Page(PAGE_SELECT)),
            ('周期挑战', '', Page(PAGE_PERIODIC)),
            ('随便什么', '', Page(PAGE_UNKNOWN)),
            (None, None, Page(PAGE_UNKNOWN)),
        ]
        for text, extra, page in cases:
            with self.subTest(text=text):
                self.assertEqual(parse_title(text, extra), page)


class ReadResultTest(unittest.TestCase):
    def test_results(self):
        self.assertEqual(read_result('挑战成功'), RESULT_SUCCESS)
        self.assertEqual(read_result('挑 战 成 功 用时 80 秒'), RESULT_SUCCESS)
        self.assertEqual(read_result('挑战失败'), RESULT_FAILED)
        self.assertEqual(read_result('时间耗尽'), RESULT_FAILED)
        self.assertEqual(read_result('挑战成功 挑战失败'), RESULT_FAILED)  # 两样都读到时按失败算, 宁可重打
        self.assertIsNone(read_result('确认成绩'))
        self.assertIsNone(read_result(''))


class FloorJobsTest(unittest.TestCase):
    def test_order_notes_and_copies(self):
        plan = ModePlan(mode=MODE_TOWER, rows=[
            CopiedRow(slot='残响之塔 1~3 层', key=(MODE_TOWER, TOWER_LEFT, 'copy', 1), members=(), cost=6),
            pick(TOWER_MIDDLE, 2, ('Aemeath', 'Linnai', 'Mornye')),
            pick(TOWER_MIDDLE, 1, ('Hsin', 'Lily', 'Suoming'), char_modes={'Hsin': '同奏'}),
            EmptySlot(slot='回音之塔 4 层', key=(MODE_TOWER, TOWER_RIGHT, 4), reason='人不够'),
            pick(TOWER_LEFT, 4, ('Sanhua', 'Suoming', 'Verina')),
            pick(MODE_MATRIX, 1, ('Hsin', 'Lily', 'Suoming')),  # 别的玩法的行不算
        ])
        jobs, notes = floor_jobs(plan)
        self.assertEqual([(job.tower, job.floor) for job in jobs],
                         [(TOWER_LEFT, 4), (TOWER_MIDDLE, 1), (TOWER_MIDDLE, 2)])
        self.assertEqual(notes, ['回音之塔 4 层没排上队(人不够), 跳过'])
        self.assertEqual(towers_in(jobs), [TOWER_LEFT, TOWER_MIDDLE])
        self.assertEqual(jobs[1].label, '深境之塔 1 层')
        self.assertEqual(jobs[1].team_label, '心(同奏)/莉莉/锁暝')

    def test_order_and_rover_label(self):
        job_list, _notes = floor_jobs(ModePlan(mode=MODE_TOWER, rows=[
            pick(TOWER_MIDDLE, 3, ('Douling', 'Hsin', 'Rover'), order=('Hsin', 'Douling', 'Rover'),
                 rover_form=Elements.ELECTRIC)]))
        self.assertEqual(job_list[0].order, ('Hsin', 'Douling', 'Rover'))
        self.assertEqual(job_list[0].team_label, '心/卜灵/雷主')


class SettingsTest(unittest.TestCase):
    """任务开打前自己读「自动打本」页存的选项(只读), 排出来的配队要和页面上看到的一样。"""

    def write(self, folder, content):
        path = os.path.join(folder, 'EndgameTab.json')
        with open(path, 'w', encoding='utf-8') as file:
            file.write(content)
        return path

    def test_missing_or_broken_file_gives_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(load_settings(os.path.join(folder, 'none.json')), OPTIONS_DEFAULT)
            path = self.write(folder, '{broken')
            self.assertEqual(load_settings(path), OPTIONS_DEFAULT)
            with open(path, encoding='utf-8') as file:
                self.assertEqual(file.read(), '{broken')  # 只读, 坏文件也不改

    def test_stored_options_become_plan_options(self):
        stored = {'allow_advanced': True, 'tower_copy': COPY_TO_2, 'copy_per_floor': False,
                  'copy_teams': {TOWER_LEFT: {'1': ['Camellya', 'Sanhua', None]}},
                  'manual_picks': {'tower/middle/3': 'axis-1', 'bad': 3},
                  'manual_teams': {'tower|middle|3': 'Hsin+Lily+Suoming', 'tower|middle|4': 'Hsin+Lily',
                                   'tower|left|4': 'Hsin+Rover+Suisui'},
                  'matrix_teams': {'stable': 1, 'singularity': 0, 'other': 2}}
        with tempfile.TemporaryDirectory() as folder:
            options = plan_options(load_settings(self.write(folder, json.dumps(stored))), MODE_TOWER)
        # 挑的人: 不是三个不同的人、漂泊者没写形态的不要; 矩阵队数: 1~20 才算
        self.assertEqual(options.teams, {'tower|middle|3': 'Hsin+Lily+Suoming'})
        self.assertEqual(options.matrix_teams, {'stable': 1})
        self.assertTrue(options.allow_advanced)
        self.assertTrue(options.allow_generic)  # 没存的用默认
        self.assertEqual(options.tower_copy, COPY_TO_2)
        self.assertEqual(options.copy_teams[TOWER_LEFT], {1: ('Camellya', 'Sanhua'), 2: ('Camellya', 'Sanhua'),
                                                          3: ('Camellya', 'Sanhua')})
        self.assertEqual(options.manual, {'tower/middle/3': 'axis-1'})
        self.assertEqual(plan_options({'tower_copy': 'nonsense'}, MODE_TOWER).tower_copy, COPY_NONE)
        # 打不打稳态协议: 会复写, 没存过、存坏了都是不打
        self.assertFalse(options.matrix_stable)
        self.assertTrue(plan_options({'matrix_stable': True}, MODE_MATRIX).matrix_stable)
        self.assertFalse(plan_options({'matrix_stable': 'yes'}, MODE_MATRIX).matrix_stable)

    def test_switches_are_kept_per_mode(self):
        # 12-09 以前三个本共用顶层那两项; 哪个本单独改过就照它自己的
        stored = {'allow_advanced': True, 'allow_generic': True,
                  'mode_options': {MODE_MATRIX: {'allow_generic': False}, MODE_WASTES: {'allow_advanced': 'yes'}}}
        self.assertTrue(plan_options(stored, MODE_TOWER).allow_generic)
        matrix = plan_options(stored, MODE_MATRIX)
        self.assertEqual((matrix.allow_advanced, matrix.allow_generic), (True, False))
        self.assertTrue(mode_option(stored, MODE_WASTES, 'allow_advanced'))  # 存坏了的照共用值
        self.assertFalse(mode_option({'mode_options': 'broken'}, MODE_TOWER, 'allow_advanced'))  # 默认
        changed = with_mode_option(stored, MODE_TOWER, 'allow_advanced', False)
        self.assertEqual(changed[MODE_TOWER], {'allow_advanced': False})
        self.assertEqual(changed[MODE_MATRIX], {'allow_generic': False})
        self.assertNotIn(MODE_TOWER, stored['mode_options'])  # 给的是新字典, 赋回选项才存盘
        self.assertFalse(plan_options(dict(stored, mode_options=changed), MODE_TOWER).allow_advanced)
        self.assertTrue(plan_options(dict(stored, mode_options=changed), MODE_WASTES).allow_advanced)


class TowerTaskHelpersTest(unittest.TestCase):
    def only(self, text):
        return TowerTask.only_floors(SimpleNamespace(config={TowerTask.CONFIG_ONLY: text},
                                                     CONFIG_ONLY=TowerTask.CONFIG_ONLY))

    def test_only_floors(self):
        self.assertEqual(self.only(''), set())
        self.assertEqual(self.only('深境3, 残响4'), {(TOWER_MIDDLE, 3), (TOWER_LEFT, 4)})
        self.assertEqual(self.only('回音之塔第2层 深境之塔 1'), {(TOWER_RIGHT, 2), (TOWER_MIDDLE, 1)})
        self.assertEqual(self.only('深境5 乱写'), set())

    def fake(self, page_kind, texts):
        clicks = []
        task = SimpleNamespace(
            read_page=lambda: Page(page_kind),
            ocr=lambda *args, **kwargs: texts,
            click_box=lambda box, after_sleep=0: clicks.append(('box', box)),
            click_relative=lambda x, y, after_sleep=0: clicks.append(('relative', x, y)),
        )
        return task, clicks

    def test_start_button_only_on_the_expected_page(self):
        task, clicks = self.fake(PAGE_FORMATION, [])
        # 以为在层列表(要点「挑战开始」), 其实已经在编队页: 同一个位置是「开启挑战」, 不能点
        self.assertFalse(TowerTask.click_start(task, None, (0.832, 0.912), PAGE_FLOORS))
        self.assertEqual(clicks, [])
        task, clicks = self.fake(PAGE_FLOORS, [])
        self.assertTrue(TowerTask.click_start(task, None, (0.832, 0.912), PAGE_FLOORS))
        self.assertEqual(clicks, [('relative', 0.832, 0.912)])
        task, clicks = self.fake(PAGE_FLOORS, ['挑战开始'])
        self.assertTrue(TowerTask.click_start(task, None, (0.832, 0.912), PAGE_FLOORS))
        self.assertEqual(clicks, [('box', '挑战开始')])


def text(name, x=100, y=100):
    return SimpleNamespace(name=name, x=x, y=y)


class ResultPageTest(unittest.TestCase):
    """12-08 的结算页: 左下「返回深塔」; 右下中间层是「继续挑战」(直接去下一层, 队不对, 不点),
    最后一层和打输了是「再次挑战」(旁边「调整阵容」开关)。esc 关不掉。"""

    def test_button_words(self):
        self.assertTrue(RETURN_TEXT.match('返回深塔'))
        self.assertTrue(RETURN_TEXT.match('确认成绩'))  # 老版本
        for other in ('继续挑战', '再次挑战', '调整阵容'):
            self.assertIsNone(RETURN_TEXT.match(other))
        self.assertTrue(RETRY_TEXT.search('再次挑战'))
        self.assertIsNone(RETRY_TEXT.search('继续挑战'))
        self.assertTrue(EXIT_TEXT.match('返回'))
        self.assertIsNone(EXIT_TEXT.match('重新挑战'))

    def fake(self, buttons, texts):
        clicks = []
        task = SimpleNamespace(
            wait_ocr=lambda *args, **kwargs: buttons,
            ocr=lambda *args, **kwargs: texts,
            click_box=lambda box, after_sleep=0: clicks.append(('box', box.name)),
            click_relative=lambda x, y, after_sleep=0: clicks.append(('relative', x, y)),
        )
        return task, clicks

    def test_click_return(self):
        task, clicks = self.fake([text('返回深塔')], [])
        self.assertTrue(TowerTask.click_result_return(task))
        self.assertEqual(clicks, [('box', '返回深塔')])
        # 字没认到, 但还在结算页: 点它的位置
        task, clicks = self.fake([], [text('挑战成功')])
        self.assertTrue(TowerTask.click_result_return(task))
        self.assertEqual(clicks, [('relative', *RESULT_RETURN_POINT)])
        # 不在结算页(还在场内): 不乱点
        task, clicks = self.fake([], [text('剩余时间')])
        self.assertFalse(TowerTask.click_result_return(task))
        self.assertEqual(clicks, [])

    def test_leave_dialog(self):
        def run(texts, overwrite=False):
            clicks = []
            task = SimpleNamespace(handle_overwrite_dialog=lambda: overwrite, ocr=lambda *args, **kwargs: texts,
                                   click_box=lambda box, after_sleep=0: clicks.append(box.name),
                                   log_info=lambda message: None)
            return TowerTask.handle_result_dialogs(task), clicks

        self.assertEqual(run([text('确定离开吗?', y=300), text('取消', 100, 500), text('确认', 300, 500)]),
                         (True, ['确认']))
        self.assertEqual(run([text('获得奖励', y=300), text('确认', 300, 500)]), (False, []))
        self.assertEqual(run([], overwrite=True), (True, []))

    def test_retry(self):
        def run(buttons, page_kind, start_ok=True):
            calls = []
            page = Page(page_kind)
            task = SimpleNamespace(
                wait_ocr=lambda *args, **kwargs: buttons,
                click_box=lambda box, after_sleep=0: calls.append(box.name),
                handle_result_dialogs=lambda: calls.append('dialog'),
                wait_page=lambda predicate, time_out=8.0, post_action=None: page if predicate(page) else None,
                log_info=lambda message: None,
                click_start=lambda match, fallback, expected: calls.append(('start', expected)) or start_ok)
            return TowerTask.click_retry(task), calls

        self.assertEqual(run([], PAGE_WORLD), (False, []))
        self.assertEqual(run([text('再次挑战')], PAGE_WORLD), (True, ['再次挑战', 'dialog']))
        # 「调整阵容」开着: 先进编队页, 队没变, 直接开打
        self.assertEqual(run([text('再次挑战')], PAGE_FORMATION),
                         (True, ['再次挑战', 'dialog', ('start', PAGE_FORMATION)]))
        self.assertFalse(run([text('再次挑战')], PAGE_FORMATION, start_ok=False)[0])

    def test_leave_after_failure(self):
        def run(returned, page_kind):
            calls = []
            task = SimpleNamespace(click_result_return=lambda time_out=8: returned,
                                   read_page=lambda: Page(page_kind),
                                   leave_arena=lambda: calls.append('esc 菜单'),
                                   after_result=lambda job: calls.append('回层列表'))
            TowerTask.leave_after_failure(task, None)
            return calls

        self.assertEqual(run(True, PAGE_WORLD), ['回层列表'])
        self.assertEqual(run(False, PAGE_WORLD), ['esc 菜单', '回层列表'])  # 还在场内(没打起来)
        self.assertEqual(run(False, PAGE_FLOORS), ['回层列表'])

    def test_leave_arena(self):
        def run(buttons):
            calls = []
            task = SimpleNamespace(
                send_key=lambda key, after_sleep=0: calls.append(key),
                wait_ocr=lambda *args, **kwargs: buttons,
                capture=lambda name: calls.append(('capture', name)),
                log_info=lambda message: None,
                click_box=lambda box, after_sleep=0: calls.append(box.name),
                handle_result_dialogs=lambda: calls.append('dialog'))
            return TowerTask.leave_arena(task), calls

        self.assertEqual(run([text('返回')]), (True, ['esc', '返回', 'dialog']))
        self.assertEqual(run([]), (False, ['esc', ('capture', 'unknown_pause_menu'), 'esc']))


class FightJobTest(unittest.TestCase):
    """只有认出「挑战失败」才按次数再次挑战; 没认出结算(不知道打没打)直接离开这层, 不重打。"""

    def run_job(self, results, retries, retry_ok=True, start_ok=True):
        calls = []
        outcomes = iter(results)
        task = SimpleNamespace(
            info_set=lambda *args: None, log_info=lambda message: None, capture=lambda name: None,
            click_start=lambda *args: start_ok,
            fight_once=lambda job: next(outcomes),
            finish_success=lambda job: calls.append('返回深塔'),
            leave_after_failure=lambda job: calls.append('离开'),
            click_retry=lambda: calls.append('再次挑战') or retry_ok,
            record=lambda job, status, reason='': calls.append((status, reason)))
        TowerTask.fight_job(task, SimpleNamespace(label='深境之塔 3 层', tower=TOWER_MIDDLE, floor=3), retries)
        return calls

    def test_outcomes(self):
        self.assertEqual(self.run_job([RESULT_SUCCESS], 0), ['返回深塔', ('成功', '')])
        self.assertEqual(self.run_job([RESULT_FAILED, RESULT_SUCCESS], 1),
                         ['再次挑战', '返回深塔', ('成功', '第 2 次')])
        self.assertEqual(self.run_job([RESULT_FAILED, RESULT_FAILED], 1),
                         ['再次挑战', '离开', ('失败', '打了 2 次没过')])
        self.assertEqual(self.run_job([RESULT_FAILED], 2, retry_ok=False),
                         ['再次挑战', '离开', ('失败', '没找到再次挑战')])
        self.assertEqual(self.run_job(['没认出结算'], 3), ['离开', ('失败', '没认出结算')])
        self.assertEqual(self.run_job([], 3, start_ok=False), [('失败', '没点到开启挑战')])


class FakeFormation:
    """假的编队页: 角色列表几页卡(每张卡背后是谁)和右下预览三个位。
    点卡和游戏一样: 不在队里就补进最前面的空位, 在队里就拿掉。"""
    width = 2560
    list_layout = TowerTask.list_layout
    preview_centers = TowerTask.preview_centers
    card_check = TowerTask.card_check
    set_formation = TowerTask.set_formation
    locate_card = TowerTask.locate_card
    target_element = TowerTask.target_element
    probe_unknown_cards = TowerTask.probe_unknown_cards
    probe_card = TowerTask.probe_card

    def __init__(self, pages, team=(None, None, None), margins=None, sticky=()):
        self.pages = pages  # [[(卡左上角 x, 卡顶 y, 背后是谁; None = 点了没反应)]]
        self.page = 0
        self.team = list(team)
        self.margins = margins or {}  # 预览认这个人时和第二名差多少(默认 0.4)
        self.sticky = set(sticky)  # 点进来就拿不掉的人(造「没还原」)
        self.clicks = []
        self.learned = []
        self.elements = []
        self.heads = SimpleNamespace(learn=self.learn, all_names=lambda: ['Hsin', 'Lily', 'Suoming', 'Verina'],
                                     has=lambda name: True)

    def learn(self, name, crop):
        self.learned.append((name, crop))
        return True

    def log_info(self, message):
        pass

    def next_frame(self):
        return self.page

    def scroll_list_to_top(self):
        self.page = 0

    def page_list_down(self, frame):
        if self.page >= len(self.pages) - 1:
            return False
        self.page += 1
        return True

    def who(self, left, top):
        return next(who for x, y, who in self.pages[self.page] if (x, y) == (left, top))

    def click(self, x, y, after_sleep=0):
        left, top = x - 90, y - 90
        self.clicks.append((self.page, left))
        who = self.who(left, top)
        if who is None:
            return
        if who in self.team:
            if who not in self.sticky:
                self.team[self.team.index(who)] = None
        elif None in self.team:
            self.team[self.team.index(None)] = who

    def unknown(self, frame, names, library, element=None, insufficient=None, layout=None):
        self.elements.append(element)
        return [Recognized('?', 0.5, x=left + 90, y=top + 90, card_left=left, card_top=top)
                for left, top, _who in self.pages[frame]]

    def preview(self, frame, names, library, centers=None):
        return [None if name is None else Recognized(name, 0.9, runner_up_score=0.9 - self.margins.get(name, 0.4))
                for name in self.team]

    def selected(self, frame, column_x, top, layout=None):
        who = self.who(column_x, top)
        return who is not None and who in self.team

    def patched(self):
        return mock.patch.multiple(
            'src.coco.endgame.TowerTask', unknown_cards=self.unknown, read_preview=self.preview, is_selected_card=self.selected,
            card_crop=lambda frame, card, layout=None: f'{frame}:{card.card_left:.0f}',
            list_signature=lambda frame, layout=None: frame, same_list=lambda before, after: before == after)


class ProbeUnknownCardsTest(unittest.TestCase):
    """穿着素材里没有的新皮肤: 列表里认不出, 把认不出的同元素卡挨个点一下, 看预览(一直是默认头像)进来的是谁。"""

    def test_miss_then_hit_and_learn(self):
        game = FakeFormation([[(142, 522, 'Verina'), (354, 522, 'Hsin')]])
        with game.patched():
            self.assertTrue(game.probe_unknown_cards('Hsin', (None, None, None), []))
        self.assertEqual(game.team, ['Hsin', None, None])
        self.assertEqual(game.clicks, [(0, 142), (0, 142), (0, 354)])  # 维里奈点进来又拿掉
        self.assertEqual(game.learned, [('Verina', '0:142'), ('Hsin', '0:354')])
        self.assertEqual(game.elements, [char_info('Hsin').element])

    def test_skips_dead_cards_and_pages_down(self):
        game = FakeFormation([[(142, 522, None), (354, 522, 'Lily')], [(566, 776, 'Hsin')]],
                             team=(None, None, 'Suoming'), margins={'Lily': 0.1})
        with game.patched():
            self.assertTrue(game.probe_unknown_cards('Hsin', (None, None, 'Suoming'), []))
        self.assertEqual(game.team, ['Hsin', None, 'Suoming'])
        self.assertEqual(game.clicks, [(0, 142), (0, 354), (0, 354), (1, 566)])
        self.assertEqual(game.learned, [('Hsin', '1:566')])  # 预览认莉莉不够准(只差 0.1), 不记

    def test_gives_up(self):
        # 点进来的人拿不掉: 不再往下点, 交回 set_formation 重读预览
        game = FakeFormation([[(142, 522, 'Verina'), (354, 522, 'Hsin')]], sticky={'Verina'})
        with game.patched():
            self.assertFalse(game.probe_unknown_cards('Hsin', (None, None, None), []))
        self.assertEqual(game.clicks, [(0, 142), (0, 142)])
        # 队满了: 没空位可试
        game = FakeFormation([[(142, 522, 'Hsin')]], team=('Lily', 'Suoming', 'Verina'))
        with game.patched():
            self.assertFalse(game.probe_unknown_cards('Hsin', ('Lily', 'Suoming', 'Verina'), []))
        self.assertEqual(game.clicks, [])
        # 最多点 PROBE_MAX 张
        game = FakeFormation([[(142, 522, 'Verina'), (354, 522, 'Lily'), (566, 522, 'Suoming')]])
        with game.patched(), mock.patch('src.coco.endgame.TowerTask.PROBE_MAX', 2):
            self.assertFalse(game.probe_unknown_cards('Hsin', (None, None, None), []))
        self.assertEqual(len(game.clicks), 4)
        self.assertEqual(game.team, [None, None, None])

    def test_element_filter(self):
        self.assertEqual(TowerTask.target_element(None, ROVER, Elements.ELECTRIC), Elements.ELECTRIC)
        self.assertIsNone(TowerTask.target_element(None, ROVER))
        self.assertIsNotNone(TowerTask.target_element(None, 'Hsin'))
        self.assertEqual(TowerTask.target_element(None, 'Hsin'), char_info('Hsin').element)
        self.assertIsNone(TowerTask.target_element(None, 'NoSuchCharacter'))


class LocateCardTest(unittest.TestCase):
    def test_probe_fills_the_slot_then_done(self):
        game = FakeFormation([[(142, 522, 'Verina'), (354, 522, 'Hsin')]], team=(None, 'Lily', 'Suoming'))
        game.find_card_scrolling = lambda target, names: (None, None)
        with game.patched():
            self.assertEqual(game.set_formation(('Hsin', 'Lily', 'Suoming')), (True, ''))
        self.assertEqual(game.team, ['Hsin', 'Lily', 'Suoming'])

    def test_other_paths(self):
        current = ('Hsin', 'Lily', None)
        game = FakeFormation([[]], team=current)
        game.find_card_scrolling = lambda target, names: (None, None)
        # 要拿掉的人卡面认不出: 按号码牌找他那张金框卡
        game.find_selected_by_slot = lambda slot, current=None: (700, 800) if slot == 1 else None
        self.assertEqual(game.locate_card('Lily', True, current, []), (700, 800))
        self.assertIn('没找到', game.locate_card('Hsin', True, current, []))
        with game.patched():
            self.assertIn('没有这个角色', game.locate_card('Verina', False, current, []))
        game.find_card_scrolling = lambda target, names: (
            Recognized(target, 0.9, x=10, y=20, insufficient=True), None)
        self.assertIn('疲劳不够', game.locate_card('Verina', False, current, []))
        game.find_card_scrolling = lambda target, names: (Recognized(target, 0.9, x=10, y=20), None)
        self.assertEqual(game.locate_card('Verina', False, current, []), (10, 20))


class TowerScrollbarTest(unittest.TestCase):
    """深塔编队页右边的滚动条(12-08 原图量的): 细线 x 989~994、y 272~1239, 滑块 x 987~996, 和矩阵的不在一个地方。"""

    def frame(self, thumb=(599, 910), width=2560, interpolation=cv2.INTER_AREA):
        frame = np.full((1440, 2560, 3), 35, np.uint8)
        frame[:, 980:1004] = 108  # 滑块两边那条暗灰底(原图 106~108)
        cv2.rectangle(frame, (989, 272), (994, 1239), (226, 226, 226), -1)  # 细线
        if thumb is not None:
            cv2.rectangle(frame, (987, thumb[0]), (996, thumb[1]), (190, 190, 190), -1)
        if width != 2560:
            frame = cv2.resize(frame, (width, width * 9 // 16), interpolation=interpolation)
        return frame

    def test_thumb(self):
        def bar(frame):
            return TowerTask.list_bar(TowerTask, frame)
        self.assertEqual(bar(self.frame()), (599, 910))
        self.assertEqual(bar(self.frame((272, 584))), (272, 584))  # 列表顶
        self.assertEqual(bar(self.frame((927, 1239))), (927, 1239))  # 列表底
        self.assertIsNone(bar(self.frame(None)))  # 只有细线、没有滑块
        self.assertIsNone(list_scrollbar(self.frame()))  # 矩阵的位置上看不到
        top, bottom = bar(self.frame(width=1920))
        self.assertAlmostEqual(top, 599, delta=3)
        self.assertAlmostEqual(bottom, 910, delta=3)

    def test_small_windows(self):
        # 1080p 及更小: 细线、滑块的边落在半个像素上(最近邻缩的最糟), 细线不能当成滑块(以前整条轨道认成滑块, 翻不了页)
        def bar(frame):
            return TowerTask.list_bar(TowerTask, frame)
        for width in (1920, 1600, 1280):
            for interpolation in (cv2.INTER_AREA, cv2.INTER_LINEAR, cv2.INTER_NEAREST):
                with self.subTest(width=width, interpolation=interpolation):
                    top, bottom = bar(self.frame(width=width, interpolation=interpolation))
                    self.assertAlmostEqual(top, 599, delta=4)
                    self.assertAlmostEqual(bottom, 910, delta=4)
                    self.assertIsNone(bar(self.frame(None, width=width, interpolation=interpolation)))
                    top, bottom = bar(self.frame((927, 1239), width=width, interpolation=interpolation))
                    self.assertIsNone(scrollbar_page_down((top, bottom), LIST_SCROLLBAR_SPAN))  # 到底了还认得出

    def test_page_down(self):
        self.assertAlmostEqual(scrollbar_page_down((272, 584), LIST_SCROLLBAR_SPAN), 584 + 312 * 0.6)
        self.assertAlmostEqual(scrollbar_page_down((850, 1162), LIST_SCROLLBAR_SPAN), 1239)  # 不超过轨道底
        self.assertIsNone(scrollbar_page_down((927, 1239), LIST_SCROLLBAR_SPAN))  # 到底了


class ListPagingTest(unittest.TestCase):
    """角色列表翻页: 点滚动条最上头回到顶、点滑块下面一页页往下翻, 滑块到底/点了没动就停; 认不出滚动条才用滚轮。"""
    PAGES = [  # (这页有谁, 滑块上下沿)
        (['Changli', 'Mortefi'], (272, 584)),
        (['Mortefi', 'Verina'], (459, 771)),
        (['Verina', 'Carlotta'], (646, 958)),
        (['Carlotta', 'Zhezhi'], (927, 1239)),  # 到底了
    ]
    TOP = ('click', LIST_SCROLLBAR_X, LIST_SCROLLBAR_SPAN[0] + 1)

    def make(self, pages, start=0, click_moves=True):
        state = {'page': start}
        log = []

        def click_ref(x, y, after_sleep=0):
            log.append(('click', x, round(y)))
            bar = pages[state['page']][1]
            if not click_moves or bar is None:
                return
            if y <= LIST_SCROLLBAR_SPAN[0] + 2:
                state['page'] = 0
            elif y > bar[1]:
                state['page'] = min(len(pages) - 1, state['page'] + 1)

        def wheel_list(notches, settle=0.6):
            log.append(('wheel', notches))
            state['page'] = 0 if notches > 0 else min(len(pages) - 1, state['page'] + 1)

        task = SimpleNamespace(width=2560, heads=None, next_frame=lambda: state['page'], click_ref=click_ref,
                               wheel_list=wheel_list, **{name: getattr(TowerTask, name) for name in (
                                   'list_layout', 'scrollbar_x', 'scrollbar_thumb_xs', 'scrollbar_track_xs',
                                   'scrollbar_span', 'card_check')})
        task.list_bar = lambda frame: TowerTask.list_bar(task, frame)
        task.scroll_list_to_top = lambda: TowerTask.scroll_list_to_top(task)
        task.page_list_down = lambda frame: TowerTask.page_list_down(task, frame)
        return task, state, log

    def patched(self, pages):
        def find(frame, target, names, heads, insufficient=None, layout=None):
            return Recognized(target, 0.9, x=500, y=600) if target in pages[frame][0] else None

        def scrollbar(frame, thumb_xs, span, track_xs):
            self.assertEqual((thumb_xs, span, track_xs),
                             (LIST_SCROLLBAR_THUMB_XS, LIST_SCROLLBAR_SPAN, LIST_SCROLLBAR_TRACK_XS))  # 深塔自己的位置
            return pages[frame][1]
        return mock.patch.multiple('src.coco.endgame.TowerTask', find_card=find, list_scrollbar=scrollbar,
                                   list_signature=lambda frame, layout=None: frame,
                                   same_list=lambda before, after: before == after)

    def find(self, target, pages=None, **kwargs):
        pages = pages or self.PAGES
        task, state, log = self.make(pages, **kwargs)
        with self.patched(pages):
            hit, frame = TowerTask.find_card_scrolling(task, target, [])
        return (hit.name if hit else None), frame, log

    def test_card_far_down(self):
        name, frame, log = self.find('Zhezhi', start=2)
        self.assertEqual((name, frame), ('Zhezhi', 3))
        page = 312 * 0.6
        self.assertEqual(log, [self.TOP, ('click', LIST_SCROLLBAR_X, round(584 + page)),
                               ('click', LIST_SCROLLBAR_X, round(771 + page)),
                               ('click', LIST_SCROLLBAR_X, round(958 + page))])

    def test_on_screen_and_missing(self):
        self.assertEqual(self.find('Verina', start=2), ('Verina', 2, []))  # 这屏就有: 不翻
        name, frame, log = self.find('Jinhsi', start=3)  # 没有这个人: 回到顶翻到滑块到底为止
        self.assertEqual((name, frame), (None, 3))
        self.assertEqual([item[0] for item in log], ['click'] * 4)

    def test_click_does_nothing(self):
        # 点了滚动条没反应: 回到顶退回滚轮, 往下翻点了滑块没动就停
        name, frame, log = self.find('Zhezhi', start=2, click_moves=False)
        self.assertEqual((name, frame), (None, 0))
        self.assertEqual(log, [self.TOP, ('wheel', 30), ('wheel', 30), ('click', LIST_SCROLLBAR_X, round(584 + 312 * 0.6))])

    def test_no_scrollbar_uses_wheel(self):
        pages = [(['Changli'], None), (['Verina'], None), (['Zhezhi'], None)]
        name, frame, log = self.find('Zhezhi', pages, start=1)
        self.assertEqual((name, frame), ('Zhezhi', 2))
        self.assertEqual(log, [('wheel', 30), ('wheel', 30), ('wheel', -15), ('wheel', -15)])

    def test_badge_search_pages_down(self):
        # 按号码牌找金框卡(穿着认不出的皮肤): 先看这屏, 再回到顶一页页往下翻
        pages = [([], (272, 584)), ([], (459, 771)), (['badge'], (646, 958))]
        task, state, log = self.make(pages, start=1)
        task.read_badge = lambda frame, column_x, top: 2
        with self.patched(pages), mock.patch.multiple(
                'src.coco.endgame.TowerTask', selected_cards=lambda frame: [(778, 280)] if pages[frame][0] else [],
                card_click_point=lambda frame, column_x, top: (frame, column_x, top)):
            self.assertEqual(TowerTask.find_selected_by_slot(task, 1), (2, 778, 280))
        self.assertEqual(log, [self.TOP, ('click', LIST_SCROLLBAR_X, 771), ('click', LIST_SCROLLBAR_X, 958)])

    def test_read_badge_upscales(self):
        # 号码牌那一小块放大到 2560 下的三倍、四周垫黑边再读(1080p 下整块读常漏掉细的「1」)
        for width, answer, expected in ((2560, ' 1 ', 1), (1920, '3', 3), (1920, '12', None), (1920, None, None)):
            seen = []

            def ocr(*box, frame=None, match=None, name=None):
                seen.append(frame.shape[:2])
                return [] if answer is None or not match.match(answer) else [SimpleNamespace(name=answer)]
            task = SimpleNamespace(width=width, ocr=ocr)
            frame = np.zeros((width * 9 // 16, width, 3), np.uint8)
            with self.subTest(width=width, answer=answer):
                self.assertEqual(TowerTask.read_badge(task, frame, 354, 522), expected)
                self.assertEqual(seen, [(52 * 3 + 60, 56 * 3 + 60)])  # 号码牌 56x52(2560 下)


if __name__ == '__main__':
    unittest.main()
