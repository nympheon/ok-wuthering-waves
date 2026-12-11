"""自动矩阵的纯逻辑(src/endgame/matrix_run.py)和任务里不碰游戏的部分: 认页面、读编队页 / 结算页的字、
按剩余疲劳和怪的抗性挑队、周期挑战页找对的「前往」、确认框写着重置/清空的一律取消、增幅回路按位置选、
编队时有人疲劳用光就换队、没练的人从「模板角色」页签选(或不上)、切不上的队友那一局不再切、主流程什么时候停。
页面的字都是 12-09 用户截图 OCR 出来的。

在 coco-ww 根目录跑:  python\\python.exe -X utf8 -m unittest tests.test_endgame_matrix_run
"""
import os
import sys
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.char.BaseChar import Elements, SwitchPriority  # noqa: E402
from src.coco.endgame.axis_catalog import KIND_FILL, KIND_WHEELCHAIR, MODE_MATRIX, SOURCE_WORKSHOP, AxisEntry  # noqa: E402
from src.coco.endgame.characters import ROVER  # noqa: E402
from src.coco.endgame.matrix_buffs import (  # noqa: E402
    clean_title, find_title, load_titles, resolve, save_titles, stored_choice, team_key, with_choice,
)
from src.coco.endgame.matrix_run import (  # noqa: E402
    LOW_SKIP, LOW_TEMPLATE, PAGE_BUFF, PAGE_DIALOG, PAGE_LIST, PAGE_MAIN, PAGE_MATRIX, PAGE_PERIODIC, PAGE_RESULT,
    PAGE_TEAM, PAGE_UNKNOWN, PAGE_WORLD,
    MatrixJob, MatrixResult, Page, TeamInfo, any_team_left, can_field, choose_team, parse_members, parse_page,
    parse_result, parse_team_info, settle_unseen, skipped_low, spend, template_members,
)
from src.coco.endgame.roster import Roster  # noqa: E402
from src.coco.endgame.planner import (  # noqa: E402
    MATRIX_SINGULARITY, MATRIX_STABLE, MISSING_PICK, NATIVE_PICK, Candidate, PlanOptions, Pools, slot_id,
)
from src.coco.endgame.formation import LIST_TAB_CENTERS, SCROLLBAR_SPAN, SCROLLBAR_X, TAB_OWN, TAB_TEMPLATE  # noqa: E402
from src.task.BaseCombatTask import NotInCombatException  # noqa: E402
from src.coco.endgame.MatrixTask import (  # noqa: E402
    ARENA_MARKER, ARENA_RUNNING, BUFF_CARD_XS, DIALOG_CANCEL_POINT, FAILED_SWITCH, LIST_CONFIRM_POINT, MatrixTask,
)


def bind(task, *names):
    """把 MatrixTask 的方法挂到假的 task 上(SimpleNamespace)。"""
    for name in names:
        setattr(task, name, getattr(MatrixTask, name).__get__(task))
    return task


def level_config(level=90, low=LOW_TEMPLATE, **extra):
    return {MatrixTask.CONFIG_LEVEL: level, MatrixTask.CONFIG_LOW: low, **extra}


LEVEL_METHODS = ('level_line', 'low_policy', 'excluded', 'templates_for')
LEVEL_ATTRS = dict(CONFIG_LEVEL=MatrixTask.CONFIG_LEVEL, CONFIG_LOW=MatrixTask.CONFIG_LOW)


def team(*members, score=50.0, rover_form=None):
    entry = AxisEntry(members=tuple(sorted(members, key=str.casefold)), source=SOURCE_WORKSHOP, kind=KIND_WHEELCHAIR,
                      rover_form=rover_form)
    return Candidate(entry=entry, score=score, order=tuple(members))


FIRE = team('Changli', 'Mortefi', 'Verina', score=90)  # 主C热熔
ICE = team('Carlotta', 'Zhezhi', 'ShoreKeeper', score=80)  # 主C冷凝
ELEC = team('Calcharo', 'Yinlin', 'Baizhi', score=70)  # 主C导电
HAVOC = team('Camellya', 'Danjin', 'Taoqi', score=40)  # 内置代码的队


def pools(manual=None, natives=(HAVOC,), notes=None):
    return Pools(ranked=[FIRE, ICE, ELEC, HAVOC], natives=list(natives), manual=dict(manual or {}),
                 notes=dict(notes or {}))


def sing(number):
    return slot_id((MODE_MATRIX, MATRIX_SINGULARITY, number))


class ParsePageTest(unittest.TestCase):
    def test_pages_from_screenshots(self):
        cases = [
            # (标题, 下面一排, 中间, 期望)
            ('周期挑战', '', '', Page(PAGE_PERIODIC)),
            ('终焉矩阵奇点扩张SS', '伍及之后的挑战记录重置全部重新挑战敌方图鉴', '', Page(PAGE_MAIN, MATRIX_SINGULARITY)),
            ('', '', '提示重新挑战并保存挑战结果后将重置当前队伍和当前队伍之后的所有记录，是否继续取消确认',
             Page(PAGE_DIALOG)),
            ('终焉矩阵阿奇点扩张SS', '11前往敌方图鉴', '', Page(PAGE_TEAM, MATRIX_SINGULARITY)),
            ('角色编队角色选择预设编队模板角色', '', '', Page(PAGE_LIST)),
            ('增幅回路', '', '', Page(PAGE_BUFF)),
            ('终焉矩阵奇点扩张', '重新挑战返回下一队伍', '', Page(PAGE_RESULT, MATRIX_SINGULARITY)),
            ('终焉矩阵奇点扩张', '重新挑战返回', '', Page(PAGE_RESULT, MATRIX_SINGULARITY)),  # 打满了没有下一队伍
            ('终焉矩阵稳态协议', '⚡1 前往', '', Page(PAGE_TEAM, MATRIX_STABLE)),
            ('终焉矩阵', '', '', Page(PAGE_MATRIX)),
            ('索拉指南', '', '', Page(PAGE_UNKNOWN)),
        ]
        for title, bottom, center, want in cases:
            with self.subTest(title=title, bottom=bottom):
                self.assertEqual(parse_page(title, bottom, center), want)


class ParseTextTest(unittest.TestCase):
    def test_team_page(self):
        self.assertEqual(parse_team_info('01', 'Lv.100 达妮娅热熔抗性', '第1轮得分倍率：1.00'),
                         TeamInfo(1, (Elements.FIRE,), 1, 1.0))
        self.assertEqual(parse_team_info('[13]', 'Lv.120 飞廉之猩气动抗性', '第4轮得分倍率：1.25'),
                         TeamInfo(13, (Elements.WIND,), 4, 1.25))
        self.assertEqual(parse_team_info('O1', '', '').number, 1)
        self.assertEqual(parse_team_info('', '达妮娅', ''), TeamInfo())

    def test_result_page(self):
        result = parse_result('队伍得分6264当前总积分182814挑战进度第4轮（1/5）')
        self.assertEqual(result, MatrixResult(6264, 182814, 4, 1, 5))
        self.assertEqual(result.summary(), '得分 6264, 总积分 182814, 第 4 轮 1/5')
        self.assertEqual(parse_result(''), MatrixResult())
        self.assertEqual(parse_result('').summary(), '')


