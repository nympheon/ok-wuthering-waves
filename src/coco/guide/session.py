"""One selected axis across fights. Every timestamp is the event wall time."""
from collections import deque
from dataclasses import replace

from src.coco.gamelog_hub import normalize_bp

from .engine import Engine


class GuideSession:
    # Capture a brief lead-in: the player's opener can itself trigger NotifyInFight.
    LEAD = 1.5

    def __init__(self, plan, now, members=None):
        self.plan = plan
        self.members = members or {}
        self.first = plan.sections[0].turns[0].slot
        self.names = {}
        self.reset(now)

    def reset(self, now, *, restart=False):
        self.engine = Engine(self.plan)
        self.active = False
        self.restart = restart
        self.since = now
        self.slot = None
        self.concerto = None
        self._waiting = deque(maxlen=64)
        self._opening = deque(maxlen=256)
        self._visits = deque(maxlen=48)
        self._settle_at = 0
        self._left_fight = 0
        self._last_key = now
        self._absent = 0
        self._last_swap = None
        self._entities = {}

    def interrupted(self, now):
        """Do not use a previous window or a partial stream to confirm new inputs."""
        self.since = now
        self._waiting.clear()
        self._opening.clear()
        self._entities.clear()
        self._visits.clear()
        self._last_swap = None
        self._settle_at = self._absent = self._left_fight = 0
        self.slot = self.concerto = None
        if self.active:
            self.engine.feed([], gap=True)

    def _begin(self, at):
        if self.active:
            return
        if self.slot not in (None, self.first):
            # The first in-combat frame can already show the second visit.
            recent = [key for key, when, down in self._waiting if down and when >= at - self.LEAD]
            if str(self.first) not in recent and str(self.slot) not in recent:
                self.restart = True
                return
        self.active = True
        self.restart = False
        self.since = max(self.since, at - self.LEAD)
        self._visits.append((self.since, self.first))
        for key, when, down in self._waiting:
            if when >= self.since:
                self._press(key, when, down)
        self._waiting.clear()
        for event in self._opening:
            if (event.get('t0') or event['t']) >= self.since:
                self._action(event, event['slot'])
        self._opening.clear()

    def _press(self, key, at, down):
        self.engine.press(key, at, down)
        if key.isdigit() and down and self.engine.view().slot == int(key):
            self._visits.append((at, int(key)))

    def input(self, key, at, down=True):
        if at < self.since:
            return
        if key == 'reset':
            if down:
                self.reset(at, restart=self.active or self.restart)
            return
        if down:
            self._last_key = at
        if self.active:
            self._press(key, at, down)
        elif self.slot in (None, self.first) or key == str(self.first):
            if down and key == str(self.first) and self.slot != self.first:
                self._waiting.clear()
                self.slot = self.first
            self._waiting.append((key, at, down))
            if self.restart and down and self.slot in (None, self.first):
                first = self.plan.sections[0].turns[0].actions[0].token
                expected = 'A' if first.startswith('A') or first == '重击' else first.removeprefix('长')
                if key == expected:
                    self._begin(at)

    def visual(self, sample):
        if sample.at < self.since or sample.error:
            return
        self.slot = sample.slot
        self.names.update(sample.names)
        self.concerto = sample.concerto
        if sample.settled:
            if self.active or self.restart or self._waiting:
                self.reset(sample.at)
            return
        if not self.active and sample.fighting:
            self._begin(sample.at)
        if not self.active:
            return
        if sample.fighting and sample.at >= self._left_fight:
            self._left_fight = 0
        if (self._left_fight and sample.slot and not sample.fighting
                and sample.at - max(self._left_fight, self._last_key) >= 5):
            # Open world: a positive exit event plus idle, visible non-combat HUD.
            self.reset(sample.at)
            return
        if sample.slot:
            self._absent = 0
            self.engine.observe(sample.slot, sample.at, sample.cooldowns)
            if not self._visits or self._visits[-1][1] != sample.slot:
                if self.engine.view().slot == sample.slot:
                    self._visits.append((sample.at, sample.slot))
        elif self._settle_at and self._settle_at <= sample.at <= self._settle_at + 2 and not sample.fighting:
            # Require fresh independent frames after a result event, not a transient hidden HUD.
            self._absent += 1
            if self._absent >= 2:
                self.reset(sample.at)

    def _by_name(self, bp, aliases):
        if bp:
            name = normalize_bp(bp)
            name = aliases.get(name, name)
            for slot, member in (self.members | self.names).items():
                if name and normalize_bp(member) == name:
                    return slot
        return None

    def _action(self, event, slot):
        if not slot and event.get('how') in ('in', 'cache'):
            at = event.get('t0') or event['t']
            slot = next((s for t, s in reversed(self._visits) if t <= at), None)
        self.engine.feed([{**event, 'slot': slot}])

    def log(self, events, now, snapshot=None, gap=False):
        if gap:
            self._entities.clear()
            self._opening.clear()
            self._last_swap = None
            if self.active:
                self.engine.feed([], gap=True)
        aliases = getattr(snapshot, 'aliases', {})
        actors = getattr(snapshot, 'eid_to_bp', {})
        for event in events:
            at, kind = event['t'], event['k']
            if at < self.since or (event.get('t0') or at) < self.since or at > now + .1:
                continue
            if kind in ('scene', 'team_refresh'):
                self.names.clear()
                self._entities.clear()
                self.since = max(self.since, at)
                self._opening = deque((e for e in self._opening if e['t'] >= at), maxlen=256)
                self._waiting = deque((item for item in self._waiting if item[1] >= at), maxlen=64)
                self._visits = deque((item for item in self._visits if item[0] >= at), maxlen=48)
                self._last_swap = None
                if self.active:
                    self.engine.feed([], gap=True)
            if kind == 'infight' and now - at <= self.LEAD:
                if event.get('v'):
                    self._left_fight = 0
                    self._begin(at)
                elif self.active:
                    self._left_fight = at
            if kind in ('settle', 'dungeon_end') and self.active and now - at <= 2:
                self._settle_at = at
            if kind not in ('skill', 'rej', 'skill_end', 'swap', 'swap_exec', 'possess'):
                continue
            who = event.get('w')
            bp = event.get('bp') or (actors.get(who) if kind != 'swap_exec' else None)
            slot = self._by_name(bp, aliases)
            if kind == 'swap':
                # CreatureDataId and the execution's New ID may be in different namespaces.
                self._last_swap = (at, who)
                continue
            if kind == 'possess' and self._last_swap:
                started, entity = self._last_swap
                if slot and 0 <= at - started < .25:
                    self._entities[entity] = slot
                self._last_swap = None
            if kind in ('skill', 'skill_end', 'rej'):
                slot = slot or self._entities.get(who)
            if kind in ('possess', 'swap_exec') and now - at > .45:
                # Stale hand-offs cannot bring an earlier visit back on screen.
                continue
            if self.active:
                self._action(event, slot)
            elif now - at <= self.LEAD:
                self._opening.append({**event, 'slot': slot})

    def view(self):
        view = self.engine.view()
        if self.active:
            return view
        if self.slot and self.slot != self.first:
            return replace(view, current=f'切 {self.first} 号位', slot=self.slot,
                           note='请切回起手角色', upcoming=(view.current, *view.upcoming[:3]), status='待命',
                           active=False, progress=None, future_slots=(self.first, *view.future_slots[:3]))
        return replace(view, active=False, status='等待起手' if self.restart else '待命')
