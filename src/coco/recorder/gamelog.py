"""鸣潮客户端自己的日志(Client.log)对到跑轴记录上: 出招、被拒、大招演出、协奏、怪的状态。

游戏把日志写在 <游戏目录>/Client/Saved/Logs/Client.log, 每满 20MB 改名成 Client-backup-<起>-<止>.log 再开新的,
一局可能跨两份。支持明文日志与客户端逐字节异或混淆日志(奇数字节 ^0xA5、偶数字节 ^0xEF, 仅只读磁盘日志文件)。
每行开头是本机时间到毫秒, 和跑轴记录开头的 wall 是同一个钟(游戏出招比 EchoDesk 按键晚 10~15ms)。

一局收尾后读这局前后那一段, 只挑下面这些事件存成 <局>.game.json 放在记录旁边。原文里有登录令牌、账号和设备信息,
一行原文都不存, 每个事件只留时刻、实体号、蓝图名、技能名、游戏给的原因这些。不依赖 Qt, 测试能直接跑。
"""
import bisect
import collections
import json
import os
import re
import time

from src.coco import gamelog_accel

GAME_SUFFIX = '.game.json'
FORMAT = 1
LOG_NAME = 'Client.log'
BACKUP_RE = re.compile(r'^Client-backup-(null|[\d.-]{19})-([\d.-]{19})\.log$')
# 开打前、收尾后多截这么多秒: 前面是入场, 后面有结算界面
MARGIN_BEFORE = 3.0
MARGIN_AFTER = 10.0
# 收尾后等这么久再读: 后面那 MARGIN_AFTER 秒要等游戏写出来
CAPTURE_DELAY = MARGIN_AFTER + 3.0
CHUNK = 4 << 20
LIVE_CHUNK = 1 << 20
TAIL_CHECK = 512
MAX_CARRY = 256 << 10
LIVE_HISTORY_LIMIT = 4096
# 一份日志最多 20MB, 再大就不是游戏的日志了, 只读这么多
MAX_READ = 64 << 20
BUSY_PAUSE = 0.02
STAMP_FORMAT = '%Y.%m.%d-%H.%M.%S'
# BeginSkillAsync 只是请求, 同一帧里跟着「条件不满足」就是没放出来
ASK_WINDOW = 0.05
# 演出(大招时停)算谁的哪一招: 同一个人开演出前这么久以内最后出的招; 没有的话往前这么久找还没收招的
STOP_SKILL_WINDOW = 1.5
STOP_RUNNING_WINDOW = 10.0

_XOR = gamelog_accel._XOR_DEC
_XOR_ENC = gamelog_accel._XOR_ENC
_ENC_NL = b'\n'.translate(_XOR_ENC)
_BOM = b'\xef\xbb\xbf'
_ENC_BOM = _BOM.translate(_XOR_ENC)
_TEXT = re.compile(rb'Log file open|\[\d{4}\.\d\d\.\d\d-')
_LINE_STAMP = re.compile(rb'^\[(\d{4}\.\d\d\.\d\d-\d\d\.\d\d\.\d\d:\d{3})\]', re.M)
# 只要 C# 层打的这几种行, 先在密文/字节上筛掉别的再解码
_WANTED_WORDS = (
    'BaseSkillComponent.', '开始切换角色', '时停', '协奏充能完成', 'ClearElementEnergy', '客户端先行切换状态',
    'RemoveHatredItem', '激活破弱按钮', 'OpenViewAsync',
)
_WANTED_NEEDLES = tuple(word.encode('utf-8') for word in _WANTED_WORDS)
_WANTED = re.compile('|'.join(re.escape(word) for word in _WANTED_WORDS).encode())
_REPLAY_WANTED = re.compile(_WANTED.pattern.decode())
_CAPTURE_NEEDLES = _WANTED_NEEDLES + ('SDK登录成功'.encode(),)

# GameLogHub 实时融合扩展信号(均已通过 4.0 实机日志核实, 绝不匹配含 token/uId 的敏感行)
_LIVE_EXTRA_WORDS = (
    '执行战斗换人', 'PerformPossess', '重置换人冷却表现', '刷新出战编队',
    '破弱按钮按下', '移除破弱按钮', '不执行破弱',
    'NotifyInFight:', 'SwitchCameraMode', 'ExitCameraMode', 'ReturnLockOnCameraMode',
    '设置位置状态', '执行角色死亡逻辑', 'HpIsZero',
    'BlockAllInputTag', '副本结束通知', '副本信息通知', 'CloseViewAsync', '不允许战斗输入',
    'UpdateLoadMode', '触发开始黑屏', '触发结束黑屏', 'JoinSceneNotify', 'EnterAreaRequest',
    'LoginProcedure-登录状态变化', 'SDK登录成功',
    'RefreshTextHeight', '服务端推送吸收器信息',
)
_LIVE_NEEDLES = _WANTED_NEEDLES + tuple(word.encode('utf-8') for word in _LIVE_EXTRA_WORDS)

ENTITY = re.compile(r'\[EntityId:(\d+):(\w+):BP_(\w+?)_C_(\d+)\]')
SKILL = re.compile(r'BaseSkillComponent\.(BeginSkillAsync|BeginSkill) \[技能Id: (\d+)\]\[技能名: ([^\]]*)\]'
                   r'.*?\[原因: ([^\]]*)\]')
REJECT = re.compile(r'CheckSkillCanBegin条件不满足 \[技能Id: (\d+)\]\[技能名: ([^\]]*)\]\[当前技能: (-?\d+)\]'
                    r'\[当前技能名: ([^\]]*)\]\[原因: (.*)\]')