class ChooseTeamTest(unittest.TestCase):
    def choose(self, number=1, sub=MATRIX_SINGULARITY, manual=None, fatigue=None, **extra):
        return choose_team(sub, number, pools(manual, **{key: extra.pop(key) for key in ('natives', 'notes')
                                                         if key in extra}),
                           dict(fatigue or {}), **extra)

    def test_strongest_team_everyone_can_still_field(self):
        self.assertIs(self.choose()[0].candidate, FIRE)
        self.assertIs(self.choose(fatigue={'Changli': 0})[0].candidate, ICE)  # 没读到的人当还有 1 点
        self.assertIs(self.choose(fatigue={'Changli': 0}, banned={'Carlotta'})[0].candidate, ELEC)
        job, notes = self.choose(fatigue={'Changli': 0, 'Zhezhi': 0, 'Yinlin': 0, 'Taoqi': 0})
        self.assertIsNone(job)
        self.assertEqual(notes, ('剩下的人凑不出队',))

    def test_resistance(self):
        job, notes = self.choose(resisted=(Elements.FIRE,))
        self.assertIs(job.candidate, ICE)
        self.assertEqual(notes, ('怪抗热熔, 换成不被抗的队',))
        self.assertIs(self.choose(resisted=(Elements.FIRE,), avoid_resist=False)[0].candidate, FIRE)
        # 能上的只剩热熔队: 照上, 写一句
        job, notes = self.choose(resisted=(Elements.FIRE,), fatigue={'Zhezhi': 0, 'Yinlin': 0, 'Taoqi': 0})
        self.assertIs(job.candidate, FIRE)
        self.assertEqual(notes, ('能上的队主C都是热熔属性, 照上',))

    def test_manual_pick(self):
        job, notes = self.choose(number=2, manual={sing(2): ELEC}, resisted=(Elements.ELECTRIC,))
        self.assertIs(job.candidate, ELEC)  # 指定的不管抗性
        self.assertTrue(job.manual)
        self.assertEqual(notes, ())
        self.assertIs(self.choose(number=1, manual={sing(2): ELEC})[0].candidate, FIRE)  # 指定的是别的队号
        job, notes = self.choose(number=2, manual={sing(2): ELEC}, fatigue={'Calcharo': 0})
        self.assertIs(job.candidate, FIRE)
        self.assertFalse(job.manual)
        self.assertIn('改成自动挑', notes[0])
        job, notes = self.choose(number=2, manual={sing(2): None})  # 指定的轴现在用不了
        self.assertIs(job.candidate, FIRE)
        self.assertEqual(notes, (MISSING_PICK,))
        # 挑了人的格子: 指定的轴没了改用这队分最高的 / 挑的人用不了, 配队时的提示带到日志里
        job, notes = self.choose(number=2, manual={sing(2): ELEC}, notes={sing(2): ('轴没了',)})
        self.assertIs(job.candidate, ELEC)
        self.assertEqual((notes, job.notes), (('轴没了',), ('轴没了',)))
        job, notes = self.choose(number=2, manual={sing(2): None}, notes={sing(2): ('你挑的人现在用不了',)})
        self.assertIs(job.candidate, FIRE)
        self.assertEqual(notes, ('你挑的人现在用不了',))

    def test_more_teams_with_fill(self):
        """有角色库和选项时照配队表同一套排: 现成的队用完了(疲劳用光), 剩下的人凑数接着打; 没开按定位凑不凑。"""
        roster = Roster()
        for name in FIRE.members + ICE.members + ('Jinhsi', 'Zani', 'Phoebe'):
            roster.set_owned(name)
        for form in list(roster.rover_forms):  # Roster() 默认四种漂泊者都有, 这里不要
            roster.set_rover_form(form, False)
        live = Pools(ranked=[FIRE, ICE], natives=[], manual={}, roster=roster, options=PlanOptions())
        # 出场顺序(12-11): 命座低、分低的先上垫分, 凑数的队先打, 最强的放最后
        job, _notes = choose_team(MATRIX_SINGULARITY, 1, live, {})
        self.assertEqual((job.entry.kind, set(job.entry.members)), (KIND_FILL, {'Jinhsi', 'Zani', 'Phoebe'}))
        # 定了还打几队(配队表的队数、「最多打几队」): 只在最强的这么多支里挑, 弱的先上
        self.assertIs(choose_team(MATRIX_SINGULARITY, 2, live, {}, remaining=2)[0].candidate, ICE)
        self.assertIs(choose_team(MATRIX_SINGULARITY, 3, live, {}, remaining=1)[0].candidate, FIRE)
        job, notes = choose_team(MATRIX_SINGULARITY, 3, live, {}, resisted=(Elements.FIRE,), remaining=1)
        self.assertEqual((job.candidate, notes), (ICE, ('怪抗热熔, 换成不被抗的队',)))
        # 稳态协议强的先上(强队一队就能全通)
        self.assertIs(choose_team(MATRIX_STABLE, 1, live, {})[0].candidate, FIRE)
        spent = {name: 0 for name in FIRE.members + ICE.members}
        job, _notes = choose_team(MATRIX_SINGULARITY, 3, live, spent)
        self.assertEqual((job.entry.kind, set(job.entry.members)), (KIND_FILL, {'Jinhsi', 'Zani', 'Phoebe'}))
        self.assertTrue(any_team_left(live, spent))
        # 选了「原代码」的格子和配队表一样只在内置标准队里挑, 不凑数
        live.manual = {sing(3): NATIVE_PICK}
        job, notes = choose_team(MATRIX_SINGULARITY, 3, live, spent)
        self.assertEqual((job, notes), (None, ('剩下的人凑不出内置代码的队',)))
        live.manual = {}
        spent.update(Jinhsi=0)
        self.assertFalse(any_team_left(live, spent))
        live.options = PlanOptions(allow_generic=False)
        spent.update(Jinhsi=1)
        self.assertFalse(any_team_left(live, spent))
        self.assertIsNone(choose_team(MATRIX_SINGULARITY, 3, live, spent)[0])

    def test_native_pick(self):
        job, _notes = self.choose(manual={sing(1): NATIVE_PICK})
        self.assertIs(job.candidate, HAVOC)
        self.assertTrue(job.native)
        job, notes = self.choose(manual={sing(1): NATIVE_PICK}, fatigue={'Taoqi': 0})
        self.assertIsNone(job)
        self.assertEqual(notes, ('剩下的人凑不出内置代码的队',))

    def test_stable_prefers_the_planned_teams(self):
        planned = (ICE, ELEC)
        self.assertIs(self.choose(sub=MATRIX_STABLE, preferred=planned)[0].candidate, ICE)
        self.assertIs(self.choose(sub=MATRIX_STABLE, preferred=planned, resisted=(Elements.ICE,))[0].candidate, ELEC)
        # 排好的都被抗: 别的队里有不被抗的就上那支
        job, notes = self.choose(sub=MATRIX_STABLE, preferred=planned, resisted=(Elements.ICE, Elements.ELECTRIC))
        self.assertIs(job.candidate, FIRE)
        self.assertEqual(notes, ('怪抗冷凝、导电, 换成不被抗的队',))
        # 排好的都上不了: 从全部里挑
        self.assertIs(self.choose(sub=MATRIX_STABLE, preferred=planned, banned={'Zhezhi', 'Baizhi'})[0].candidate,
                      FIRE)

    def test_rover_form_and_spend(self):
        rover = team(ROVER, 'Zhezhi', 'Verina', rover_form=Elements.SPECTRO)
        self.assertTrue(can_field(rover, {}))
        self.assertTrue(can_field(rover, {}, rover_form=Elements.SPECTRO))
        self.assertFalse(can_field(rover, {}, rover_form=Elements.HAVOC))
        fatigue = {'Changli': 2, 'Mortefi': 1}
        spend(fatigue, FIRE.order)
        self.assertEqual(fatigue, {'Changli': 1, 'Mortefi': 0, 'Verina': 0})
        self.assertTrue(any_team_left(pools(), fatigue))
        self.assertFalse(any_team_left(pools(), {'Changli': 0, 'Zhezhi': 0, 'Yinlin': 0, 'Taoqi': 0}))

    def test_settle_unseen(self):
        """列表翻到底以后, 没看到能上的卡的人记 0(疲劳用光的卡灰着认不出); 有认不出的卡时同元素的人不下结论。"""
        element = {'Changli': Elements.FIRE, 'Zhezhi': Elements.ICE, 'Baizhi': Elements.ICE,
                   'Calcharo': Elements.ELECTRIC, ROVER: None}.get
        members = ['Changli', 'Zhezhi', 'Baizhi', 'Calcharo', ROVER]
        fatigue = {'Changli': 2}
        self.assertEqual(settle_unseen(fatigue, members, (), element), ['Zhezhi', 'Baizhi', 'Calcharo', ROVER])
        self.assertEqual(fatigue['Changli'], 2)
        fatigue = {'Changli': 2}
        # 有一张认不出的冷凝卡: 折枝、白芷可能就是它; 漂泊者现在什么形态不知道, 也不下结论
        self.assertEqual(settle_unseen(fatigue, members, {Elements.ICE}, element), ['Calcharo'])
        self.assertEqual(settle_unseen({}, members, {None}, element), [])  # 认不出的卡连元素都看不出
        # 看到了卡、疲劳数字没读出来的人不记 0(12-09 实机: 莫特斐的牌子沾了红头发的黄点, 读不出)
        fatigue = {'Changli': 2}
        self.assertEqual(settle_unseen(fatigue, members, (), element, seen={'Calcharo'}),
                         ['Zhezhi', 'Baizhi', ROVER])
        self.assertNotIn('Calcharo', fatigue)

    def test_templates_and_low_levels(self):
        levels = {'Lumi': 1, 'Youhu': 70, 'Douling': 90, ROVER: 1}
        order = ('Douling', 'Lumi', 'Xiangliyao')
        self.assertEqual(template_members(order, levels, 90), {'Lumi'})  # 相里要没读到等级: 用自己的
        self.assertEqual(template_members(order, levels, 90, LOW_SKIP), set())
        self.assertEqual(template_members(order, levels, 90, LOW_SKIP, chosen=('Douling',)), {'Douling'})
        self.assertEqual(template_members(('Youhu', 'Lumi'), levels, 60), {'Lumi'})
        self.assertEqual(template_members((ROVER, 'Lumi'), levels, 90, chosen=(ROVER,)), {'Lumi'})  # 漂泊者不换
        self.assertEqual(skipped_low(levels, 90), set())  # 用模板时谁都不划掉
        self.assertEqual(skipped_low(levels, 90, LOW_SKIP), {'Lumi', 'Youhu', ROVER})
        self.assertEqual(skipped_low(levels, 90, LOW_SKIP, chosen=('Youhu',)), {'Lumi', ROVER})
        # 不上场的当列表里没有: 挑队时跳过
        job, _notes = choose_team(MATRIX_SINGULARITY, 1, pools(), {}, banned=skipped_low({'Changli': 50}, 90, LOW_SKIP))
        self.assertIs(job.candidate, ICE)

    def test_parse_members(self):
        members = ['Yangyang', 'Taoqi', 'Mortefi', 'Lumi']
        self.assertEqual(parse_members('秧秧, 桃祈 莫特斐、秧秧', members), (('Yangyang', 'Taoqi', 'Mortefi'), ()))
        self.assertEqual(parse_members('灯灯，谁啊', members), (('Lumi',), ('谁啊',)))
        self.assertEqual(parse_members('', members), ((), ()))
        self.assertEqual(parse_members(None, members), ((), ()))

    def test_job_label(self):
        job = MatrixJob(MATRIX_SINGULARITY, 13, ICE)
        self.assertEqual(job.label, '奇点扩张 第 13 队')
        self.assertEqual(job.order, ('Carlotta', 'Zhezhi', 'ShoreKeeper'))
        self.assertEqual(job.team_label, '珂莱塔/折枝/守岸人')


