"""自动矩阵(终焉矩阵): 按「自动打本」页的配队打分和角色编队页读到的疲劳, 一队队挑人、选增幅回路、开打、看结算,
点「下一队伍」接着打, 打到疲劳用完(或打满设定的队数)。界面和挑队规则见 src/endgame/matrix_run.py。

和深塔一样: 每队打之前把这队的队伍代码覆盖挂到任务上, 打完撤掉, configs/custom_teams 一个文件都不动;
不从任务页启动, 从「自动打本」页的「开始自动矩阵」启动。

12-09 实机看过(没开打): 索拉指南 → 奇点扩张「前往」→ 主页(选中下一个空队)右下「开始挑战」→ 编队页 → 点圆圈 →
角色编队页(点一下卡进队、再点一下拿掉, 和深塔一样)。角色列表翻页点右边的滚动条, 不用滚轮(后台滚轮游戏不一定认,
见 formation.SCROLLBAR_X)。没练的角色(卡上自己的等级低于设定)和用户点名的人从「模板角色」页签选(90 级模板版,
和原角色共用疲劳); 也可以设成没练的不上场。用谁只看「自动打本」用人里勾的人(三个本共用),
列表上有、没勾的不上, 日志里提一句。
增幅回路每队单独选(配队表「增幅」那格, 按队里的人存, 见 src/endgame/matrix_buffs.py): 打开增幅回路页先读四张卡的名字,
照这队选的卡名找第几张; 没单独选的用设置里的默认第几个。
打的时候切人 10 秒切不上(多半倒了, 矩阵里不复活), 这一局不再切他(12-09 第 13 队 1 级灯灯开场倒了, 框架反复切她
白等了 5 回 10 秒)。
进场以后和深塔一样走到开战标记按 F, 计时照深塔的位置读: 12-09 第 14 队实机打通(前往 → 开打 → 结算页读分 →
「下一队伍」→ 下一队编队页)。
稳态协议是低难度的、会复写(用户 12-09 说的): 「自动打本」矩阵页签没勾「打稳态协议」(默认不勾)时只打奇点扩张。
还没核对的(对不上会停下, 画面存到 screenshots/matrix): 稳态协议, 当成和奇点扩张同一套页面。
主页和结算页的「重新挑战」「重置全部」会清掉记录, 任何时候都不点; 弹出来的确认框里写着重置/清空的一律点取消。
"""
import os
import re
import time

import cv2

from ok import Logger
from src.coco.endgame.axis_catalog import MODE_MATRIX, build_catalog
from src.coco.endgame.characters import ROVER, all_characters, char_info, match_member, member_zh
from src.coco.endgame.formation import (
    BUFF_SLOT_BOX, LEARNED_FOLDER, LIST_TAB_CENTERS, REF_WIDTH, SCROLLBAR_END_SLACK, SCROLLBAR_SPAN, SCROLLBAR_X,
    TAB_OWN, TAB_TEMPLATE, TEAM_CIRCLES, UNKNOWN_MEMBER, HeadLibrary, buff_pending, buff_slot_filled,
    card_click_point, card_crop, card_element, card_exhausted, fatigue_box, fatigue_mask_image, fatigue_ocr_image,
    find_card, is_selected_card, level_box, list_scrollbar, list_tab, parse_fatigue, parse_level,
    read_team_circles, scan_cards, scrollbar_page_down, selected_cards, unknown_cards,
)
from src.coco.endgame.last_runs import save_last_run
from src.coco.endgame.matrix_run import (
    FULL_LEVEL, LOW_CHOICES, LOW_TEMPLATE, MATRIX_TITLE_RE, PAGE_BUFF, PAGE_DIALOG, PAGE_LIST, PAGE_MAIN,
    PAGE_MATRIX, PAGE_PERIODIC, PAGE_RESULT, PAGE_TEAM, PAGE_WORLD, MatrixResult, Page, any_team_left, choose_team,
    is_low, parse_members, parse_page, parse_result, parse_sub, parse_team_info, resist_zh, settle_unseen,
    skipped_low, spend, template_members,
)
from src.coco.endgame.matrix_buffs import load_titles, resolve, save_titles, stored_choice, titles_from_boxes
from src.coco.endgame.planner import (
    MATRIX_LABELS, MATRIX_SINGULARITY, MATRIX_STABLE, candidate_pools, matrix_team_counts, plan_matrix,
)
from src.coco.endgame.roster import load_roster
from src.coco.endgame.settings import load_settings, matrix_stable, plan_options
from src.coco.endgame.team_code import build_overrides, ensure_local_copy, note_program_f_press, use_team_code
from src.coco.team_refresh import TeamChangedException
from src.task.BaseCombatTask import BaseCombatTask, CharDeadException, NotInCombatException
from src.coco.endgame.TowerTask import (
    BOOK_LIST_BOX, BOOK_PANEL_BOX, CONFIRM_TEXT, EXIT_TEXT, GO_TEXT, LIST_MAX_PAGES, PAUSE_MENU_BOX, PROBE_MAX,
    TowerTask, _join,
)
from src.task.WWOneTimeTask import WWOneTimeTask
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)

# ---- 界面位置(相对坐标; 带 REF 的是 2560x1440 下的像素, 12-09 用户截图量的) ----
TITLE_BOX = (0.0, 0.0, 0.42, 0.17)  # 左上角标题 + 子模式名
BOTTOM_BOX = (0.0, 0.84, 1.0, 0.96)  # 下面一排按钮
DIALOG_BOX = (0.2, 0.25, 0.8, 0.75)  # 「提示」确认框
DIALOG_CANCEL_POINT = (0.335, 0.627)
TEAM_NUMBER_REF = (1215, 950, 1360, 1065)  # 编队页圆圈左边的队号「01」
ENEMY_BOX = (0.44, 0.06, 0.70, 0.21)  # 怪的名字和「热熔抗性」
ROUND_BOX = (0.03, 0.63, 0.30, 0.72)  # 「第1轮 得分倍率:1.00」
GO_BOX = (0.70, 0.85, 0.99, 0.95)  # 右下「⚡1 前往」
GO_POINT = (0.863, 0.90)
LIST_CONFIRM_BOX = (0.75, 0.85, 0.99, 0.97)  # 角色编队页右下「确定」
LIST_CONFIRM_POINT = (0.863, 0.913)
DETAIL_NAME_BOX = (0.415, 0.10, 0.62, 0.16)  # 角色编队页右边详情的名字(点了哪张卡)
BUFF_CARD_XS = (0.149, 0.392, 0.636, 0.879)  # 增幅回路四张卡的中心 x
BUFF_CARD_HALF = 0.12
BUFF_CARD_Y = 0.55  # 点卡身(下半截的说明): 点上面的图标不算选中(12-09 实机)
BUFF_TAG_BOX = (0.02, 0.15, 0.99, 0.24)  # 卡右上角「已选择」(这队已经装上的那张)那一行
BUFF_TITLE_BOX = (0.02, 0.37, 0.99, 0.43)  # 四张卡的名字那一行(「通用强化」…; 12-09 实机截图 4 张都读得出)
BUFF_CONFIRM_BOX = (0.75, 0.85, 0.99, 0.95)
BUFF_CONFIRM_POINT = (0.879, 0.899)
RESULT_LEFT_BOX = (0.03, 0.18, 0.35, 0.45)  # 结算页左边 队伍得分 / 当前总积分 / 挑战进度
RESULT_BUTTON_BOX = (0.55, 0.85, 0.99, 0.96)  # 结算页右下「返回」「下一队伍」(左下的「重新挑战」不在框里)
RESULT_RETURN_POINT = (0.707, 0.909)
MAIN_BUTTON_BOX = (0.45, 0.84, 0.99, 0.96)

