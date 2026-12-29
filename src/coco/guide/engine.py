"""Fixed-order manual guide. All timestamps are event wall times, never drain times."""
import re
from collections import deque
from dataclasses import dataclass
from itertools import groupby

from .model import Plan


@dataclass(frozen=True)
class View:
    section: str
    lap: int
    slot: int
    current: str
    note: str
    upcoming: tuple[str, ...]
    warning: str
    status: str
    stopped: bool
    progress: tuple[int, int] | None = None
    future_slots: tuple[int, ...] = ()


@dataclass(frozen=True)
class _Step:
    section: str
    slot: int
    key: str
    text: str
    note: str = ''
    attacks: tuple[str, ...] = ()


def _compile(plan):
    """A switch belongs to the outgoing visit. The opening never repeats."""
    steps = []
    loop_slot = plan.sections[plan.loop_start].turns[0].slot

    def switch_to(slot):
        if steps and steps[-1].slot != slot:
            prev = steps[-1]
            steps.append(_Step(prev.section, prev.slot, str(slot), f'切 {slot} 号位'))

    for i, section in enumerate(plan.sections):
        for line, turn in enumerate(section.turns):
            switch_to(turn.slot)
            if i == plan.loop_start and not line:
                start = len(steps)
            for attack, actions in groupby(turn.actions, lambda a: _attack(a.token)):
                if not attack:
                    steps.extend(_Step(section.name, turn.slot, a.token.removeprefix('长'), a.token, a.note)
                                 for a in actions)
                    continue
                group = list(actions)
                attacks = []
                for action in group:
                    token = action.token
                    attacks.extend(['A'] * int(token[2:]) if token.startswith('A×') else [token])
                steps.append(_Step(section.name, turn.slot, 'A', ' '.join(a.token for a in group),
                                   ' · '.join(a.note for a in group if a.note), tuple(attacks)))
    switch_to(loop_slot)
    return steps, start


def _attack(token):
    return token.startswith('A') or token == '重击'


_NORMAL = re.compile(r'(?:普攻|普通攻击|平A|^A(?=\d|$))(?:[\s_·-]*第?([0-9]+|[一二三四五六七八九]))?', re.I)
_IGNORE = re.compile('被动|协同|变奏|延奏|触发|判断|闪避|反击|破弱|QTE', re.I)


def _action(name):
    if _IGNORE.search(name):
        return ''
    if '幻象' in name or '声骸' in name or name == 'Q':
        return 'Q'
    if '大招' in name or '解放' in name or name == 'R':
        return 'R'
    if '技能' in name or name == 'E':
        return 'E'
    if '重击' in name or '蓄力' in name or '长按普攻' in name:
        return '重击'
    match = _NORMAL.search(name)
    if not match:
        return ''
    n = match[1]
    if not n:
        return 'A'
    return 'A' + str(int(n) if n.isdigit() else ' 一二三四五六七八九'.index(n))


@dataclass
class _Play:
    index: int                 # Absolute, including every loop and short return visit.
    step: _Step
    since: float               # Earliest event that can belong to this step.
    count: int = 0
    at: float = 0.0            # Key press, actual cast or skip time.
    retry: float = 0.0
    state: str = ''
    held_since: float | None = None