def text(name, x=0.5, y=0.5, width=0.03, height=0.03, frame=(2560, 1440)):
    return SimpleNamespace(name=name, x=x * frame[0], y=y * frame[1], width=width * frame[0],
                           height=height * frame[1])


class BookAndDialogTest(unittest.TestCase):
    # 周期挑战页右边(1.png): 两块各一个「前往」
    PANEL = [text('稳态协议', 0.378, 0.178), text('稳态协议', 0.467, 0.259), text('当前进度', 0.475, 0.317),
             text('前往', 0.867, 0.318), text('奇点扩张', 0.378, 0.489), text('奇点扩张', 0.468, 0.57),
             text('前往', 0.867, 0.627), text('第3轮(5/5)', 0.635, 0.628)]

    def test_find_sub_go(self):
        for sub, y in ((MATRIX_SINGULARITY, 0.627), (MATRIX_STABLE, 0.318)):
            task = SimpleNamespace(ocr=lambda *args, **kwargs: self.PANEL, sub=sub)
            self.assertAlmostEqual(MatrixTask.find_sub_go(task).y / 1440, y)
        task = SimpleNamespace(ocr=lambda *args, **kwargs: self.PANEL[:4], sub=MATRIX_SINGULARITY)
        self.assertIsNone(MatrixTask.find_sub_go(task))

    def dialog(self, texts, confirm):
        clicks = []
        task = SimpleNamespace(ocr=lambda *args, **kwargs: texts, log_info=lambda message: None,
                               click_box=lambda box, after_sleep=0: clicks.append(box.name),
                               click_relative=lambda x, y, after_sleep=0: clicks.append((x, y)))
        return MatrixTask.handle_dialog(task, confirm), clicks

    def test_dialog_never_confirms_a_reset(self):
        reset = [text('提示', 0.25, 0.3), text('重新挑战并保存挑战结果后将重置当前队伍和当前队伍之后的所有记录，是', 0.25, 0.45),
                 text('取消', 0.32, 0.61), text('确认', 0.64, 0.61)]
        self.assertEqual(self.dialog(reset, confirm=True), (False, ['取消']))
        plain = [text('提示', 0.25, 0.3), text('是否出战', 0.4, 0.45), text('取消', 0.32, 0.61), text('确认', 0.64, 0.61)]
        self.assertEqual(self.dialog(plain, confirm=True), (True, ['确认']))
        self.assertEqual(self.dialog(plain, confirm=False), (False, ['取消']))
        # 认不出取消按钮: 点它的位置
        self.assertEqual(self.dialog([text('重置全部记录?', 0.4, 0.45)], confirm=True), (False, [DIALOG_CANCEL_POINT]))
        self.assertEqual(self.dialog([], confirm=True), (False, []))