SKILL_END = re.compile(r'BaseSkillComponent\.DoSkillEnd \[技能Id: (\d+)\]')
SWAP = re.compile(r'开始切换角色 \[CreatureDataId: (\d+)\]')
SWAP_EXEC = re.compile(r'执行战斗换人 \[Last: (\d+|null)\]\[New: (\d+)\]')
POSSESS = re.compile(r'PerformPossess \[roleActor: BP_(\w+?)_C_(\d+)\]\[valid:: (\w+)\]')
STOP = re.compile(r'(开启|结束)(大招|副本)时停')
STATE = re.compile(r'客户端先行切换状态 \[from: ([^\]]*)\]\[to: ([^\]]*)\]')
DEAD = re.compile(r'RemoveHatredItem \[Actor: BP_(\w+?)_C_(\d+)\].*\[reason: Dead\]')
DEATH_LOGIC = re.compile(r'\[DeathComponent\]执行角色死亡逻辑 \[Entity: \[object WorldEntity\(Id=(\d+)\)\]')
VIEW = re.compile(r'\[OpenViewAsync\]请求打开界面 \[界面名称: ([^\]]*)\]')
VIEW_CLOSE = re.compile(r'\[CloseViewAsync\](?:请求关闭界面|关闭界面成功) \[界面名称: ([^\]]*)\]')
VIEW_BLOCK_ADD = re.compile(r'将界面添加至[“"]不允许战斗输入[”"]Set中 \[viewName: ([^\]]*)\]')
VIEW_BLOCK_SET = re.compile(r'\[NotAllowFightInputViewNameSet: \[([^\]]*)\]\]')
INFIGHT = re.compile(r'NotifyInFight:\s*(True|False)')
CAM_SWITCH = re.compile(r'SwitchCameraMode[^\[]*\[mode:\s*([^\]]+)\]')
CAM_EXIT = re.compile(r'ExitCameraMode\s*\[mode:\s*([^\]]+)\]')
POS_STATE = re.compile(r'设置位置状态 \[old:\s*([^\]]+)\]\[new:\s*([^\]]+)\]')
LOAD_MODE = re.compile(r'UpdateLoadMode \[OldLoadMode:\s*([^\]]+)\]\[NewLoadMode:\s*([^\]]+)\]')
BLACK_SCREEN = re.compile(r'触发(开始|结束)黑屏(?:async)? \[标签:\s*([^\]]*)\]')
JOIN_SCENE = re.compile(r'\[CreatureController\.JoinSceneNotify\] Begin \[InstanceId:\s*(\d+)\]')
ENTER_AREA = re.compile(r'\[AreaController\.EnterAreaRequest\] \[CurArea:\s*(\d+)\]\[EnterArea:\s*(\d+)\]')
DUNGEON_END = re.compile(r'副本结束通知 \[副本Id::?\s*(\d+)\]')
DUNGEON_INFO = re.compile(r'副本信息通知 \[副本玩法Id::?\s*(\d+)\]')
LOGIN_CHANGE = re.compile(r'LoginProcedure-登录状态变化 \[Before:\s*([^\]]+)\]\[After:\s*([^\]]+)\]')
INTERACT_TEXT = re.compile(r'\[RefreshTextHeight\].*?\[text:\s*([^\]]*)\]')
CON_FULL = '协奏充能完成的变化触发'
CON_USE = 'ClearElementEnergy消耗元素能量'
BREAK = '激活破弱按钮'

# 出招的「原因」→ 怎么出的: 按键 / 预输入(演出、硬直里按的, 能动了才出) / 连段(招式自己接的) / 触发(变奏、延奏、协同) / 被动
HOWS = (('PostProcessInput', 'in'), ('QueryInputCaches', 'cache'), ('BlueprintFunctionLibrary', 'bp'),
        ('技能触发器', 'trig'), ('Passive', 'pass'))
HOW_LABELS = {'in': '按键', 'cache': '预输入', 'bp': '连段', 'trig': '触发', 'pass': '被动'}
# 后台一直在触发的(协同攻击、领域开关、退场判断), 时间线上不画
MINOR_WORDS = ('被动', '判断', '协同攻击')
# 怪的状态机一直在切受击、落地这些, 只留这几种; 同一只怪同一种隔 MON_STATE_GAP 秒以内只记第一次(瘫痪开始→瘫痪循环…)
MON_STATES = (('瘫痪', '瘫痪'), ('狂暴', '狂暴'), ('出生', '出现'), ('入战', '出现'))
MON_STATE_GAP = 15.0
NOISY_VIEWS = {'NetWorkMaskView'}
STOP_KINDS = {'u': '大招', 'd': '副本'}


class GameLogError(Exception):
    """对不上游戏日志的原因, 给人看的。"""


def game_log_path(run_path):
    return os.path.splitext(run_path)[0] + GAME_SUFFIX


def is_minor(event):
    return (event.get('k') == 'skill' and event.get('how') in ('trig', 'pass')
            and any(word in event.get('n', '') for word in MINOR_WORDS))


def monster_label(bp):
    """MB1XinjiLemuMd10011 -> XinjiLemu: 去掉开头的种类编号和结尾的版本号。"""
    name = re.sub(r'(?:M[dD]\d+|\d+)$', '', re.sub(r'^M[A-Z]\d+', '', bp))
    return name or bp


def _how(reason):
    for key, how in HOWS:
        if key in reason:
            return how
    return 'other'


def _state_label(state):
    for word, label in MON_STATES:
        if word in state:
            return label
    return None


# ---------- 找日志、截一段 ----------

def log_dir_from_exe(exe_path):
    """...\\Client\\Binaries\\Win64\\Client-Win64-Shipping.exe 往上找 Saved\\Logs\\Client.log; 找不到返回 None。"""
    if not exe_path:
        return None
    folder = os.path.dirname(os.path.abspath(exe_path))
    for _ in range(5):
        for parts in (('Saved', 'Logs'), ('Client', 'Saved', 'Logs')):
            candidate = os.path.join(folder, *parts)
            if os.path.isfile(os.path.join(candidate, LOG_NAME)):
                return candidate
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return None


def game_exe_paths():
    """EchoDesk 连着的游戏窗口的 exe, 再是设置里的游戏路径。"""
    paths = []
    try:
        from ok import og
        manager = og.device_manager
    except Exception:
        return paths
    try:
        paths.append(manager.hwnd_window.exe_full_path)
    except Exception:
        pass
    try:
        device = manager.get_preferred_device()
        if device and device.get('device') == 'windows':
            paths.append(manager.get_exe_path(device))
    except Exception:
        pass
    return [p for p in paths if p]


def find_log_dir(exe_paths=None):
    for exe in game_exe_paths() if exe_paths is None else exe_paths:
        folder = log_dir_from_exe(exe)
        if folder:
            return folder
    return None


def log_format(head):
    """看文件开头: 'plain' 明文 / 'xor' 异或混淆 / None 认不出来。混淆开头 3 字节是 BOM 一类的东西, 跳过再认。"""
    if _TEXT.match(head.removeprefix(_BOM)):
        return 'plain'
    if _TEXT.search(head[:24].translate(_XOR)):
        return 'xor'
    return None


def stamp_epoch(stamp):
    """'2026.12.14-00.58.21:739'(本地时间) -> 时间戳。不用 strptime: 它在线程里第一次调用会出错。"""
    y, mo, d = int(stamp[0:4]), int(stamp[5:7]), int(stamp[8:10])
    h, mi, s = int(stamp[11:13]), int(stamp[14:16]), int(stamp[17:19])
    return time.mktime((y, mo, d, h, mi, s, 0, 0, -1)) + int(stamp[20:23] or 0) / 1000


