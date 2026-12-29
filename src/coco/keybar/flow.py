"""悬浮按键框的逻辑: 从 watch 听来的事件里整理出「现在场上这个人这一段按了哪些键、接下来该按哪些」。

不读队伍代码, 只看实际按出去的键, 所以哪支队、谁写的轴都能用:
- 一次上场算一段。轴里会一直点左键、一直按技能键直到放出来, 按了几次不算数, 游戏里打出来几下就是几下:
  游戏日志里每一招都有一条, 0.2 秒写一次。技能键按下就先标上。读不到日志时连着按的同一个键算一下。
- 接下来按哪些, 是翻这支队以前打过的同一段(前几次上场的人也一样的那段)得来的, 打过一遍的段才有。
不依赖 Qt, 测试能直接跑。
"""
import collections
import json
import os
import re

# 每支队按过什么存在这儿, 一支队一个文件
FLOW_DIR = os.path.join('cache', 'keybar')

ROLE_LABELS = {'Resonance Key': 'E', 'Liberation Key': 'R', 'Echo Key': 'Q', 'Tool Key': 'T', 'Dodge Key': '闪',
               'Jump Key': '跳'}
# 键盘上的 WASD 是走路, 不显示, 也就不会和普攻(左键)的 A 混
KEY_LABELS = {'e': 'E', 'r': 'R', 'q': 'Q', 't': 'T', 'f': 'F', 'space': '跳', 'shift': '闪', 'lshift': '闪'}
MOUSE_LABELS = {'left': 'A', 'right': '闪'}
SWITCH_KEYS = ('1', '2', '3', '4')
ATTACK, EXECUTE = 'A', 'F'
HOLD_PREFIX = '长按'
HOLD_ATTACK = HOLD_PREFIX + ATTACK
CAN_HOLD = ('A', 'E', 'Q', 'R')
INSTANT = ('跳', '闪')  # 按下就动的

# 按住到这么久算长按, 点一下都不到 0.1 秒
HOLD = 0.2
# 同一个技能键隔这么久以内又按, 还算这一下(轴里会一直按到放出来)
SAME = 0.8
# 长按松开这么久以内又按住, 还是同一下(轴里有一拍一拍按住的)
AGAIN = 0.2
# 技能键按完这么久还在点左键, 才算开始普攻: 连按技能时中间常夹着左键
SETTLE = 0.3
# 按了切人键以后这么久以内的左键不算: 等换人时会一直点
AFTER_SWITCH = 0.35
# 按了切人键以后这么久以内, 队伍栏没认全也信, 只要认出来的就是要切的那个人; 刚切下场的这么久以内也切不回来
SWITCH_TRUST = 1.0
# 能换的时候按下切人键 0.02 秒就换了, 日志里换人之前这么久以内按的就是换成谁
SWITCH_DONE = 0.3

# 一招是哪个键打出来的: 在上一招以后(最多往前 CAUSE 秒)按过的键里找
CAUSE = 0.8
NORMAL_NAME = re.compile('普攻|平[Aa]')
ATTACK_NAME = re.compile('普攻|平[Aa]|攻击|反击')
SKILL_NAME = re.compile('技能|切人|变身|预备|[eE](?![a-zA-Z])')
# 只点过左键也不算普攻: 长按打出来的重击, 或者更早按的大招、声骸、闪避这时候才放出来
NEVER_NAME = re.compile('长按|重击|蓄力|大招(?!摩托派生)|解放|幻象|闪(?!避反击)|QTE|qte|变奏|延奏|破弱')
# 名字一看就是哪个键的; 别的算最后按的那个技能键的
OWN_NAME = {'Q': re.compile('幻象'), 'R': re.compile('大招|解放'), '闪': re.compile('闪'),
            HOLD_ATTACK: re.compile('重击|蓄力')}
# 处决打出来的那一招。F 是夹在别的键中间一直按的, 多半没有东西可处决
EXECUTE_NAME = '破弱'
# 刚出手这么久以内就被别的招顶掉, 看不出来打了, 不算
MIN_HIT = 0.12
# 按住左键的第一刀不到这么久就会变成重击, 超过了才是一下普攻
CHARGE = 0.3
# 上场时游戏自己打出来的那一下, 和换人是同一刻
SWAP_IN = 0.03
# 日志这么久没有新的就当读不到了
LOG_DEAD = 2.0