class BuffTest(unittest.TestCase):
    def test_equipped_buff(self):
        def equipped(tags):
            task = SimpleNamespace(ocr=lambda *args, **kwargs: tags, width=2560)
            return MatrixTask.equipped_buff(task)

        self.assertEqual(equipped([text('已选择', 0.214, 0.182, width=0.044)]), 1)  # 6.png: 第一张右上角
        self.assertEqual(equipped([text('已选择', 0.214 + 0.2435 * 2, 0.182, width=0.044)]), 3)
        self.assertIsNone(equipped([]))

    TITLES = ('通用强化', '异常效应强化', '基础伤害强化', '谐度破坏强化')  # 12-09 这期

    def run_buff(self, choice, selectable, opened=True, filled=True, equipped=None, titles=(), known=(), default=1):
        """choice: 配队表里这队单独选的(卡名 / 位置 / None); selectable: 点得上的位置; equipped: 这队本来装着的
        (「已选择」); titles: 这次读到的卡名; known: 上次读到的。点中的看边框(buff_pending)。"""
        state = {'pending': None, 'page': PAGE_TEAM}
        clicks = []
        self.logs = []

        def click_relative(x, y, after_sleep=0):
            clicks.append(round(x, 3))
            index = min(range(4), key=lambda i: abs(BUFF_CARD_XS[i] - x)) + 1
            if abs(BUFF_CARD_XS[index - 1] - x) < 0.01 and index in selectable:
                state['pending'] = index

        def click_ref(x, y, after_sleep=0):
            if opened:
                state['page'] = PAGE_BUFF

        def click_box(box, after_sleep=0):
            clicks.append(box.name)
            state['page'] = PAGE_TEAM

        def send_key(key, after_sleep=0):
            clicks.append(key)
            state['page'] = PAGE_TEAM

        task = SimpleNamespace(
            click_ref=click_ref, click_relative=click_relative, click_box=click_box, send_key=send_key,
            wait_page=lambda predicate, time_out=0: Page(state['page']) if predicate(Page(state['page'])) else None,
            read_page=lambda: Page(state['page']), equipped_buff=lambda: equipped,
            ocr=lambda *args, **kwargs: [text('确认', 0.87, 0.9)], next_frame=lambda: None,
            log_info=self.logs.append, sub=MATRIX_SINGULARITY, buff_choice=lambda job: choice,
            read_buff_titles=lambda: tuple(titles), buff_position=lambda: default)
        with mock.patch('src.coco.endgame.MatrixTask.buff_slot_filled', return_value=filled), \
                mock.patch('src.coco.endgame.MatrixTask.buff_pending', side_effect=lambda frame: state['pending']), \
                mock.patch('src.coco.endgame.MatrixTask.load_titles', return_value=tuple(known)):
            return MatrixTask.set_buff(task, None), clicks

    def test_set_buff(self):
        x1, x2, x3, x4 = BUFF_CARD_XS
        self.assertEqual(self.run_buff(3, {1, 2, 3, 4}), ((True, ''), [x3, '确认']))
        # 第 3 张点不上: 顺延到第 4 张
        self.assertEqual(self.run_buff(3, {1, 2, 4}), ((True, ''), [x3, x4, '确认']))
        self.assertEqual(self.run_buff(4, {1}), ((True, ''), [x4, x1, '确认']))  # 到头了从第 1 张接着试
        # 要的就是这队装着的: 不点卡, 关掉
        self.assertEqual(self.run_buff(1, {1, 2, 3, 4}, equipped=1), ((True, ''), ['esc']))
        # 第 2 张点不上, 顺延到的第 3 张正好装着
        self.assertEqual(self.run_buff(2, {1, 4}, equipped=3), ((True, ''), [x2, 'esc']))
        self.assertEqual(self.run_buff(3, set()), ((False, '增幅回路一个都选不上'), [x3, x4, x1, x2, 'esc']))
        self.assertEqual(self.run_buff(3, {1, 2, 3, 4}, filled=False)[0], (False, '增幅回路没选上'))
        self.assertEqual(self.run_buff(3, {1, 2, 3, 4}, opened=False, filled=False)[0], (False, '打不开增幅回路'))

    def test_buff_by_title(self):
        x1, x2, x3, x4 = BUFF_CARD_XS
        # 存的是卡名: 在这次读到的卡里找第几张(换了位置也跟着走)
        self.assertEqual(self.run_buff('谐度破坏强化', {1, 2, 3, 4}, titles=self.TITLES), ((True, ''), [x4, '确认']))
        self.assertIn('增幅回路选了第 4 个「谐度破坏强化」', self.logs)
        moved = ('谐度破坏强化', '通用强化', '异常效应强化', '基础伤害强化')
        self.assertEqual(self.run_buff('谐度破坏强化', {1, 2, 3, 4}, titles=moved)[1], [x1, '确认'])
        # 换期了这期没有: 用默认
        self.assertEqual(self.run_buff('旧的强化', {1, 2, 3, 4}, titles=self.TITLES, default=2)[1], [x2, '确认'])
        self.assertIn('这期增幅回路里没有「旧的强化」, 用默认第 2 个', self.logs)
        # 这次一个卡名都没读出来: 照上次读到的位置
        self.assertEqual(self.run_buff('基础伤害强化', {1, 2, 3, 4}, known=self.TITLES)[1], [x3, '确认'])
        self.assertIn('没读出卡名, 照上次读到的位置选「基础伤害强化」', self.logs)
        # 没单独选: 默认第几个
        self.assertEqual(self.run_buff(None, {1, 2, 3, 4}, titles=self.TITLES, default=2)[1], [x2, '确认'])
        self.assertIn('增幅回路选了第 2 个「异常效应强化」', self.logs)

    def test_read_buff_titles(self):
        def title(name, center, width=0.08):
            return text(name, center - width / 2, 0.40, width=width)

        boxes = [title('通用強化', 0.149, 0.06), title('異常效应强化', 0.392), title('基础伤害强化', 0.637)]  # 第 4 张没读出
        saved = []
        task = SimpleNamespace(ocr=lambda *args, **kwargs: boxes, width=2560, sub=MATRIX_SINGULARITY)
        with mock.patch('src.coco.endgame.MatrixTask.save_titles', side_effect=lambda sub, titles: saved.append((sub, titles))):
            titles = MatrixTask.read_buff_titles(task)
        self.assertEqual(titles, ('通用强化', '异常效应强化', '基础伤害强化', ''))
        self.assertEqual(saved, [(MATRIX_SINGULARITY, titles)])

    def test_buff_choice_follows_the_team(self):
        settings = {'matrix_buffs': {team_key(MATRIX_SINGULARITY, FIRE.members): '通用强化'}}
        task = SimpleNamespace(settings=settings, sub=MATRIX_SINGULARITY)
        self.assertEqual(MatrixTask.buff_choice(task, MatrixJob(MATRIX_SINGULARITY, 15, FIRE)), '通用强化')
        self.assertIsNone(MatrixTask.buff_choice(task, MatrixJob(MATRIX_SINGULARITY, 15, ICE)))
        task.sub = MATRIX_STABLE  # 稳态协议另存
        self.assertIsNone(MatrixTask.buff_choice(task, MatrixJob(MATRIX_STABLE, 1, FIRE)))


class MatrixBuffsTest(unittest.TestCase):
    """每队选哪张增幅回路: 按队里的人存, 存卡名(读到过的话), 换期对不上用默认。"""

    def test_team_key(self):
        self.assertEqual(team_key(MATRIX_SINGULARITY, ('Hsin', 'Rover', 'Douling'), Elements.ELECTRIC),
                         f'{MATRIX_SINGULARITY}|Douling+Hsin+Rover@ELECTRIC')
        self.assertEqual(team_key(MATRIX_SINGULARITY, ('Suoming', 'Hsin', 'Lily'), Elements.ELECTRIC),
                         team_key(MATRIX_SINGULARITY, ('Hsin', 'Lily', 'Suoming')))  # 没漂泊者不带形态
        self.assertNotEqual(team_key(MATRIX_STABLE, ('Hsin',)), team_key(MATRIX_SINGULARITY, ('Hsin',)))

    def test_stored_choices(self):
        key = team_key(MATRIX_SINGULARITY, FIRE.members)
        options = {'matrix_buffs': {key: '異常效应強化', 'a': 0, 'b': 5, 'c': True, 'd': 'abc', 'e': 3}}
        self.assertEqual(stored_choice(options, MATRIX_SINGULARITY, FIRE.members), '异常效应强化')
        changed = with_choice(options, 'f', 2)
        self.assertEqual(changed, {key: '异常效应强化', 'e': 3, 'f': 2})  # 坏的项去掉
        self.assertEqual(with_choice({'matrix_buffs': changed}, key, None), {'e': 3, 'f': 2})  # None = 改回默认
        self.assertEqual(len(options['matrix_buffs']), 6)  # 给的是新字典
        self.assertIsNone(stored_choice({'matrix_buffs': 'broken'}, MATRIX_SINGULARITY, FIRE.members))

    def test_titles_and_matching(self):
        self.assertEqual(clean_title(' 異常效应強化。'), '异常效应强化')
        titles = ('通用强化', '异常效应强化', '基础伤害强化', '谐度破坏强化')
        self.assertEqual(find_title(titles, '基础伤害强化'), 3)
        self.assertEqual(find_title(titles, '異常效应強化'), 2)
        self.assertEqual(find_title(titles, '谐度破环强化'), 4)  # OCR 认错一个字
        self.assertIsNone(find_title(titles, '护盾强化'))
        self.assertIsNone(find_title(('甲强化', '乙强化', '', ''), '丙强化'))  # 两张一样像: 不猜
        self.assertIsNone(find_title((), '通用强化'))

    def test_resolve(self):
        titles = ('通用强化', '异常效应强化', '基础伤害强化', '谐度破坏强化')
        self.assertEqual(resolve(3, titles, 1), (3, ''))
        self.assertEqual(resolve(None, titles, 2), (2, ''))
        self.assertEqual(resolve('通用强化', titles, 2), (1, ''))
        self.assertEqual(resolve('旧的强化', titles, 2), (2, '这期增幅回路里没有「旧的强化」, 用默认第 2 个'))
        self.assertEqual(resolve('通用强化', ('', '', '', ''), 2), (2, '没读出卡名, 「通用强化」用默认第 2 个'))

    def test_titles_cache(self):
        import tempfile
        from datetime import datetime
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'cache' / 'matrix_buffs.json'
            self.assertEqual(load_titles(MATRIX_SINGULARITY, path), ())
            when = datetime(2026, 12, 9, 10, 0)
            self.assertTrue(save_titles(MATRIX_SINGULARITY, ('通用強化', '异常效应强化', '基础伤害强化', '谐度破坏强化'),
                                        path, when))
            self.assertFalse(save_titles(MATRIX_SINGULARITY, ('通用强化', '', '', ''), path, when))  # 没变不写
            self.assertFalse(save_titles(MATRIX_STABLE, ('', '', '', ''), path, when))  # 一个都没读出不写
            self.assertTrue(save_titles(MATRIX_SINGULARITY, ('', '', '新的强化', ''), path, when))  # 读不出的沿用上次
            self.assertEqual(load_titles(MATRIX_SINGULARITY, path), ('通用强化', '异常效应强化', '新的强化', '谐度破坏强化'))
            self.assertEqual(load_titles(MATRIX_STABLE, path), ())
            path.write_text('{broken', encoding='utf-8')
            self.assertEqual(load_titles(MATRIX_SINGULARITY, path), ())


