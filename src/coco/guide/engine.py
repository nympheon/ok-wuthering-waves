"""Fixed-order manual guide. All timestamps are event wall times, never drain times."""
import re
from collections import deque
from dataclasses import dataclass, field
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
    step_id: int = 0
    feedback_id: int = 0
    feedback: str = ''
    active: bool = True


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
_SKILLS = ('E', 'Q', 'R')
_MATCH_SECONDS = 1.0
_TAP_SECONDS = .3
_SWITCH_GRACE = .65
_IMAGE_PRIORITY = .100
_SIMPLE_TAPS = ('闪', '跳', 'F')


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
    attack_started: bool = False


@dataclass
class _SkillBurst:
    """Only the most recent tap skill can absorb more presses on this visit."""
    play: _Play
    inputs: deque[tuple[str, float, bool]] = field(default_factory=lambda: deque(maxlen=64))
    begin: tuple | None = None  # actor, skill id, actual BeginSkill time
    ended: float | None = None

    def discard(self, through):
        while self.inputs and self.inputs[0][1] <= through:
            self.inputs.popleft()


class Engine:
    def __init__(self, plan: Plan):
        self._steps, self._loop = _compile(plan)
        self._current = _Play(0, self._steps[0], 0)
        self._past = deque(maxlen=48)
        self._burst = None
        self._requests = {}
        self._seen = deque(maxlen=128)
        self._actors = {}
        self._hud = None
        self._last_image = None
        self._field_at = self._prefer_until = 0.
        self._switch_log = None
        self._conflict = None
        self._warning = ''
        self._status = '进行中'
        self._stopped = False
        self._feedback_id = 0
        self._feedback = ''

    def _signal(self, result):
        # Keep the last result stable across redraws, including consecutive hits.
        self._feedback_id += 1
        self._feedback = result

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
                    self._warning, self._status, self._stopped, progress, slots,
                    play.index, self._feedback_id, self._feedback)

    def _advance(self, at, state):
        play = self._current
        play.at, play.state = at, state
        self._past.append(play)
        self._current = _Play(play.index + 1, self._step(play.index + 1), at)
        self._burst = None
        if state != 'skipped' and play.step.key in _SKILLS and (play.held_since is None or self._current.step.attacks):
            self._burst = _SkillBurst(play)

    def _target(self, key):
        """Only an adjacent action or the next prescribed switch can bridge a gap."""
        play = self._current
        if key == play.step.key:
            return play.index
        if key.isdigit():
            # A string of slot keys cannot stand in for an entire visit.
            # A real attack/hold may be cancelled by switching immediately.
            if (self._past and self._past[-1].step.key.isdigit()
                    and not play.attack_started and play.held_since is None):
                return None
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
        if key.isdigit():
            if self._switch_log:
                # A rapid return can beat the image deadline. Keep proof of
                # the intervening visit without flashing an obsolete cue.
                previous, _ = self._switch_log
                previous.state = 'done'
            self._switch_log = None
            self._prefer_until = 0.
            self._conflict = None
        self._warning = ''
        while self._current.index < target:
            self._advance(at, 'skipped')
        if self._current.step.text.startswith('长'):
            # The release cue belongs to the current tile even if the cast starts now.
            if self._current.held_since is None:
                self._burst = None
                self._current.held_since = at
                self._current.state = 'pending'
                self._status = f'{self._current.step.text} 进行中'
            return
        if not pending:
            self._signal('success')
        self._finish(at, pending)

    def _finish(self, at, pending):
        text = self._current.step.text
        self._status = f'{text} 待确认' if pending else f'已确认 {text}'
        self._advance(at, 'pending' if pending else 'done')

    def _retry(self, key, at):
        burst = self._burst
        if not burst or burst.play.step.key != key:
            return False
        prev, step = burst.play, self._current.step
        if step.key == key:
            # A confirmed cast may still be playing. A sustained stream of
            # presses stays one attempt even if confirmation arrives mid-stream.
            gap = at - max(prev.at, prev.retry)
            fresh = self._hud and self._hud[0] == step.slot and 0 <= at - self._hud[2] <= .15
            cooling = fresh and key in self._hud[1]
            active = (prev.state == 'pending' or (burst.begin and burst.ended is None)) and at - prev.at < _MATCH_SECONDS
            # An end delivered late may already have another press after it.
            # Keep that candidate until confirmed, even when a third tap arrives.
            ready = burst.ended is not None and (prev.retry < burst.ended or (fresh and self._hud[2] > prev.retry))
            if not cooling and (ready or (gap >= _TAP_SECONDS and not active)):
                return False
            burst.inputs.append((key, at, True))
        # E -> A1 A2 -> E must not bridge the group on E spam alone.
        # Starting the attack or leaving this step clears the burst.
        prev.retry = at
        return True

    def press(self, key: str, at: float, down: bool = True):
        play = self._current
        if self._stopped or at < play.since:
            return
        # E E Q: Q can arrive before either E reaches disk. Keep it with the
        # ambiguous second tap. A prescribed switch always wins immediately.
        if (self._burst and self._burst.inputs and not key.isdigit()
                and (not down or key != self._burst.play.step.key)):
            # E -> 长E: a genuine hold can be established on release even
            # when both cast logs are missing. Rapid taps keep the hold cue.
            if (not down and key == play.step.key and play.step.text.startswith('长')
                    and at - self._burst.play.retry >= _TAP_SECONDS):
                self._accept(key, self._burst.play.retry, True)
                self._finish(at, True)
                return
            self._burst.inputs.append((key, at, down))
            return
        if key == 'A':
            if play.step.attacks:
                label = '重击' if play.step.attacks[play.count] == '重击' else '普攻'
                if down:
                    self._burst = None
                    play.attack_started = True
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
        if key.isdigit() and int(key) == play.step.slot:
            switch = self._last_switch()
            if switch and switch.state == 'pending' and switch.step.key == key:
                switch.retry = at
            return
        if key in _SIMPLE_TAPS and self._past and self._past[-1].step.key == key:
            prev = self._past[-1]
            if ((play.step.attacks and not play.attack_started)
                    or (play.step.key == key and at - max(prev.retry, prev.at) < _TAP_SECONDS)):
                prev.retry = at
                return
        if self._retry(key, at):
            return
        self._accept(key, at, key in ('E', 'Q', 'R', '1', '2', '3'))

    def _pending(self, key, slot, at):
        held = self._current
        if (held.held_since is not None and held.state == 'pending' and held.step.key == key
                and held.step.slot == slot and at >= held.held_since - 0.002):
            return held
        for play in reversed(self._past):
            if at - max(play.at, play.retry) > _MATCH_SECONDS:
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
            if play is self._current or (latest and not self._current.state and not self._warning):
                self._signal('success')
            return
        self._signal('error')
        self._warning = f'{play.step.text} 未成功'
        play.state = 'failed'
        play.held_since = None
        if latest and (self._current.held_since is None or play.step.key.isdigit()):
            self._current = self._past.pop()
        if play is self._current:
            self._burst = None
            play.retry = 0.
            self._status = '请重试'

    def _hit(self, token, slot, at):
        play = self._current
        if at < play.since:
            # A flushed batch can span several visits by the same actor.
            play = next((p for p in reversed(self._past)
                         if p.step.slot == slot and p.since <= at <= p.at and p.step.attacks), None)
        if not play or slot != play.step.slot or play.count >= len(play.step.attacks):
            return
        if play is self._current:
            self._burst = None
            play.attack_started = True
        expected = play.step.attacks[play.count]
        if token != expected and not (expected == 'A' and token.startswith('A')):
            if play is self._current:
                if token == 'A' or expected == '重击':
                    self._status = f'{expected} 待确认'
                else:
                    self._signal('error')
                    self._warning = f'目标 {expected}，实际 {token}'
            return
        play.count += 1
        done = play.count == len(play.step.attacks)
        if play is self._current:
            self._signal('success')
            self._warning = ''
            play.state = ''
            self._status = f'已确认 {token}'
            if done:
                self._advance(at, 'done')
            else:
                self._status += f' · {play.count}/{len(play.step.attacks)}'
        elif done:
            play.state = 'done'

    def _track_cast(self, event, token, slot, at):
        """Split a rapid double tap only with two casts and two physical presses."""
        burst = self._burst
        if not burst or burst.play.step.key != token or burst.play.step.slot != slot or at < burst.play.at - .002:
            return
        if event['k'] == 'rej':
            burst.discard(at + .002)
            return
        if burst.play.state != 'done':
            return
        # A matched request/end pair can stand in for a missing BeginSkill.
        # An overlapping request can inherit the first cast's end, however.
        ended = event['t'] if event['k'] == 'skill_end' else None
        if ended is not None and burst.begin and (burst.ended is None or at < burst.ended):
            return
        begin = (event.get('w'), event.get('id'), at if ended is not None else event['t'])
        if burst.begin is None:
            burst.begin = begin
            burst.ended = ended
            burst.discard(at + .002)
            return
        if (self._current.step.key != token or burst.begin[0] != begin[0]
                or begin[2] <= burst.begin[2]):
            return
        press = next((t for k, t, down in reversed(burst.inputs)
                      if k == token and down and t <= at + .002), None)
        if press is None or at - press > _MATCH_SECONDS:
            return
        if self._current.step.text.startswith('长'):
            self._accept(token, press, True)
            self._resolve(self._current, True)
        else:
            self._accept(token, press, False)
            self._burst.begin = begin
            self._burst.ended = ended
        # Only replay into this engine, in original time order, never into the game.
        for key, t, down in burst.inputs:
            if t > press:
                self.press(key, t, down)

    def _skill(self, event, slot):
        kind = event['k']
        at = event.get('t0', event['t'])
        ref = (event.get('w'), event.get('id'), at)
        if (kind == 'skill_end' and self._burst and self._burst.begin == ref
                and slot in (None, self._burst.play.step.slot)):
            self._burst.ended = event['t']
            return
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
            # A rejected retry does not cancel an earlier open request. Its
            # matching BeginSkill or skill_end can arrive in another batch.
            earlier = kind == 'rej' and 't0' not in event and play.retry and any(
                (w, skill) == ref[:2] and play.at <= t < play.retry and action == token and owner == slot
                for (w, skill, t), (action, owner) in self._requests.items())
            if not earlier:
                self._resolve(play, kind != 'rej')
        self._track_cast(event, token, slot, at)

    def _last_switch(self, at=float('inf')):
        return next((p for p in reversed(self._past) if p.step.key.isdigit() and p.at <= at), None)

    def prefer_image(self, at):
        """The key already advanced the guide. Give the HUD first chance to confirm."""
        switch = self._last_switch()
        if switch and switch.at == at and switch.state == 'pending':
            self._prefer_until = at + _IMAGE_PRIORITY

    def flush_switches(self, now):
        if self._switch_log and now >= self._prefer_until:
            switch, at = self._switch_log
            self._switch_log = None
            if switch.state == 'pending' and not self._stopped:
                self._resolve(switch, True)
                self._field_at = max(at, self._field_at)

    def _unconfirmed_origin(self):
        # A quick 1 -> 2 -> 1 can still show the old 1 throughout. Until we
        # see 2 or confirm its action this is not proof of either hand-off.
        if self._current.count or self._current.state == 'done':
            return None
        first = None
        for play in reversed(self._past):
            if play.count or (play.state == 'done' and play.step.key not in _SIMPLE_TAPS):
                break
            if play.step.key.isdigit() and play.state == 'pending':
                first = play
        return first

    def _still_on_origin(self, switch, slot, at, previous):
        first = self._unconfirmed_origin()
        if not first:
            return False
        if first is not switch and first.step.slot != slot and switch.step.slot == slot:
            # The first image of 2 can trail a fast 2 E 1 sequence.
            prior = next((p for p in reversed(self._past)
                          if p.index >= first.index and p.step.key == str(slot)), None)
            if prior:
                self._resolve(prior, True)
                first = switch
        if first.step.slot != slot:
            return False
        if (at - max(switch.at, switch.retry) >= _SWITCH_GRACE and previous
                and previous[0] == slot and switch.at <= previous[1] < at):
            while self._past[-1] is not first:
                self._past.pop()
            self._switch_log = None
            self._field_at = at
            self._resolve(first, False)
        return True

    def _field(self, slot, at, visual=False):
        switch = self._last_switch()
        if switch and at < switch.at:
            # Only settle a historical visit, never use it as a new input.
            old = self._last_switch(at)
            if old and old.state == 'pending' and old.step.key == str(slot):
                self._resolve(old, True)
            return
        if at < self._field_at:
            return
        previous = self._last_image
        if visual:
            self._last_image = slot, at
        if switch and switch.state == 'pending':
            if visual and self._still_on_origin(switch, slot, at, previous):
                return
            if not visual and slot == switch.step.slot and self._unconfirmed_origin():
                return  # a late report of the departing character is not another switch
        if slot == self._current.step.slot:
            if switch and switch.state == 'pending':
                if not visual and at < self._prefer_until:
                    self._switch_log = switch, at
                    return
                self._switch_log = None
                self._resolve(switch, True)
            self._field_at = at
            if self._conflict:
                self._warning = ''
            self._conflict = None
            return
        if at < self._current.since:
            return
        # A frame or possess log showing the previous actor can trail several inputs.
        if switch and switch.step.slot == slot:
            if at - max(switch.at, switch.retry) < (_SWITCH_GRACE if visual else .15):
                return
        if visual and switch and (not previous or previous[0] != slot or previous[1] >= at):
            return  # a single contradictory frame is not a new switch
        self._field_at = at
        if self._target(str(slot)) is not None:
            self._accept(str(slot), at, False)
            self._conflict = None
        elif not self._conflict or self._conflict[0] != slot:
            self._signal('error')
            self._conflict = slot, at
            self._warning = f'当前 {slot} 号位，请回到 {self._current.step.slot} 号位'
        elif at - self._conflict[1] > 1.5:
            self._signal('error')
            self._stopped = True
            self._status = '跟轴中止'
            self._warning = '无法定位当前上场段，请重新开始'

    def feed(self, events: list[dict], gap=False):
        if self._stopped:
            return
        if gap:
            self._switch_log = self._last_image = None
            self._prefer_until = 0.
            if self._burst and self._current.step.attacks:
                self._burst = _SkillBurst(self._burst.play)
            else:
                self._burst = None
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

    def observe_slot(self, slot: int, at: float):
        if not self._stopped:
            self._field(slot, at, visual=True)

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
