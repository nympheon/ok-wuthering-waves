"""悬浮按键框的耳朵: 战斗任务什么时候开打、按了什么键、谁在场上, 一条条事件交出去。

给判战斗、认队伍栏、发按键的那几个函数外面各套一层, 记一笔就放行, 不让轴等。开关没开过时只套着判战斗的那一层。
跑轴记录也是这么套的, 各套各的, 谁先谁后都行; 事件也和它写的 jsonl 一个格式, 它记下的局能直接拿来放。
"""
import ctypes
import functools
import inspect
import threading
import time

from ok import Logger

logger = Logger.get_logger(__name__)

# 交互后端(PostMessage/SendInput/...)上真正发键的方法: 名字 -> (动作, 固定按钮)
INPUT_METHODS = {
    'send_key': ('key', None),
    'send_key_down': ('kd', None),
    'send_key_up': ('ku', None),
    'click': ('click', None),
    'middle_click': ('click', 'middle'),
    'right_click': ('click', 'right'),
    'mouse_down': ('md', None),
    'mouse_up': ('mu', None),
}
MOUSE_FLAGS = {
    0x0002: ('md', 'left'), 0x0004: ('mu', 'left'),
    0x0008: ('md', 'right'), 0x0010: ('mu', 'right'),
    0x0020: ('md', 'middle'), 0x0040: ('mu', 'middle'),
}
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
VK_NAMES = {
    0x20: 'space', 0x10: 'shift', 0xA0: 'lshift', 0xA1: 'rshift', 0x11: 'ctrl', 0x12: 'alt',
    0x1B: 'esc', 0x09: 'tab', 0x0D: 'enter',
}


def _param_pos(function, name):
    """name 在位置参数里的下标(不算 self), 和它的默认值。"""
    try:
        params = list(inspect.signature(function).parameters.values())[1:]
    except (TypeError, ValueError):
        return None, None
    for i, param in enumerate(params):
        if param.name == name:
            default = None if param.default is inspect.Parameter.empty else param.default
            return i, default
    return None, None


def _arg(args, kwargs, name, pos, default):
    if name in kwargs:
        return kwargs[name]
    if pos is not None and pos < len(args):
        return args[pos]
    return default


def _executor_paused(task):
    return bool(getattr(task, 'paused', False) or getattr(getattr(task, 'executor', None), 'paused', False))


def _input_bytes(args):
    """SendInput(n, 指针, 结构大小) 的 INPUT 数组原样拷出来。调用一返回调用方的结构就可能被回收。"""
    if len(args) < 3:
        return None
    count, pointer, size = int(args[0]), args[1], int(args[2])
    if not 0 < count <= 16 or not 0 < size <= 64:
        return None
    obj = getattr(pointer, '_obj', None)  # ctypes.byref(...)
    if obj is not None:
        address = ctypes.addressof(obj)
    elif isinstance(pointer, ctypes._Pointer):
        address = ctypes.cast(pointer, ctypes.c_void_p).value
    elif isinstance(pointer, (ctypes.Structure, ctypes.Array)):
        address = ctypes.addressof(pointer)
    else:
        return None
    if not address:
        return None
    return ctypes.string_at(address, count * size), size


def decode_send_input(raw, size):
    """INPUT 数组 -> [(动作, 按键)]。只认鼠标按下/抬起和键盘, 纯移动不记。"""
    union_offset = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 4
    events = []
    for start in range(0, len(raw) - size + 1, size):
        chunk = raw[start:start + size]
        kind = int.from_bytes(chunk[0:4], 'little')
        body = chunk[union_offset:]
        if kind == 0 and len(body) >= 16:
            flags = int.from_bytes(body[12:16], 'little')
            for bit, event in MOUSE_FLAGS.items():
                if flags & bit:
                    events.append(event)
            if flags & 0x0800:
                events.append(('wheel', 'wheel'))
        elif kind == 1 and len(body) >= 8:
            vk = int.from_bytes(body[0:2], 'little')
            scan = int.from_bytes(body[2:4], 'little')
            flags = int.from_bytes(body[4:8], 'little')
            action = 'ku' if flags & KEYEVENTF_KEYUP else 'kd'
            if vk == 0 and flags & KEYEVENTF_SCANCODE:
                key = f'sc{scan:02x}'
            elif 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
                key = chr(vk).lower()
            else:
                key = VK_NAMES.get(vk, f'vk{vk:02x}')
            events.append((action, key))
    return events