class SetupTeamTest(unittest.TestCase):
    """编队时有人疲劳用光(列表里是红「⚡0」)或者找不到: 记下来, 重新挑一队。"""

    def make(self, outcomes, circles_ok=True, levels=None, low=LOW_TEMPLATE):
        calls = []
        outcomes = iter(outcomes)
        task = SimpleNamespace(
            sub=MATRIX_SINGULARITY, pools=pools(), fatigue={}, banned=set(), rover_form=None, scanned=True,
            planned={}, config=level_config(low=low, **{MatrixTask.CONFIG_RESIST: True}),
            CONFIG_RESIST=MatrixTask.CONFIG_RESIST, name='自动矩阵', levels=dict(levels or {}), chosen=(),
            **LEVEL_ATTRS,
            read_page=lambda: Page(PAGE_TEAM), info_set=lambda *args: None,
            log_info=lambda message: calls.append(('log', message)),
            read_team_info=lambda: TeamInfo(number=4, resisted=(Elements.FIRE,)),
            read_circles=lambda: (None, None, None), open_list=lambda: True, close_list=lambda: calls.append('esc'),
            confirm_list=lambda: calls.append('确定') or True,
            check_circles=lambda job: (circles_ok, '' if circles_ok else '编队页上是 空 / 空 / 空'),
            set_buff=lambda job: calls.append(('buff', job.order)) or (True, ''),
            capture=lambda tag: None, preferred=lambda number: (),
            record_label=lambda label, status, reason='', team='': calls.append((label, status, reason)),
            record=lambda job, status, reason='': calls.append((job.label, status, reason)))

        def select_members(order, filled=3):
            calls.append(('select', order))
            ok, reason, again, update = next(outcomes)
            task.fatigue.update(update)
            return ok, reason, again

        task.select_members = select_members
        return bind(task, *LEVEL_METHODS, 'remaining_teams'), calls

    @staticmethod
    def steps(calls):
        return [call for call in calls if not (isinstance(call, tuple) and call[0] == 'log')]

    def test_exhausted_member_then_next_team(self):
        task, calls = self.make([(False, '珂莱塔疲劳用光了', True, {'Carlotta': 0}), (True, '', False, {})])
        job = MatrixTask.setup_team(task, 1)
        self.assertIs(job.candidate, ELEC)  # 怪抗热熔: 先挑冷凝队, 珂莱塔用光了换导电队
        self.assertEqual(job.number, 4)
        self.assertEqual(self.steps(calls), [('select', ICE.order), 'esc', ('select', ELEC.order), '确定',
                                             ('buff', ELEC.order)])

    def test_gives_up(self):
        task, calls = self.make([(False, '点卡没进队', False, {})])
        self.assertIsNone(MatrixTask.setup_team(task, 1))
        self.assertEqual(calls[-1], ('奇点扩张 第 4 队', '失败', '点卡没进队'))
        # 圆圈对不上: 同一队重编一次, 还不对就停
        task, calls = self.make([(True, '', False, {}), (True, '', False, {})], circles_ok=False)
        self.assertIsNone(MatrixTask.setup_team(task, 1))
        self.assertEqual([call for call in calls if call[0] == 'select'], [('select', ICE.order)] * 2)
        self.assertEqual(calls[-1], ('奇点扩张 第 4 队', '失败', '编队页上是 空 / 空 / 空'))
        # 谁都上不了
        task, calls = self.make([])
        task.fatigue.update({'Changli': 0, 'Zhezhi': 0, 'Yinlin': 0, 'Taoqi': 0})
        self.assertIsNone(MatrixTask.setup_team(task, 1))
        self.assertEqual(self.steps(calls), ['esc', ('奇点扩张 第 4 队', '失败', '剩下的人凑不出队')])

    def test_low_level_members(self):
        """没练的(卡上自己的等级低于 90): 默认上场从模板角色里选(日志写出来); 设成不上场就换一队。"""
        task, calls = self.make([(True, '', False, {})], levels={'Zhezhi': 50, 'Carlotta': 90})
        self.assertIs(MatrixTask.setup_team(task, 1).candidate, ICE)
        self.assertIn(('log', '奇点扩张 第 4 队: 从模板角色里选 折枝(自己 50 级)'), calls)
        task, calls = self.make([(True, '', False, {})], levels={'Zhezhi': 50}, low=LOW_SKIP)
        self.assertIs(MatrixTask.setup_team(task, 1).candidate, ELEC)  # 冷凝队有折枝: 跳过
        self.assertFalse(any(isinstance(call, tuple) and '模板' in str(call[1]) for call in calls))


def card(name, value=1, exhausted=False, element=None, level=90, selected=False):
    return SimpleNamespace(name=name, value=value, insufficient=exhausted, element=element, card_left=142,
                           card_top=280, level=level, selected=selected)