class Engine:
    def __init__(self, plan: Plan):
        self._steps, self._loop = _compile(plan)
        self._current = _Play(0, self._steps[0], 0)
        self._past = deque(maxlen=48)
        self._requests = {}
        self._seen = deque(maxlen=128)
        self._actors = {}
        self._hud = None
        self._conflict = None
        self._warning = ''
        self._status = '进行中'
        self._stopped = False

    def _step(self, index):
        if index >= self._loop:
            index = self._loop + (index - self._loop) % (len(self._steps) - self._loop)
        return self._steps[index]

    def view(self) -> View:
        play = self._current
        step = play.step
        lap = 0 if play.index < self._loop else 1 + (play.index - self._loop) // (len(self._steps) - self._loop)
        future = tuple(self._step(play.index + i) for i in range(1, 5))
        upcoming = tuple(s.text for s in future)
        slots = tuple(int(s.key) if s.key.isdigit() else s.slot for s in future)
        progress = (play.count, len(step.attacks)) if step.attacks else None
        return View(step.section, lap, step.slot, step.text, step.note, upcoming,
                    self._warning, self._status, self._stopped, progress, slots)

    def _advance(self, at, state):
        play = self._current
        play.at, play.state = at, state
        self._past.append(play)
        self._current = _Play(play.index + 1, self._step(play.index + 1), at)

    def _target(self, key):
        """Only an adjacent action or the next prescribed switch can bridge a gap."""
        play = self._current
        if key == play.step.key:
            return play.index
        if key.isdigit():
            for i in range(play.index, play.index + len(self._steps)):
                switch = self._step(i).key
                if switch.isdigit():
                    return i if switch == key else None
        elif play.step.attacks and self._step(play.index + 1).key == key:
            return play.index + 1
        return None

    def _accept(self, key, at, pending):
        target = self._target(key)
        if target is None:
            return
        self._warning = ''
        while self._current.index < target:
            self._advance(at, 'skipped')
        if self._current.step.text.startswith('长'):
            # The release cue belongs to the current tile even if the cast starts now.
            if self._current.held_since is None:
                self._current.held_since = at
                self._current.state = 'pending'
                self._status = f'{self._current.step.text} 进行中'
            return
        self._finish(at, pending)

    def _finish(self, at, pending):
        text = self._current.step.text
        self._status = f'{text} 待确认' if pending else f'已确认 {text}'
        self._advance(at, 'pending' if pending else 'done')

    def press(self, key: str, at: float, down: bool = True):
        play = self._current
        if self._stopped or at < play.since:
            return
        if key == 'A':
            if play.step.attacks:
                label = '重击' if play.step.attacks[play.count] == '重击' else '普攻'
                if down:
                    play.state = 'attacking'
                    self._status = f'{label}进行中'
                elif play.state == 'attacking':
                    play.state = ''
                    self._status = f'{label}待确认'
            return
        if not down:
            if play.held_since is not None and play.step.key == key and at >= play.held_since:
                self._finish(at, play.state == 'pending')
            return
        if key.isdigit() and int(key) == self._current.step.slot:
            return
        if key in ('E', 'Q', 'R') and self._past and not play.step.text.startswith('长'):
            prev = self._past[-1]
            if (prev.step.key == key and prev.state == 'pending' and prev.held_since is None
                    and at - max(prev.at, prev.retry) < 0.3):
                prev.retry = at
                return
        self._accept(key, at, key in ('E', 'Q', 'R', '1', '2', '3'))

    def _pending(self, key, slot, at):
        held = self._current
        if (held.held_since is not None and held.state == 'pending' and held.step.key == key
                and held.step.slot == slot and at >= held.held_since - 0.002):
            return held
        for play in reversed(self._past):
            if at - max(play.at, play.retry) > 1.0:
                break
            began = play.at if play.held_since is None else play.held_since
            if (play.state == 'pending' and play.step.key == key and at >= began - 0.002
                    and (key.isdigit() or play.step.slot == slot)):
                return play

    def _resolve(self, play, ok):
        latest = play is not self._current and play is self._past[-1] and not self._current.count
        if ok:
            play.state = 'done'
            if latest and not self._current.state:
                self._status = f'已确认 {play.step.text}'
            return
        self._warning = f'{play.step.text} 未成功'
        play.state = 'failed'
        play.held_since = None
        if latest and (self._current.held_since is None or play.step.key.isdigit()):
            self._current = self._past.pop()
        if play is self._current:
            self._status = '请重试'

    def _hit(self, token, slot, at):
        play = self._current
        if at < play.since:
            # A flushed batch can span several visits by the same actor.
            play = next((p for p in reversed(self._past)
                         if p.step.slot == slot and p.since <= at <= p.at and p.step.attacks), None)
        if not play or slot != play.step.slot or play.count >= len(play.step.attacks):
            return
        expected = play.step.attacks[play.count]
        if token != expected and not (expected == 'A' and token.startswith('A')):
            if play is self._current:
                if token == 'A' or expected == '重击':
                    self._status = f'{expected} 待确认'
                else:
                    self._warning = f'目标 {expected}，实际 {token}'
            return
        play.count += 1
        done = play.count == len(play.step.attacks)
        if play is self._current:
            self._warning = ''
            play.state = ''
            self._status = f'已确认 {token}'
            if done:
                self._advance(at, 'done')
            else:
                self._status += f' · {play.count}/{len(play.step.attacks)}'
        elif done:
            play.state = 'done'

    def _skill(self, event, slot):
        kind = event['k']
        at = event.get('t0', event['t'])
        ref = (event.get('w'), event.get('id'), at)
        if ref in self._seen:
            return
        requested = self._requests.pop(ref, None)
        if kind == 'rej' and 't0' in event and not requested:
            return
        if kind == 'skill_end':
            if requested is None:
                return
            token = requested[0]
        else:
            token = _action(event.get('n', ''))
            how = event.get('how')
            if kind == 'skill' and how not in ('in', 'cache') and not (how == 'bp' and _attack(token)):
                return
        if requested:
            if slot and requested[1] and slot != requested[1]:
                return
            slot = slot or requested[1]
            token = token or requested[0]
        if event.get('requested'):
            if len(self._requests) >= 128:
                del self._requests[next(iter(self._requests))]
            self._requests[ref] = token, slot
            return
        if not token or not slot:
            return
        self._seen.append(ref)
        if _attack(token):
            if kind != 'rej':
                self._hit(token, slot, at)
            return
        play = self._pending(token, slot, at)
        if play and (kind != 'rej' or at >= play.retry - 0.002):
            self._resolve(play, kind != 'rej')

    def _field(self, slot, at, visual=False):
        play = self._pending(str(slot), slot, at)
        if play:
            self._resolve(play, True)
        if at < self._current.since:
            return
        if slot == self._current.step.slot or play:
            if self._conflict:
                self._warning = ''
            self._conflict = None
            return
        # A frame or possess log showing the previous actor can trail several inputs.
        switch = next((p for p in reversed(self._past) if p.step.key.isdigit()), None)
        if switch and switch.step.slot == slot:
            if at - switch.at < (0.65 if visual else 0.15):
                return
            committed = self._current.count or self._current.state == 'done' or any(
                p.index > switch.index and (p.state == 'done' or p.count) for p in self._past)
            if visual and switch.state == 'pending' and not committed:
                while self._past[-1] is not switch:
                    self._past.pop()
                self._resolve(switch, False)
                return
        if self._target(str(slot)) is not None:
            self._accept(str(slot), at, False)
            self._conflict = None
        elif not self._conflict or self._conflict[0] != slot:
            self._conflict = slot, at
            self._warning = f'当前 {slot} 号位，请回到 {self._current.step.slot} 号位'
        elif at - self._conflict[1] > 1.5:
            self._stopped = True
            self._status = '跟轴中止'
            self._warning = '无法定位当前上场段，请重新开始'

    def feed(self, events: list[dict], gap=False):
        if self._stopped:
            return
        if gap:
            self._requests.clear()
            self._actors.clear()
            if self._conflict:
                self._warning = ''
            self._hud = self._conflict = None
            self._status = '日志中断 · 待确认'
        for event in events:
            if self._stopped:
                return
            kind = event['k']
            if kind not in ('skill', 'skill_end', 'rej', 'swap_exec', 'possess'):
                continue
            slot = event.get('slot')
            if kind in ('swap_exec', 'possess'):
                if slot:
                    self._field(slot, event['t'])
            else:
                # Skill EntityId and switch identifiers are different namespaces.
                who = event.get('w')
                if who is not None and slot:
                    self._actors[who] = slot
                self._skill(event, slot or self._actors.get(who))

    def observe(self, slot: int | None, at: float, cooldowns: frozenset[str] = frozenset()):
        if self._stopped or slot is None:
            return
        old = self._hud
        if old and at < old[2]:
            return
        self._hud = slot, cooldowns, at
        self._field(slot, at, visual=True)
        if old and old[0] == slot:
            for key in cooldowns - old[1]:
                play = self._pending(key, slot, at)
                if play:
                    self._resolve(play, True)
