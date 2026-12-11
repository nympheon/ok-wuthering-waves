"""自动深塔: 按「自动打本」页的配队, 进深境区一层层编队、开打、结算, 打完回层列表接着打下一层。

界面流程(12-08 实机):
  大世界 → 索拉指南(F2) → 周期挑战(左边第 3 个页签) → 逆境深塔 → 深境区「前往」(传送进深境区)
  → 选塔页(残响/深境/回音之塔, 左下「离开深境区」) → 点塔 → 层列表(标题「深境区 · X之塔」, 右下 重置 / 挑战开始)
  → 点层 → 挑战开始 → 编队页(标题「X之塔 · 第N层」, 左边角色列表, 右下预览三人和「开启挑战」)
  → 编队(src/endgame/formation.py 认卡片和预览) → 开启挑战
  → 场内: 关说明弹窗、走到开战标记、按 F(记成玩家按的, 持宏队伍从启动轴开打)、打到出结算
  → 结算页(12-08 用户截图): 标题「挑战成功」/「挑战失败」, 下面三条印记条件, 左下「返回深塔」, 右下
    中间层打完是「继续挑战」(下写「即将前往深境之塔-第3层」)、最后一层打完和打输了是「再次挑战」(旁边「调整阵容」开关)。
    esc 关不掉这一页。成功点「返回深塔」(下一层要换队, 照常从层列表进); 输了按次数点「再次挑战」, 用完点「返回深塔」
  → 回到层列表打下一层; 一座塔打完 esc 回选塔页进下一座

每层用配队里那份轴: 打之前把这一层的队伍代码覆盖挂到任务上(工坊才有的先下到存档), 打完撤掉,
configs/custom_teams 一个文件都不动。不从任务页启动, 从「自动打本」页的「开始自动深塔」启动。
"""
import os
import re
import time

import cv2
import win32api
import win32con
import win32gui

from ok import Logger, PostMessageInteraction
from src.coco.endgame.axis_catalog import MODE_TOWER, build_catalog
from src.coco.endgame.characters import DUAL_MODES, ELEMENT_ZH, ROVER, ROVER_FORM_ZH, char_info, member_zh
from src.coco.endgame.formation import (
    LEARNED_FOLDER, LIST_SCROLL_POINT, MODE_BUTTON, MODE_TITLE_BOX, PREVIEW_CENTERS, REF_WIDTH, SCROLLBAR_END_SLACK,
    TOWER_LIST, HeadLibrary, badge_box, card_click_point, card_crop, card_element, card_insufficient, find_card,
    is_selected_card, list_scrollbar, list_signature, mode_icon_point, mode_label_box, mode_selected_side,
    parse_mode_label, plan_team_changes, preview_names, read_preview, same_list, scrollbar_page_down, selected_cards,
    unknown_cards,
)
from src.coco.endgame.last_runs import save_last_run
from src.coco.endgame.planner import TOWER_LABELS, TOWER_LEFT, TOWER_MIDDLE, TOWER_RIGHT, plan_tower
from src.coco.endgame.roster import load_roster
from src.coco.endgame.settings import load_settings, plan_options
from src.coco.endgame.team_code import build_overrides, ensure_local_copy, note_program_f_press, use_team_code
from src.coco.endgame.tower_run import (
    PAGE_FLOORS, PAGE_FORMATION, PAGE_OTHER_ZONE, PAGE_PERIODIC, PAGE_SELECT, PAGE_UNKNOWN, PAGE_WORLD,
    RESULT_FAILED, RESULT_SUCCESS, Page, floor_jobs, parse_title, read_result, towers_in,
)
from src.coco.team_refresh import TeamChangedException
from src.task.BaseCombatTask import BaseCombatTask, CharDeadException, NotInCombatException
from src.task.WWOneTimeTask import WWOneTimeTask
from src.task.task_icons import task_icon

logger = Logger.get_logger(__name__)

# ---- 界面位置(相对坐标, 2560x1440 实机量的) ----
TITLE_BOX = (0.0, 0.0, 0.42, 0.10)  # 左上角标题
LEAVE_ZONE_BOX = (0.03, 0.85, 0.30, 0.97)  # 选塔页左下「离开深境区」
BOOK_TAB_X = 0.039  # 索拉指南左边一排页签
BOOK_TAB_YS = (0.424, 0.299, 0.549, 0.178, 0.674, 0.799)  # 周期挑战一般是第 3 个(0.424), 找不到挨个点
BOOK_LIST_BOX = (0.09, 0.12, 0.36, 0.45)  # 周期挑战页左边: 逆境深塔 / 冥歌海墟 / 终焉矩阵
BOOK_PANEL_BOX = (0.36, 0.12, 0.99, 0.97)  # 右边各区的卡片和「前往」
TOWER_LABEL_BOX = (0.10, 0.06, 0.90, 0.16)  # 选塔页三座塔的名字
TOWER_FALLBACK_X = {TOWER_LEFT: 0.232, TOWER_MIDDLE: 0.5, TOWER_RIGHT: 0.768}
TOWER_CLICK_Y = 0.5  # 点塔身(名字正下方)
TOWER_COUNT_BOX = (0.20, 0.57, 0.95, 0.65)  # 塔身旁的「12/12」
FLOOR_CLICK_X = 0.13
FLOOR_ROW_YS = {1: 0.213, 2: 0.356, 3: 0.497, 4: 0.639}
MARK_XS = (0.1008, 0.1313, 0.1617)  # 层列表每行三个印记
MARK_HALF = (0.0117, 0.0194)  # 量印记的小块(半宽, 半高)
MARK_LIT = 0.09  # 小块里亮像素(>200)占比: 实测点亮的 0.18
START_BOX = (0.55, 0.86, 0.98, 0.97)  # 右下「挑战开始」「开启挑战」
FLOORS_START_FALLBACK = (0.832, 0.912)
FORMATION_START_FALLBACK = (0.80, 0.912)
RESULT_TEXT_BOX = (0.15, 0.08, 0.85, 0.55)
RESULT_BUTTON_BOX = (0.10, 0.55, 0.95, 0.98)
RESULT_RETURN_POINT = (0.37, 0.853)  # 结算页「返回深塔」(12-08 截图), 字没认到时点这儿
DIALOG_BOX = (0.2, 0.25, 0.8, 0.75)
PAUSE_MENU_BOX = (0.05, 0.25, 0.95, 0.95)  # 场内 esc 出来的菜单(「返回」「重新挑战」)