class ScanListTest(unittest.TestCase):
    """读疲劳和等级: 切到「角色选择」页签、点滚动条回到顶、一页页往下翻(不用滚轮), 翻到底以后列表上没看到的人记 0。"""
    PAGES = [  # (这页的卡, 滑块上下沿)
        # 队里装着模板釉瑚(金框、Lv.90, 排最前面); 原来的釉瑚(70 级)在后面
        ([card('Youhu', 1, selected=True), card('Changli', 2), card('Mortefi', 1, level=50),
          card('', element=Elements.ICE)], (269, 568)),
        ([card('Mortefi', 1, level=50), card('Verina', None, level=None), card('Youhu', 1, level=70)],
         (449, 748)),  # 维里奈这页疲劳、等级都没读出来
        ([card('Verina', 1, level=1), card('Carlotta', exhausted=True)], (896, 1195)),  # 到底了
    ]

    def run_scan(self, pages, start=2, tab_ok=True):
        state = {'page': start}
        clicks, logs, tabs, levels_read = [], [], [], []

        def click_ref(x, y, after_sleep=0):
            clicks.append((x, round(y)))
            state['page'] = 0 if y <= SCROLLBAR_SPAN[0] + 2 else min(len(pages) - 1, state['page'] + 1)

        def read_level(frame, item, k):
            levels_read.append(item.name)
            return item.level

        task = SimpleNamespace(
            name='自动矩阵', width=2560, fatigue={}, levels={}, rover_form=None, scanned=False, config=level_config(),
            **LEVEL_ATTRS, heads=SimpleNamespace(all_names=lambda: []), info_set=lambda *args: None,
            log_info=logs.append, next_frame=lambda: state['page'], click_ref=click_ref,
            switch_tab=lambda tab: tabs.append(tab) or tab_ok,
            read_fatigue=lambda frame, item, k: item.value, read_level=read_level,
            pool_members=lambda: ['Baizhi', 'Calcharo', 'Carlotta', 'Changli', 'Mortefi', 'Verina', 'Youhu', 'Zhezhi'])
        task.target_element = lambda name: MatrixTask.target_element(task, name)
        task.scroll_list_to_top = lambda: MatrixTask.scroll_list_to_top(task)
        task.page_list_down = lambda frame: MatrixTask.page_list_down(task, frame)
        bind(task, 'level_line', 'low_policy')
        with mock.patch('src.coco.endgame.MatrixTask.scan_cards', side_effect=lambda frame, names, heads: pages[frame][0]),                 mock.patch('src.coco.endgame.MatrixTask.list_scrollbar', side_effect=lambda frame: pages[frame][1]),                 mock.patch('src.coco.endgame.MatrixTask.card_element', side_effect=lambda frame, item: item.element):
            MatrixTask.scan_list(task)
        task.tabs, task.levels_read = tabs, levels_read
        return task, clicks, logs

    def test_reads_every_page_and_settles_the_rest(self):
        task, clicks, logs = self.run_scan(self.PAGES)
        self.assertEqual(task.tabs, [TAB_OWN])
        top = (SCROLLBAR_X, SCROLLBAR_SPAN[0] + 1)
        self.assertEqual(clicks, [top, (SCROLLBAR_X, round(568 + 299 * 0.6)), (SCROLLBAR_X, round(748 + 299 * 0.6)), top])
        # 卡里读到的 + 灰卡(珂莱塔); 没看到的: 卡卡罗 0, 折枝 / 白芷 可能是那张认不出的冷凝卡, 不下结论
        self.assertEqual(task.fatigue, {'Youhu': 1, 'Changli': 2, 'Mortefi': 1, 'Verina': 1, 'Carlotta': 0,
                                        'Calcharo': 0})
        # 等级: 模板釉瑚的 90 被原卡的 70 盖掉; 莫特斐读过一次就不再读; 维里奈第二页没读出来, 第三页再读
        self.assertEqual(task.levels, {'Youhu': 70, 'Changli': 90, 'Mortefi': 50, 'Verina': 1})
        self.assertEqual(task.levels_read, ['Youhu', 'Changli', 'Mortefi', 'Verina', 'Youhu', 'Verina'])
        self.assertTrue(task.scanned)
        self.assertIn('没练的(低于 90 级, 上场从模板角色里选): 维里奈 1, 莫特斐 50, 釉瑚 70', logs)
        self.assertIn('卡卡罗', logs[-1])

    def test_tab_not_recognized_still_reads(self):
        task, _clicks, logs = self.run_scan(self.PAGES, tab_ok=False)
        self.assertIn('没认出「角色选择」页签选上了没有, 照当前列表读', logs)
        self.assertEqual(task.levels['Youhu'], 70)

    def test_seen_but_unread_is_not_zeroed(self):
        pages = [([card('Changli', None), card('Mortefi', 1)], (896, 1195))]  # 一页就到底; 长离的疲劳没读出来
        task, _clicks, logs = self.run_scan(pages, start=0)
        self.assertNotIn('Changli', task.fatigue)
        self.assertEqual(task.fatigue['Calcharo'], 0)
        self.assertIn('疲劳没读出来, 当还有 1 点: 长离', logs)
        self.assertEqual(task.listed, {'Changli', 'Mortefi'})

    def test_no_scrollbar_settles_nothing(self):
        pages = [([card('Changli', 2)], None)]
        task, clicks, logs = self.run_scan(pages, start=0)
        self.assertEqual(clicks, [])
        self.assertEqual(task.fatigue, {'Changli': 2})
        self.assertIn('没翻到底', logs[-1])


class SubToRunTest(unittest.TestCase):
    """稳态协议会复写: 「自动打本」页没勾「打稳态协议」(默认)时, 「打哪个」选了稳态也改打奇点扩张, 日志里说一句。"""

    def sub(self, chosen, settings):
        logs = []
        task = bind(SimpleNamespace(config={MatrixTask.CONFIG_SUB: chosen}, CONFIG_SUB=MatrixTask.CONFIG_SUB,
                                    log_info=logs.append), 'sub_to_run')
        return task.sub_to_run(settings), logs

    def test_stable_needs_the_page_switch(self):
        self.assertEqual(self.sub('奇点扩张', {}), (MATRIX_SINGULARITY, []))
        sub, logs = self.sub('稳态协议', {})
        self.assertEqual(sub, MATRIX_SINGULARITY)
        self.assertEqual(len(logs), 1)
        self.assertIn('改打奇点扩张', logs[0])
        self.assertEqual(self.sub('稳态协议', {'matrix_stable': True}), (MATRIX_STABLE, []))
        self.assertEqual(self.sub('奇点扩张', {'matrix_stable': True}), (MATRIX_SINGULARITY, []))


class NoteUnlistedTest(unittest.TestCase):
    """列表上有、用人里没勾的人: 没勾就不上(候选不动), 只在日志里提一句。"""

    def run_note(self, listed, roster=None):
        logs = []
        roster = roster or Roster(owned={'Changli': {'chain': 0}, 'Zhezhi': {'chain': 0}})
        task = SimpleNamespace(roster=roster, listed=set(listed), pools=pools(), log_info=logs.append)
        bind(task, 'note_unlisted')
        before = task.pools
        task.note_unlisted()
        self.assertIs(task.pools, before)  # 不补人、不重算候选
        return logs

    def test_unticked_listed_members_are_only_logged(self):
        logs = self.run_note(['Changli', 'Yangyang', 'Taoqi', ROVER, 'NoSuchChar'])
        # 勾了的长离、漂泊者(形态另算)、不认识的名字不提
        self.assertEqual(logs, ['游戏列表里有、用人里没勾的(没拿来配队, 要用就在「自动打本」的用人里勾上): 桃祈、秧秧'])

    def test_all_ticked_says_nothing(self):
        self.assertEqual(self.run_note(['Changli', 'Zhezhi']), [])
        logs = []
        task = SimpleNamespace(roster=None, listed={'Yangyang'}, log_info=logs.append)  # 还没读角色库
        bind(task, 'note_unlisted')
        task.note_unlisted()
        self.assertEqual(logs, [])