# 找以前的同一段时, 往前最多对几次上场
CONTEXT = 4
# 每支队留最近几局
KEEP_RUNS = 3
# 对不上时的代价: 以前按过这次没按 / 这次多按了
SKIPPED, EXTRA = 0.7, 1.5
_START = object()
INF = float('inf')


def align(pressed, flow):
    """已经按的对到以前那段的哪儿了: (代价, 走到第几个)。后面还没按的不算代价。"""
    row = [i * SKIPPED for i in range(len(flow) + 1)]
    for key in pressed:
        above, row = row, [row[0] + EXTRA]
        for i, expected in enumerate(flow):
            best = min(above[i + 1] + EXTRA, row[i] + SKIPPED)
            row.append(min(best, above[i]) if key == expected else best)
    cost = min(row)
    return cost, row.index(cost)


def _seconds(began, ended):
    """长按按了几秒, 点一下的和没松开过的是 0。"""
    return round(ended - began, 2) if began < ended < INF else 0


def _is_attack(event, keys):
    """日志里这一招是不是点左键打出来的普攻。keys: 上一招以后按过的键{标签: 最后一下}。"""
    name = event['n']
    if NEVER_NAME.search(name):
        return False
    if event['how'] == 'bp':
        return not SKILL_NAME.search(name)
    if keys.keys() == {ATTACK} or NORMAL_NAME.search(name):
        return True
    return ATTACK in keys and ATTACK_NAME.search(name) is not None and not SKILL_NAME.search(name)


def _skill_of(event, keys):
    """日志里这一招是哪个技能键放出来的, 看不出来是 None。"""
    for label, words in OWN_NAME.items():
        if words.search(event['n']):
            return label if label in keys else None
    others = [label for label in keys if label not in (ATTACK, 'Q')]  # 声骸的招名里都有幻象
    return max(others, key=keys.get, default=None)


