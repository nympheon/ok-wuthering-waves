"""自动深塔的纯逻辑: 看左上角标题认在哪一页、配队 -> 要打的层、结算界面的字 -> 结果。
游戏操作在 src/task/TowerTask.py; 这里不碰游戏, 能单测。

页面标题(12-08 实机, 左上角):
  选塔页「逆境深塔」(左下「离开深境区」), 层列表「深境区 · 深境之塔」, 编队页「深境之塔 · 第3层」,
  索拉指南的周期挑战页「周期挑战」。OCR 有时吞掉中间的点, 有时读成「.」「-」, 正则都放宽。
"""
import re
from dataclasses import dataclass

from src.coco.endgame.axis_catalog import MODE_TOWER
from src.coco.endgame.characters import team_zh
from src.coco.endgame.planner import (
    TOWER_LABELS, TOWER_LEFT, TOWER_MIDDLE, TOWER_ORDER, TOWER_RIGHT, CopiedRow, EmptySlot, TeamPick,
)

PAGE_WORLD = 'world'  # 大世界(有队伍 HUD)
PAGE_PERIODIC = 'periodic'  # 索拉指南 · 周期挑战
PAGE_SELECT = 'select'  # 深境区选塔页
PAGE_FLOORS = 'floors'  # 某座塔的层列表
PAGE_FORMATION = 'formation'  # 某层的编队页
PAGE_OTHER_ZONE = 'other_zone'  # 稳定区/实验区/超载区的层列表或编队页: 不在这里打
PAGE_UNKNOWN = 'unknown'

TOWER_BY_WORD = {'残响': TOWER_LEFT, '深境': TOWER_MIDDLE, '回音': TOWER_RIGHT}
FLOOR_DIGITS = {'1': 1, '2': 2, '3': 3, '4': 4, '一': 1, '二': 2, '三': 3, '四': 4}
DEEP_ZONE = '深境区'
_SEP = r'[\s·・.\-—_:：•]*'
FORMATION_RE = re.compile(rf'(残响|深境|回音)之塔{_SEP}第{_SEP}([1-4一二三四]){_SEP}层')
FLOORS_RE = re.compile(rf'(深境区|稳定区|实验区|超载区){_SEP}(残响|深境|回音)之塔')
SELECT_RE = re.compile(r'逆境深塔')
PERIODIC_RE = re.compile(r'周期挑战')
LEAVE_ZONE_RE = re.compile(r'离开深境区')

RESULT_SUCCESS = 'success'
RESULT_FAILED = 'failed'
RESULT_SUCCESS_RE = re.compile(r'挑战成功|挑戰成功|通关|通關')
RESULT_FAILED_RE = re.compile(r'挑战失败|挑戰失敗|时间耗尽|時間耗盡|挑战结束|挑戰結束')


@dataclass(frozen=True)
class Page:
    kind: str
    tower: str = ''
    floor: int = 0
    zone: str = ''


def parse_title(text, extra=''):
    """左上角标题(OCR 出来拼成一串) -> Page。extra: 页面别处读到的字(选塔页左下「离开深境区」)。"""
    text = (text or '').replace(' ', '')
    if match := FORMATION_RE.search(text):
        # 编队页标题里没有区名; 从深境区的层列表点进来的才会到这里, 区名交给调用的人判断
        return Page(PAGE_FORMATION, TOWER_BY_WORD[match[1]], FLOOR_DIGITS[match[2]])
    if match := FLOORS_RE.search(text):
        tower = TOWER_BY_WORD[match[2]]
        if match[1] != DEEP_ZONE:
            return Page(PAGE_OTHER_ZONE, tower, zone=match[1])
        return Page(PAGE_FLOORS, tower, zone=match[1])
    if SELECT_RE.search(text) or LEAVE_ZONE_RE.search(extra or ''):
        return Page(PAGE_SELECT)
    if PERIODIC_RE.search(text):
        return Page(PAGE_PERIODIC)
    return Page(PAGE_UNKNOWN)


def read_result(text):
    """结算界面中间那块的字 -> RESULT_SUCCESS / RESULT_FAILED / None(还没出结果)。"""
    text = (text or '').replace(' ', '')
    if RESULT_FAILED_RE.search(text):
        return RESULT_FAILED
    if RESULT_SUCCESS_RE.search(text):
        return RESULT_SUCCESS
    return None


@dataclass
class FloorJob:
    tower: str
    floor: int
    pick: TeamPick

    @property
    def order(self):
        """一二三号位的类名。"""
        return tuple(self.pick.order or self.pick.entry.members)

    @property
    def label(self):
        return f'{TOWER_LABELS.get(self.tower, self.tower)} {self.floor} 层'

    @property
    def team_label(self):
        return team_zh(self.order, self.pick.entry.rover_form, self.pick.entry.char_modes)


def floor_jobs(plan, towers=TOWER_ORDER):
    """深塔配队 -> 要打的层(按 残响 1~4、回音 1~4、深境 1~4)和提示(没排上队的层)。复写的层不用打, 不出现。"""
    jobs, notes = [], []
    for row in plan.rows:
        key = getattr(row, 'key', ())
        if len(key) != 3 or key[0] != MODE_TOWER or isinstance(row, CopiedRow):
            continue
        tower, floor = key[1], key[2]
        if tower not in towers:
            continue
        if isinstance(row, EmptySlot):
            notes.append(f'{TOWER_LABELS.get(tower, tower)} {floor} 层没排上队({row.reason}), 跳过')
        elif isinstance(row, TeamPick):
            jobs.append(FloorJob(tower, floor, row))
    jobs.sort(key=lambda job: (towers.index(job.tower), job.floor))
    return jobs, notes


def towers_in(jobs):
    """要进的塔, 按打的顺序, 不重复。"""
    seen = []
    for job in jobs:
        if job.tower not in seen:
            seen.append(job.tower)
    return seen
