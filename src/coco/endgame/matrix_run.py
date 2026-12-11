"""自动矩阵(终焉矩阵)的纯逻辑: 认页面、读编队页 / 结算页的字、按剩余疲劳和怪的抗性当场挑队。
游戏操作在 src/task/MatrixTask.py; 这里不碰游戏, 能单测。

界面(12-09 用户截图 + 实机, 奇点扩张; 稳态协议还没看到, 按同一套页面处理):
  索拉指南 · 周期挑战「终焉矩阵」: 右边 稳态协议 / 奇点扩张 各有一个「前往」
  → 矩阵主页: 标题「终焉矩阵」+ 子模式名, 中间各队的记录(滚到最后、选中下一个空队), 右下「重置全部」(清记录, 不点)
    「开始挑战」; 打满了的模式是「重新挑战」(也清记录, 不点)
  → 编队页: 标题同上; 右边怪的名字和「热熔抗性」, 下面队号「01」、三个圆圈头像、增幅回路方块, 右下「⚡1 前往」
  → 点圆圈 → 角色编队页: 标题「角色编队」, 左边角色卡(右下「⚡1」「⚡2」是剩余疲劳, 底下「Lv. 90」是自己练到几级),
    疲劳用光的卡灰着、写红色「⚡0」, 排在列表最后; 点一下卡进队(金框 + 号码), 再点一下拿掉; 右下「确定」。
    列表上面三个页签「角色选择」「预设编队」「模板角色」: 模板角色是同一批人的 90 级模板版(继承原角色的共鸣链),
    和原角色共用疲劳; 没练的、不常用的可以从这里选(只有矩阵有)
  → 点方块 → 增幅回路页: 标题「增幅回路」, 四张卡每期不同(卡名在卡中间那条灰底上), 右下「确认」;
    每队选哪张见 matrix_buffs.py
  → 前往 → 场内打 → 结算页: 左边 队伍得分 / 当前总积分 / 挑战进度「第4轮（1/5）」, 下面「重新挑战」「返回」「下一队伍」
  → 下一队伍 → 下一队的编队页

挑队: 和配队表同一套打分(planner.candidate_pools)。用户在配队表里指定了这一队的就用指定的; 稳态协议先在配队表排好的
3 队里挑; 其余用现在还能上的人照配队表同一套排一遍(planner.auto_teams: 尽量多出队, 凑不齐一套的凑数; 定了还打几队的
只排这么多支最强的), 按出场顺序挑排在最前的那队: 奇点扩张命座低的先上垫分、高命座的放后面(planner.matrix_order),
稳态协议强的先上(强队一队就能全通)。
怪抗某个属性时, 能避开就避开主C是这个属性的队。
抗性不按期写死: 每队编队前读编队页右上怪名那块(12-09 实机读到「Lv.120 飞廉之猩气动抗性」), 每期每只怪都照读到的;
没写「X抗性」的(比如每轮最后的宝箱怪)当不抗, 直接按分数挑; 读不出也当不抗(日志 matrix team page 里有原文)。
自己的等级低于设定的人: 默认上场时从「模板角色」里选; 设成不上场就当列表里没有他。用户另外点名的人也从模板里选。
"""
import re
from dataclasses import dataclass

from src.coco.endgame.axis_catalog import MODE_MATRIX
from src.coco.endgame.characters import ELEMENT_ZH, ROVER, match_member, team_zh
from src.coco.endgame.planner import (
    MATRIX_LABELS, MATRIX_SINGULARITY, MATRIX_STABLE, MISSING_PICK, NATIVE_PICK, auto_teams, fill_teams, matrix_order,
    slot_id, team_element,
)
# 大世界 / 场内(有队伍 HUD)、索拉指南 · 周期挑战、认不出: 和深塔同一套(打开索拉指南那段两个任务共用)
from src.coco.endgame.tower_run import PAGE_PERIODIC, PAGE_UNKNOWN, PAGE_WORLD  # noqa: F401