LEAVE_TEXT = re.compile(r'离开(深境区|稳定区|实验区|超载区)')
FLOORS_START_TEXT = re.compile(r'挑战开始|挑戰開始')  # 层列表右下: 只是进编队页, 不花疲劳
FORMATION_START_TEXT = re.compile(r'开启挑战|開啟挑戰|开始挑战|開始挑戰')  # 编队页右下: 真开打
DEEP_ZONE_TEXT = re.compile(r'^\s*深境区\s*$')
ZONE_TITLE_TEXT = re.compile(r'^\s*(深境区|超载区|实验区|稳定区)\s*$')
GO_TEXT = re.compile(r'^\s*前往\s*$')
TOWER_BOOK_TEXT = re.compile(r'逆境深塔')
TOWER_NAME_TEXT = re.compile(r'(残响|深境|回音)之塔')
COUNT_TEXT = re.compile(r'(\d{1,2})\s*/\s*(\d{1,2})')
RETURN_TEXT = re.compile(r'^\s*(返回深塔|确认成绩|確認成績)\s*$')  # 结算页回层列表(「确认成绩」是老版本的)
RETRY_TEXT = re.compile(r'重新挑战|重新挑戰|再次挑战|再次挑戰')
EXIT_TEXT = re.compile(r'^\s*(返回深塔|返回|退出挑战|退出挑戰|退出|离开|離開|放弃挑战|放棄挑戰)\s*$')
OVERWRITE_TEXT = re.compile(r'覆盖|覆蓋')
MODE_TITLE_TEXT = re.compile(r'共鸣模态|共鳴模態')
BADGE_TEXT = re.compile(r'^\s*([123])\s*$')
WORSE_TEXT = re.compile(r'低于|低於|不如|少于|少於|较低|較低')
CONFIRM_TEXT = re.compile(r'^\s*(确认|確認|确定|確定)\s*$')
LEAVE_DIALOG_TEXT = re.compile(r'离开|離開|返回|退出|结束挑战|結束挑戰|放弃|放棄|重新挑战|重新挑戰|再次挑战|再次挑戰')
CANCEL_TEXT = re.compile(r'^\s*(取消|不覆盖|不覆蓋)\s*$')
TOWER_WORDS = {TOWER_LEFT: '残响', TOWER_MIDDLE: '深境', TOWER_RIGHT: '回音'}

# 角色列表翻页点右边的滚动条(12-08 编队页原图量的, 2560 下): 细线 x 989~994、y 272~1239(灰度 226), 滑块宽一点
# (x 987~996, 灰度 190), 和矩阵的不在一个地方。点在滑块下面, 滑块下沿跳到点的地方(和矩阵一样)。
# 不用滚轮: 后台发的滚轮游戏按真实鼠标在哪找该滚的控件, 鼠标不在列表上就不滚; 认不出滚动条时才退回滚轮
LIST_SCROLLBAR_X = 992  # 点这一列(细线和滑块的中间)
LIST_SCROLLBAR_THUMB_XS = (987, 996)  # 滑块左右沿(含)
LIST_SCROLLBAR_TRACK_XS = (989, 994)  # 细线左右沿(含)
LIST_SCROLLBAR_SPAN = (272, 1239)
LIST_SETTLE = 0.6  # 点了滚动条等列表停稳
LIST_PAGE_NOTCHES = 15  # (退回滚轮时)往下翻一页的格数: 一格约 35 像素(2560 下), 一页 ≈2 行, 每张卡总有一页整张露出来
LIST_TOP_NOTCHES = 30  # (退回滚轮时)回到列表顶一次滚这么多格, 滚到不动为止
LIST_MAX_PAGES = 12
PROBE_MAX = 12  # 认不出的卡最多点几张(找一个人)
PROBE_LEARN_SCORE = 0.70  # 预览认得这么准才把卡面记成他(预览实测 0.79~0.95)
PROBE_LEARN_MARGIN = 0.20
WHEEL_INTERVAL = 0.02  # 滚轮一格一条消息(一条带大 delta 游戏不认), 发得太密会丢
COMBAT_TIME_OUT = 360  # 一层最多打多久(深境区一层限时 4~5 分钟)
CAPTURE_FOLDER = os.path.join('screenshots', 'tower')


def _join(texts):
    return ''.join(text.name for text in sorted(texts or [], key=lambda item: (round(item.y / 20), item.x)))