# 任务不在跑了、这么久也没再判过战斗, 就当这一场没人收尾
GONE_SECONDS = 3.0


class Fight:
    """正在打的一场。"""

    def __init__(self, task):
        self.task = task
        self.wall = time.time()
        self.t0 = self.checked = time.perf_counter()
        self.field = None

    @property
    def now(self):
        return time.perf_counter() - self.t0

    @property
    def gone(self):
        """没走判战斗那一步就停了: 任务关了、EchoDesk 停止了、任务不跑了。"""
        task = self.task
        return (not getattr(task, 'enabled', True) or _executor_paused(task)
                or not getattr(task, 'running', True) and time.perf_counter() - self.checked >= GONE_SECONDS)


class _SendInputLayer:
    """队伍代码自己用 SendInput 按的键走这里, 和 src/foreground_input.py 的 _SendInputHook 是同一个套法。"""

    def __init__(self, original, heard):
        object.__setattr__(self, '_original', original)
        object.__setattr__(self, '_heard', heard)

    def __call__(self, *args):
        self._heard(args)
        return self._original(*args)

    def __getattr__(self, name):
        return getattr(self._original, name)

    def __setattr__(self, name, value):
        setattr(self._original, name, value)


class Watch:
    """fight 是正在看的那一场。wanted(): 现在要不要看; put(fight, event): 收事件的, 在按键的那条线程里叫, 要快。"""

    def __init__(self, wanted, put):
        self.fight = None
        self.last_error = None
        self._wanted = wanted
        self._put = put
        self._missed = None  # 没在看的时候就在打的任务
        self._layers = {}    # (类, 函数名) -> (原来的, 套上去的)
        self._send_input = None
        self._local = threading.local()

    def install(self):
        from src.combat.CombatCheck import CombatCheck
        self._wrap(CombatCheck, 'in_combat', self._after(self._look))
        self._wrap(CombatCheck, 'reset_to_false', self._after(self._look))

    def uninstall(self):
        self._wanted, self.fight = lambda: False, None
        for (owner, name), (original, layer) in self._layers.items():
            if owner.__dict__.get(name) is layer:
                setattr(owner, name, original)
        self._layers.clear()
        user32 = ctypes.windll.user32
        if self._send_input is not None and user32.SendInput is self._send_input:
            user32.SendInput = vars(self._send_input)['_original']
        self._send_input = None

    def stop(self, fight):
        """这一场不看了。界面那边也会叫: 开关关了、任务停了, 判战斗的那一层看不到。"""
        if self.fight is fight:
            self.fight = None
            self._missed = fight.task if getattr(fight.task, '_in_combat', False) else None

    # --- 套一层 -----------------------------------------------------------------------

    def _wrap(self, owner, name, make):
        if (owner, name) in self._layers:
            return
        original = owner.__dict__[name]
        # 带上 __wrapped__, 跑轴记录再套上来时才看得见参数名; 它自己的记号不能跟着抄过来
        layer = functools.wraps(original, updated=())(make(original))
        self._layers[owner, name] = original, layer
        setattr(owner, name, layer)

    def _listen(self, task):
        """开打了才套: 认队伍栏和发按键的。输入方式在设置里能换, 每一场都看一眼, 套过的不再套。"""
        from src.task.BaseWWTask import BaseWWTask
        self._wrap(BaseWWTask, 'in_team', self._after(self._look_field))
        for owner in type(task.executor.interaction).__mro__:
            for name, (action, button) in INPUT_METHODS.items():
                if name in owner.__dict__:
                    self._wrap(owner, name, self._before(action, button))
        if self._send_input is None:
            user32 = ctypes.windll.user32
            self._send_input = user32.SendInput = _SendInputLayer(user32.SendInput, self._guard(self._hear_raw))

    def _guard(self, note):
        """记一笔出了错不能连累轴: 写进日志, 重启前不再看了。"""
        def guarded(*args):
            try:
                note(*args)
            except Exception as e:
                self.last_error = str(e)
                self._wanted, self.fight = lambda: False, None
                logger.error('悬浮按键框出错, 重启 EchoDesk 前不再显示', e)
        return guarded

    def _after(self, note):
        note = self._guard(note)

        def make(original):
            def layer(task, *args, **kwargs):
                result = original(task, *args, **kwargs)
                note(task, result)
                return result
            return layer
        return make

    def _before(self, action, button):
        note, local = self._guard(self._hear), self._local

        def make(original):
            plain = inspect.unwrap(original)
            key_at, key_default = _param_pos(plain, 'key')
            hold_at, _ = _param_pos(plain, 'down_time')

            def layer(backend, *args, **kwargs):
                # 点一下多半是拿按下加松开拼的, 前台输入还会再走一遍 SendInput, 里面的都不另算
                if self.fight is None or getattr(local, 'inside', False):
                    return original(backend, *args, **kwargs)
                note(action, button or _arg(args, kwargs, 'key', key_at, key_default or 'left'),
                     _arg(args, kwargs, 'down_time', hold_at, None))
                local.inside = True
                try:
                    return original(backend, *args, **kwargs)
                finally:
                    local.inside = False
            return layer
        return make

    # --- 记一笔(在按键的那条线程里) ---------------------------------------------------------

    def _look(self, task, _result):
        """判完战斗看一眼: 开打了, 还是打完了。"""
        inside, fight = getattr(task, '_in_combat', False), self.fight
        if fight is not None:
            if fight.task is task:
                fight.checked = time.perf_counter()
                if not inside:
                    self.stop(fight)
        elif not inside:
            if self._missed is task:
                self._missed = None
        elif self._wanted():
            self._start(task)
        else:
            self._missed = task

    def _start(self, task):
        self._listen(task)
        late, self._missed = self._missed is task, None
        self.fight = fight = Fight(task)
        chars = [char for char in getattr(task, 'chars', None) or () if char is not None]
        self._put(fight, {'e': 'start', 't': 0.0, 'wall': fight.wall, 'keys': dict(task.key_config), 'late': late,
                          'team': [{'i': char.index, 'cls': type(char).__name__} for char in chars],
                          # 有的本里开打好几秒以后轴才第一次看队伍栏, 先按它当在场的那个人算
                          'on': next((char.index for char in chars if char.is_current_char), None)})
        if task.scene._in_team is not None:
            self._look_field(task, task.scene._in_team)

    def _look_field(self, _task, result):
        fight = self.fight
        if fight is None:
            return
        field = bool(result[0]), int(result[1]), int(result[2])
        if field != fight.field:
            fight.field = field
            self._put(fight, {'e': 'field', 't': fight.now, 'team': field[0], 'i': field[1], 'cnt': field[2]})

    def _hear(self, action, key, seconds):
        fight = self.fight
        if fight is not None:
            event = {'e': 'in', 't': fight.now, 'a': action, 'k': str(key).lower()}
            if seconds is not None:
                event['dt'] = float(seconds)
            self._put(fight, event)

    def _hear_raw(self, args):
        fight = self.fight
        copied = _input_bytes(args) if fight is not None and not getattr(self._local, 'inside', False) else None
        if copied is not None:
            for action, key in decode_send_input(*copied):
                self._put(fight, {'e': 'in', 't': fight.now, 'a': action, 'k': key})