PAGE_MAIN = 'main'  # 矩阵主页(各队记录)
PAGE_TEAM = 'team'  # 某一队的编队页(圆圈头像、前往)
PAGE_LIST = 'list'  # 角色编队(选人)
PAGE_BUFF = 'buff'  # 增幅回路
PAGE_RESULT = 'result'  # 一队打完的结算
PAGE_DIALOG = 'dialog'  # 「提示」确认框
PAGE_MATRIX = 'matrix'  # 标题是终焉矩阵, 但认不出是哪一页

MATRIX_TITLE_RE = re.compile(r'终焉矩阵|終焉矩陣|终焉矩陣')
LIST_TITLE_RE = re.compile(r'角色编队|角色編隊')
BUFF_TITLE_RE = re.compile(r'增幅回路')
PERIODIC_RE = re.compile(r'周期挑战|週期挑戰')
SUB_RES = {MATRIX_STABLE: re.compile(r'稳态|穩態'), MATRIX_SINGULARITY: re.compile(r'奇点|奇點')}
NEXT_RE = re.compile(r'下一队伍|下一隊伍')
RESET_ALL_RE = re.compile(r'重置全部')
GO_RE = re.compile(r'前往')
RETRY_RE = re.compile(r'重新挑战|重新挑戰')
RETURN_RE = re.compile(r'返回')
DIALOG_CONFIRM_RE = re.compile(r'确认|確認|确定|確定')
DIALOG_CANCEL_RE = re.compile(r'取消')

RESIST_RE = re.compile(r'(热熔|冷凝|导电|气动|衍射|湮灭)抗性')
ELEMENT_BY_ZH = {zh: element for element, zh in ELEMENT_ZH.items()}
ROUND_RE = re.compile(r'第\s*(\d{1,2})\s*轮')
MULTIPLIER_RE = re.compile(r'倍率\s*[:：]?\s*(\d+(?:\.\d+)?)')
TEAM_SCORE_RE = re.compile(r'队伍得分\D{0,4}(\d+)')
TOTAL_RE = re.compile(r'总积分\D{0,4}(\d+)')
PROGRESS_RE = re.compile(r'第\s*(\d{1,2})\s*轮\D{0,3}(\d{1,2})\s*/\s*(\d{1,2})')


def _clean(text):
    return str(text or '').replace(' ', '')


@dataclass(frozen=True)
class Page:
    kind: str
    sub: str = ''  # MATRIX_STABLE / MATRIX_SINGULARITY / '' (没认出)


def parse_sub(text):
    """标题里的子模式名 -> MATRIX_STABLE / MATRIX_SINGULARITY / ''。"""
    text = _clean(text)
    for sub, pattern in SUB_RES.items():
        if pattern.search(text):
            return sub
    return ''


def parse_page(title, bottom='', center=''):
    """title: 左上角标题那块的字; bottom: 下面一排按钮的字; center: 画面中间(确认框)的字。-> Page。

    确认框盖在矩阵页上面时标题读不出来, 先看中间有没有「取消」+「确认」。主页和结算页都有「重新挑战」:
    结算页有「下一队伍」或「返回」, 主页有「重置全部」。"""
    title, bottom, center = _clean(title), _clean(bottom), _clean(center)
    if DIALOG_CANCEL_RE.search(center) and DIALOG_CONFIRM_RE.search(center):
        return Page(PAGE_DIALOG)
    if LIST_TITLE_RE.search(title):
        return Page(PAGE_LIST)
    if BUFF_TITLE_RE.search(title):
        return Page(PAGE_BUFF)
    if MATRIX_TITLE_RE.search(title):
        sub = parse_sub(title)
        if NEXT_RE.search(bottom) or (RETURN_RE.search(bottom) and RETRY_RE.search(bottom)):
            return Page(PAGE_RESULT, sub)
        if RESET_ALL_RE.search(bottom):
            return Page(PAGE_MAIN, sub)
        if GO_RE.search(bottom):
            return Page(PAGE_TEAM, sub)
        if RETRY_RE.search(bottom):
            return Page(PAGE_MAIN, sub)
        return Page(PAGE_MATRIX, sub)
    if PERIODIC_RE.search(title):
        return Page(PAGE_PERIODIC)
    return Page(PAGE_UNKNOWN)