class Turn:
    """一次上场。keys 是按键看到的 [[标签, 第一下, 最后一下]], skills 是里面不算普攻的;
    moves 是游戏日志里出的招: [(日志里那条, 上一招以后按过的键{标签: 最后一下})]。"""

    def __init__(self, slot, since):
        self.slot = slot
        self.since = since
        self.exact = False  # since 已经按游戏日志里的换人对准了
        self.keys = []
        self.skills = []
        self.moves = []
        self._attack = None

    def steps(self, now, holding=None, until=INF, attacks=False):
        """按过的键, 按先后: [(标签, 从哪一刻按住, 哪一刻松开)], 没松开的是 INF; 点一下的后两个都是 0。
        now: 游戏日志写到哪一刻了, 读不到是 None; holding: 左键从这时候按着还没松, 是点还是长按还不知道;
        until: 这一刻以后打出来的不算这一段的; attacks: 以前打到这儿接着的是普攻。"""
        if now is None:
            return [(label, first, last) if label.startswith(HOLD_PREFIX) else (label, 0, 0) for label, first, last in self.keys]
        marks, attacking, out = self._read(now, until if holding is None else min(until, holding - 0.02))
        marks = [(t, label, 0, 0) for t, label in marks]
        for label, first, last in self.skills:
            hold = label.startswith(HOLD_PREFIX)
            if first in out:
                times = [first] + out[first][1:] if label in INSTANT else out[first]
                for i, t in enumerate(times):
                    # 先连着打了几下普攻的, 从蓄出来那一刻算起
                    began = first if i == 0 and first not in attacking else t
                    marks.append((t, label, began, last) if hold else (t, label, 0, 0))
            elif label != HOLD_ATTACK or first not in attacking and not (attacks and last == INF):
                # 还没放出来的先标上: 技能键会一直按到放出来, 按最后一下排
                marks.append((first, label, first, last) if hold else (first if label in INSTANT else last, label, 0, 0))
        return [step for _, *step in sorted(marks, key=lambda mark: mark[0])]

    def _read(self, now, until):
        """游戏日志里的招都是哪个键打出来的: 普攻和处决 [(哪一刻, 标签)]; 哪几次按住左键其实是在连着打普攻{按下的时刻};
        技能键和蓄力是哪几刻放出来的{按下的时刻: [出招的时刻]}。"""
        marks, attacking, out = [], set(), {}
        holds = [(first, last) for label, first, last in self.skills if label == HOLD_ATTACK]
        # 上场自带的那一下, 一上来就放技能的话会被顶掉
        starts_with_attack = bool(self.keys) and self.keys[0][0] == ATTACK
        last_event = None
        for event, keys in self.moves:
            before, last_event = last_event, event
            t, lasted = event['t'], event.get('d')
            if event['k'] != 'skill' or t >= until or event['how'] == 'bp' and not starts_with_attack:
                continue
            if EXECUTE in keys:
                marks.append((t, EXECUTE))
                continue
            hold = next((first for first, last in holds if first - 0.02 <= t <= last), None)
            if _is_attack(event, keys) if hold is None else (NORMAL_NAME.search(event['n'])
                                                             and not NEVER_NAME.search(event['n'])):
                may_charge = hold is not None and t - hold < CHARGE  # 刚按下去的这一刀可能会变成重击
                if lasted is not None and lasted < (CHARGE if may_charge else MIN_HIT):
                    continue
                if hold is not None:
                    attacking.add(hold)
                if marks and marks[-1][1] == ATTACK and t - marks[-1][0] < MIN_HIT:
                    marks.pop()  # 同一下日志里有时记两条
                if lasted is not None or not may_charge or now - t >= CHARGE:
                    marks.append((t, ATTACK))
            elif hold is not None and (keys.keys() <= {ATTACK} or OWN_NAME[HOLD_ATTACK].search(event['n'])):
                # 先打了几下普攻才蓄出来的, 按蓄出来那一刻排
                out.setdefault(hold, [t if hold in attacking else hold])
            else:
                skill = _skill_of(event, keys)
                for label, first, last in self.skills:
                    if label == skill and first - 0.02 <= t <= last + SETTLE:
                        times = out.setdefault(first, [])
                        # 一直按着能接着放好几段(E、跳), 一闪而过的不算
                        if times and lasted is not None and lasted < MIN_HIT:
                            continue
                        # 前一条没收尾又来一条的是同一下: 空按时每按一次都会记一条
                        if times and times[-1] == before['t'] and before.get('d', 0) < MIN_HIT:
                            times.pop()
                        times.append(t)
        return marks, attacking, out

    def press(self, label, t):
        if label == ATTACK:
            self._press_attack(t)
            return
        if label == EXECUTE:
            return  # 有没有处决要看日志
        self._attack = None
        if label.startswith(HOLD_PREFIX):
            if self.keys and self.keys[-1][0] == label and t - self.keys[-1][2] < AGAIN:
                self.keys[-1][2] = INF
                return
            key = [label, t, INF]
            self.keys.append(key)
            self.skills.append(key)
            return
        if [key[0] for key in self.keys[-2:]] == [label, ATTACK] and t - self.keys[-2][2] < SAME:
            self.keys.pop()  # 技能键是和左键轮着按的, 还没放出来
        for keys in (self.keys, self.skills):
            if keys and keys[-1][0] == label and t - keys[-1][2] < SAME:
                keys[-1][2] = t
            else:
                keys.append([label, t, t])

    def _press_attack(self, t):
        last = self.keys[-1] if self.keys else None
        if last is None or last[0].startswith(HOLD_PREFIX):
            self.keys.append([ATTACK, t, t])
        elif last[0] == ATTACK:
            last[2] = t
        else:
            if self._attack is None:
                self._attack = t
            if t - last[2] >= SETTLE:
                self.keys.append([ATTACK, self._attack, t])
                self._attack = None

    def release(self, label, t):
        """长按的松开了。"""
        for key in reversed(self.skills):
            if key[0] == label:
                key[2] = min(key[2], t)
                return