MATRIX_BOOK_TEXT = re.compile(r'终焉矩阵|終焉矩陣')
SUB_TITLE_TEXT = re.compile(r'稳态协议|穩態協議|奇点扩张|奇點擴張')
NEXT_TEXT = re.compile(r'下一队伍|下一隊伍')
RESULT_RETURN_TEXT = re.compile(r'^\s*返回\s*$')
MAIN_START_TEXT = re.compile(r'^\s*(前往|开始挑战|開始挑戰|继续挑战|繼續挑戰|开始|開始)\s*$')  # 「重新挑战」「重置全部」对不上
BUFF_TAG_TEXT = re.compile(r'已选择|已選擇')
CANCEL_TEXT = re.compile(r'^\s*取消\s*$')
DESTRUCTIVE_TEXT = re.compile(r'重新挑战|重新挑戰|重置|清空|清除')  # 确认框里写着这些的一律取消

LIST_SETTLE = 0.6  # 点了滚动条等列表停稳
COMBAT_TIME_OUT = 420  # 一队最多打多久
ARENA_MARKER, ARENA_RUNNING = 'marker', 'running'  # 进场后: 有开战标记(走过去按 F) / 计时已经在走
REARM_GRACE = 3  # 计时读不到、脱战时等下一只怪的次数
SUB_CHOICES = {'奇点扩张': MATRIX_SINGULARITY, '稳态协议': MATRIX_STABLE}
CAPTURE_FOLDER = os.path.join('screenshots', 'matrix')
TAB_LABELS = {TAB_OWN: '角色选择', TAB_TEMPLATE: '模板角色'}
FAILED_SWITCH = '切换角色失败'
FAILED_SWITCH_WINDOW = 15  # 挑完切谁以后这么多秒内报的才算这个人切不上