def parse_team_number(text):
    """编队页圆圈左边的队号「01」「13」(OCR 偶尔把 0 读成 O) -> int; 读不出 None。"""
    text = _clean(text).translate(str.maketrans({'O': '0', 'o': '0'}))
    match = re.search(r'\d{1,3}', text)
    if match is None:
        return None
    number = int(match[0])
    return number if number > 0 else None


def parse_resistances(text):
    """「热熔抗性」「气动抗性」 -> (Elements, …), 按出现顺序不重复。"""
    return tuple(dict.fromkeys(ELEMENT_BY_ZH[word] for word in RESIST_RE.findall(_clean(text))))


def resist_zh(resisted):
    return '、'.join(ELEMENT_ZH.get(element, str(element)) for element in resisted)


@dataclass(frozen=True)
class TeamInfo:
    """编队页上读到的: 队号、怪抗的属性、第几轮、得分倍率。"""
    number: int | None = None
    resisted: tuple = ()
    round: int | None = None
    multiplier: float | None = None


def parse_team_info(number_text, enemy_text, left_text=''):
    """number_text: 队号那一小块; enemy_text: 右边怪名字和抗性那块; left_text: 左边「第1轮 得分倍率:1.00」那块。"""
    left = _clean(left_text)
    round_match = ROUND_RE.search(left)
    multiplier = MULTIPLIER_RE.search(left)
    return TeamInfo(number=parse_team_number(number_text), resisted=parse_resistances(enemy_text),
                    round=int(round_match[1]) if round_match else None,
                    multiplier=float(multiplier[1]) if multiplier else None)


@dataclass(frozen=True)
class MatrixResult:
    """结算页左边: 这队得分、当前总积分、挑战进度(第几轮, 这轮打掉了几个 / 一共几个)。读不到的是 None。"""
    team_score: int | None = None
    total: int | None = None
    round: int | None = None
    beaten: int | None = None
    enemies: int | None = None

    def summary(self):
        parts = []
        if self.team_score is not None:
            parts.append(f'得分 {self.team_score}')
        if self.total is not None:
            parts.append(f'总积分 {self.total}')
        if self.round is not None:
            progress = f'第 {self.round} 轮'
            if self.beaten is not None and self.enemies:
                progress += f' {self.beaten}/{self.enemies}'
            parts.append(progress)
        return ', '.join(parts)


def parse_result(text):
    """结算页左边那块的字(「队伍得分6264当前总积分182814挑战进度第4轮（1/5）」) -> MatrixResult。"""
    text = _clean(text)
    team = TEAM_SCORE_RE.search(text)
    total = TOTAL_RE.search(text)
    progress = PROGRESS_RE.search(text)
    return MatrixResult(
        team_score=int(team[1]) if team else None,
        total=int(total[1]) if total else None,
        round=int(progress[1]) if progress else None,
        beaten=int(progress[2]) if progress else None,
        enemies=int(progress[3]) if progress else None,
    )


# ---------------- 挑队 ----------------

@dataclass
class MatrixJob:
    sub: str
    number: int  # 队号(编队页读到的; 读不到按这次第几队)
    candidate: object  # planner.Candidate
    manual: bool = False  # 用户在配队表里指定的
    native: bool = False  # 用户选了「原代码」, 队是程序在内置代码的队里挑的
    notes: tuple = ()

    @property
    def entry(self):
        return self.candidate.entry

    @property
    def order(self):
        """一二三号位的类名。"""
        return tuple(self.candidate.order or self.candidate.entry.members)

    @property
    def label(self):
        return f'{MATRIX_LABELS.get(self.sub, self.sub)} 第 {self.number} 队'

    @property
    def team_label(self):
        return team_zh(self.order, self.entry.rover_form, self.entry.char_modes)


def can_field(candidate, fatigue, banned=(), rover_form=None):
    """这队现在上得了吗: 每人还有疲劳(列表里没读到的人当还有 1 点), 没被划掉(列表里找不到),
    漂泊者现在的形态(读到了的话)是轴要的。"""
    for name in candidate.members:
        if name in banned or fatigue.get(name, 1) <= 0:
            return False
    form = candidate.entry.rover_form
    return not (ROVER in candidate.members and form is not None and rover_form is not None and form != rover_form)