class RunTeamsTest(unittest.TestCase):
    def run_flow(self, jobs, limit=0, rehearsal=False, left=(True,) * 9, next_ok=True, results=None, fallen=(),
                 planned=None):
        calls = []
        jobs = iter(jobs)
        results = iter(results or [MatrixResult(1000, 5000, 1, 2, 5)] * 9)
        task = SimpleNamespace(
            config={MatrixTask.CONFIG_REHEARSAL: rehearsal}, fatigue={}, pools=pools(), banned=set(), rover_form=None,
            sub=MATRIX_SINGULARITY, planned_count=planned,
            CONFIG_REHEARSAL=MatrixTask.CONFIG_REHEARSAL, go_to_team_page=lambda: calls.append('进编队页'),
            max_teams=lambda: limit, setup_team=lambda index: next(jobs, None),
            fight_team=lambda job: calls.append(('打', job.number)) or next(results),
            record=lambda job, status, reason='': calls.append((status, reason)), log_info=lambda message: None,
            click_result_return=lambda: calls.append('返回'), excluded=lambda: set(), fallen_names=lambda: list(fallen),
            click_next_team=lambda: calls.append('下一队伍') or next_ok)
        with mock.patch('src.coco.endgame.MatrixTask.any_team_left', side_effect=list(left)):
            MatrixTask.run_teams(task)
        self.task = task
        return calls, task.fatigue

    def test_flow(self):
        first, second = MatrixJob(MATRIX_SINGULARITY, 1, FIRE), MatrixJob(MATRIX_SINGULARITY, 2, ICE)
        done = ('打完', '得分 1000, 总积分 5000, 第 1 轮 2/5')
        calls, fatigue = self.run_flow([first, second], left=(True, False))
        self.assertEqual(calls, ['进编队页', ('打', 1), done, '下一队伍', ('打', 2), done, '返回'])
        self.assertEqual(fatigue['Changli'], 0)
        calls, _ = self.run_flow([first, second], limit=1)
        self.assertEqual(calls, ['进编队页', ('打', 1), done, '返回'])
        calls, _ = self.run_flow([first, second], next_ok=False)
        self.assertEqual(calls, ['进编队页', ('打', 1), done, '下一队伍', '返回'])
        calls, _ = self.run_flow([first], rehearsal=True)
        self.assertEqual(calls, ['进编队页', ('编好了', '只编队不开打, 停在这一队的编队页')])
        calls, _ = self.run_flow([first, second], results=[None])  # 没打成: 停下(失败在 fight_team 里记了)
        self.assertEqual(calls, ['进编队页', ('打', 1)])
        calls, _ = self.run_flow([first], limit=1, fallen=('灯灯',))  # 打的时候切不上的人记在结果里
        self.assertEqual(calls[2], ('打完', '得分 1000, 总积分 5000, 第 1 轮 2/5 · 切不上: 灯灯'))
        # 配队表里给这个子模式定了队数(加过、删过队): 打满就停; 「最多打几队」更少的照它
        calls, _ = self.run_flow([first, second], planned=1)
        self.assertEqual(calls, ['进编队页', ('打', 1), done, '返回'])
        calls, _ = self.run_flow([first, second], limit=1, planned=3)
        self.assertEqual(calls, ['进编队页', ('打', 1), done, '返回'])
        calls, _ = self.run_flow([first, second], planned=2, left=(True, True))
        self.assertEqual(calls, ['进编队页', ('打', 1), done, '下一队伍', ('打', 2), done, '返回'])
        self.assertEqual(self.task.team_limit, 2)

    def test_remaining_teams(self):
        """打满几队就停的: 挑队时告诉 choose_team 算上这队还剩几队(只在最强的这么多支里按出场顺序挑)。"""
        task = bind(SimpleNamespace(team_limit=3), 'remaining_teams')
        self.assertEqual([task.remaining_teams(index) for index in (1, 2, 3, 4)], [3, 2, 1, 1])
        task.team_limit = 0
        self.assertIsNone(task.remaining_teams(1))


class ArenaTest(unittest.TestCase):
    """进场: 有开战标记走过去按 F; 没标记但计时在往下走就直接打; 计时不动(还没开始)不算。"""

    def arena(self, markers, timers, hud=True, time_out=0.05):
        markers, timers = iter(markers), iter(timers)
        task = SimpleNamespace(next_frame=lambda: None, find_start_marker=lambda: next(markers, False),
                               in_team=lambda: (hud, 0, 3), start_dialog=lambda: False, sleep=lambda seconds: None,
                               get_abyss_remaining_time=lambda force=False: next(timers, None))
        return MatrixTask.wait_arena(task, time_out=time_out)

    def test_wait_arena(self):
        self.assertEqual(self.arena([False, True], [None]), ARENA_MARKER)
        self.assertEqual(self.arena([], [240.0, 240.0, 239.0]), ARENA_RUNNING)
        self.assertIsNone(self.arena([], [240.0] * 100000))  # 计时停着: 还没开打
        self.assertIsNone(self.arena([], [239.0, 238.0], hud=False))  # 没有队伍 HUD: 不读计时

    def fight(self, arena, walked=True, result_page=True):
        calls = []
        task = SimpleNamespace(
            reset_combat_state=lambda reason: None, wait_arena=lambda: arena, capture=lambda tag: calls.append(tag),
            walk_to_box=lambda *args, **kwargs: calls.append('走过去') or walked, find_start_marker=None,
            find_f_with_text=None, load_chars=lambda: True, chars=[], log_info=lambda message: None,
            send_key=lambda key, after_sleep=0: calls.append(key), force_abyss_combat=lambda: calls.append('开战'),
            combat_loop=lambda: calls.append('打'), wait_result=lambda: Page(PAGE_RESULT) if result_page else None,
            ocr=lambda *args, **kwargs: [text('队伍得分', y=0.2), text('6264', y=0.25)])
        with mock.patch('src.coco.endgame.MatrixTask.note_program_f_press', side_effect=lambda t: calls.append('记成按了 F')):
            return MatrixTask.fight_once(task, MatrixJob(MATRIX_SINGULARITY, 3, FIRE)), calls

    def test_fight_once(self):
        result, calls = self.fight(ARENA_MARKER)
        self.assertEqual(result.team_score, 6264)
        self.assertEqual(calls, ['走过去', 'f', '记成按了 F', '开战', '打'])
        result, calls = self.fight(ARENA_RUNNING)
        self.assertEqual(calls, ['记成按了 F', '开战', '打'])  # 不走、不按 F
        self.assertEqual(self.fight(None), ('没进场或没找到开战标记', ['3_no_marker']))
        self.assertEqual(self.fight(ARENA_MARKER, walked=False)[0], '走不到开战标记')
        self.assertEqual(self.fight(ARENA_MARKER, result_page=False)[0], '没认出结算页')

    def wait_result(self, timers, fighting):
        pages = iter([Page(PAGE_WORLD)] * len(timers) + [Page(PAGE_RESULT)])
        timers, fighting = iter(timers), iter(fighting)
        calls = []
        task = SimpleNamespace(read_page=lambda: next(pages), in_combat=lambda: next(fighting),
                               log_info=lambda message: None, sleep=lambda seconds: None,
                               get_abyss_remaining_time=lambda force=False: next(timers),
                               force_abyss_combat=lambda: calls.append('开战'), combat_loop=lambda: calls.append('打'))
        return MatrixTask.wait_result(task), calls

    def test_wait_result_resumes_a_fight(self):
        self.assertEqual(self.wait_result([100.0, None], [True, False]), (Page(PAGE_RESULT), ['开战', '打']))
        # 计时读不到(矩阵的计时位置没核对过)但还在打: 也回去接着打
        self.assertEqual(self.wait_result([None, None], [True, False]), (Page(PAGE_RESULT), ['开战', '打']))
        self.assertEqual(self.wait_result([0.0], []), (Page(PAGE_RESULT), []))  # 计时到 0: 不接着打