def epoch_stamp(epoch):
    whole, millis = divmod(round(epoch * 1000), 1000)
    return time.strftime(STAMP_FORMAT, time.localtime(whole)) + f':{millis:03d}'


_WIN32_IO = None


def _get_win32_io():
    global _WIN32_IO
    if _WIN32_IO is None and os.name == 'nt':
        import ctypes
        import msvcrt
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        create = kernel32.CreateFileW
        create.restype = wintypes.HANDLE
        create.argtypes = (
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        )
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        close_handle.restype = wintypes.BOOL
        _WIN32_IO = (create, close_handle, wintypes.HANDLE(-1).value, msvcrt)
    return _WIN32_IO


def _open_shared(path):
    """读的时候也让游戏能改名(满 20MB 轮换): Python 的 open 不带 FILE_SHARE_DELETE, 会挡住游戏改名。"""
    if os.name != 'nt':
        return open(path, 'rb', buffering=0)
    import ctypes
    create, close_handle, invalid, msvcrt = _get_win32_io()
    # GENERIC_READ, FILE_SHARE_READ|WRITE|DELETE, OPEN_EXISTING, SEQUENTIAL_SCAN.
    handle = create(os.fsdecode(path), 0x80000000, 0x7, None, 3, 0x08000080, None)
    if not handle or handle == invalid:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except Exception:
        close_handle(handle)
        raise
    try:
        # A buffered reader may serve pre-truncation bytes after seeking backwards.
        return os.fdopen(fd, 'rb', buffering=0)
    except Exception:
        os.close(fd)
        raise


def _stamp_at(f, offset, mode):
    for read_size in (1024, 1 << 16):
        f.seek(offset)
        data = f.read(read_size)
        if not data:
            return None
        if mode == 'xor':
            data = gamelog_accel.decrypt_bytes(data)
        if not offset:
            data = data.removeprefix(_BOM)
        nl = data.find(b'\n')
        for found in _LINE_STAMP.finditer(data, nl + 1 if offset and nl >= 0 else 0):
            if gamelog_accel.valid_stamp(found.group(1)):
                return found.group(1)
        if len(data) < read_size:
            return None
    return None


def _start_offset(f, size, start, mode):
    """二分找一个偏移, 它前面的行都比 start 早(时间戳一路往后走, 多线程乱序只差几毫秒)。"""
    lo, hi = 0, size
    while hi - lo > CHUNK:
        mid = (lo + hi) // 2
        stamp = _stamp_at(f, mid, mode)
        if stamp is not None and stamp < start:
            lo = mid
        else:
            hi = mid
    return lo


def _scan(data, start, end, out):
    """data 里时间戳在 [start, end] 的有用行加进 out; 返回最后一个时间戳。"""
    lines, last = gamelog_accel.filter_chunk(
        data, _WANTED_NEEDLES, is_xor=False, require_csharp=True, start_b=start, end_b=end,
    )
    if lines:
        out.extend(lines)
    return last


def read_window(path, start, end, busy=None, coverage=None):
    """path 里时间戳在 [start, end](日志里的写法)之间、可能有用的行: [(时间戳, 行)]。认不出格式返回 []。"""
    start_b, end_b = start.encode(), end.encode()
    needles = _CAPTURE_NEEDLES if coverage is not None else _WANTED_NEEDLES
    out = []
    with _open_shared(path) as f:
        mode = log_format(f.read(64))
        if mode is None:
            if coverage is not None:
                coverage.missing_file(path, 'format')
            return out
        is_xor = mode == 'xor'
        nl = _ENC_NL if is_xor else b'\n'
        size = f.seek(0, os.SEEK_END)
        if coverage is not None:
            coverage.observe(_stamp_at(f, 0, mode))
        offset = _start_offset(f, size, start_b, mode)
        f.seek(offset)
        carry, total, skip_partial = b'', 0, False
        while total < MAX_READ:
            chunk = f.read(CHUNK)
            if not chunk:
                break
            if not offset and not total:
                chunk = chunk.removeprefix(_ENC_BOM if is_xor else _BOM)
            total += len(chunk)
            if skip_partial:
                split = chunk.find(nl)
                if split < 0:
                    continue
                skip_partial = False
                chunk = chunk[split + 1:]
            data = carry + chunk if carry else chunk
            cut = data.rfind(nl) + 1
            skip_partial = len(data) - cut > MAX_CARRY
            if skip_partial and coverage is not None:
                coverage.missing_file(path, 'line_limit')
            carry = b'' if skip_partial else data[cut:]
            if cut:
                lines, last = gamelog_accel.filter_chunk(
                    data[:cut], needles, is_xor=is_xor, require_csharp=True,
                    start_b=start_b, end_b=end_b,
                )
                if lines:
                    out.extend(lines)
                if coverage is not None:
                    coverage.observe(last)
                if last is not None and last > end_b:
                    carry = b''
                    break
            if busy is not None and busy():
                time.sleep(BUSY_PAUSE)
        if carry:
            lines, last = gamelog_accel.filter_chunk(
                carry, needles, is_xor=is_xor, require_csharp=True,
                start_b=start_b, end_b=end_b,
            )
            if lines:
                out.extend(lines)
            if coverage is not None:
                coverage.observe(last)
    return out


def log_files(folder, start, end):
    """可能盖住 [start, end] 的日志, 早的在前: 先是名字里的起止时间对得上的备份, 最后是正在写的 Client.log。"""
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    backups = []
    for name in names:
        m = BACKUP_RE.match(name)
        if m and m.group(2) >= start[:19] and (m.group(1) == 'null' or m.group(1) <= end[:19]):
            backups.append((m.group(2), name))
    found = [name for _, name in sorted(backups)]
    if LOG_NAME in names:
        found.append(LOG_NAME)
    return [os.path.join(folder, name) for name in found]


def clock_shift(path):
    """日志时间戳比本机时间快多少秒(整 15 分钟): 日志记的是本地时间, 一般是 0。拿最后一行和文件修改时间比。"""
    try:
        with _open_shared(path) as f:
            mode = log_format(f.read(64))
            return _file_clock_shift(f, mode) or 0
    except OSError:
        return 0


def _file_clock_shift(f, mode):
    """Use one handle for both the timestamp and mtime, even during rotation."""
    if mode is None:
        return None
    st = os.fstat(f.fileno())
    f.seek(max(0, st.st_size - (1 << 16)))
    tail = f.read(1 << 16)
    plain = tail.translate(_XOR) if mode == 'xor' else tail
    stamps = _LINE_STAMP.findall(plain.removeprefix(_BOM))
    for stamp in reversed(stamps):
        if gamelog_accel.valid_stamp(stamp):
            try:
                diff = stamp_epoch(stamp.decode('ascii')) - st.st_mtime
                break
            except (ValueError, OverflowError, OSError):
                continue
    else:
        return None
    shift = round(diff / 900) * 900
    # 差得不像整时区(文件被拷过、改过时间)就不信, 还按本地时间
    return int(shift) if 1800 <= abs(shift) <= 26 * 3600 and abs(diff - shift) <= 120 else 0