class TowerTask(WWOneTimeTask, BaseCombatTask):
    CONFIG_RETRY = '失败重试次数'
    CONFIG_REHEARSAL = '只编队不开打'
    CONFIG_FULL = '满印记的层也打'
    CONFIG_ONLY = '只打这些层'
    CONFIG_SHOTS = '存过程截图'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = 'Auto Tower'
        self.description = 'Form teams and clear Tower of Adversity floors using the Auto Endgame plan.'
        self.icon = task_icon('nightmare')
        self.visible = False  # 从「自动打本」页启动, 任务页不列
        self.default_config.update({
            self.CONFIG_RETRY: 1,
            self.CONFIG_REHEARSAL: False,
            self.CONFIG_FULL: False,
            self.CONFIG_ONLY: '',
            self.CONFIG_SHOTS: False,
        })
        self.config_description.update({
            self.CONFIG_RETRY: '一层打输了再打几次, 用完跳过这层',
            self.CONFIG_REHEARSAL: '只进塔、编好每层的队就退回, 不点开启挑战(先看编得对不对)',
            self.CONFIG_FULL: '三个印记都拿了的层默认跳过; 勾上照样重打(成绩不如原来时不覆盖)',
            self.CONFIG_ONLY: '空 = 配队里的层都打; 填「深境3, 残响4」只打这几层',
            self.CONFIG_SHOTS: '每层的编队、结算画面存到 screenshots/tower',
        })
        self.add_first_run_alert('自动深塔会真的进深境区一层层开打, 打一层扣一次疲劳(这期内不会恢复, 重置那层才返还)。'
                                 '第一次建议先勾「只编队不开打」, 看每层编得对不对。')
        self.heads = HeadLibrary(learned_folder=LEARNED_FOLDER)
        self.results = []

    # 角色列表和预览的布局: 深塔编队页的; 自动海墟借编队这几个方法时换成海域详情页的
    list_layout = TOWER_LIST
    preview_centers = PREVIEW_CENTERS
    scrollbar_x = LIST_SCROLLBAR_X
    scrollbar_thumb_xs = LIST_SCROLLBAR_THUMB_XS
    scrollbar_track_xs = LIST_SCROLLBAR_TRACK_XS
    scrollbar_span = LIST_SCROLLBAR_SPAN
    list_scroll_point = LIST_SCROLL_POINT
    card_check = staticmethod(card_insufficient)  # 卡上看疲劳够不够

    # ---------------- 入口 ----------------

    def run(self):
        WWOneTimeTask.run(self)
        self.results = []
        self.planned = 0  # 这次排了几层(首页记「上次 x/y 层」)
        self.info_set(self.name, '准备配队')
        try:
            jobs = self.prepare_jobs()
            if not jobs:
                self.log_info('没有要打的层', notify=True)
                return
            self.planned = len(jobs)
            self.run_jobs(jobs)
        finally:
            self.report()

    def revive_action(self):
        # 深塔里倒人不能传送回血; 交给结算(全倒 = 挑战失败)
        return False

    # ---------------- 配队 ----------------

    def prepare_jobs(self):
        """按页面存的选项重排一遍深塔配队(和页面上看到的一样), 返回要打的层。"""
        settings = load_settings()
        roster = load_roster()  # 「自动打本」用人里勾的人(三个本共用)
        catalog = build_catalog()
        plan = plan_tower(catalog, roster, plan_options(settings, MODE_TOWER))
        jobs, notes = floor_jobs(plan)
        only = self.only_floors()
        if only:
            jobs = [job for job in jobs if (job.tower, job.floor) in only]
        for note in notes:
            self.log_info(note)
        for job in jobs:
            issues = '; '.join(job.pick.issues)
            self.log_info(f'{job.label}: {job.team_label} · {job.pick.entry.title}' + (f'(注意: {issues})' if issues else ''))
        return jobs

    def only_floors(self):
        """「只打这些层」: 「深境3, 残响4」-> {(塔, 层)}; 空 = 不限。"""
        raw = str(self.config.get(self.CONFIG_ONLY) or '')
        wanted = set()
        for word, tower in (('残响', TOWER_LEFT), ('深境', TOWER_MIDDLE), ('回音', TOWER_RIGHT)):
            for match in re.finditer(rf'{word}(?:之塔)?\s*第?\s*([1-4])', raw):
                wanted.add((tower, int(match[1])))
        return wanted

    def code_overrides(self, job):
        """这一层的队伍代码覆盖表: 工坊才有的先下到存档(要联网)。"""
        entry = ensure_local_copy(job.pick.entry)
        return build_overrides([entry])

    # ---------------- 主流程 ----------------

    def run_jobs(self, jobs):
        self.go_to_tower_select()
        for tower in towers_in(jobs):
            tower_jobs = [job for job in jobs if job.tower == tower]
            if not self.config.get(self.CONFIG_FULL) and self.tower_full(tower):
                for job in tower_jobs:
                    self.record(job, '跳过', '这座塔印记已满(12/12)')
                continue
            if not self.enter_tower(tower):
                for job in tower_jobs:
                    self.record(job, '失败', '进不了这座塔')
                continue
            for job in tower_jobs:
                self.run_floor(job)
            self.back_to_select()

    def run_floor(self, job):
        self.info_set('自动深塔', f'{job.label} 编队')
        if not self.open_formation(job):
            return
        ok, reason = self.check_rover_form(job)
        if ok:
            ok, reason = self.set_formation(job.order, job.pick.entry.rover_form)
        if ok:
            ok, reason = self.set_modes(job)
        self.capture(f'{job.tower}{job.floor}_formation')
        if not ok:
            self.record(job, '失败', reason)
            self.back_to_floors(job.tower)
            return
        if self.config.get(self.CONFIG_REHEARSAL):
            self.record(job, '编好了', '只编队不开打')
            self.back_to_floors(job.tower)
            return
        retries = max(0, int(self.config.get(self.CONFIG_RETRY) or 0))
        try:
            overrides = self.code_overrides(job)
        except Exception as e:  # noqa: BLE001 下载失败只跳过这层
            self.record(job, '失败', f'轴下载不下来: {e}')
            self.back_to_floors(job.tower)
            return
        with use_team_code(self, overrides):
            self.fight_job(job, retries)

    def fight_job(self, job, retries):
        self.info_set('自动深塔', f'{job.label} 开打')
        if not self.click_start(FORMATION_START_TEXT, FORMATION_START_FALLBACK, PAGE_FORMATION):
            self.record(job, '失败', '没点到开启挑战')
            return
        attempt = 0
        while True:
            attempt += 1
            result = self.fight_once(job)
            self.capture(f'{job.tower}{job.floor}_result{attempt}')
            if result == RESULT_SUCCESS:
                self.finish_success(job)
                self.record(job, '成功', f'第 {attempt} 次' if attempt > 1 else '')
                return
            if result != RESULT_FAILED:
                # 没打成(没进场、走不到开战点、认不出队伍、没认出结算): 不知道打没打, 不重打, 离开这层
                self.leave_after_failure(job)
                self.record(job, '失败', str(result))
                return
            if attempt > retries:
                self.leave_after_failure(job)
                self.record(job, '失败', f'打了 {attempt} 次没过')
                return
            self.log_info(f'{job.label} 没过, 再次挑战(第 {attempt + 1} 次)')
            if not self.click_retry():
                self.leave_after_failure(job)
                self.record(job, '失败', '没找到再次挑战')
                return

    # ---------------- 认页面 ----------------

    def read_page(self):
        self.next_frame()
        if self.in_team_and_world():
            return Page(PAGE_WORLD)
        title = _join(self.ocr(*TITLE_BOX, name='tower_title'))
        page = parse_title(title)
        if page.kind in (PAGE_SELECT, PAGE_UNKNOWN):
            # 选塔页: 左下「离开深境区」; 别的区(稳定/实验/超载)的选塔页标题一样, 靠这行字分
            leave = LEAVE_TEXT.search(_join(self.ocr(*LEAVE_ZONE_BOX, name='tower_leave_zone')))
            if leave is not None:
                page = Page(PAGE_SELECT) if leave[1] == '深境区' else Page(PAGE_OTHER_ZONE, zone=leave[1])
        logger.debug(f'tower page {page} title={title!r}')
        return page

    def wait_page(self, predicate, time_out=8.0, post_action=None):
        """等到 predicate(page) 成立, 返回那个 page; 超时返回 None。"""
        deadline = time.time() + time_out
        while time.time() < deadline:
            page = self.read_page()
            if predicate(page):
                return page
            if post_action is not None:
                post_action()
            self.sleep(0.4)
        return None

    # ---------------- 进深境区 ----------------

    def go_to_tower_select(self):
        """从大世界、索拉指南或深塔里任何一页走到深境区选塔页。"""
        unknown = 0
        for _ in range(12):
            page = self.read_page()
            if page.kind == PAGE_SELECT:
                return
            if page.kind == PAGE_OTHER_ZONE and not page.tower:
                self.leave_other_zone(page.zone)
            elif page.kind in (PAGE_FORMATION, PAGE_FLOORS, PAGE_OTHER_ZONE):
                self.send_key('esc', after_sleep=1.5)
            elif page.kind == PAGE_PERIODIC:
                self.enter_deep_zone_from_book()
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
        raise RuntimeError('走不到深境区选塔页, 请从大世界开始')

    def leave_other_zone(self, zone):
        """在别的区(稳定/实验/超载区)的选塔页: 点左下「离开…区」回大世界。"""
        self.log_info(f'现在在{zone}, 先离开')
        if leave := self.ocr(*LEAVE_ZONE_BOX, match=LEAVE_TEXT, name='tower_leave_zone'):
            self.click_box(leave[0], after_sleep=2)
        self.wait_until(self.in_team_and_world, time_out=60, post_action=self.click_skip_dialog_confirm)

    def open_book_periodic(self):
        self.info_set(self.name, '打开索拉指南')  # 自动矩阵也借这一段
        self.ensure_main(esc=True, time_out=30)
        book_key = self.key_config.get('Guidebook Key', self.key_config.get('索拉指南', 'f2'))
        self.send_key(book_key, after_sleep=2.5)
        if self.in_team_and_world():
            # 和 openF2Book 一样: 按键没开就点右上角菜单里的索拉指南
            self.send_key_down('alt')
            self.sleep(0.05)
            self.click_relative(0.77, 0.05)
            self.sleep(0.02)
            self.send_key_up('alt')
            self.sleep(2.5)
        if self.wait_page(lambda page: page.kind != PAGE_WORLD, time_out=6) is None:
            raise RuntimeError(f'按 {book_key} 没打开索拉指南')
        self.sleep(1)  # 指南打开有一段动画, 动画里点页签不一定算
        # 挨个点页签, 点完看标题; 点一遍没找到再来一遍(12-08 用户第一次启动时第一下没点上, 一圈下来停在漂泊日志)
        for y in BOOK_TAB_YS * 2:
            if self.read_page().kind == PAGE_PERIODIC:
                return
            self.click_relative(BOOK_TAB_X, y, after_sleep=1.5)
        if self.read_page().kind != PAGE_PERIODIC:
            self.capture('book_no_periodic')
            raise RuntimeError('索拉指南里没找到周期挑战')

    def enter_deep_zone_from_book(self):
        self.info_set('自动深塔', '进深境区')
        if entry := self.ocr(*BOOK_LIST_BOX, match=TOWER_BOOK_TEXT, name='tower_book_list'):
            self.click_box(entry[0], after_sleep=1.5)
        go = self.find_deep_zone_go()
        if go is None:
            self.capture('book_no_go')
            raise RuntimeError('周期挑战页没找到深境区的「前往」')
        self.click_box(go, after_sleep=2)
        if self.wait_page(lambda page: page.kind == PAGE_SELECT, time_out=60) is None:
            self.capture('zone_not_loaded')
            raise RuntimeError('点了前往, 60 秒没进深境区')

    def find_deep_zone_go(self):
        """右边各区卡片里深境区那张的「前往」: 每个前往归给它上方最近的区名。"""
        texts = self.ocr(*BOOK_PANEL_BOX, name='tower_book_panel') or []
        titles = [text for text in texts if ZONE_TITLE_TEXT.match(text.name)]
        buttons = [text for text in texts if GO_TEXT.match(text.name)]
        best = None
        for button in buttons:
            above = [title for title in titles if title.y <= button.y + button.height]
            if not above:
                continue
            nearest = max(above, key=lambda title: title.y)
            if DEEP_ZONE_TEXT.match(nearest.name) and (best is None or button.y < best.y):
                best = button
        if best is None and buttons:
            # 区名没读到: 深境区是周期挑战, 排最上面
            best = min(buttons, key=lambda button: button.y)
            logger.info(f'tower: zone titles not read ({[t.name for t in titles]}), use the top 前往')
        return best

    # ---------------- 选塔、选层 ----------------

    def tower_full(self, tower):
        """选塔页这座塔旁边是不是「12/12」。读不到当没满。"""
        if self.read_page().kind != PAGE_SELECT:
            return False
        labels = self.ocr(*TOWER_LABEL_BOX, match=TOWER_NAME_TEXT, name='tower_labels') or []
        counts = [text for text in (self.ocr(*TOWER_COUNT_BOX, name='tower_counts') or [])
                  if COUNT_TEXT.search(text.name)]
        label = next((text for text in labels if TOWER_WORDS[tower] in text.name), None)
        if label is None or not counts:
            return False
        # 数字在塔身右边, 归给左边最近的塔名
        center = label.x + label.width / 2
        count = min(counts, key=lambda text: abs((text.x - center) - 0.07 * self.width))
        match = COUNT_TEXT.search(count.name)
        got, total = int(match[1]), int(match[2])
        self.log_info(f'{TOWER_LABELS[tower]} 印记 {got}/{total}')
        return total > 0 and got >= total

    def enter_tower(self, tower):
        self.info_set('自动深塔', f'进{TOWER_LABELS[tower]}')
        for _ in range(3):
            labels = self.ocr(*TOWER_LABEL_BOX, match=TOWER_NAME_TEXT, name='tower_labels') or []
            label = next((text for text in labels if TOWER_WORDS[tower] in text.name), None)
            x = (label.x + label.width / 2) / self.width if label is not None else TOWER_FALLBACK_X[tower]
            self.click_relative(x, TOWER_CLICK_Y, after_sleep=1.5)
            if self.wait_page(lambda page: page.kind == PAGE_FLOORS and page.tower == tower, time_out=6):
                return True
            page = self.read_page()
            if page.kind == PAGE_FLOORS:
                self.send_key('esc', after_sleep=1.5)  # 进错塔了
        self.capture(f'enter_{tower}_failed')
        return False

    def floor_full(self, floor):
        """层列表这一层的三个印记是不是都亮着。"""
        frame = self.next_frame()
        height, width = frame.shape[:2]
        y = FLOOR_ROW_YS[floor]
        lit = []
        for x in MARK_XS:
            x1, x2 = int((x - MARK_HALF[0]) * width), int((x + MARK_HALF[0]) * width)
            y1, y2 = int((y - MARK_HALF[1]) * height), int((y + MARK_HALF[1]) * height)
            gray = cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
            lit.append(float((gray > 200).mean()) if gray.size else 0.0)
        logger.info(f'tower floor {floor} marks {[round(value, 3) for value in lit]}')
        return all(value >= MARK_LIT for value in lit)

    def open_formation(self, job):
        """在层列表点这一层 → 挑战开始 → 等到这一层的编队页。满印记跳过时返回 False(已记结果)。"""
        for attempt in range(3):
            page = self.read_page()
            if page.kind == PAGE_FORMATION and (page.tower, page.floor) == (job.tower, job.floor):
                return True
            if page.kind == PAGE_FORMATION:
                self.send_key('esc', after_sleep=1.5)
                continue
            if page.kind != PAGE_FLOORS or page.tower != job.tower:
                if not self.back_to_floors(job.tower):
                    self.record(job, '失败', '回不到层列表')
                    return False
            self.click_relative(FLOOR_CLICK_X, FLOOR_ROW_YS[job.floor], after_sleep=1.0)
            if attempt == 0 and not self.config.get(self.CONFIG_FULL) and self.floor_full(job.floor):
                self.record(job, '跳过', '三个印记都拿了')
                return False
            if not self.click_start(FLOORS_START_TEXT, FLOORS_START_FALLBACK, PAGE_FLOORS):
                continue
            page = self.wait_page(lambda item: item.kind == PAGE_FORMATION, time_out=6)
            if page is not None and (page.tower, page.floor) == (job.tower, job.floor):
                return True
            if page is not None:
                self.log_info(f'点 {job.label} 进到了 {TOWER_LABELS.get(page.tower)} {page.floor} 层, 退回重点')
        self.capture(f'{job.tower}{job.floor}_no_formation')
        self.record(job, '失败', '进不了编队页')
        return False

    def back_to_floors(self, tower):
        """从编队页/结算后回到这座塔的层列表。"""
        for _ in range(4):
            page = self.read_page()
            if page.kind == PAGE_FLOORS and page.tower == tower:
                return True
            if page.kind == PAGE_SELECT:
                return self.enter_tower(tower)
            if page.kind == PAGE_WORLD:
                self.go_to_tower_select()
                return self.enter_tower(tower)
            self.send_key('esc', after_sleep=1.5)
        return False

    def back_to_select(self):
        for _ in range(4):
            page = self.read_page()
            if page.kind == PAGE_SELECT:
                return True
            if page.kind == PAGE_WORLD:
                self.go_to_tower_select()
                return True
            self.send_key('esc', after_sleep=1.5)
        return False

    def click_start(self, text, fallback, page_kind):
        """右下「挑战开始」(层列表)/「开启挑战」(编队页)。先确认还在那一页: 层列表的按钮和编队页的
        「开启挑战」在同一个位置, 页面没认对就点, 可能直接开打。"""
        if self.read_page().kind != page_kind:
            return False
        buttons = self.ocr(*START_BOX, match=text, name='tower_start')
        if buttons:
            self.click_box(buttons[0], after_sleep=1.5)
        else:
            self.click_relative(*fallback, after_sleep=1.5)
        return True

    # ---------------- 编队 ----------------

    def set_formation(self, order, rover_form=None, max_clicks=10):
        """把编队改成 order(一二三号位)。每点一下都重读预览, 照实际状态决定下一下, 点错了也能改回来。
        rover_form: 队里有漂泊者时轴要的形态(认不出的卡按元素筛)。返回 (成没成, 没成的原因)。"""
        names = self.heads.all_names()
        missing = [name for name in order if not self.heads.has(name)]
        if missing:
            return False, '没有这些角色的头像素材: ' + '、'.join(missing)
        stuck = {}
        for _ in range(max_clicks):
            current = preview_names(read_preview(self.next_frame(), names, self.heads, self.preview_centers))
            if current == tuple(order):
                self.log_info('编队好了: ' + ' / '.join(member_zh(name) for name in order))
                return True, ''
            remove, add = plan_team_changes(current, order)
            target, want_out = (remove[0], True) if remove else (add[0], False)
            point = self.locate_card(target, want_out, current, names, rover_form)
            if point is None:
                continue  # 认不出的卡点出来就是他, 已经在队里了
            if isinstance(point, str):
                return False, point
            self.click(*point, after_sleep=0.8)
            after = preview_names(read_preview(self.next_frame(), names, self.heads, self.preview_centers))
            if after == current:
                stuck[target] = stuck.get(target, 0) + 1
                if stuck[target] >= 2:
                    return False, f'点{member_zh(target)}的卡没反应'
        return False, '编队没对上(预览认不出或点不动)'

    def locate_card(self, target, want_out, current, names, rover_form=None):
        """编队要点的那张卡: 返回点击点 (x, y); 已经靠「点认不出的卡」编进去了返回 None; 点不了返回原因。"""
        hit, _frame = self.find_card_scrolling(target, names)
        if hit is not None:
            if not want_out and hit.insufficient:
                return f'{member_zh(target)}疲劳不够'
            if want_out != hit.selected:
                # 预览说在队里但卡没金框(或反过来): 认岔了, 点完重读预览会纠正
                logger.info(f'tower formation: {target} selected={hit.selected} but want_out={want_out}')
            logger.info(f'tower formation: {current} -> click {target} ({"out" if want_out else "in"}) '
                        f'at ({hit.x:.0f},{hit.y:.0f}) score {hit.score:.2f}')
            return hit.x, hit.y
        if want_out:
            # 穿着素材里没有的皮肤, 列表卡面认不出(预览里还是默认头像, 认得出): 按号码牌找他那张金框卡
            slot = current.index(target)
            point = self.find_selected_by_slot(slot, current)
            if point is not None:
                logger.info(f'tower formation: {current} -> click badge {slot + 1} to take out {target}')
                return point
            return f'角色列表里没找到{member_zh(target)}'
        if self.probe_unknown_cards(target, current, names, rover_form):
            return None
        return f'角色列表里没找到{member_zh(target)}(没有这个角色, 或者疲劳不够)'

    def target_element(self, target, rover_form=None):
        """找认不出的卡时按元素筛: 漂泊者看轴要的形态, 别人看框架登记的元素; 不知道 None(不筛)。"""
        if target == ROVER:
            return rover_form
        info = char_info(target)
        return info.element if info is not None else None

    def probe_unknown_cards(self, target, current, names, rover_form=None):
        """target 用默认头像和皮肤素材都没找到(穿着素材里没有的新皮肤): 把列表里认不出的、同元素的卡挨个点一下,
        看预览新进来的是谁(预览圆圈里一直是默认头像)。是他就留着; 不是就再点一下拿掉。
        点出来是谁的卡面存成学到的卡面, 下次直接认。返回 target 编进去没有。"""
        if None not in current:
            return False
        slot = current.index(None)  # 点没选的卡填最前面的空位
        element = self.target_element(target, rover_form)
        self.log_info(f'列表里认不出{member_zh(target)}, 挨个点认不出的卡看看(可能穿了新皮肤)')
        self.scroll_list_to_top()
        tried = 0
        for _ in range(LIST_MAX_PAGES):
            frame = self.next_frame()
            for card in unknown_cards(frame, names, self.heads, element, self.card_check, self.list_layout):
                if tried >= PROBE_MAX:
                    return False
                tried += 1
                outcome = self.probe_card(frame, card, slot, current, target, names)
                if outcome == 'hit':
                    return True
                if outcome == 'mess':
                    return False  # 没还原成原来的队: 交给 set_formation 重读预览(这层多半就算失败)
            if not self.page_list_down(self.next_frame()):
                break
        return False

    def probe_card(self, frame, card, slot, current, target, names):
        """点一张认不出的卡: 'hit' 进来的是 target(留着); 'miss' 是别人, 已拿掉; 'none' 点了没反应; 'mess' 没还原。"""
        k = self.width / REF_WIDTH
        column_x, top = card.card_left / k, card.card_top / k
        crop = card_crop(frame, card, self.list_layout)
        self.click(card.x, card.y, after_sleep=0.8)
        after_frame = self.next_frame()
        preview = read_preview(after_frame, names, self.heads, self.preview_centers)
        after = preview_names(preview)
        added = preview[slot]
        if after == tuple(current) and not is_selected_card(after_frame, column_x, top, self.list_layout):
            logger.info(f'tower probe: card at ({card.x:.0f},{card.y:.0f}) did nothing (best {card.name} {card.score:.2f})')
            return 'none'
        if added is not None and added.score >= PROBE_LEARN_SCORE and added.margin >= PROBE_LEARN_MARGIN:
            if self.heads.learn(added.name, crop):
                self.log_info(f'记下了{member_zh(added.name)}现在的卡面(列表里认不出的皮肤)')
        if added is not None and added.name == target:
            logger.info(f'tower probe: card at ({card.x:.0f},{card.y:.0f}) is {target}')
            return 'hit'
        logger.info(f'tower probe: card at ({card.x:.0f},{card.y:.0f}) is {added.name if added else "?"}, take it out')
        self.click(card.x, card.y, after_sleep=0.8)
        back = preview_names(read_preview(self.next_frame(), names, self.heads, self.preview_centers))
        return 'miss' if back == tuple(current) else 'mess'

    def find_selected_by_slot(self, slot, current=None):
        """队里 slot 号位(0~2)那张金框卡的点击点, 看右上角号码牌; 先看这屏, 再回到顶往下翻。找不到 None。
        current = 预览里现在的队(深塔用不着; 海墟的牌子写的是队伍「I」「II」, 按金框卡的先后认号位)。"""
        for page in range(LIST_MAX_PAGES + 1):
            frame = self.next_frame()
            for column_x, top in selected_cards(frame):
                if self.read_badge(frame, column_x, top) == slot + 1:
                    return card_click_point(frame, column_x, top)
            if page == 0:
                self.scroll_list_to_top()
                continue
            if not self.page_list_down(frame):
                break
        return None

    def read_badge(self, frame, column_x, top):
        """金框卡右上角号码牌上的数字(1~3): 那一小块放大三倍单独读(1080p 下整块读常漏掉细的「1」)。读不出 None。"""
        k = self.width / REF_WIDTH
        x1, y1, x2, y2 = (int(round(value * k)) for value in badge_box(column_x, top))
        crop = frame[max(0, y1):max(0, y2), max(0, x1):max(0, x2)]
        if crop.size == 0:
            return None
        big = cv2.resize(crop, None, fx=3 / k, fy=3 / k, interpolation=cv2.INTER_CUBIC)
        padded = cv2.copyMakeBorder(big, 30, 30, 30, 30, cv2.BORDER_CONSTANT, value=(0, 0, 0))
        digits = self.ocr(frame=padded, match=BADGE_TEXT, name='tower_badge')
        return int(BADGE_TEXT.match(digits[0].name)[1]) if digits else None

    def find_card_scrolling(self, target, names):
        """角色列表里找 target: 先看当前这屏, 没有就回到顶一页页往下翻。返回 (卡 或 None, 找到它的那帧)。"""
        frame = self.next_frame()
        hit = find_card(frame, target, names, self.heads, self.card_check, self.list_layout)
        if hit is not None:
            return hit, frame
        self.scroll_list_to_top()
        frame = self.next_frame()
        for _ in range(LIST_MAX_PAGES):
            hit = find_card(frame, target, names, self.heads, self.card_check, self.list_layout)
            if hit is not None:
                return hit, frame
            if not self.page_list_down(frame):
                break  # 到底了
            frame = self.next_frame()
        return None, frame

    def check_rover_form(self, job):
        """队里有漂泊者: 列表里他那张卡的元素图标就是他现在的形态, 和轴要的不一样就不打这层。
        形态只能在共鸣者界面切(编队页的模态切换面板里漂泊者是「无法切换」)。"""
        form = job.pick.entry.rover_form
        if ROVER not in job.order or form is None:
            return True, ''
        hit, frame = self.find_card_scrolling(ROVER, self.heads.all_names())
        if hit is None:
            return False, '角色列表里没找到漂泊者'
        current = card_element(frame, hit)
        if current is None:
            self.log_info('没认出漂泊者现在的形态, 照编')
            return True, ''
        if current != form:
            now = ROVER_FORM_ZH.get(current) or ELEMENT_ZH.get(current, str(current))
            return False, f'漂泊者现在是{now}, 这层的轴要{ROVER_FORM_ZH.get(form, form)}(先在共鸣者界面切形态)'
        return True, ''

    def set_modes(self, job):
        """双模态角色切到轴要的模态: 编队页 ✦ 按钮打开「共鸣模态临时切换」, 点另一个模态图标。说明没写模态的不切。"""
        modes = job.pick.entry.char_modes or {}
        wanted = [(slot, name, modes[name]) for slot, name in enumerate(job.order) if name in modes]
        if not wanted:
            return True, ''
        self.click_ref(*MODE_BUTTON, after_sleep=1.2)
        if not self.wait_ocr(*self.ref_box(MODE_TITLE_BOX), match=MODE_TITLE_TEXT, time_out=4, name='tower_mode_title'):
            return False, '没打开共鸣模态切换面板'
        try:
            for slot, name, mode in wanted:
                for attempt in range(3):
                    current = self.read_mode(slot, DUAL_MODES.get(name, (mode,)))
                    if current == mode:
                        self.log_info(f'{member_zh(name)}用{mode}模态')
                        break
                    side = mode_selected_side(self.next_frame(), slot)
                    target = 1 - side if side is not None else attempt % 2
                    logger.info(f'tower mode: {name} slot {slot} is {current} side {side}, click side {target}')
                    self.click_ref(*mode_icon_point(slot, target), after_sleep=1.0)
                else:
                    return False, f'{member_zh(name)}没切到{mode}模态'
        finally:
            self.send_key('esc', after_sleep=1.2)
            if self.read_page().kind != PAGE_FORMATION:
                self.send_key('esc', after_sleep=1.2)
        return True, ''

    def read_mode(self, slot, choices):
        text = _join(self.ocr(*self.ref_box(mode_label_box(slot)), name='tower_mode_label'))
        return parse_mode_label(text, choices)

    def ref_box(self, box):
        """2560x1440 下量的框 -> 相对坐标(ocr 用)。"""
        x1, y1, x2, y2 = box
        height = REF_WIDTH * 9 / 16
        return x1 / REF_WIDTH, y1 / height, x2 / REF_WIDTH, y2 / height

    def click_ref(self, x, y, after_sleep=0.0):
        self.click_relative(x / REF_WIDTH, y / (REF_WIDTH * 9 / 16), after_sleep=after_sleep)

    def list_bar(self, frame):
        """角色列表滚动条滑块的 (上沿, 下沿)(2560 下); 认不出 None。"""
        return list_scrollbar(frame, self.scrollbar_thumb_xs, self.scrollbar_span, self.scrollbar_track_xs)

    def scroll_list_to_top(self):
        """角色列表回到顶: 点滚动条最上头。认不出滚动条、或者点了滑块没回到顶, 退回滚轮(滚到不动为止)。"""
        frame = self.next_frame()
        bar = self.list_bar(frame)
        span = self.scrollbar_span
        if bar is not None:
            if bar[0] <= span[0] + SCROLLBAR_END_SLACK:
                return
            self.click_ref(self.scrollbar_x, span[0] + 1, after_sleep=LIST_SETTLE)
            frame = self.next_frame()
            bar = self.list_bar(frame)
            if bar is not None and bar[0] <= span[0] + SCROLLBAR_END_SLACK:
                return
            logger.info(f'tower list: scrollbar click did not reach the top ({bar}), use the wheel')
        before = list_signature(frame, self.list_layout)
        for _ in range(6):
            self.wheel_list(LIST_TOP_NOTCHES)
            after = list_signature(self.next_frame(), self.list_layout)
            if same_list(before, after):
                return
            before = after

    def page_list_down(self, frame):
        """角色列表往下翻 0.6 屏: 点滑块下面的滚动条(认不出滚动条退回滚轮)。到底了、点了(滚了)没动返回 False。"""
        bar = self.list_bar(frame)
        if bar is None:
            before = list_signature(frame, self.list_layout)
            self.wheel_list(-LIST_PAGE_NOTCHES)
            return not same_list(before, list_signature(self.next_frame(), self.list_layout))
        target = scrollbar_page_down(bar, self.scrollbar_span)
        if target is None:
            return False  # 滑块到底了
        self.click_ref(self.scrollbar_x, target, after_sleep=LIST_SETTLE)
        after = self.list_bar(self.next_frame())
        return after is not None and after[1] > bar[1] + 1

    def wheel_list(self, notches, settle=0.6):
        """在角色列表上滚轮(正数往上), 认不出滚动条时才用。后台 PostMessage 时 WM_MOUSEWHEEL 要带屏幕坐标、
        一格一条消息, 游戏才滚(框架的 scroll 带的是客户区坐标, 这个列表不认); 游戏按真实鼠标位置找该滚的控件,
        鼠标不在列表上可能滚不动。"""
        self.wheel_at(self.list_scroll_point, notches, settle)

    def wheel_at(self, point, notches, settle=0.6):
        """在 point(2560 下)滚轮 notches 格(正数往上); 后台时一格一条带屏幕坐标的 WM_MOUSEWHEEL。"""
        k = self.width / 2560
        x, y = int(point[0] * k), int(point[1] * k)
        step = 1 if notches > 0 else -1
        interaction = self.executor.interaction
        if isinstance(interaction, PostMessageInteraction):
            client = interaction.update_mouse_pos(x, y)
            interaction.post(win32con.WM_MOUSEMOVE, 0, client)
            screen_x, screen_y = win32gui.ClientToScreen(interaction.hwnd, interaction.mouse_pos)
            position = win32api.MAKELONG(screen_x & 0xFFFF, screen_y & 0xFFFF)
            delta = win32api.MAKELONG(0, (win32con.WHEEL_DELTA * step) & 0xFFFF)
            for _ in range(abs(notches)):
                interaction.post(win32con.WM_MOUSEWHEEL, delta, position)
                time.sleep(WHEEL_INTERVAL)
        else:
            for _ in range(abs(notches)):
                interaction.scroll(x, y, step)
                time.sleep(WHEEL_INTERVAL)
        self.sleep(settle)

    # ---------------- 场内 ----------------

    def dismiss_arena_details(self):
        """进场后可能弹的角色介绍(战斗特色)和环境特性说明。"""
        if self.dismiss_abyss_character_info():
            return True
        if self.ocr(0.02, 0.25, 0.35, 0.4, match=re.compile(r'^\s*(?:环境特性|環境特性)\s*$'), name='abyss_env'):
            self.send_key('esc', after_sleep=0.8)
            return True
        return False

    def find_start_marker(self):
        self.dismiss_arena_details()
        return self.find_abyss_start_marker()

    def fight_once(self, job):
        """从点了开启挑战/重新挑战开始: 等进场 → 走到开战标记 → 按 F → 打 → 认结果。"""
        self.reset_combat_state(f'tower {job.label}')
        if not self.wait_until(self.find_start_marker, time_out=60):
            self.capture(f'{job.tower}{job.floor}_no_marker')
            return '没进场或没找到开战标记'
        if not self.walk_to_box(self.find_start_marker, end_condition=self.find_f_with_text, time_out=30):
            return '走不到开战标记'
        if not self.load_chars():
            return '认不出场上的队伍'
        loaded = tuple(char.__class__.__name__ for char in self.chars if char is not None)
        self.log_info(f'{job.label} 开打: ' + ', '.join(loaded))
        self.send_key('f')
        note_program_f_press(self)
        self.force_abyss_combat()
        self.combat_loop()
        return self.wait_result()

    def combat_loop(self):
        deadline = time.monotonic() + COMBAT_TIME_OUT
        rounds = 0
        while time.monotonic() < deadline and rounds < 20:
            rounds += 1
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
                logger.info(f'tower combat out of combat: {e}')
            # 计时还在走(换波、一时没锁到怪、有人倒下)就接着打
            if self.in_team()[0] and (self.get_abyss_remaining_time(force=True) or 0) > 0:
                self.force_abyss_combat()
                continue
            break
        self.combat_end()

    def wait_result(self, time_out=40):
        deadline = time.time() + time_out
        while time.time() < deadline:
            self.next_frame()
            result = read_result(_join(self.ocr(*RESULT_TEXT_BOX, name='tower_result')))
            if result is not None:
                return result
            self.sleep(0.5)
        self.capture('no_result')
        return '没认出结算'

    def finish_success(self, job):
        """挑战成功: 点「返回深塔」回层列表。右边的「继续挑战」(直接去下一层)、「再次挑战」不点:
        下一层要先换成那层的队, 照常从层列表进编队页。"""
        if not self.click_result_return(time_out=10):
            self.capture(f'{job.tower}{job.floor}_no_return')
        self.after_result(job)

    def click_result_return(self, time_out=8):
        """结算页左下「返回深塔」(老版本是「确认成绩」)。字没认到、但结算标题还在时点它的位置。返回点没点。"""
        button = self.wait_ocr(*RESULT_BUTTON_BOX, match=RETURN_TEXT, time_out=time_out, name='tower_return')
        if button:
            self.click_box(button[0], after_sleep=2)
            return True
        if read_result(_join(self.ocr(*RESULT_TEXT_BOX, name='tower_result'))) is not None:
            logger.info('tower: result screen but no 返回深塔 text, click its position')
            self.click_relative(*RESULT_RETURN_POINT, after_sleep=2)
            return True
        return False

    def after_result(self, job):
        """点了返回深塔(或离开了场内)以后: 处理可能的确认框, 等回到深塔的页面, 再回这座塔的层列表。"""
        self.handle_overwrite_dialog()
        page = self.wait_page(lambda item: item.kind in (PAGE_FLOORS, PAGE_FORMATION, PAGE_SELECT, PAGE_WORLD),
                              time_out=30, post_action=self.handle_result_dialogs)
        if page is None:
            self.capture(f'{job.tower}{job.floor}_unknown_after_result')
        self.back_to_floors(job.tower)

    def handle_result_dialogs(self):
        """离开结算/场内时可能弹的框: 问覆不覆盖照字判断; 问确不确定离开就确定(本来就要走)。"""
        if self.handle_overwrite_dialog():
            return True
        texts = self.ocr(*DIALOG_BOX, name='tower_dialog') or []
        if not LEAVE_DIALOG_TEXT.search(_join(texts)):
            return False
        button = next((item for item in texts if CONFIRM_TEXT.match(item.name)), None)
        if button is None:
            return False
        self.log_info(f'确认离开: {_join(texts)}')
        self.click_box(button, after_sleep=1.5)
        return True

    def handle_overwrite_dialog(self):
        texts = self.ocr(*DIALOG_BOX, name='tower_dialog') or []
        text = _join(texts)
        if not OVERWRITE_TEXT.search(text):
            return False
        self.capture('overwrite_dialog')
        worse = bool(WORSE_TEXT.search(text))
        wanted = CANCEL_TEXT if worse else CONFIRM_TEXT
        button = next((item for item in texts if wanted.match(item.name)), None)
        self.log_info(f'结算问是否覆盖: {text} -> {"不覆盖" if worse else "覆盖"}')
        if button is not None:
            self.click_box(button, after_sleep=1.5)
        elif worse:
            self.send_key('esc', after_sleep=1.5)
        else:
            self.send_key('esc', after_sleep=1.5)  # 认不出按钮: 宁可不覆盖
        return True

    def click_retry(self):
        """打输了: 结算页右下「再次挑战」。旁边「调整阵容」开关关着就是原队直接重开; 开着会先进编队页, 队没变, 直接开打。"""
        button = self.wait_ocr(*RESULT_BUTTON_BOX, match=RETRY_TEXT, time_out=5, name='tower_retry')
        if not button:
            return False
        self.click_box(button[0], after_sleep=1.5)
        self.handle_result_dialogs()
        page = self.wait_page(lambda item: item.kind in (PAGE_FORMATION, PAGE_WORLD), time_out=6)
        if page is not None and page.kind == PAGE_FORMATION:
            self.log_info('再次挑战进了编队页(「调整阵容」开着), 原队开打')
            return self.click_start(FORMATION_START_TEXT, FORMATION_START_FALLBACK, PAGE_FORMATION)
        return True

    def leave_after_failure(self, job):
        """这层不打了: 在结算页就点「返回深塔」; 还在场内(没进场就卡住、走不到开战点)就 esc 菜单里点「返回」。"""
        if not self.click_result_return(time_out=3) and self.read_page().kind == PAGE_WORLD:
            self.leave_arena()
        self.after_result(job)

    def leave_arena(self):
        """场内 esc 出菜单, 点「返回」(清掉这次进度、结束挑战), 有确认框就确认。没找到「返回」就关掉菜单, 返回 False。"""
        self.send_key('esc', after_sleep=1.5)
        button = self.wait_ocr(*PAUSE_MENU_BOX, match=EXIT_TEXT, time_out=4, name='tower_pause_return')
        if not button:
            self.capture('unknown_pause_menu')
            self.send_key('esc', after_sleep=1.0)
            return False
        self.log_info('离开场内(esc 菜单里点返回)')
        self.click_box(button[0], after_sleep=1.5)
        self.handle_result_dialogs()
        return True

    # ---------------- 记录 ----------------

    def record(self, job, status, reason=''):
        self.results.append((job.label, job.team_label, status, reason))
        line = f'{job.label} {status}' + (f': {reason}' if reason else '')
        self.log_info(line)
        self.info_set(job.label, f'{status} {reason}'.strip())

    def report(self):
        if not self.results:
            return
        done = sum(1 for _label, _team, status, _reason in self.results if status in ('成功', '编好了'))
        summary = f'自动深塔结束: {done}/{len(self.results)} 层'
        self.info_set('自动深塔', summary)
        save_last_run(MODE_TOWER, self.results, self.planned, bool(self.config.get(self.CONFIG_REHEARSAL)))
        self.log_info(summary + '\n' + '\n'.join(
            f'  {label} {team} {status} {reason}'.rstrip() for label, team, status, reason in self.results),
            notify=True)

    def capture(self, tag):
        """存一张当前画面(打开「存过程截图」才存; 认不出的画面总是存)。"""
        always = tag.startswith(('unknown', 'book_', 'zone_', 'no_')) or tag.endswith(('_failed', 'no_marker'))
        if not (self.config.get(self.CONFIG_SHOTS) or always):
            return None
        frame = self.frame
        if frame is None:
            return None
        try:
            os.makedirs(CAPTURE_FOLDER, exist_ok=True)
            stamp = time.strftime('%Y%m%d_%H%M%S')
            path = os.path.join(CAPTURE_FOLDER, f'{stamp}_{tag}.png')
            ok, data = cv2.imencode('.png', frame)
            if ok:
                data.tofile(path)
                logger.info(f'tower capture {path}')
                return path
        except Exception as e:  # noqa: BLE001 截图失败不影响打本
            logger.warning(f'tower capture failed: {e}')
        return None
