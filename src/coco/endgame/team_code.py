"""打本时每支队用哪份代码, 以及程序自己按 F 开战时让队伍代码认得。

配队挑中的是一份轴(AxisEntry), 打本时要落到一个能加载的地方:
    内置标准队 / 按定位凑的   → 'builtin': 这队这次用内置代码, 队伍目录里有自定义代码也不用
    本地正在生效的就是这份    → 不覆盖, 照常从 configs/custom_teams 加载
    本地存档里有              → 那个存档目录
    只有工坊有                → 先下到存档(不动生效的那份), 再用存档目录

覆盖表挂在任务上: task.team_code_overrides = {队伍键: 目录 或 'builtin'}, CharFactory.apply_team_char_classes
认人时按它加载。configs/custom_teams 一个文件都不碰, 任务结束清掉覆盖就恢复, 中途崩了也不会留下换过去的状态,
角色代码页显示的也还是原来那份。
"""
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from ok import Logger

from src.char.CustomCharLoader import TEAM_CODE_OVERRIDE_BUILTIN, get_custom_team_folder, normalize_team
from src.coco.endgame.characters import team_zh

logger = Logger.get_logger(__name__)

CODE_BUILTIN = 'builtin'
CODE_LIVE = 'live'
CODE_VARIANT = 'variant'
CODE_DOWNLOAD = 'download'
CODE_MISSING = 'missing'
CODE_STATUS_LABELS = {
    CODE_BUILTIN: '内置代码',
    CODE_LIVE: '本地生效中',
    CODE_VARIANT: '本地存档',
    CODE_DOWNLOAD: '要下载',
    CODE_MISSING: '找不到代码',
}


def code_status(entry):
    if not entry.runs_custom_code:
        return CODE_BUILTIN
    if entry.local_folder:
        if not Path(entry.local_folder).is_dir():
            # 目录在配队之后被删了/换了: 工坊有就重新下
            return CODE_DOWNLOAD if entry.code else CODE_MISSING
        return CODE_LIVE if entry.is_live else CODE_VARIANT
    return CODE_DOWNLOAD if entry.code else CODE_MISSING


def code_status_label(entry):
    return CODE_STATUS_LABELS[code_status(entry)]


def ensure_local_copy(entry):
    """工坊里才有的轴下到存档库(不动生效的那份), 返回带上本地目录的条目; 本地本来就有的原样返回。

    要联网, 放后台线程。下下来的和生效的那份一字不差时, 直接算「本地生效中」。"""
    if code_status(entry) != CODE_DOWNLOAD:
        return entry
    from src.char.Workshop import download_workshop_archive
    from src.coco.team_variants import prepare_team_variant
    info = download_workshop_archive(entry.code)
    if tuple(normalize_team(info['team'])) != tuple(entry.members):
        raise ValueError(f'工坊包里的队伍和索引对不上: {entry.filename}')
    folder = prepare_team_variant(info)
    live = get_custom_team_folder(entry.members)
    if folder == live:
        logger.info(f'endgame: {entry.filename} is the live code of {entry.team_key}')
        return replace(entry, local_folder=str(live), is_live=True, variant_id='')
    logger.info(f'endgame: {entry.filename} -> {folder}')
    return replace(entry, local_folder=str(folder), is_live=False, variant_id=folder.name)


def override_for(entry):
    """这份代码在覆盖表里写什么: 'builtin' / 存档目录 / None(就用生效的那份, 不用覆盖)。"""
    status = code_status(entry)
    if status == CODE_BUILTIN:
        return TEAM_CODE_OVERRIDE_BUILTIN
    if status == CODE_LIVE:
        return None
    if status == CODE_VARIANT:
        return str(Path(entry.local_folder).resolve())
    raise ValueError(f'{team_zh(entry.members)} 选的「{entry.title}」还没下到本地')


def build_overrides(entries):
    """要用的几份代码 -> 覆盖表。同一支队只能用一份, 选了两份不一样的直接报错(配队每队只出一份, 不该发生)。"""
    chosen = {}
    for entry in entries:
        value = override_for(entry)
        key = entry.team_key
        if key in chosen and chosen[key] != value:
            raise ValueError(f'{team_zh(entry.members)} 选了两份不同的代码')
        chosen[key] = value
    return {key: value for key, value in chosen.items() if value is not None}


@contextmanager
def use_team_code(task, overrides):
    """打本期间按覆盖表加载队伍代码, 出来恢复原来的(一般是没有覆盖)。"""
    previous = getattr(task, 'team_code_overrides', None)
    task.team_code_overrides = dict(overrides)
    try:
        yield task.team_code_overrides
    finally:
        task.team_code_overrides = previous


def note_program_f_press(task, now=None):
    """程序自己按了 F 开战: 记成玩家亲手按的。

    持宏队伍的启动轴靠 task._f_last_press(物理 F)重新武装, 程序发的 F 物理 F 监视看不到;
    这里补上, 「F 之后等待秒数」照样生效, 每层都从启动轴第一格开始。"""
    now = time.time() if now is None else now
    task._f_last_press = now
    task._f_pressed_at = now
    return now