def field_capacity(pools, fatigue, banned=()):
    """现在还能上的人 {类名: 还能上几次}: 矩阵勾了的人里列表上找得到、疲劳没用光的(没读到的当还有 1 点)。"""
    roster = pools.roster
    names = roster.owned_classes() if roster is not None else {
        name for candidate in pools.ranked for name in candidate.members}
    return {name: fatigue.get(name, 1) for name in names if name not in banned and fatigue.get(name, 1) > 0}


def teams_now(pools, fatigue, banned=(), rover_form=None, remaining=None, low_first=True):
    """用现在还能上的人照配队表同一套排(尽量多出队; remaining = 还要打几队, 给了就只排这么多支最强的),
    按出场顺序排(low_first: 奇点扩张 matrix_order 命座低的先上; 关着 = 稳态协议, 强的先上),
    后面再接上排剩下的能上的队(给避抗性换着挑, 强的在前)。
    没有角色库时(只在单测里)排不了队, 返回能上的队、强的在前。"""
    fieldable = [candidate for candidate in pools.ranked if can_field(candidate, fatigue, banned, rover_form)]
    if pools.roster is None:
        return fieldable
    planned = auto_teams(fieldable, field_capacity(pools, fatigue, banned), remaining, pools.roster, MODE_MATRIX,
                         pools.options, rover_form)
    if low_first:
        planned = matrix_order(planned)
    seen = {id(candidate) for candidate in planned}
    return planned + [candidate for candidate in fieldable if id(candidate) not in seen]


def fill_now(pools, fatigue, banned=(), rover_form=None):
    """剩下的人凑一队(凑数, 内置代码打); 没开按定位凑、或者凑不出三个人时空列表。"""
    options = pools.options
    if pools.roster is None or options is None or not options.allow_generic:
        return []
    return fill_teams(field_capacity(pools, fatigue, banned), pools.roster, MODE_MATRIX, options, 1, rover_form)


def _avoid(candidates, resisted):
    """按顺序挑第一支主C不是被抗属性的; 都被抗返回 None。"""
    return next((candidate for candidate in candidates
                 if team_element(candidate.members, candidate.entry.rover_form) not in resisted), None)


def choose_team(sub, number, pools, fatigue, resisted=(), banned=(), rover_form=None, preferred=(),
                avoid_resist=True, remaining=None):
    """这一队上谁。pools: planner.candidate_pools 的结果; fatigue: {类名: 剩余疲劳}; resisted: 怪抗的属性;
    banned: 列表里找不到的人; preferred: 先在这几队里挑(稳态协议配队表排好的 3 队, 按顺序);
    remaining: 算上这队还要打几队(定了队数、「最多打几队」时), 只在最强的这么多支里按出场顺序挑; None = 打到疲劳用完。
    出场顺序: 奇点扩张命座低的先上, 稳态协议强的先上。
    返回 (MatrixJob 或 None, 说明)。"""
    notes = []
    slot = slot_id((MODE_MATRIX, sub, number))
    wanted = pools.manual.get(slot)
    native = isinstance(wanted, str) and wanted == NATIVE_PICK
    picked_notes = tuple(pools.notes.get(slot, ()))  # 指定的轴没了改用这队分最高的、挑的人用不了
    if wanted is not None and not native:
        if can_field(wanted, fatigue, banned, rover_form):
            return MatrixJob(sub, number, wanted, manual=True, notes=picked_notes), picked_notes
        notes.append('指定的队上不了(有人疲劳用光、列表里找不到或漂泊者形态不对), 改成自动挑')
    elif slot in pools.manual and wanted is None:
        notes.extend(picked_notes or (MISSING_PICK,))
    if native:  # 和配队表一样只在内置标准队里挑(凑不出就空着)
        groups = [[candidate for candidate in pools.natives if can_field(candidate, fatigue, banned, rover_form)]]
    else:
        groups = [[candidate for candidate in preferred if can_field(candidate, fatigue, banned, rover_form)],
                  teams_now(pools, fatigue, banned, rover_form, remaining, low_first=sub != MATRIX_STABLE)]
    usable = next((group for group in groups if group), [])
    if not usable:
        notes.append('剩下的人凑不出内置代码的队' if native else '剩下的人凑不出队')
        return None, tuple(notes)
    choice = usable[0]
    if avoid_resist and resisted:
        better = _avoid(usable, resisted)
        if better is None and len(groups) > 1 and groups[0]:
            better = _avoid(groups[-1], resisted)  # 排好的几队都被抗, 别的队里有不被抗的
        if better is None:
            notes.append(f'能上的队主C都是{resist_zh(resisted)}属性, 照上')
        else:
            if better is not choice:
                notes.append(f'怪抗{resist_zh(resisted)}, 换成不被抗的队')
            choice = better
    return MatrixJob(sub, number, choice, native=native, notes=tuple(notes)), tuple(notes)