class SelectMembersTest(unittest.TestCase):
    """编队点人: 先在「角色选择」页签拿掉原来的人, 再按号位顺序点; 要用模板的人切到「模板角色」页签去点。"""

    def run_select(self, order, levels=None, chosen=(), found=None, low=LOW_TEMPLATE):
        calls, selected = [], set()
        state = {'tab': TAB_OWN, 'last': None}

        def switch_tab(tab):
            calls.append(('tab', tab))
            state['tab'] = tab
            return True

        def find_card_scrolling(name, names):
            state['last'] = name
            if found is not None and (name, state['tab']) not in found:
                return None, None
            return SimpleNamespace(name=name, x=1.0, y=2.0, score=0.9, insufficient=False,
                                   selected=(name, state['tab']) in selected), None

        def click(x, y, after_sleep=0):
            calls.append(('click', state['last'], state['tab']))
            selected.add((state['last'], state['tab']))

        task = SimpleNamespace(
            heads=SimpleNamespace(all_names=lambda: [], has=lambda name: True), banned=set(), fatigue={},
            levels=dict(levels or {}), chosen=tuple(chosen), config=level_config(low=low), **LEVEL_ATTRS,
            switch_tab=switch_tab, clear_selection=lambda expected: calls.append('clear') or True,
            find_card_scrolling=find_card_scrolling, click=click, probe_for=lambda name, names: False,
            log_info=lambda message: None)
        bind(task, 'level_line', 'low_policy', 'templates_for')
        return MatrixTask.select_members(task, order), calls, task.banned

    def test_template_member_from_its_tab(self):
        result, calls, _banned = self.run_select(('Douling', 'Lumi', 'Xiangliyao'), levels={'Lumi': 1, 'Douling': 90})
        self.assertEqual(result, (True, '', False))
        self.assertEqual(calls, [('tab', TAB_OWN), 'clear',
                                 ('tab', TAB_OWN), ('click', 'Douling', TAB_OWN),
                                 ('tab', TAB_TEMPLATE), ('click', 'Lumi', TAB_TEMPLATE),
                                 ('tab', TAB_OWN), ('click', 'Xiangliyao', TAB_OWN)])
        # 点名用模板的: 没练的设成不上场也照样从模板里选
        _result, calls, _banned = self.run_select(('Douling', 'Lumi'), chosen=('Douling',), low=LOW_SKIP)
        self.assertIn(('click', 'Douling', TAB_TEMPLATE), calls)
        self.assertIn(('click', 'Lumi', TAB_OWN), calls)

    def test_template_missing(self):
        found = {('Douling', TAB_OWN), ('Lumi', TAB_OWN)}  # 模板角色里没有灯灯: 不拿 1 级的凑, 换一队
        result, calls, banned = self.run_select(('Douling', 'Lumi'), levels={'Lumi': 1}, found=found)
        self.assertEqual(result, (False, '模板角色里没找到灯灯', True))
        self.assertEqual(banned, {'Lumi'})
        self.assertNotIn(('click', 'Lumi', TAB_OWN), calls)


class SwitchTabTest(unittest.TestCase):
    def run_switch(self, tab, seen):
        seen, clicks = iter(seen), []
        task = SimpleNamespace(next_frame=lambda: None, click_ref=lambda x, y, after_sleep=0: clicks.append((x, y)))
        with mock.patch('src.coco.endgame.MatrixTask.list_tab', side_effect=lambda frame: next(seen)):
            return MatrixTask.switch_tab(task, tab), clicks

    def test_switch_tab(self):
        self.assertEqual(self.run_switch(TAB_OWN, [TAB_OWN]), (True, []))  # 已经在了: 不点
        self.assertEqual(self.run_switch(TAB_TEMPLATE, [TAB_OWN, TAB_TEMPLATE]),
                         (True, [LIST_TAB_CENTERS[TAB_TEMPLATE]]))
        self.assertEqual(self.run_switch(TAB_OWN, [None] * 4), (False, [LIST_TAB_CENTERS[TAB_OWN]] * 3))


class FakeChar:
    """切人挑目标(BaseCombatTask._choose_switch_target)要用到的那几样; 名字按号位是 卜灵 / 灯灯 / 相里要。"""
    NAMES = ('Douling', 'Lumi', 'Xiangliyao')

    def __init__(self, index, role):
        self.index = index
        self.is_main_dps, self.is_sub_dps, self.is_healer = role == 'main', role == 'sub', role == 'healer'
        self.char_type = SimpleNamespace(value={'main': 'MainDps', 'sub': 'SubDps', 'healer': 'Healer'}[role])
        self.buff_time, self.last_buff_time, self.last_switch_time, self.last_switch_in_time = 0, 0.0, -1.0, 0.0

    def __str__(self):
        return self.NAMES[self.index]

    def get_switch_priority(self, current_char=None, has_intro=False, target_low_con=False):
        return SwitchPriority.NORMAL

    def healer_full_con_switch_locked(self):
        return False

    def has_buff(self):
        return False

    def native_perform(self):
        return True

    def time_elapsed_accounting_for_freeze(self, since):
        return 100.0


class FallenTest(unittest.TestCase):
    """切人 10 秒没切上(框架报 failed switch chars): 那个人多半倒了, 这一局不再切他(12-09 1 级灯灯开场就倒了,
    框架反复切她, 每回白等 10 秒)。"""

    def make(self, fallen=()):
        task = object.__new__(MatrixTask)
        task.chars = [FakeChar(0, 'healer'), FakeChar(1, 'sub'), FakeChar(2, 'main')]
        task.fallen = set(fallen)
        task.switch_target = (None, 0.0)
        task.logs = []
        task.log_info = task.logs.append
        return task

    def test_switch_skips_fallen(self):
        task = self.make()
        current = task.chars[0]
        self.assertIs(task._choose_switch_target(current, True), task.chars[2])  # 有入场技: 先主C
        self.assertIs(task.switch_target[0], task.chars[2])
        task.fallen = {2}
        self.assertIs(task._choose_switch_target(current, True), task.chars[1])
        task.fallen = {1, 2}
        self.assertIs(task._choose_switch_target(current, True), current)  # 没人能切: 留在场上

    def test_note_failed_switch(self):
        task = self.make()
        task.switch_target = (task.chars[1], time.time())
        task.note_failed_switch(NotInCombatException('combat check not in combat'))
        self.assertEqual(task.fallen, set())
        task.note_failed_switch(NotInCombatException(FAILED_SWITCH))
        self.assertEqual(task.fallen, {1})
        self.assertEqual(task.logs, ['切不到灯灯(多半倒了), 这一局不再切他'])
        self.assertEqual(task.fallen_names(), ['灯灯'])
        task.note_failed_switch(NotInCombatException(FAILED_SWITCH))  # 记过了不再说
        self.assertEqual(len(task.logs), 1)
        task = self.make()
        task.switch_target = (task.chars[2], time.time() - 60)  # 挑目标是一分钟前的事: 不算他
        task.note_failed_switch(NotInCombatException(FAILED_SWITCH))
        self.assertEqual(task.fallen, set())


class ResultButtonsTest(unittest.TestCase):
    def test_return_only_on_the_result_page(self):
        def run(kind, buttons):
            clicks = []
            task = SimpleNamespace(read_page=lambda: Page(kind), ocr=lambda *args, **kwargs: buttons,
                                   click_box=lambda box, after_sleep=0: clicks.append(box.name),
                                   click_relative=lambda x, y, after_sleep=0: clicks.append((x, y)))
            return MatrixTask.click_result_return(task), clicks

        self.assertEqual(run(PAGE_RESULT, [text('返回', 0.7, 0.9)]), (True, ['返回']))
        self.assertEqual(run(PAGE_TEAM, [text('返回', 0.7, 0.9)]), (False, []))
        self.assertTrue(run(PAGE_RESULT, [])[0])

    def test_confirm_list_never_blind_clicks_on_the_team_page(self):
        """「确定」认不出字: 只有还在角色编队页才点它的位置; 编队页同一个地方是「前往」(点了就开打)。"""
        def run(kind, buttons):
            clicks = []
            pages = iter([kind, PAGE_TEAM, PAGE_TEAM])
            task = SimpleNamespace(read_page=lambda: Page(next(pages)), ocr=lambda *args, **kwargs: buttons,
                                   click_box=lambda box, after_sleep=0: clicks.append(box.name),
                                   click_relative=lambda x, y, after_sleep=0: clicks.append((x, y)),
                                   wait_page=lambda predicate, time_out=0: Page(PAGE_TEAM))
            return MatrixTask.confirm_list(task), clicks

        self.assertEqual(run(PAGE_LIST, [text('确定', 0.86, 0.9)]), (True, ['确定']))
        self.assertEqual(run(PAGE_LIST, []), (True, [LIST_CONFIRM_POINT]))
        self.assertEqual(run(PAGE_TEAM, []), (True, []))  # 已经回编队页了: 不点


if __name__ == '__main__':
    unittest.main()