class MatrixTask(WWOneTimeTask, BaseCombatTask):
    CONFIG_SUB = '打哪个'
    CONFIG_BUFF = '增幅回路选第几个'
    CONFIG_MAX = '最多打几队'
    CONFIG_RESIST = '避开怪抗的属性'
    CONFIG_REHEARSAL = '只编队不开打'
    CONFIG_SHOTS = '存过程截图'
    CONFIG_LEVEL = '低于几级算没练'
    CONFIG_LOW = '没练的角色'
    CONFIG_TEMPLATES = '这些角色也用模板'

    # 深塔任务里和深塔页面无关的几段直接借来用: 索拉指南、等页面、场内开战点(角色列表翻页不借: 矩阵点滚动条)
    wait_page = TowerTask.wait_page
    open_book_periodic = TowerTask.open_book_periodic
    ref_box = TowerTask.ref_box
    click_ref = TowerTask.click_ref
    dismiss_arena_details = TowerTask.dismiss_arena_details
    find_start_marker = TowerTask.find_start_marker

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = 'Auto Matrix'
        self.description = 'Form teams, select buffs, and fight in the Matrix using the Auto Endgame plan.'
        self.icon = task_icon('boss')
        self.visible = False  # 从「自动打本」页启动, 任务页不列
        self.default_config.update({
            self.CONFIG_SUB: '奇点扩张',
            self.CONFIG_BUFF: 1,
            self.CONFIG_MAX: 0,
            self.CONFIG_RESIST: True,
            self.CONFIG_REHEARSAL: False,
            self.CONFIG_SHOTS: False,
            self.CONFIG_LEVEL: FULL_LEVEL,
            self.CONFIG_LOW: LOW_TEMPLATE,
            self.CONFIG_TEMPLATES: '',
        })
        self.config_type[self.CONFIG_SUB] = {'type': 'drop_down', 'options': list(SUB_CHOICES)}
        self.config_type[self.CONFIG_LOW] = {'type': 'drop_down', 'options': list(LOW_CHOICES)}
        self.config_description.update({
            self.CONFIG_SUB: '奇点扩张能打很多队(打到疲劳用完); 稳态协议会复写, 「自动打本」矩阵页签勾了「打稳态协议」才打',
            self.CONFIG_BUFF: '配队表里没单独选增幅的队用这个: 按从左到右的位置(1~4); 点不上就往后顺延',
            self.CONFIG_MAX: '0 = 打到疲劳用完',
            self.CONFIG_RESIST: '怪抗某个属性时, 先上主C不是这个属性的队',
            self.CONFIG_REHEARSAL: '只给下一队编好队、选好增幅, 不点前往(先看编得对不对)',
            self.CONFIG_SHOTS: '每队的编队、结算画面存到 screenshots/matrix',
            self.CONFIG_LEVEL: '编队时读卡上自己练到几级, 低于这个算没练',
            self.CONFIG_LOW: '没练的角色上场时从「模板角色」里选(90 级, 继承原角色的共鸣链), 或者不上场',
            self.CONFIG_TEMPLATES: '另外点名从「模板角色」里选的人(四星、不常用的), 例: 秧秧, 桃祈',
        })
        self.add_first_run_alert('自动矩阵会真的一队队开打, 每上一次队每人扣 1 点疲劳(这期内不会恢复)。'
                                 '第一次建议先勾「只编队不开打」, 看编得对不对。')
        self.heads = HeadLibrary(learned_folder=LEARNED_FOLDER)
        self.results = []
        self.fatigue = {}
        self.levels = {}  # 类名 -> 自己练到几级(角色选择页签的卡上读的)
        self.banned = set()
        self.chosen = ()  # 用户点名用模板的
        self.rover_form = None
        self.scanned = False
        self.listed = set()  # 角色选择列表上看到了能上的卡的人
        self.pools = None
        self.planned = {}
        self.planned_count = None  # 配队表里这个子模式定了几队(加过、删过队才有)
        self.team_limit = 0  # 这次打满几队就停(配队表定的队数和「最多打几队」取小的); 0 = 打到疲劳用完
        self.sub = MATRIX_SINGULARITY
        self.roster = None  # 用人里勾的人(读完列表后对一下谁没勾)
        self.settings = {}  # 「自动打本」页存的选项(每队选哪张增幅回路在这里)
        self.fallen = set()  # 这一局切不上的人(号位), 不再切他
        self.switch_target = (None, 0.0)  # 最近一次挑的切人目标和时刻

    # ---------------- 入口 ----------------

    def run(self):
        WWOneTimeTask.run(self)
        self.results = []
        self.fatigue = {}
        self.levels = {}
        self.banned = set()
        self.rover_form = None
        self.scanned = False
        self.listed = set()
        self.info_set(self.name, '准备配队')
        try:
            self.prepare()
            self.run_teams()
        finally:
            self.report()

    def revive_action(self):
        # 矩阵里倒人不能传送回血; 全倒就是这队打完
        return False

    def prepare(self):
        """和配队表同一套打分算出候选; 稳态协议另外按配队表排好 3 队(先在这 3 队里挑)。"""
        settings = load_settings()
        self.sub = self.sub_to_run(settings)
        roster = load_roster()  # 「自动打本」用人里勾的人(三个本共用)
        catalog = build_catalog()
        options = plan_options(settings, MODE_MATRIX)
        self.roster, self.settings = roster, settings
        self.pools = candidate_pools(catalog, roster, MODE_MATRIX, options)
        # 配队表里给这个子模式加过、删过队的: 打满那么多队就停(高链队一队就能打通稳态); 没改过的照旧打到疲劳用完
        self.planned_count = matrix_team_counts(options.matrix_teams).get(self.sub)
        self.planned = {}
        if self.sub == MATRIX_STABLE:
            plan = plan_matrix(catalog, roster, options)
            self.planned = {pick.key[2]: pick.candidate for pick in plan.picks if pick.key[1] == MATRIX_STABLE}
        if not self.pools.ranked:
            raise RuntimeError('勾的人凑不出矩阵的队, 先在「自动打本」的用人里勾上要用的角色')
        self.log_info(f'自动矩阵: 打{MATRIX_LABELS[self.sub]}, 能用的队 {len(self.pools.ranked)} 支')
        self.chosen, unknown = parse_members(self.config.get(self.CONFIG_TEMPLATES), list(all_characters()))
        if self.chosen:
            self.log_info('这些人从模板角色里选: ' + '、'.join(member_zh(name) for name in self.chosen))
        if unknown:
            self.log_info('「这些角色也用模板」里认不出: ' + '、'.join(unknown))

    def sub_to_run(self, settings):
        """「打哪个」选的子模式; 「自动打本」页设成不打稳态协议(会复写)时改打奇点扩张。"""
        sub = SUB_CHOICES.get(str(self.config.get(self.CONFIG_SUB) or ''), MATRIX_SINGULARITY)
        if sub == MATRIX_STABLE and not matrix_stable(settings):
            self.log_info('「自动打本」矩阵页签没勾「打稳态协议」(稳态会复写), 改打奇点扩张')
            return MATRIX_SINGULARITY
        return sub

    def level_line(self):
        """自己的等级低于这个算没练。"""
        try:
            return max(1, int(self.config.get(self.CONFIG_LEVEL) or FULL_LEVEL))
        except (TypeError, ValueError):
            return FULL_LEVEL

    def low_policy(self):
        value = str(self.config.get(self.CONFIG_LOW) or '')
        return value if value in LOW_CHOICES else LOW_TEMPLATE

    def excluded(self):
        """挑队时当没有的人: 列表里找不到的, 加上没练又设成不上场的。"""
        return self.banned | skipped_low(self.levels, self.level_line(), self.low_policy(), self.chosen)

    def note_unlisted(self):
        """列表上有能上的卡、用人里没勾的人: 不拿来配队(没勾就是不用), 日志里提一句。
        (12-09 上午这里曾经自动补进候选。)"""
        if self.roster is None:
            return
        known = all_characters()
        missing = sorted((name for name in self.listed if name in known and name != ROVER
                          and not self.roster.has(name)), key=member_zh)
        if missing:
            self.log_info('游戏列表里有、用人里没勾的(没拿来配队, 要用就在「自动打本」的用人里勾上): '
                          + '、'.join(member_zh(name) for name in missing))

    def templates_for(self, order):
        """这一队里从「模板角色」页签选的人。"""
        return template_members(order, self.levels, self.level_line(), self.low_policy(), self.chosen)

    def preferred(self, number):
        """稳态协议先在配队表排好的 3 队里挑, 这一队排的那支在最前。"""
        if not self.planned:
            return ()
        first = self.planned.get(number)
        rest = [candidate for key, candidate in sorted(self.planned.items()) if key != number]
        return tuple(([first] if first is not None else []) + rest)

    def max_teams(self):
        try:
            return max(0, int(self.config.get(self.CONFIG_MAX) or 0))
        except (TypeError, ValueError):
            return 0

    def buff_position(self):
        try:
            return min(4, max(1, int(self.config.get(self.CONFIG_BUFF) or 1)))
        except (TypeError, ValueError):
            return 1

    # ---------------- 主流程 ----------------

    def remaining_teams(self, index):
        """算上第 index 队还要打几队(打满就停的才有; 挑队时只在最强的这么多支里按出场顺序挑); None = 打到疲劳用完。"""
        limit = getattr(self, 'team_limit', 0)
        return max(1, limit - index + 1) if limit else None

    def run_teams(self):
        self.go_to_team_page()
        limit = self.max_teams()
        if self.planned_count and (not limit or self.planned_count < limit):
            limit = self.planned_count
            self.log_info(f'配队表里{MATRIX_LABELS[self.sub]}排了 {limit} 队, 打满就停')
        self.team_limit = limit
        fought = 0
        while True:
            job = self.setup_team(fought + 1)
            if job is None:
                return
            if self.config.get(self.CONFIG_REHEARSAL):
                self.record(job, '编好了', '只编队不开打, 停在这一队的编队页')
                return
            result = self.fight_team(job)
            if result is None:
                return  # 失败已经记了: 不知道打没打成, 停下来让人看
            fought += 1
            spend(self.fatigue, job.order)
            fallen = self.fallen_names()
            self.record(job, '打完', result.summary() + (' · 切不上: ' + '、'.join(fallen) if fallen else ''))
            if limit and fought >= limit:
                self.log_info(f'打满 {limit} 队, 停下')
                self.click_result_return()
                return
            if not any_team_left(self.pools, self.fatigue, self.excluded(), self.rover_form):
                self.log_info('剩下的人凑不出队了, 停下')
                self.click_result_return()
                return
            if not self.click_next_team():
                self.log_info('结算页没有「下一队伍」(这个模式打满了), 停下')
                self.click_result_return()
                return

    # ---------------- 认页面 ----------------

    def read_page(self):
        self.next_frame()
        if self.in_team_and_world():
            return Page(PAGE_WORLD)
        title = _join(self.ocr(*TITLE_BOX, name='matrix_title'))
        page = parse_page(title)
        if page.kind in (PAGE_LIST, PAGE_BUFF, PAGE_PERIODIC):
            return page
        center = _join(self.ocr(*DIALOG_BOX, name='matrix_dialog'))
        bottom = _join(self.ocr(*BOTTOM_BOX, name='matrix_bottom')) if MATRIX_TITLE_RE.search(title) else ''
        page = parse_page(title, bottom, center)
        logger.debug(f'matrix page {page} title={title!r} bottom={bottom!r}')
        return page

    def wrong_sub(self, page):
        return bool(page.sub) and page.sub != self.sub

    # ---------------- 进矩阵 ----------------

    def go_to_team_page(self):
        """从大世界、索拉指南或矩阵里任何一页走到要打的模式的下一队编队页。"""
        unknown = settling = 0
        for _ in range(15):
            page = self.read_page()
            if self.wrong_sub(page):
                self.log_info(f'现在在{MATRIX_LABELS[page.sub]}, 退出去换{MATRIX_LABELS[self.sub]}')
                self.send_key('esc', after_sleep=1.5)
                continue
            if page.kind == PAGE_TEAM:
                return
            if page.kind == PAGE_MATRIX and settling < 2:
                settling += 1  # 标题是矩阵但下面的按钮还没认出来(刚切页): 等一下再看
                self.sleep(1)
                continue
            if page.kind in (PAGE_LIST, PAGE_BUFF):
                self.send_key('esc', after_sleep=1.5)
            elif page.kind == PAGE_RESULT:
                if not self.click_next_team():
                    self.click_result_return()
            elif page.kind == PAGE_MAIN:
                self.enter_from_main()
            elif page.kind == PAGE_DIALOG:
                self.handle_dialog(confirm=False)
            elif page.kind == PAGE_PERIODIC:
                self.enter_matrix_from_book()
            elif page.kind == PAGE_WORLD:
                self.open_book_periodic()
            else:
                unknown += 1
                if unknown >= 3:
                    self.capture('unknown_page')
                    self.ensure_main(esc=True, time_out=30)
                    unknown = 0
                else:
                    self.send_key('esc', after_sleep=1.5)
        self.capture('unknown_no_team_page')
        raise RuntimeError('走不到矩阵的编队页: 请从大世界开始, 或者先手动点进下一队的编队页(看得到三个圆圈和「前往」)')

    def enter_matrix_from_book(self):
        self.info_set(self.name, '进终焉矩阵')
        if entry := self.ocr(*BOOK_LIST_BOX, match=MATRIX_BOOK_TEXT, name='matrix_book_list'):
            self.click_box(entry[0], after_sleep=1.5)
        go = self.find_sub_go()
        if go is None:
            self.capture('book_no_go')
            raise RuntimeError(f'周期挑战页没找到{MATRIX_LABELS[self.sub]}的「前往」')
        self.click_box(go, after_sleep=2)
        matrix_pages = (PAGE_MAIN, PAGE_TEAM, PAGE_RESULT, PAGE_MATRIX, PAGE_DIALOG)
        if self.wait_page(lambda page: page.kind in matrix_pages, time_out=60) is None:
            self.capture('zone_not_loaded')
            raise RuntimeError('点了前往, 60 秒没进终焉矩阵')

    def find_sub_go(self):
        """周期挑战页右边 稳态协议 / 奇点扩张 两块各有一个「前往」: 每个前往归给它上方最近的那个名字。"""
        texts = self.ocr(*BOOK_PANEL_BOX, name='matrix_book_panel') or []
        titles = [text for text in texts if SUB_TITLE_TEXT.search(text.name)]
        buttons = [text for text in texts if GO_TEXT.match(text.name)]
        best = None
        for button in buttons:
            above = [title for title in titles if title.y <= button.y + button.height]
            if not above:
                continue
            nearest = max(above, key=lambda title: title.y)
            if parse_sub(nearest.name) == self.sub and (best is None or button.y < best.y):
                best = button
        return best

    def enter_from_main(self):
        """矩阵主页 → 下一队的编队页。主页上怎么进还没实机看过: 只点右下明摆着是开始的按钮, 没有就停下。"""
        buttons = self.ocr(*MAIN_BUTTON_BOX, match=MAIN_START_TEXT, name='matrix_main_start')
        if not buttons:
            self.capture('unknown_main')
            raise RuntimeError('矩阵主页上没找到进下一队的按钮: 请先手动点进下一队的编队页(看得到三个圆圈和「前往」), 再点开始')
        self.log_info(f'矩阵主页: 点「{buttons[0].name}」')
        self.click_box(buttons[0], after_sleep=2)

    def handle_dialog(self, confirm):
        """「提示」确认框: confirm=True 时点确认(写着重新挑战/重置/清空的除外, 那些一律取消)。返回点了确认没有。"""
        texts = self.ocr(*DIALOG_BOX, name='matrix_dialog') or []
        message = _join(texts)
        if not texts:
            return False
        wanted = confirm and not DESTRUCTIVE_TEXT.search(message)
        button = next((item for item in texts if (CONFIRM_TEXT if wanted else CANCEL_TEXT).match(item.name)), None)
        self.log_info(f'确认框: {message} -> {"确认" if wanted else "取消"}')
        if button is not None:
            self.click_box(button, after_sleep=1.5)
        elif wanted:
            return False
        else:
            self.click_relative(*DIALOG_CANCEL_POINT, after_sleep=1.5)
        return wanted

    # ---------------- 一队: 编队、增幅 ----------------

    def read_team_info(self):
        self.next_frame()
        number_text = _join(self.ocr(*self.ref_box(TEAM_NUMBER_REF), name='matrix_team_number'))
        enemy_text = _join(self.ocr(*ENEMY_BOX, name='matrix_enemy'))
        round_text = _join(self.ocr(*ROUND_BOX, name='matrix_round'))
        info = parse_team_info(number_text, enemy_text, round_text)
        logger.info(f'matrix team page: {info} number={number_text!r} enemy={enemy_text!r} round={round_text!r}')
        return info

    def read_circles(self):
        return read_team_circles(self.next_frame(), self.heads.all_names(), self.heads)

    def setup_team(self, index):
        """在编队页: 读队号和怪的抗性 → 挑队 → 在角色编队页换人 → 核对圆圈 → 选增幅。返回 MatrixJob; 不行返回 None(已记)。"""
        if self.read_page().kind != PAGE_TEAM:
            self.capture('unknown_not_team_page')
            self.record_label(f'第 {index} 队', '失败', '不在编队页')
            return None
        info = self.read_team_info()
        number = info.number or index
        label = f'{MATRIX_LABELS[self.sub]} 第 {number} 队'
        self.info_set(self.name, f'{label} 编队')
        if info.resisted:
            self.log_info(f'{label}: 怪抗{resist_zh(info.resisted)}')
        job, reason, recheck = None, '', 0
        for _attempt in range(4):
            filled = sum(1 for member in self.read_circles() if member is not None)
            if not self.open_list():
                reason = '打不开角色编队页'
                break
            if not self.scanned:
                self.scan_list()
                self.note_unlisted()
            job, notes = choose_team(self.sub, number, self.pools, self.fatigue, info.resisted, self.excluded(),
                                     self.rover_form, self.preferred(number),
                                     avoid_resist=bool(self.config.get(self.CONFIG_RESIST, True)),
                                     remaining=self.remaining_teams(index))
            if job is None:
                reason = '; '.join(notes)
                self.close_list()
                break
            for note in notes:
                self.log_info(f'{label}: {note}')
            self.log_info(f'{label}: {job.team_label} · {job.entry.title}')
            templates = self.templates_for(job.order)
            if templates:
                self.log_info(f'{label}: 从模板角色里选 ' + '、'.join(
                    member_zh(name) + (f'(自己 {self.levels[name]} 级)' if name in self.levels else '')
                    for name in job.order if name in templates))
            ok, reason, again = self.select_members(job.order, filled)
            if ok and not self.confirm_list():
                ok, reason, again = False, '点了确定没回到编队页', False
            elif not ok:
                self.close_list()
            if ok:
                ok, reason = self.check_circles(job)
                recheck += not ok
                again = not ok and recheck <= 1  # 圆圈对不上: 同一队重编一次, 还不对就停
            if ok:
                break
            self.log_info(f'{label}: {reason}' + (', 换一队再试' if again else ''))
            job = None
            if not again:
                break
        if job is None:
            self.capture(f'{number}_team_failed')
            self.record_label(label, '失败', reason or '编不好队')
            return None
        ok, reason = self.set_buff(job)
        self.capture(f'{number}_team')
        if not ok:
            self.record(job, '失败', reason)
            return None
        return job

    def open_list(self):
        """编队页点圆圈(第一个没反应点第二个) → 角色编队页。"""
        for center in TEAM_CIRCLES[:2]:
            self.click_ref(*center, after_sleep=1.2)
            if self.wait_page(lambda page: page.kind == PAGE_LIST, time_out=5) is not None:
                return True
        return False

    def close_list(self):
        """不改了: esc 回编队页(改了一半的不算)。"""
        for _ in range(2):
            self.send_key('esc', after_sleep=1.2)
            if self.wait_page(lambda page: page.kind == PAGE_TEAM, time_out=4) is not None:
                return True
        return False

    def confirm_list(self):
        """角色编队页右下「确定」。认不出字只在确实还在角色编队页时点位置: 编队页同一个地方是「前往」, 点错就开打了。"""
        buttons = self.ocr(*LIST_CONFIRM_BOX, match=CONFIRM_TEXT, name='matrix_list_confirm')
        if buttons:
            self.click_box(buttons[0], after_sleep=1.2)
        elif self.read_page().kind == PAGE_LIST:
            self.click_relative(*LIST_CONFIRM_POINT, after_sleep=1.2)
        else:
            return self.read_page().kind == PAGE_TEAM
        return self.wait_page(lambda page: page.kind == PAGE_TEAM, time_out=6) is not None

    def scan_list(self):
        """角色编队页(角色选择页签)从头翻到尾, 读每张卡是谁、还剩几点疲劳、自己练到几级, 顺便看漂泊者现在的形态。
        翻到了底: 角色库里有、列表上没看到能上的卡的人记 0 点(疲劳用光的卡灰着排在最后, 认不出来);
        没翻到底(看不到滚动条)就不下结论, 没读到的人当还有 1 点(编队时找不到再换队)。
        等级: 队里装着模板角色时, 那张模板卡(Lv.90)排在最前面, 原角色的卡照旧在列表里, 同一个人取低的。"""
        self.info_set(self.name, '读角色疲劳')
        names = self.heads.all_names()
        k = self.width / REF_WIDTH
        unknown_elements = set()
        complete = False
        from_selected = set()  # 等级是从金框卡上读的(可能是模板卡): 再看到他的卡还要读
        seen = set()  # 看到了能上的卡的人(疲劳数字没读出来也算还有)
        if not self.switch_tab(TAB_OWN):
            self.log_info('没认出「角色选择」页签选上了没有, 照当前列表读')
        self.scroll_list_to_top()
        frame = self.next_frame()
        for _ in range(LIST_MAX_PAGES):
            for card in scan_cards(frame, names, self.heads):
                if card.insufficient:
                    if card.name:
                        self.fatigue[card.name] = 0
                    continue
                if not card.name:
                    unknown_elements.add(card_element(frame, card))
                    continue
                seen.add(card.name)
                if card.name == ROVER and self.rover_form is None:
                    self.rover_form = card_element(frame, card)
                if card.name not in self.fatigue:
                    value = self.read_fatigue(frame, card, k)
                    if value is not None:
                        self.fatigue[card.name] = value
                if card.name not in self.levels or card.name in from_selected:
                    level = self.read_level(frame, card, k)
                    if level is not None:
                        self.levels[card.name] = min(level, self.levels.get(card.name, level))
                        if card.selected:
                            from_selected.add(card.name)
                        else:
                            from_selected.discard(card.name)
            bar = list_scrollbar(frame)
            if bar is not None and scrollbar_page_down(bar) is None:
                complete = True  # 滑块到底了
                break
            if not self.page_list_down(frame):
                break
            frame = self.next_frame()
        self.scroll_list_to_top()
        self.scanned = True
        self.listed = seen
        summary = ', '.join(f'{member_zh(name)} {value}' for name, value in sorted(
            self.fatigue.items(), key=lambda item: (-item[1], member_zh(item[0]))))
        self.log_info(f'剩余疲劳: {summary or "一个都没读到(都当 1 点)"}')
        unread = sorted(seen - set(self.fatigue), key=member_zh)
        if unread:
            self.log_info('疲劳没读出来, 当还有 1 点: ' + '、'.join(member_zh(name) for name in unread))
        line = self.level_line()
        low = sorted((name for name in self.levels if is_low(name, self.levels, line)),
                     key=lambda name: (self.levels[name], member_zh(name)))
        if low:
            action = '上场从模板角色里选' if self.low_policy() == LOW_TEMPLATE else '不上场'
            self.log_info(f'没练的(低于 {line} 级, {action}): ' + ', '.join(
                f'{member_zh(name)} {self.levels[name]}' for name in low))
        if not complete:
            self.log_info('角色列表没翻到底(没看到滚动条), 没读到的人当还有 1 点')
            return
        zero = settle_unseen(self.fatigue, self.pool_members(), unknown_elements, self.target_element, seen)
        if zero:
            self.log_info('列表上没有能上的卡, 当疲劳用光: ' + '、'.join(member_zh(name) for name in sorted(zero)))

    def read_fatigue(self, frame, card, k):
        """卡上「⚡1」的数字: 放大了读, 读不出再只留黄字读一次。都读不出 None。"""
        box = self.ref_box(fatigue_box(card.card_left / k, card.card_top / k))
        for processor in (fatigue_ocr_image, fatigue_mask_image):
            value = parse_fatigue(_join(self.ocr(*box, frame=frame, frame_processor=processor, name='matrix_fatigue')))
            if value is not None:
                return value
        return None

    def read_level(self, frame, card, k):
        """卡底下「Lv. 90」: 照疲劳牌子放大了读(直接读一位数的读不出)。读不出 None。"""
        box = self.ref_box(level_box(card.card_left / k, card.card_top / k))
        return parse_level(_join(self.ocr(*box, frame=frame, frame_processor=fatigue_ocr_image, name='matrix_level')))

    def switch_tab(self, tab):
        """角色编队页列表上面切到 tab 页签(TAB_OWN 角色选择 / TAB_TEMPLATE 模板角色), 已经在了不点。返回切到了没有。"""
        for _ in range(3):
            if list_tab(self.next_frame()) == tab:
                return True
            self.click_ref(*LIST_TAB_CENTERS[tab], after_sleep=1.0)
        return list_tab(self.next_frame()) == tab

    def pool_members(self):
        """候选队里出现的所有人(配队表能挑到的), 加上矩阵勾了的人(剩下的人会拿来凑数)。"""
        candidates = list(self.pools.ranked) + list(self.pools.natives) + [
            value for value in self.pools.manual.values() if hasattr(value, 'members')]
        names = {name for candidate in candidates for name in candidate.members}
        if self.roster is not None:
            names |= set(self.roster.owned_classes())
        return sorted(names)

    def scroll_list_to_top(self):
        """角色列表回到顶: 点滚动条最上头(后台滚轮游戏不一定认, 见 formation.SCROLLBAR_X)。"""
        bar = list_scrollbar(self.next_frame())
        if bar is not None and bar[0] > SCROLLBAR_SPAN[0] + SCROLLBAR_END_SLACK:
            self.click_ref(SCROLLBAR_X, SCROLLBAR_SPAN[0] + 1, after_sleep=LIST_SETTLE)

    def page_list_down(self, frame):
        """角色列表往下翻 0.6 屏: 点滑块下面的滚动条。到底了、看不到滚动条、点了没动返回 False。"""
        bar = list_scrollbar(frame)
        target = scrollbar_page_down(bar)
        if target is None:
            return False
        self.click_ref(SCROLLBAR_X, target, after_sleep=LIST_SETTLE)
        after = list_scrollbar(self.next_frame())
        return after is not None and after[1] > bar[1] + 1

    def select_members(self, order, filled=3):
        """在角色编队页把队里的人换成 order: 先在「角色选择」页签拿掉原来在队里的(金框卡, 模板卡也排在这里),
        再按一二三号位的顺序点; 要用模板的人切到「模板角色」页签去点。返回 (成没成, 原因, 换一队再试有没有用)。"""
        names = self.heads.all_names()
        missing = [name for name in order if not self.heads.has(name)]
        if missing:
            self.banned.update(missing)
            return False, '没有这些角色的头像素材: ' + '、'.join(member_zh(name) for name in missing), True
        templates = self.templates_for(order)
        if not self.switch_tab(TAB_OWN):
            return False, '切不到「角色选择」页签', False
        if not self.clear_selection(filled):
            return False, '拿不掉原来队里的人', False
        for name in order:
            tab = TAB_TEMPLATE if name in templates else TAB_OWN
            if not self.switch_tab(tab):
                return False, f'切不到「{TAB_LABELS[tab]}」页签', False
            hit, _frame = self.find_card_scrolling(name, names)
            if hit is None:
                if tab == TAB_OWN and self.probe_for(name, names):
                    continue
                self.banned.add(name)
                return False, f'{TAB_LABELS[tab]}里没找到{member_zh(name)}', True
            if hit.insufficient:
                self.fatigue[name] = 0
                return False, f'{member_zh(name)}疲劳用光了', True
            if not hit.selected:
                logger.info(f'matrix formation: click {name} at ({hit.x:.0f},{hit.y:.0f}) score {hit.score:.2f}')
                self.click(hit.x, hit.y, after_sleep=0.8)
                after, _frame = self.find_card_scrolling(name, names)
                if after is None or not after.selected:
                    return False, f'点{member_zh(name)}的卡没进队', False
        return True, '', False

    def clear_selection(self, expected):
        """拿掉列表里在队里的卡(金框), 一般都在列表最上面。拿掉一张重看一次(列表可能重排);
        这屏拿完了还不够编队页上原来的人数, 往下翻着找。"""
        removed = clicks = 0
        self.scroll_list_to_top()
        for _ in range(LIST_MAX_PAGES + 6):
            frame = self.next_frame()
            selected = selected_cards(frame)
            if selected:
                if clicks >= 6:
                    return False
                clicks += 1
                column_x, top = selected[0]
                self.click(*card_click_point(frame, column_x, top), after_sleep=0.8)
                if len(selected_cards(self.next_frame())) < len(selected):
                    removed += 1
                continue
            if removed >= expected or not self.page_list_down(frame):
                break
        self.scroll_list_to_top()
        return not selected_cards(self.next_frame())

    def find_card_scrolling(self, target, names):
        """角色列表里找 target(矩阵: 红「⚡0」算疲劳用光): 先看这屏, 没有就回到顶一页页往下翻。返回 (卡 或 None, 那帧)。"""
        frame = self.next_frame()
        hit = find_card(frame, target, names, self.heads, insufficient=card_exhausted)
        if hit is not None:
            return hit, frame
        self.scroll_list_to_top()
        frame = self.next_frame()
        for _ in range(LIST_MAX_PAGES):
            hit = find_card(frame, target, names, self.heads, insufficient=card_exhausted)
            if hit is not None:
                return hit, frame
            if not self.page_list_down(frame):
                break
            frame = self.next_frame()
        return None, frame

    def target_element(self, target):
        if target == ROVER:
            return self.rover_form
        info = char_info(target)
        return info.element if info is not None else None

    def detail_member(self):
        """角色编队页右边详情写的名字 -> 类名; 认不出 None。"""
        text = _join(self.ocr(*DETAIL_NAME_BOX, name='matrix_detail_name'))
        return match_member(text, list(all_characters())) if text else None

    def probe_for(self, target, names):
        """target 的卡用头像素材认不出(多半穿着素材里没有的皮肤): 认不出的、同元素的卡挨个点, 看右边详情写的名字;
        是他就留在队里, 不是就再点一下拿掉。点出来是谁就把卡面记下来, 下次直接认。返回 target 进队没有。"""
        self.log_info(f'列表里认不出{member_zh(target)}, 挨个点认不出的卡看看(可能穿了新皮肤)')
        element = self.target_element(target)
        k = self.width / REF_WIDTH
        self.scroll_list_to_top()
        tried = 0
        for _ in range(LIST_MAX_PAGES):
            frame = self.next_frame()
            for card in unknown_cards(frame, names, self.heads, element, insufficient=card_exhausted):
                if tried >= PROBE_MAX:
                    return False
                tried += 1
                crop = card_crop(frame, card)
                self.click(card.x, card.y, after_sleep=0.8)
                shown = self.detail_member()
                selected = is_selected_card(self.next_frame(), card.card_left / k, card.card_top / k)
                if shown is not None and crop is not None and self.heads.learn(shown, crop):
                    self.log_info(f'记下了{member_zh(shown)}现在的卡面(列表里认不出的皮肤)')
                logger.info(f'matrix probe: card at ({card.x:.0f},{card.y:.0f}) is {shown}, selected={selected}')
                if shown == target:
                    return selected
                if selected:
                    self.click(card.x, card.y, after_sleep=0.8)  # 不是他: 拿掉
            if not self.page_list_down(self.next_frame()):
                break
        return False

    def check_circles(self, job):
        """回到编队页看三个圆圈: 每个位置是 job 要的人(认不出是谁的圆圈算对)。"""
        circles = self.read_circles()
        if all(got == want or got == UNKNOWN_MEMBER for got, want in zip(circles, job.order)):
            self.log_info('编队好了: ' + ' / '.join(member_zh(name) for name in job.order))
            return True, ''
        shown = ' / '.join(member_zh(got) if got not in (None, UNKNOWN_MEMBER) else ('空' if got is None else '?')
                           for got in circles)
        return False, f'编队页上是 {shown}'

    def buff_choice(self, job):
        """配队表里给这队单独选的增幅回路(卡名 / 位置 1~4); None = 用默认的第几个。"""
        return stored_choice(self.settings, self.sub, job.candidate.members, job.entry.rover_form)

    def read_buff_titles(self):
        """增幅回路页四张卡的名字(读不出的是 ''); 读到了就存一份给页面的「增幅」下拉显示。"""
        boxes = self.ocr(*BUFF_TITLE_BOX, name='matrix_buff_titles')
        titles = titles_from_boxes(boxes, self.width, BUFF_CARD_XS, BUFF_CARD_HALF)
        try:
            save_titles(self.sub, titles)
        except OSError as e:
            logger.warning(f'matrix: save buff titles failed: {e}')
        return titles

    def set_buff(self, job):
        """编队页右边的方块 → 增幅回路页, 选这队要的那张(配队表里单独选的, 没选的用默认第几个): 点卡身, 看它边框变亮白
        (点中); 点不上就往后顺延, 再点「确认」回编队页。要的那张就是这队已经装着的(右上角「已选择」)就不用点, 直接关掉。"""
        self.click_ref((BUFF_SLOT_BOX[0] + BUFF_SLOT_BOX[2]) / 2, (BUFF_SLOT_BOX[1] + BUFF_SLOT_BOX[3]) / 2,
                       after_sleep=1.2)
        if self.wait_page(lambda page: page.kind == PAGE_BUFF, time_out=5) is None:
            if buff_slot_filled(self.next_frame()):
                self.log_info('没打开增幅回路, 方块里已经有了, 照用')
                return True, ''
            return False, '打不开增幅回路'
        titles = self.read_buff_titles()
        position, note = resolve(self.buff_choice(job), titles, self.buff_position(), load_titles(self.sub))
        if note:
            self.log_info(note)
        positions = [position] + list(range(position + 1, 5)) + list(range(1, position))
        equipped = self.equipped_buff()
        chosen = None
        for wanted in positions:
            if wanted == equipped:
                chosen = wanted
                break
            if buff_pending(self.next_frame()) != wanted:  # 已经点中的别再点(可能又点掉)
                self.click_relative(BUFF_CARD_XS[wanted - 1], BUFF_CARD_Y, after_sleep=0.8)
            if buff_pending(self.next_frame()) == wanted:
                chosen = wanted
                break
            self.log_info(f'第 {wanted} 个增幅回路点不上, 试下一个')
        if chosen is None:
            self.send_key('esc', after_sleep=1.2)
            return False, '增幅回路一个都选不上'
        if chosen == equipped:
            self.send_key('esc', after_sleep=1.2)  # 这队本来就装着它: 关掉就行
        else:
            buttons = self.ocr(*BUFF_CONFIRM_BOX, match=CONFIRM_TEXT, name='matrix_buff_confirm')
            if buttons:
                self.click_box(buttons[0], after_sleep=1.2)
            elif self.read_page().kind == PAGE_BUFF:  # 认不出字: 确实还在增幅回路页才点位置(编队页那儿是「前往」)
                self.click_relative(*BUFF_CONFIRM_POINT, after_sleep=1.2)
        if self.wait_page(lambda page: page.kind == PAGE_TEAM, time_out=6) is None:
            return False, '选了增幅回路没回到编队页'
        if not buff_slot_filled(self.next_frame()):
            return False, '增幅回路没选上'
        title = titles[chosen - 1] if chosen <= len(titles) and titles[chosen - 1] else ''
        self.log_info(f'增幅回路选了第 {chosen} 个' + (f'「{title}」' if title else '')
                      + ('(这队本来就装着)' if chosen == equipped else ''))
        return True, ''

    def equipped_buff(self):
        """增幅回路页哪张卡右上角有「已选择」(这队已经装上的): 1~4; 都没有 None。"""
        for tag in self.ocr(*BUFF_TAG_BOX, match=BUFF_TAG_TEXT, name='matrix_buff_tag') or []:
            x = (tag.x + tag.width / 2) / self.width
            for index, center in enumerate(BUFF_CARD_XS, start=1):
                if abs(x - center) <= BUFF_CARD_HALF:
                    return index
        return None

    # ---------------- 开打 ----------------

    def fight_team(self, job):
        """点前往 → 场内打 → 结算页。返回 MatrixResult; 没打成返回 None(已记, 已尽量退回矩阵页面)。"""
        try:
            overrides = build_overrides([ensure_local_copy(job.entry)])
        except Exception as e:  # noqa: BLE001 下载失败就停
            self.record(job, '失败', f'轴下载不下来: {e}')
            return None
        self.info_set(self.name, f'{job.label} 开打')
        with use_team_code(self, overrides):
            if not self.click_go():
                self.record(job, '失败', '没点到前往')
                return None
            outcome = self.fight_once(job)
        self.capture(f'{job.number}_result')
        if isinstance(outcome, MatrixResult):
            return outcome
        self.leave_after_failure()
        self.record(job, '失败', str(outcome))
        return None

    def click_go(self):
        """编队页右下「前往」(真开打, 扣疲劳)。先确认还在编队页。"""
        if self.read_page().kind != PAGE_TEAM:
            return False
        buttons = self.ocr(*GO_BOX, match=GO_TEXT, name='matrix_go')
        if buttons:
            self.click_box(buttons[0], after_sleep=2)
        else:
            self.click_relative(*GO_POINT, after_sleep=2)
        return True

    def start_dialog(self):
        """点了前往可能弹确认框(没核对过写什么): 不是重置/清空之类就确认。"""
        texts = self.ocr(*DIALOG_BOX, name='matrix_dialog') or []
        if not (any(CANCEL_TEXT.match(item.name) for item in texts)
                and any(CONFIRM_TEXT.match(item.name) for item in texts)):
            return False
        self.capture('start_dialog')
        return self.handle_dialog(confirm=True)

    def fight_once(self, job):
        """从点了前往开始: 等进场 → 走到开战标记按 F(没有标记、计时已经在走就直接打) → 打 → 等结算页。
        返回 MatrixResult 或没打成的原因。"""
        self.reset_combat_state(f'matrix {job.label}')
        self.fallen = set()
        self.switch_target = (None, 0.0)
        arena = self.wait_arena()
        if arena is None:
            self.capture(f'{job.number}_no_marker')
            return '没进场或没找到开战标记'
        if arena == ARENA_MARKER and not self.walk_to_box(self.find_start_marker, end_condition=self.find_f_with_text,
                                                          time_out=30):
            return '走不到开战标记'
        if not self.load_chars():
            return '认不出场上的队伍'
        loaded = tuple(char.__class__.__name__ for char in self.chars if char is not None)
        self.log_info(f'{job.label} 开打: ' + ', '.join(loaded))
        if arena == ARENA_MARKER:
            self.send_key('f')
        else:
            self.log_info('没看到开战标记, 计时已经在走: 直接开打')
        note_program_f_press(self)  # 持宏队伍从启动轴第一格开始
        self.force_abyss_combat()
        self.combat_loop()
        if self.wait_result() is None:
            self.capture(f'{job.number}_no_result')
            return '没认出结算页'
        return parse_result(_join(self.ocr(*RESULT_LEFT_BOX, name='matrix_result')))

    def wait_arena(self, time_out=60):
        """点了前往以后等进场: 看到开战标记 ARENA_MARKER; 没标记但计时在往下走(进场就开打) ARENA_RUNNING;
        超时 None。等的时候弹确认框照 start_dialog 处理。"""
        deadline = time.time() + time_out
        first = None  # 第一次读到的 (时刻, 剩余秒数)
        while time.time() < deadline:
            self.next_frame()
            if self.find_start_marker():
                return ARENA_MARKER
            if self.in_team()[0]:
                remaining = self.get_abyss_remaining_time(force=True)
                if remaining is not None:
                    if first is None:
                        first = (time.time(), remaining)
                    elif first[1] - remaining >= 1:
                        return ARENA_RUNNING
            else:
                self.start_dialog()
            self.sleep(0.3)
        return None

    def wait_result(self, time_out=60):
        """打完(脱战、计时不走)以后等结算页。等的时候又打起来了(过场动画、下一只怪)就回去接着打, 最多 3 回。"""
        deadline = time.time() + time_out
        resumed = 0
        while time.time() < deadline:
            page = self.read_page()
            if page.kind == PAGE_RESULT:
                return page
            if page.kind == PAGE_WORLD and resumed < 3:
                remaining = self.get_abyss_remaining_time(force=True)  # 矩阵的计时还没核对位置, 读不到也看在不在打
                if (remaining is None or remaining > 0) and self.in_combat():
                    resumed += 1
                    self.log_info('还没出结算, 又打起来了, 接着打')
                    self.force_abyss_combat()
                    self.combat_loop()
                    deadline = time.time() + time_out
                    continue
            self.sleep(0.5)
        return None

    def combat_loop(self):
        deadline = time.monotonic() + COMBAT_TIME_OUT
        grace = 0
        while time.monotonic() < deadline:
            try:
                while time.monotonic() < deadline and self.in_combat():
                    char = self.get_current_char()
                    if char is None:
                        break
                    char.perform()
            except TeamChangedException:
                self.chars = [None, None, None]
            except CharDeadException:
                self.log_info('有角色倒下')
            except NotInCombatException as e:
                logger.info(f'matrix combat out of combat: {e}')
                self.note_failed_switch(e)
            if not self.in_team()[0]:
                break  # 队伍 HUD 没了: 出结算了
            remaining = self.get_abyss_remaining_time(force=True)
            if remaining is not None and remaining > 0:
                self.force_abyss_combat()  # 计时还在走(换怪、一时没锁到): 接着打
                continue
            if remaining is None and grace < REARM_GRACE and self.wait_until(self.in_combat, time_out=5):
                grace += 1  # 计时没读到: 等一会儿看下一只怪出来没有
                continue
            break
        self.combat_end()

    def switchable(self, char):
        return char.index not in self.fallen

    def _choose_switch_target(self, current_char, has_intro, target_low_con=False):
        target = super()._choose_switch_target(current_char, has_intro, target_low_con=target_low_con)
        self.switch_target = (target, time.time())
        return target

    def note_failed_switch(self, error):
        """框架切人 10 秒没切上(按了号码键队伍 HUD 一直没换到他): 那个人多半倒了(矩阵里不会复活),
        这一局不再切他, 免得每次都白等 10 秒。"""
        target, chosen_at = self.switch_target
        if str(error) != FAILED_SWITCH or target is None or time.time() - chosen_at > FAILED_SWITCH_WINDOW:
            return
        if target.index in self.fallen:
            return
        self.fallen.add(target.index)
        self.log_info(f'切不到{member_zh(str(target))}(多半倒了), 这一局不再切他')

    def fallen_names(self):
        return [member_zh(str(char)) for char in self.chars if char is not None and char.index in self.fallen]

    # ---------------- 结算之后 ----------------

    def click_next_team(self):
        """结算页右下「下一队伍」→ 下一队的编队页。"""
        buttons = self.wait_ocr(*RESULT_BUTTON_BOX, match=NEXT_TEXT, time_out=5, name='matrix_next')
        if not buttons:
            return False
        self.click_box(buttons[0], after_sleep=2)
        page = self.wait_page(lambda item: item.kind in (PAGE_TEAM, PAGE_DIALOG), time_out=10)
        if page is not None and page.kind == PAGE_DIALOG:
            self.handle_dialog(confirm=True)
            page = self.wait_page(lambda item: item.kind == PAGE_TEAM, time_out=8)
        return page is not None and page.kind == PAGE_TEAM

    def click_result_return(self):
        """结算页右下「返回」回矩阵主页(左下的「重新挑战」会清记录, 不点)。不在结算页就不点。"""
        if self.read_page().kind != PAGE_RESULT:
            return False
        buttons = self.ocr(*RESULT_BUTTON_BOX, match=RESULT_RETURN_TEXT, name='matrix_return')
        if buttons:
            self.click_box(buttons[0], after_sleep=2)
        else:
            self.click_relative(*RESULT_RETURN_POINT, after_sleep=2)
        return True

    def leave_after_failure(self):
        """没打成: 还在场内就 esc 菜单里退出, 在结算页就点返回。"""
        page = self.read_page()
        if page.kind == PAGE_WORLD:
            self.leave_arena()
        elif page.kind == PAGE_RESULT:
            self.click_result_return()

    def leave_arena(self):
        """场内 esc 出菜单, 点退出/返回, 有确认框就确认(写着重新挑战/重置的不点)。"""
        self.send_key('esc', after_sleep=1.5)
        button = self.wait_ocr(*PAUSE_MENU_BOX, match=EXIT_TEXT, time_out=4, name='matrix_pause_return')
        if not button:
            self.capture('unknown_pause_menu')
            self.send_key('esc', after_sleep=1.0)
            return False
        self.log_info('离开场内(esc 菜单里点返回)')
        self.click_box(button[0], after_sleep=1.5)
        if self.read_page().kind == PAGE_DIALOG:
            self.handle_dialog(confirm=True)
        return True

    # ---------------- 记录 ----------------

    def record(self, job, status, reason=''):
        self.record_label(job.label, status, reason, job.team_label)

    def record_label(self, label, status, reason='', team=''):
        self.results.append((label, team, status, reason))
        line = f'{label} {team} {status}'.replace('  ', ' ') + (f': {reason}' if reason else '')
        self.log_info(line)
        self.info_set(label, f'{status} {reason}'.strip())

    def report(self):
        if not self.results:
            return
        done = sum(1 for _label, _team, status, _reason in self.results if status in ('打完', '编好了'))
        summary = f'自动矩阵结束: 打了 {done} 队'
        self.info_set(self.name, summary)
        save_last_run(MODE_MATRIX, self.results, rehearsal=bool(self.config.get(self.CONFIG_REHEARSAL)))
        self.log_info(summary + '\n' + '\n'.join(
            f'  {label} {team} {status} {reason}'.rstrip() for label, team, status, reason in self.results),
            notify=True)

    def capture(self, tag):
        """存一张当前画面(打开「存过程截图」才存; 认不出的画面总是存)。"""
        always = tag.startswith(('unknown', 'book_', 'zone_', 'start_')) or tag.endswith(
            ('_failed', '_no_marker', '_no_result'))
        if not (self.config.get(self.CONFIG_SHOTS) or always):
            return None
        frame = self.frame
        if frame is None:
            return None
        try:
            os.makedirs(CAPTURE_FOLDER, exist_ok=True)
            path = os.path.join(CAPTURE_FOLDER, f'{time.strftime("%Y%m%d_%H%M%S")}_{tag}.png')
            ok, data = cv2.imencode('.png', frame)
            if ok:
                data.tofile(path)
                logger.info(f'matrix capture {path}')
                return path
        except Exception as e:  # noqa: BLE001 截图失败不影响打本
            logger.warning(f'matrix capture failed: {e}')
        return None