def settle_unseen(fatigue, members, unknown_elements=(), element_of=None, seen=()):
    """角色列表从头翻到尾读完以后: members 里列表上没看到能上的卡的人记 0 点(疲劳用光的卡灰着, 认不出来)。
    seen: 看到了能上的卡、只是疲劳数字没读出来的人, 不记 0(没读到的当还有 1 点)。
    有认不出的卡(多半穿着素材里没有的皮肤)时, 和它们同元素的人先不下结论(编队找不到时再挨个点卡认);
    认不出的卡连元素也看不出(None)就谁都不下结论。返回记成 0 的人。"""
    unknown = set(unknown_elements or ())
    if None in unknown:
        return []
    zero = []
    for name in members:
        if name in fatigue or name in seen:
            continue
        element = element_of(name) if element_of is not None else None
        if unknown and (element is None or element in unknown):
            continue
        fatigue[name] = 0
        zero.append(name)
    return zero


def any_team_left(pools, fatigue, banned=(), rover_form=None):
    """还有能上的队吗(现成的队, 或者剩下的人还凑得出一队)。"""
    return any(can_field(candidate, fatigue, banned, rover_form) for candidate in pools.ranked) \
        or bool(fill_now(pools, fatigue, banned, rover_form))


# ---------------- 模板角色 / 等级 ----------------

LOW_TEMPLATE = '用模板角色'
LOW_SKIP = '不上场'
LOW_CHOICES = (LOW_TEMPLATE, LOW_SKIP)
FULL_LEVEL = 90
MEMBER_SPLIT_RE = re.compile(r'[\s,，、;；/|]+')


def parse_members(text, members):
    """「秧秧, 桃祈 莫特斐」 -> (认出来的类名(按顺序不重复), 认不出的那几段)。members: 拿来认的类名。"""
    found, unknown = [], []
    for token in MEMBER_SPLIT_RE.split(str(text or '')):
        if not token:
            continue
        name = match_member(token, members)
        if name is None:
            unknown.append(token)
        elif name not in found:
            found.append(name)
    return tuple(found), tuple(unknown)


def is_low(name, levels, threshold):
    level = levels.get(name)
    return level is not None and level < threshold


def template_members(members, levels, threshold, low_policy=LOW_TEMPLATE, chosen=()):
    """这一队里从「模板角色」页签选的人: 用户点名的, 加上(低等级用模板时)自己的等级读到了、低于 threshold 的。
    漂泊者不换: 模板里他是哪个形态对不上轴。"""
    return {name for name in members if name != ROVER and (
        name in chosen or (low_policy == LOW_TEMPLATE and is_low(name, levels, threshold)))}


def skipped_low(levels, threshold, low_policy=LOW_TEMPLATE, chosen=()):
    """低等级设成不上场时, 挑队要当列表里没有的人(用户点名用模板的照样上)。"""
    if low_policy != LOW_SKIP:
        return set()
    return {name for name in levels if is_low(name, levels, threshold) and name not in chosen}


def spend(fatigue, members):
    """出战一次, 每人扣 1 点(没读到的人按 1 点算, 扣完是 0)。"""
    for name in members:
        fatigue[name] = max(0, fatigue.get(name, 1) - 1)