# ---------- 挑事件 ----------

class _Parser:
    """按时间顺序喂行, 攒成事件。每个事件: t(相对开局秒) k(种类) w(实体号) 和各自的几个字段。"""

    def __init__(self, wall0, shift=0, *, live_signals=False, streaming=False):
        self.wall0, self.shift = wall0, shift
        self.live_signals = live_signals
        self.streaming = streaming or live_signals
        self.events = []
        self.actors = {}
        self.actor_updates = {}
        self.last_t = None
        self._second_key = self._second_epoch = None
        self._full_names = {}  # (蓝图名, 对象号) -> 实体号: 怪死亡那行只写了 Actor 全名
        self._open = {}        # (实体, 技能) -> 出招事件, 等 DoSkillEnd 填时长
        self._asked = {}       # (实体, 技能) -> BeginSkillAsync 的事件, 同一帧可能被拒
        self._stops = {}       # (实体, 种类) -> 还没结束的演出
        self._mon_seen = {}    # (实体, 状态) -> 最后一次看到
        self._dead = {}
        self._last_use = None  # 最近一次协奏用掉: (t, 实体)

    def _t(self, stamp):
        base = stamp[:19]
        if base != self._second_key:
            self._second_epoch = stamp_epoch(base + ':000')
            self._second_key = base
        return round(self._second_epoch + int(stamp[20:23]) / 1000 - self.shift - self.wall0, 3)

    def trim_history(self):
        # Live parsers survive many scenes and file rotations. Keep recent identities
        # for matching, without rescanning all previous monsters on every chunk.
        for history in (self.actors, self._full_names, self._mon_seen, self._dead,
                        self._open, self._asked, self._stops):
            if len(history) > LIVE_HISTORY_LIMIT:
                for key in list(history)[:-(LIVE_HISTORY_LIMIT // 2)]:
                    del history[key]

    def feed(self, stamp, text):
        try:
            t = self._t(stamp)
        except (ValueError, OverflowError, OSError):
            return  # A damaged timestamp must not poison subsequent lines.
        self.last_t = t
        found = ENTITY.search(text)
        eid = kind = None
        if found is not None:
            eid, kind, bp = int(found.group(1)), found.group(2), found.group(3)
            if kind in ('Player', 'Monster'):
                info = self.actors.get(eid)
                if info is None or (self.streaming and (info['bp'] != bp or info['kind'] != kind)):
                    self.actors[eid] = {'bp': bp, 'kind': kind}
                if self.streaming:
                    # A consumer may have forgotten the actor during a stale interval.
                    self.actor_updates[eid] = self.actors[eid]
                self._full_names[(bp, found.group(4))] = eid
        if 'BaseSkillComponent.' in text:
            if kind in ('Player', 'Monster'):
                self._skill_line(t, eid, kind, text)
        elif '时停' in text:
            m = STOP.search(text)
            if m and eid is not None:
                self._stop(t, eid, 'u' if m.group(2) == '大招' else 'd', m.group(1) == '开启')
        elif '开始切换角色' in text:
            m = SWAP.search(text)
            if m:
                event = {'t': t, 'k': 'swap', 'w': int(m.group(1))}
                use = self._last_use
                if use is not None and 0 <= t - use[0] <= ASK_WINDOW and use[1] != event['w']:
                    event['out'] = use[1]
                self.events.append(event)
        elif CON_FULL in text:
            if kind == 'Player':
                self.events.append({'t': t, 'k': 'con', 'w': eid})
        elif CON_USE in text:
            if kind == 'Player':
                self.events.append({'t': t, 'k': 'use', 'w': eid})
                self._last_use = (t, eid)
        elif '客户端先行切换状态' in text:
            m = STATE.search(text)
            label = _state_label(m.group(2)) if m and kind == 'Monster' else None
            if label:
                last = self._mon_seen.get((eid, label))
                self._mon_seen[(eid, label)] = t
                if last is None or t - last > MON_STATE_GAP:
                    self.events.append({'t': t, 'k': 'mon', 'w': eid, 's': label})
        elif 'RemoveHatredItem' in text:
            m = DEAD.search(text)
            if m:
                who = self._full_names.get((m.group(1), m.group(2)))
                key = who if who is not None else m.group(1) + '_' + m.group(2)
                if key not in self._dead:
                    self._dead[key] = None
                    event = {'t': t, 'k': 'dead'}
                    if who is not None:
                        event['w'] = who
                    else:
                        event['n'] = monster_label(m.group(1))
                    self.events.append(event)
        elif BREAK in text:
            if kind == 'Monster':
                self.events.append({'t': t, 'k': 'brk', 'w': eid})
        elif 'OpenViewAsync' in text:
            m = VIEW.search(text)
            if m and m.group(1) not in NOISY_VIEWS:
                self.events.append({'t': t, 'k': 'ui', 'n': m.group(1)})
        elif self.live_signals:
            self._feed_live_extra(t, eid, kind, text)

    def _feed_live_extra(self, t, eid, kind, text):
        if '执行战斗换人' in text:
            m = SWAP_EXEC.search(text)
            if m:
                last_id = None if m.group(1) == 'null' else int(m.group(1))
                self.events.append({'t': t, 'k': 'swap_exec', 'from': last_id, 'w': int(m.group(2))})
        elif 'PerformPossess' in text:
            m = POSSESS.search(text)
            if m and m.group(3) == 'True':
                self.events.append({'t': t, 'k': 'possess', 'bp': m.group(1)})
        elif '重置换人冷却表现' in text:
            self.events.append({'t': t, 'k': 'swap_cd'})
        elif '刷新出战编队' in text:
            if '结束' in text:
                self.events.append({'t': t, 'k': 'team_refresh', 'phase': 'end'})
            elif '开始' in text:
                self.events.append({'t': t, 'k': 'team_refresh', 'phase': 'begin'})
        elif '破弱按钮按下' in text:
            self.events.append({'t': t, 'k': 'brk_press'})
        elif '移除破弱按钮' in text or '不执行破弱' in text:
            self.events.append({'t': t, 'k': 'brk_end', 'w': eid})
        elif 'NotifyInFight:' in text:
            m = INFIGHT.search(text)
            if m:
                self.events.append({'t': t, 'k': 'infight', 'v': m.group(1) == 'True'})
        elif 'SwitchCameraMode' in text:
            m = CAM_SWITCH.search(text)
            if m:
                self.events.append({'t': t, 'k': 'cam', 'mode': m.group(1).strip()})
        elif 'ExitCameraMode' in text:
            m = CAM_EXIT.search(text)
            if m:
                self.events.append({'t': t, 'k': 'cam_exit', 'mode': m.group(1).strip()})
        elif 'ReturnLockOnCameraMode' in text:
            self.events.append({'t': t, 'k': 'cam', 'mode': 'LockOn'})
        elif '设置位置状态' in text and kind == 'Player' and eid is not None:
            m = POS_STATE.search(text)
            if m:
                self.events.append({'t': t, 'k': 'pos', 'w': eid, 'old': m.group(1).strip(), 'new': m.group(2).strip()})
        elif '执行角色死亡逻辑' in text:
            m = DEATH_LOGIC.search(text)
            if m:
                self.events.append({'t': t, 'k': 'pdead', 'w': int(m.group(1))})
        elif 'HpIsZero' in text:
            self.events.append({'t': t, 'k': 'hp_zero'})
        elif 'BlockAllInputTag' in text and '战斗结算' in text:
            self.events.append({'t': t, 'k': 'settle'})
        elif '副本结束通知' in text:
            m = DUNGEON_END.search(text)
            if m:
                self.events.append({'t': t, 'k': 'dungeon_end', 'id': int(m.group(1))})
        elif '副本信息通知' in text:
            m = DUNGEON_INFO.search(text)
            if m:
                self.events.append({'t': t, 'k': 'dungeon_info', 'id': int(m.group(1))})
        elif 'CloseViewAsync' in text:
            m = VIEW_CLOSE.search(text)
            if m and m.group(1) not in NOISY_VIEWS:
                self.events.append({'t': t, 'k': 'ui_close', 'n': m.group(1)})
        elif '不允许战斗输入' in text:
            m = VIEW_BLOCK_SET.search(text)
            if m:
                names = [item.strip() for item in m.group(1).split(',') if item.strip() and item.strip() not in NOISY_VIEWS]
                self.events.append({'t': t, 'k': 'ui_block_set', 'names': names})
            else:
                m = VIEW_BLOCK_ADD.search(text)
                if m and m.group(1) not in NOISY_VIEWS:
                    self.events.append({'t': t, 'k': 'ui_block', 'n': m.group(1)})
        elif 'UpdateLoadMode' in text:
            m = LOAD_MODE.search(text)
            if m:
                self.events.append({'t': t, 'k': 'load', 'old': m.group(1).strip(), 'new': m.group(2).strip()})
        elif '触发开始黑屏' in text or '触发结束黑屏' in text:
            m = BLACK_SCREEN.search(text)
            if m:
                self.events.append({'t': t, 'k': 'black', 'on': m.group(1) == '开始', 'tag': m.group(2).strip()})
        elif 'JoinSceneNotify' in text:
            m = JOIN_SCENE.search(text)
            if m:
                self.events.append({'t': t, 'k': 'scene', 'id': int(m.group(1))})
        elif 'EnterAreaRequest' in text:
            m = ENTER_AREA.search(text)
            if m:
                self.events.append({'t': t, 'k': 'area', 'cur': int(m.group(1)), 'enter': int(m.group(2))})
        elif 'LoginProcedure-登录状态变化' in text:
            m = LOGIN_CHANGE.search(text)
            if m:
                self.events.append({'t': t, 'k': 'login_state', 'before': m.group(1).strip(), 'after': m.group(2).strip()})
        elif 'SDK登录成功' in text:
            self.events.append({'t': t, 'k': 'login_state', 'before': 'Sdk', 'after': 'SdkSuccess'})
        elif 'RefreshTextHeight' in text:
            m = INTERACT_TEXT.search(text)
            if m and m.group(1).strip():
                self.events.append({'t': t, 'k': 'interact', 'text': m.group(1).strip()})
        elif '服务端推送吸收器信息' in text:
            self.events.append({'t': t, 'k': 'calabash'})

    def _skill_line(self, t, eid, kind, text):
        m = SKILL.search(text)
        if m:
            skill_id = int(m.group(2))
            if kind == 'Monster':
                self.events.append({'t': t, 'k': 'mskill', 'w': eid, 'n': m.group(3)})
                return
            key = (eid, skill_id)
            pending = self._open.get(key)
            if pending is not None and t < pending['t']:
                return
            event = {'t': t, 'k': 'skill', 'w': eid, 'id': skill_id, 'n': m.group(3), 'how': _how(m.group(4))}
            if m.group(1) == 'BeginSkillAsync':
                event['requested'] = True
                self._asked[key] = event
            else:
                request = self._asked.pop(key, None)
                if request is not None and round(t - request['t'], 3) <= ASK_WINDOW:
                    event['t0'] = request['t']
                    if not self.streaming:
                        # The replay owns its records. Merge the pair into one cast.
                        request.pop('requested')
                        request.update(event)
                        self._open[key] = request
                        return
            self.events.append(event)
            self._open[key] = event
            return
        m = REJECT.search(text) if kind == 'Player' else None
        if m:
            key = (eid, int(m.group(1)))
            event = self._asked.get(key)
            if event is not None and t < event['t']:
                return
            self._asked.pop(key, None)
            if event is None or event['k'] != 'skill' or round(t - event['t'], 3) > ASK_WINDOW:
                event = {'t': t, 'k': 'rej', 'w': eid, 'id': key[1], 'n': m.group(2)}
                self.events.append(event)
            else:
                if self._open.get(key) is event:
                    del self._open[key]
                if self.streaming:
                    # Another subscriber may already have consumed the original event.
                    event = {'t': t, 't0': event['t'], 'k': 'rej', 'w': eid, 'id': key[1], 'n': m.group(2)}
                    self.events.append(event)
                else:
                    event['k'] = 'rej'
            current = m.group(4)
            if current and current not in ('null', 'None', 'undefined') and int(m.group(3)) > 0:
                event['cur'] = current
            event['why'] = m.group(5)[:80]
            return
        m = SKILL_END.search(text)
        if m:
            key = (eid, int(m.group(1)))
            event = self._open.get(key)
            if event is not None and t >= event['t']:
                del self._open[key]
                if self._asked.get(key) is event:
                    del self._asked[key]
                duration = round(t - event['t'], 3)
                if self.streaming:
                    self.events.append({'t': t, 't0': event['t'], 'k': 'skill_end',
                                        'w': eid, 'id': event['id'], 'd': duration})
                else:
                    event['d'] = duration

    def _stop(self, t, eid, kind, begin):
        key = (eid, kind)
        old = self._stops.get(key)
        if old is not None and t < old['t']:
            return
        if begin:
            if not self.streaming and old is not None and 't2' not in old:
                old['t2'] = t  # 没等到结束又开了一次: 前一段算到这里
            event = {'t': t, 'k': 'stop', 'w': eid, 'x': kind}
            self._stops[key] = event
            self.events.append(event)
        else:
            event = self._stops.pop(key, None)
            if not self.streaming and event is not None:
                event['t2'] = t
            if self.streaming:
                self.events.append({'t': t, 'k': 'stop_end', 'w': eid, 'x': kind,
                                    't0': event['t'] if event is not None else None})

    def result(self):
        players = {a['bp'] for a in self.actors.values() if a['kind'] == 'Player'}
        # 角色召出来的东西(心的领域这类)在日志里也叫 Monster, 蓝图名是「角色名_xxx」
        summons = {eid for eid, a in self.actors.items()
                   if a['kind'] == 'Monster' and any(a['bp'].startswith(p + '_') for p in players)}
        events = [e for e in self.events if e.get('w') not in summons]
        for event in events:
            if event['k'] == 'stop' and 't2' not in event:
                event['t2'] = self.last_t
                event['cut'] = 1
        main = collections.defaultdict(list)
        for event in events:
            if event['k'] == 'skill' and not is_minor(event):
                main[event['w']].append(event)
        for event in events:
            if event['k'] == 'stop' and event['x'] == 'u' and main.get(event['w']):
                name = _stop_skill(main[event['w']], event['t'])
                if name:
                    event['n'] = name
        used = {e.get('w') for e in events} | {e.get('out') for e in events}
        actors = {str(eid): dict(a) for eid, a in sorted(self.actors.items()) if eid in used and eid not in summons}
        return {'actors': actors, 'events': events}


def _stop_skill(skills, t):
    """演出是哪一招: 开演出前 STOP_SKILL_WINDOW 秒内最后出的招; 没有就找还没收招的(索明终结-电钻出招 1.7 秒后才演出)。"""
    i = bisect.bisect_right([s['t'] for s in skills], t + ASK_WINDOW) - 1
    if i >= 0 and t - skills[i]['t'] <= STOP_SKILL_WINDOW:
        return skills[i]['n']
    while i >= 0 and t - skills[i]['t'] <= STOP_RUNNING_WINDOW:
        if skills[i].get('d') is not None and skills[i]['t'] + skills[i]['d'] >= t:
            return skills[i]['n']
        i -= 1
    return None


def parse_lines(lines, wall0, shift=0):
    """[(时间戳, 行)] -> {'actors': {实体号: {bp, kind}}, 'events': [...]}; 行要按时间排好。"""
    parser = _Parser(wall0, shift)
    for stamp, text in lines:
        parser.feed(stamp, text)
    return parser.result()


def _current_identity(path):
    try:
        st = os.stat(path)
        return st.st_ino, st.st_size
    except OSError:
        return None, 0


class _WindowCoverage:
    """Coverage comes from log timestamps, including lines with no replay keyword."""

    def __init__(self, wall0, wall1, shift):
        self.origin = wall0 + shift
        self.start, self.end = -MARGIN_BEFORE, round(wall1 - wall0 + MARGIN_AFTER, 3)
        self.first = self.last = None
        self.gaps = []

    def relative(self, stamp):
        return round(stamp_epoch(stamp) - self.origin, 3)

    def observe(self, stamp):
        if stamp is None:
            return
        try:
            t = self.relative(stamp.decode('ascii'))
        except (ValueError, OverflowError, OSError):
            return
        self.first = t if self.first is None else min(t, self.first)
        self.last = t if self.last is None else max(t, self.last)

    def mark(self, start, end, reason):
        start, end = max(self.start, start), min(self.end, end)
        gap = {'from': start, 'to': end, 'reason': reason}
        if end > start and gap not in self.gaps:
            self.gaps.append(gap)

    def missing_file(self, path, reason):
        match = BACKUP_RE.match(os.path.basename(path))
        start, end = self.start, self.end
        if match:
            try:
                if match[1] != 'null':
                    start = self.relative(match[1] + ':000')
                end = self.relative(match[2] + ':999')
            except (ValueError, OverflowError, OSError):
                start, end = self.start, self.end
        elif self.last is not None:
            start = self.last
        self.mark(start, end, reason)

    def same_session(self, lines):
        if self.first is not None:
            self.mark(self.start, self.first, 'unverified')
            self.mark(self.last, self.end, 'unverified')
        # A relog within the pre/post-roll must not attach a different session's
        # entities or skill pairs to the fight. Never serialize login lines.
        first, last = 0, len(lines)
        for index, (stamp, text) in enumerate(lines):
            if 'SDK登录成功' in text:
                t = self.relative(stamp)
                if t <= 0:
                    first = index + 1
                    self.mark(self.start, t, 'session')
                else:
                    last = index
                    self.mark(t, self.end, 'session')
                    break
        return lines[first:last]


def capture(run_path, wall0, wall1, log_dir=None, busy=None):
    """把这局 [wall0 - MARGIN_BEFORE, wall1 + MARGIN_AFTER] 的游戏日志挑好写进 <局>.game.json, 返回路径。
    找不到日志、日志里没有这段时间时抛 GameLogError。"""
    folder = log_dir or find_log_dir()
    if not folder:
        raise GameLogError('没找到游戏日志: EchoDesk 没连上游戏, 设置里也没有游戏路径')
    current = os.path.join(folder, LOG_NAME)
    # A rename between enumeration and open can otherwise lose the newly created backup.
    for _ in range(2):
        ino, size = _current_identity(current)
        shift = clock_shift(current) if ino is not None else 0
        start = epoch_stamp(wall0 - MARGIN_BEFORE + shift)
        end = epoch_stamp(wall1 + MARGIN_AFTER + shift)
        coverage = _WindowCoverage(wall0, wall1, shift)
        lines, used = [], []
        for path in log_files(folder, start, end):
            try:
                found = read_window(path, start, end, busy, coverage)
            except OSError:
                coverage.missing_file(path, 'read')
                continue
            if found:
                used.append(os.path.basename(path))
                lines.extend(found)
        final_ino, final_size = _current_identity(current)
        if final_ino == ino and final_size >= size:
            break
    else:
        coverage.mark(coverage.start, coverage.end, 'rotation')
    if not lines and (coverage.first is None or coverage.first > coverage.end or coverage.last < coverage.start):
        raise GameLogError('游戏日志里没有这一局那段时间(游戏的日志满 20MB 就轮换, 太早的局可能已经被删了)')
    lines.sort(key=lambda item: item[0])
    lines = coverage.same_session(lines)
    data = {'v': FORMAT, 'files': used, 'from': -MARGIN_BEFORE, 'to': round(wall1 - wall0 + MARGIN_AFTER, 3)}
    if coverage.gaps:
        data['gaps'] = coverage.gaps
    if shift:
        data['shift'] = shift
    data.update(parse_lines(lines, wall0, shift))
    path = game_log_path(run_path)
    part = path + '.part'
    with open(part, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(part, path)
    return path


class LiveLog:
    """边打边读(悬浮按键框 / GameLogHub 用): 从现在写到的地方往后读。"""

    def __init__(self, folder, wall0, *, live_signals=False, lookback=1 << 16):
        self._path = os.path.join(folder, LOG_NAME)
        self._wall0 = wall0
        self._live_signals = live_signals
        self._needles = _LIVE_NEEDLES if live_signals else _WANTED_NEEDLES
        self._parser = _Parser(wall0, live_signals=live_signals, streaming=True)
        self.generation = 0
        self.last_read_mono = 0.0
        self.last_scan_us = 0.0
        self.total_bytes = 0
        self._mode = None
        self._file = _open_shared(self._path)
        try:
            self._prepare_file(lookback)
        except BaseException:
            self.close()
            raise

    @property
    def mode(self):
        return self._mode

    @property
    def clock_shift(self):
        return self._parser.shift

    @property
    def actors(self):
        return self._parser.actors

    @property
    def actor_updates(self):
        return self._parser.actor_updates

    def close(self):
        self._file.close()

    def _reset_stream(self):
        self.generation += 1
        self._parser = _Parser(self._wall0, self.clock_shift, live_signals=self._live_signals, streaming=True)

    def _prepare_file(self, lookback=None):
        self._ino = os.fstat(self._file.fileno()).st_ino
        self._offset = 0
        self._anchor = self._carry = b''
        self._skip_partial = False
        self._previous_mode, self._mode = self._mode, None
        self._probe_mode(lookback)

    def _probe_mode(self, lookback=None):
        # A newly created log may still be empty or contain only part of a header.
        f = self._file
        f.seek(0)
        self._mode = log_format(f.read(64))
        if self._mode is None:
            return
        if self._previous_mode and self._previous_mode != self._mode:
            self._reset_stream()
        shift = _file_clock_shift(f, self._mode)
        self._need_clock = shift is None
        if shift is not None:
            self._parser.shift = shift
        if lookback is not None:
            self._offset = max(0, f.seek(0, os.SEEK_END) - lookback)
            if self._offset:
                n = min(TAIL_CHECK, self._offset)
                f.seek(self._offset - n)
                self._anchor = f.read(n)

    def _renamed_to_backup(self):
        # Only an ordinary rollover preserves skill/stop pairs from the old handle.
        try:
            with os.scandir(os.path.dirname(self._path) or '.') as entries:
                return any(e.name.startswith('Client-backup-') and e.inode() == self._ino for e in entries)
        except OSError:
            return False

    def _read_chunk(self):
        # Drain the old handle before moving to a new Client.log. Check the previous
        # tail in the same read so truncate + immediate regrowth cannot skip a prefix.
        for _ in range(2):
            try:
                st = os.stat(self._path)
            except FileNotFoundError:
                st = None
            replaced = st is not None and st.st_ino != self._ino
            if self._mode is None:
                self._probe_mode()
            if self._mode is not None:
                n = len(self._anchor)
                # Do not allocate a 1 MiB bytes object on each empty poll. Allow
                # small appends that became visible between stat and read.
                size = st.st_size if st and not replaced else os.fstat(self._file.fileno()).st_size
                self._file.seek(self._offset - n)
                raw = self._file.read(n + min(LIVE_CHUNK, max(4096, size - self._offset)))
                if not raw.startswith(self._anchor):
                    self._reset_stream()
                    self._prepare_file()
                    continue
                if len(raw) > n:
                    self.last_read_mono = time.monotonic()
                    self._offset += len(raw) - n
                    self._anchor = raw[-TAIL_CHECK:]
                    return raw[n:]
            if not replaced:
                break
            replacement = _open_shared(self._path)
            if self._carry or self._mode is None or not self._renamed_to_backup():
                self._reset_stream()
            self.close()
            self._file = replacement
            self._prepare_file()
        return b''

    def read(self, *, include_lines=False):
        """读至多一个块。跨批次的结束/拒绝另发事件，不回写已交付的字典。"""
        self._parser.actor_updates = {}
        empty = ([], None, []) if include_lines else ([], None)
        chunk = self._read_chunk()
        if not chunk:
            return empty
        self.total_bytes += len(chunk)
        is_xor = self._mode == 'xor'
        if self._offset == len(chunk):
            chunk = chunk.removeprefix(_ENC_BOM if is_xor else _BOM)
        nl = _ENC_NL if is_xor else b'\n'
        if self._skip_partial:
            cut = chunk.find(nl)
            if cut < 0:
                return empty
            self._skip_partial = False
            chunk = chunk[cut + 1:]
        data = self._carry + chunk if self._carry else chunk
        cut = data.rfind(nl) + 1
        if len(data) - cut > MAX_CARRY:
            self._reset_stream()
            self._skip_partial = True
            self._carry = b''
        else:
            self._carry = data[cut:]
        if not cut:
            return empty
        t0 = time.perf_counter()
        lines, last = gamelog_accel.filter_chunk(
            data[:cut], self._needles, is_xor=is_xor, require_csharp=True,
        )
        self.last_scan_us = (time.perf_counter() - t0) * 1e6
        if self._need_clock and last is not None:
            self._parser.shift = _file_clock_shift(self._file, self._mode) or 0
            self._need_clock = False
        first = 0
        for i, (stamp, text) in enumerate(lines):
            if self._live_signals and 'SDK登录成功' in text:
                self._reset_stream()
                first = i + 1
            self._parser.feed(stamp, text)
        events, self._parser.events = self._parser.events, []
        self._parser.trim_history()
        try:
            at = self._parser._t(last.decode('ascii')) if last is not None else None
        except (ValueError, OverflowError, OSError):
            at = events[-1]['t'] if events else None
        if include_lines:
            return events, at, lines[first:] if first else lines
        return events, at


# ---------- 复盘页用 ----------

def map_slots(events, actors, presses, field_slot=None, names=None):
    """游戏里的角色(实体号) -> 队伍第几号位。
    presses: 跑轴记录里按的切人键 [(t, 号位)], 按时间排好; field_slot(t): 那一刻 HUD 认准谁在场, 认不准返回 None。
    游戏里每次换人, 换之前最近按的那个切人键投一票; 按键/预输入出的招按当时在场的人投小半票(HUD 认人比换人晚一点)。
    一个号位只给一个人; 一票没有的, 蓝图名和队伍里的类名一样就认(Suoming)。"""
    votes = collections.defaultdict(collections.Counter)
    press_times = [p[0] for p in presses]
    for event in events:
        kind, who = event.get('k'), event.get('w')
        if kind == 'swap':
            i = bisect.bisect_right(press_times, event['t'] + ASK_WINDOW) - 1
            if i >= 0 and event['t'] - press_times[i] <= 0.6:
                votes[who][presses[i][1]] += 1.0
        elif kind == 'skill' and event.get('how') in ('in', 'cache') and field_slot is not None:
            slot = field_slot(event['t'])
            if slot is not None and slot >= 0:
                votes[who][slot] += 0.2
    players = [eid for eid, actor in actors.items() if actor.get('kind') == 'Player']
    ranked = sorted(((n, eid, slot) for eid in players for slot, n in votes[eid].items()),
                    key=lambda item: (-item[0], item[1], item[2]))
    result, taken = {}, set()
    for _, eid, slot in ranked:
        if eid not in result and slot not in taken:
            result[eid] = slot
            taken.add(slot)
    for eid in players:
        if eid in result:
            continue
        bp = str(actors[eid].get('bp') or '').casefold()
        for slot, name in (names or {}).items():
            if slot not in taken and str(name).casefold() == bp:
                result[eid] = slot
                taken.add(slot)
                break
    return result


class GameLog:
    """读回 <局>.game.json。events 按时间排好, 每个加了 e='g'(describe/表格认这个)。"""

    def __init__(self, data, path=None):
        self.path = path
        self.files = list(data.get('files') or ())
        self.gaps = list(data.get('gaps') or ())
        self.actors = {}
        for key, actor in (data.get('actors') or {}).items():
            try:
                self.actors[int(key)] = actor
            except (TypeError, ValueError):
                pass
        self.events = sorted((e for e in data.get('events') or () if isinstance(e, dict) and 't' in e),
                             key=lambda e: e['t'])
        for event in self.events:
            event['e'] = 'g'
        self.times = [e['t'] for e in self.events]
        self.slots = {}

    def assign(self, presses, field_slot=None, names=None):
        self.slots = map_slots(self.events, self.actors, presses, field_slot, names)

    def slot_of(self, eid):
        return self.slots.get(eid)

    def name(self, eid, char_name=None):
        """实体号 -> 名字: 认出号位的用跑轴记录里的角色名, 没认出的用蓝图名(怪去掉编号)。"""
        slot = self.slots.get(eid)
        if slot is not None and char_name is not None:
            return char_name(slot)
        actor = self.actors.get(eid)
        if actor is None:
            return '?' if eid is None else str(eid)
        bp = actor.get('bp') or str(eid)
        return monster_label(bp) if actor.get('kind') == 'Monster' else bp

    def between(self, t0, t1):
        lo = bisect.bisect_left(self.times, t0)
        hi = bisect.bisect_right(self.times, t1)
        return self.events[lo:hi]

    def shown(self):
        """时间线上画的: 去掉后台被动、怪的普通出招和界面。"""
        return [e for e in self.events if e['k'] not in ('mskill', 'ui') and not is_minor(e)]

    def stops(self, kind='u'):
        return [e for e in self.events if e['k'] == 'stop' and e.get('x') == kind and e.get('t2') is not None]

    def stop_at(self, t):
        """t 时刻正在放的大招演出(时停), 没有返回 None。"""
        for event in self.stops('u'):
            if event['t'] <= t < event['t2']:
                return event
        return None

    def summary(self):
        skills = sum(1 for e in self.events if e['k'] == 'skill' and not is_minor(e))
        rejected = sum(1 for e in self.events if e['k'] == 'rej')
        stops = self.stops('u')
        shown = sum(e['t2'] - e['t'] for e in stops)
        paused = sum(e['t2'] - e['t'] for e in self.stops('d'))
        text = f'游戏日志: 出招 {skills}  ·  没放出来 {rejected}  ·  大招演出 {len(stops)} 次共 {shown:.1f}s'
        if paused:
            text += f'  ·  副本计时停了 {paused:.1f}s'
        if self.gaps:
            spans = '、'.join(f"{gap['from']:g}～{gap['to']:g}s" for gap in self.gaps[:3])
            text += f'  ·  日志覆盖未确认 {spans}' + ('…' if len(self.gaps) > 3 else '')
        return text


def load_game_log(run_path):
    """读 <局>.game.json; 没有或坏了返回 None。"""
    path = game_log_path(run_path)
    try:
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return GameLog(data, path) if isinstance(data, dict) else None


def game_text(event, name):
    """事件 -> 一句话。name(实体号) -> 名字。"""
    kind = event.get('k')
    who = name(event.get('w')) if event.get('w') is not None else event.get('n', '?')
    if kind == 'skill':
        extras = []
        how = HOW_LABELS.get(event.get('how'))
        if how and how != '按键':
            extras.append(how)
        if event.get('d') is not None:
            extras.append(f"{event['d']:.2f}s")
        return f"{who} {event.get('n')}" + (f"  ({', '.join(extras)})" if extras else '')
    if kind == 'rej':
        text = f"{who} {event.get('n')} 没放出来: {event.get('why', '?')}"
        if event.get('cur') and event.get('cur') != event.get('n'):
            text += f"  (正在 {event['cur']})"
        return text
    if kind == 'swap':
        if event.get('out') is not None:
            return f"{name(event['out'])} 延奏 → {who} 变奏入场"
        return f'换到 {who}'
    if kind == 'stop':
        length = (event.get('t2') or event['t']) - event['t']
        cut = '(没等到结束)' if event.get('cut') else ''
        if event.get('x') == 'd':
            return f'副本计时停 {length:.2f}s{cut}'
        return f"{who} {event.get('n') or '大招'} 演出 {length:.2f}s{cut}"
    if kind == 'con':
        return f'{who} 协奏满'
    if kind == 'use':
        return f'{who} 协奏用掉'
    if kind == 'mon':
        return f"{who} {event.get('s')}"
    if kind == 'dead':
        return f'{who} 倒下'
    if kind == 'brk':
        return f'{who} 出现破弱按钮'
    if kind == 'mskill':
        return f"{who} 出招 {event.get('n')}"
    if kind == 'ui':
        return f"打开界面 {event.get('n')}"
    return json.dumps({k: v for k, v in event.items() if k != 'e'}, ensure_ascii=False)