class KeyFlow:
    """一支队的按键流程。feed() 喂 watch 的事件(按发生顺序), feed_log() 喂游戏日志的, 没有新事件时叫 tick();
    都是显示要变就返回真。pressed/coming 是现在要显示的, held 是最后按的那个长按 (从哪一刻按住, 一共按几秒):
    还没松的照以前这一步按了多久, 不知道是 0; 最后按的不是长按就是 None。"""

    def __init__(self, runs=()):
        # 以前打的几局, 新的在后: [[(号位, [标签], [按几秒])]]
        self.past = [list(run) for run in runs]
        self.turns = []
        self.pressed = []
        self.held = None
        self.team = {}
        self.size = 3
        self.hidden = False
        self._late = False     # 打到一半才开始看的, 前面打了什么不知道
        self._seen = False     # 队伍栏认出过在场的人没有
        self._labels = dict(KEY_LABELS)
        self._down = {}
        self._recent = collections.deque(maxlen=64)
        self._switch = None    # 最后按的切人键: (时刻, 号位), 换好了就清掉
        self._switches = collections.deque(maxlen=16)
        self._slots = {}       # 日志里的实体号是几号位, 换上来过一次就知道了
        self._log_at = None    # 游戏日志读到哪一刻了
        self._moved = 0.0      # 上一招什么时候出的
        self._swap = None      # 日志里最近一次换人: (时刻, 实体号)
        self._t = 0.0
        self._shown = None
        self._dirty = False
        self._again_until = None
        self._choices = []
        self._flow = self._times = ()
        self._at = 0

    @property
    def turn(self):
        return self.turns[-1] if self.turns else None

    @property
    def coming(self):
        return list(self._flow[self._at:])

    @property
    def cls(self):
        return self.team.get(self.turn.slot) if self.turns else None

    # --- 按键和谁在场上 ---------------------------------------------------------------

    def feed(self, event):
        kind = event.get('e')
        self._t = max(self._t, event.get('t', 0))
        if kind == 'in':
            self._input(event)
        elif kind == 'field':
            self._field(event)
        elif kind == 'start':
            self.team = {char['i']: char.get('cls') or char.get('n') for char in event.get('team') or () if char}
            self.size = len(self.team) or 3
            self._late = bool(event.get('late'))
            for role, label in ROLE_LABELS.items():
                key = (event.get('keys') or {}).get(role)
                if key:
                    self._labels[str(key).lower()] = label
            if event.get('on') in self.team:
                self._choose(event['on'])
                self.turns.append(Turn(event['on'], 0.0))
        self._dirty = True
        return self._update()

    def tick(self, t):
        """按住的键到点了变成长按; 日志断了就退回按点左键算。"""
        self._t = max(self._t, t)
        promoted = self._holds(t)
        log_expired = self._log_at is not None and t - self._log_at > LOG_DEAD
        if log_expired:
            self._log_at = None
        again_due = self._again_until is not None and self._t >= self._again_until
        if not (self._dirty or promoted or log_expired or again_due):
            return False
        return self._update()

    def _holds(self, t):
        promoted = False
        for key, (label, since) in tuple(self._down.items()):
            if label is None:
                continue
            hold = HOLD_PREFIX + label if label in CAN_HOLD else label
            if t - since >= HOLD:
                self._down[key] = (None, since)
                self._press(hold, since)
                promoted = True
        return promoted

    def _input(self, event):
        action, key, t = event.get('a'), str(event.get('k') or ''), event['t']
        self._holds(t)
        mouse = action in ('click', 'md', 'mu')
        if not mouse and key in SWITCH_KEYS:
            if action != 'ku':
                self._switch = (t, SWITCH_KEYS.index(key))
                self._switches.append(self._switch)
            return
        label = (MOUSE_LABELS if mouse else self._labels).get(key)
        if label is None:
            return
        if action in ('md', 'kd'):
            if key not in self._down:
                self._down[key] = (label, t)
                self._recent.append((t, label))
            return
        if key in self._down:  # 松开了。有的轴按下以后不松, 直接用点一下代替
            tapped, since = self._down.pop(key)
            if tapped is not None:
                self._press(tapped, since)
            elif self.turns:
                self.turn.release(HOLD_PREFIX + label, t)
        if action in ('click', 'key'):
            self._recent.append((t, label))
            held = event.get('dt', 0)
            if held >= HOLD and label in CAN_HOLD:
                self._press(HOLD_PREFIX + label, t)
                if self.turns:
                    self.turn.release(HOLD_PREFIX + label, t + held)
            else:
                self._press(label, t)

    def _press(self, label, t):
        if not self.turns:
            return
        if self.hidden and label == ATTACK:
            return  # 大招演出时框架会一直点左键
        if label == ATTACK and self._switch is not None and 0 <= t - self._switch[0] < AFTER_SWITCH:
            return
        self.turn.press(label, t)

    def _field(self, event):
        t, slot = event['t'], event.get('i', -1)
        self._holds(t)
        self.hidden = not event.get('team')
        if self.hidden or slot < 0:
            return
        # 号码没认全的那几帧(HUD 淡入淡出)认的人不准, 除非就是刚按的切人键
        if event.get('cnt', self.size) < self.size and not (
                self._switch is not None and self._switch[1] == slot and t - self._switch[0] < SWITCH_TRUST):
            return
        last, first, swap = self.turn, not self._seen, self._swap
        self._seen = True
        if last is None:
            self._enter(slot, 0.0)
        elif last.slot == slot:
            if self._switch is not None and self._switch[1] == slot:
                self._switch = None  # 日志先看到、已经换过去了
            return
        elif first and self._switch is None:
            # 没换过人, 是开局时认错了: 已经按的都是这个人的
            self.turns.pop()
            self._choose(slot)
            last.slot = slot
            self.turns.append(last)
            return
        elif last.exact and t - last.since < SWITCH_TRUST and slot in [turn.slot for turn in self.turns[-2:-1]]:
            return  # 看的还是换人以前的画面
        else:
            self._enter(slot, t)
            if swap is not None and last.since < swap[0] and t - swap[0] < SWITCH_TRUST:
                self._align(*swap)
        self._switch = None

    def _enter(self, slot, t):
        self._choose(slot)
        self.turns.append(Turn(slot, t))

    def _align(self, t, who, turn=None):
        """这一段改成从日志里换人的准时刻算起, 那以后打出来的都归它。"""
        turn = turn or self.turn
        turn.since, turn.exact = t, True
        self._slots[who] = turn.slot
        at = self.turns.index(turn)
        if at:
            last = self.turns[at - 1]
            turn.moves[:0] = [move for move in last.moves if move[0]['t'] >= t]
            last.moves = [move for move in last.moves if move[0]['t'] < t]

    # --- 游戏日志 --------------------------------------------------------------------

    def reset_log(self):
        """Keep observed key presses while discarding stale entity associations."""
        self._slots.clear()
        self._swap = self._log_at = None
        self._moved = 0.0
        self._dirty = True

    def feed_log(self, events, at):
        """游戏日志里新的事件(gamelog 的格式), at 是日志写到哪一刻了。"""
        self._log_at = at
        for event in events:
            if event['t'] < 0:
                continue
            if event['k'] == 'swap':
                self._swapped(event['t'], event['w'])
            elif event['k'] in ('rej', 'skill_end') and 't0' in event:
                self._correct_skill(event)
            elif event['k'] == 'skill':
                if 't0' in event and self._correct_skill(event):
                    continue
                execute = EXECUTE_NAME in event['n']
                if not execute and event['how'] not in ('in', 'cache', 'bp'):
                    continue
                turn = next((turn for turn in reversed(self.turns) if turn.since <= event['t'] + 0.005), None)
                keys = {EXECUTE: event['t']} if execute else self._cause(event)
                if turn is not None and keys is not None:
                    turn.moves.append((event, keys))
                if not execute:
                    self._moved = event['t']
        self._dirty = True
        return self._update()

    def _correct_skill(self, update):
        """A rejection or short duration can arrive after the previous UI tick."""
        for turn in reversed(self.turns):
            for index in range(len(turn.moves) - 1, -1, -1):
                move, keys = turn.moves[index]
                if (move['t'], move['w'], move.get('id')) != (update['t0'], update['w'], update['id']):
                    continue
                if update['k'] == 'skill':
                    turn.moves[index] = (update, keys)
                    if self._moved == move['t']:
                        self._moved = update['t']
                elif update['k'] == 'rej':
                    turn.moves.pop(index)
                    if self._moved == move['t']:
                        self._moved = next((prev['t'] for old in reversed(self.turns)
                                            for prev, cause in reversed(old.moves) if EXECUTE not in cause), 0.0)
                else:
                    turn.moves[index] = ({**move, 'd': update['d']}, keys)
                return True
            if turn.since < update['t0'] - SWITCH_TRUST:
                break

    def _swapped(self, t, who):
        """日志里换人了。队伍栏要晚几十毫秒才认出来, 有的轴一两秒才看一眼, 知道换成谁就不等它。"""
        self._swap = (t, who)
        slot = self._slots.get(who)
        if slot is None:
            slot = next((slot for at, slot in reversed(self._switches) if t - SWITCH_DONE < at <= t + 0.005), None)
        turn = next((turn for turn in self.turns[-4:] if not turn.exact and slot in (None, turn.slot)
                     and t - 0.02 <= turn.since < t + SWITCH_TRUST), None)
        if turn is None and slot in self.team and self.turns and t > self.turn.since:
            if slot != self.turn.slot:
                self._enter(slot, t)
            turn = self.turn
        if turn is not None:
            self._align(t, who, turn)

    def _cause(self, event):
        """这一招可能是哪些键打出来的{标签: 最后一下}。游戏自己接的没有键(None), 只有上场自带的那一下当左键的。"""
        t, swap = event['t'], self._swap
        if event['how'] == 'bp':
            return {ATTACK: t} if swap is not None and swap[1] == event['w'] and t - swap[0] < SWAP_IN else None
        return {label: at for at, label in self._recent
                if max(self._moved, t - CAUSE) < at <= t + 0.005 and label != EXECUTE}

    # --- 接下来按什么 -----------------------------------------------------------------

    def _update(self):
        self._dirty = False
        if not self.turns:
            self._again_until = None
            return False
        now, swap = self._log_at, self._swap
        tapped, since = self._down.get('left', (None, None))
        # 日志先看到换人、队伍栏还没认出来: 那以后打出来的是下一个人的
        ahead = now is not None and swap is not None and swap[0] > self.turn.since and now - swap[0] < SWITCH_TRUST
        steps = self.turn.steps(now, since if tapped is not None else None,
                                swap[0] if ahead else INF, self.coming[:1] == [ATTACK])
        self.pressed = [label for label, _, _ in steps]
        _, began, ended = steps[-1] if steps else (None, 0, 0)
        whole = _seconds(began, ended)
        raw_ended = ended
        if raw_ended and raw_ended != INF:
            if self._t < raw_ended:
                self._again_until = raw_ended
            elif self._t - raw_ended < AGAIN:
                self._again_until = raw_ended + AGAIN
            else:
                self._again_until = None
        else:
            self._again_until = None
        if ended and self._t - ended < AGAIN:
            # 刚松开的可能马上又按住, 过一会儿才算按完。松开的时刻还没到: 代码里写好了按多久的, 一按就知道
            whole, ended = whole if self._t < ended else 0, INF
        shown = (len(self.turns), self.turn.slot, self.pressed, began, ended, whole)
        if shown == self._shown:
            return False
        self._shown = shown
        self._follow()
        self.held = None
        if ended:
            known = self._at and self._flow[self._at - 1] == self.pressed[-1]
            self.held = began, whole or (self._times[self._at - 1] if known else 0)
        return True

    def _history(self):
        """这一局打过的: [(号位, [标签], [按几秒])]。一个键都没按的不算上过场(开局那一下会认错人)。"""
        run = []
        for turn, end in zip(self.turns, [turn.since for turn in self.turns[1:]] + [INF]):
            if turn.keys:
                steps = turn.steps(self._log_at)
                # 有的轴按着就换人
                run.append((turn.slot, [label for label, _, _ in steps],
                            [_seconds(began, min(ended, end)) for _, began, ended in steps]))
        return run

    def _choose(self, slot):
        self._choices = self._find(slot)
        self._flow, self._times = self._choices[0] if self._choices else ((), ())
        self._at = 0

    def _find(self, slot):
        """以前的同一段都按了什么 [(标签, 按几秒)], 最像的排前面: 先看前几次上场的人对得上几个, 一样多的看哪次近。
        一个都对不上的不是同一段, 不拿来猜。"""
        history = self._history()
        now = [None if self._late else _START] + [turn[0] for turn in history]
        runs, found = self.past + [history], []
        for age, run in enumerate(runs):
            who = [_START] + [turn[0] for turn in run]
            # 以前那几局的最后一段是打到一半结束的, 不算
            for i in range(1, len(who) - (run is not history)):
                if who[i] != slot:
                    continue
                same = 0
                while same < min(CONTEXT, i, len(now)) and who[i - 1 - same] == now[-1 - same]:
                    same += 1
                if same:
                    found.append((same, age, i))
        flows = {}
        for _, age, i in sorted(found, reverse=True):
            _, keys, times = runs[age][i - 1]
            flows.setdefault(tuple(keys), times)
        return list(flows.items())

    def _follow(self):
        """按了新的键: 看走到哪了; 对不上时换成以前按过的更像的那种。"""
        cost, self._at = align(self.pressed, self._flow)
        if cost <= 0:
            return
        for flow, times in self._choices:
            other, at = align(self.pressed, flow)
            if other < cost:
                cost, self._flow, self._times, self._at = other, flow, times, at

    # --- 存 -------------------------------------------------------------------------

    def runs(self):
        """留给下一局用的几局。"""
        run = self._history()
        # 一段都没打完的、从半截看起的没有用, 别把以前的挤掉
        return (self.past + ([run] if len(run) > 1 and not self._late else []))[-KEEP_RUNS:]


def flow_path(team):
    return os.path.join(FLOW_DIR, '__'.join(team) + '.json')


def load_runs(path):
    try:
        with open(path, encoding='utf-8') as f:
            return [[(int(slot), [str(key) for key in keys], [float(time) for time in times]) for slot, keys, times in run]
                    for run in json.load(f)['runs']]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def save_runs(path, runs):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part = path + '.part'
    with open(part, 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'runs': runs}, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(part, path)
