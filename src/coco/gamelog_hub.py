"""Unified, E-Core-pinned read-only Client.log live hub and combat state snapshot.

Owns a single shared read-only handle on <GameDir>/Client/Saved/Logs/Client.log,
decodes/filters incremental updates via AVX2+GFNI C DLL (releasing the GIL, with
pure-Python fallback), and broadcasts parsed events + O(1) LiveCombatState snapshots
to KeyBar, AxisRecorder, combat tasks, endgame tasks, and MapOverlay.

Never reads game process memory and never persists raw log lines or secrets.
"""
import atexit
import collections
import os
import re
import threading
import time
from functools import cache
from types import MappingProxyType

from ok import Logger
from ok.util.GlobalConfig import BASIC_GROUP_GAME
from src.coco import gamelog_accel
from src.coco.gamelog_watcher import _DirWatcher
from src.coco.recorder import gamelog
from src.coco.thread_priority import pin_background_thread_to_ecores

logger = Logger.get_logger(__name__)

FUSION_ENABLED_KEY = 'Client.log 实时融合加速'
ACTIVE_POLL_SEC = 0.010   # Fallback while fighting when an open writer delays directory notifications.
SUBSCRIBER_POLL_SEC = 0.025
IDLE_POLL_SEC = 0.150     # 150 ms wakeup while idle
RETRY_OPEN_SEC = 1.5
STALE_LOG_SEC = 3.5

SETTLEMENT_VIEW_RE = re.compile(
    r'(?:SettleView|FightFinishView|ChallengeSuccessFloatTips|DungeonFailSettleView|ResultView)$',
    re.IGNORECASE,
)
MONTH_CARD_VIEWS = frozenset({'MonthCardRewardView'})
REVIVE_VIEW_RE = re.compile(r'Revive|Dead|Resurrect', re.IGNORECASE)
INTERACT_VIEW = 'InteractionHintView'
LOADING_VIEW = 'LoadingView'

# Known blueprint-name aliases between game Client.log BP_<Name> (after stripping
# R<n>T<n> prefixes and Md<n> suffixes) and EchoDesk CharFactory class names.
_BP_PREFIX_RE = re.compile(r'^r\d+t\d+')
_BP_SUFFIX_RE = re.compile(r'md\d+$')
BP_ALIASES = {
    'aimisi': 'aemeath',
    'mecha': 'aemeath',
    'daniya': 'denia',
    'dania': 'denia',
    'feixue': 'hiyuki',
    'katixiya': 'cartethyia',
    'xinyuehu': 'hsin',
    'suoming': 'suoming',
    'suisui': 'suisui',
    'lili': 'lily',
    'shouanren': 'shorekeeper',
    'jinxi': 'jinhsi',
    'changli': 'changli',
    'weilinai': 'verina',
    'kelaite': 'carlotta',
    'zhezhi': 'zhezhi',
    'lynae': 'linnai',
    'buling': 'douling',
    'luuk': 'luhesi',
    'luukherssen': 'luhesi',
    'sigrika': 'xigelika',
    'xiangliyao': 'xiangliyao',
    'yangyangsp': 'yangyangsp',
    'nvzhu': 'rover',
    'nanzhu': 'rover',
    'qianshao': 'chisa',
    'fuluoluo': 'phrolova',
    'furuoluo': 'phrolova',
    'kanteleila': 'cantarella',
    'jiabeilina': 'galbrena',
    'moning': 'mornye',
    'younuo': 'iuno',
    'aogusita': 'augusta',
    'luosela': 'lucilla',
    'anke': 'encore',
    'kakaluo': 'calcharo',
    'chun': 'camellya',
    'bulante': 'brant',
    'feibi': 'phoebe',
    'zanni': 'zani',
    'xiakong': 'ciaccona',
    'luokeke': 'roccia',
    'dengdeng': 'lumi',
    'qiushui': 'aalto',
}
HISTORY_SECONDS = 6.0
HISTORY_LIMIT = 512
# Control decisions are deliberately much shorter lived than replay and alias evidence.
MAX_CONTROL_LAG = 0.45
MAX_ULT_SECONDS = 7.0


def add_gamelog_settings(basic):
    """Register the Client.log live fusion master toggle under Basic Options -> Game."""
    basic.default_config[FUSION_ENABLED_KEY] = True
    basic.config_description[FUSION_ENABLED_KEY] = (
        '只读磁盘 Client.log 并以本机 AVX2+GFNI 加速解析，融合结算停手、月卡、大招时停、协奏满、破弱、切人与阵亡判定（云游戏自动禁用）'
    )
    basic.config_type[FUSION_ENABLED_KEY] = {'group': BASIC_GROUP_GAME}


def is_live_fusion_enabled():
    """Basic Options belongs to the executor in both headless and desktop ok-script."""
    from ok import og
    basic = getattr(getattr(og, 'executor', None), 'basic_options', None)
    if basic is None:
        config = getattr(og, 'global_config', None)
        if config is None:
            return False
        try:
            basic = config.get_config('Basic Options')
        except (KeyError, RuntimeError):
            return False
    return bool(basic is not None and basic.get(FUSION_ENABLED_KEY, False))


def local_log_allowed(task=None):
    """Only attach an actual local Windows game window to a local log."""
    source = _local_source(task)
    if source is None:
        return False
    # A device switch can precede the next watcher wake-up. Do not expose the
    # previous window's snapshot or pre-roll in that interval.
    hub = _HUB_SINGLETON
    return hub is None or not hub.running or hub._source is None or hub._source == source


def _local_source(task=None):
    from ok import og
    executor = getattr(task, 'executor', None) if task is not None else getattr(og, 'executor', None)
    manager = getattr(executor, 'device_manager', None) or getattr(og, 'device_manager', None)
    try:
        if task is not None and getattr(task, 'is_browser', lambda: False)():
            return None
        if manager is not None:
            device = manager.get_preferred_device()
            if not device or device.get('device') != 'windows' or manager.uses_child_session():
                return None
        window = getattr(getattr(executor, 'interaction', None), 'hwnd_window', None)
        if window is None:
            window = getattr(manager, 'hwnd_window', None)
        if window and getattr(window, 'hwnd', 0) and not getattr(window, 'is_child_session', False):
            return window.hwnd, getattr(window, 'exe_full_path', None)
        return None
    except (AttributeError, RuntimeError, OSError):
        return None


def _raw_bp_key(name):
    key = re.sub(r'[^a-z0-9]', '', str(name).casefold())
    key = _BP_PREFIX_RE.sub('', key)
    key = _BP_SUFFIX_RE.sub('', key)
    return key


def normalize_bp(name):
    """Normalize a character blueprint or class name for cross-matching."""
    if not name:
        return ''
    key = _raw_bp_key(name)
    return BP_ALIASES.get(key, key)


@cache
def _known_char_names():
    from src.char.CharFactory import char_dict
    return frozenset(normalize_bp(info['cls'].__name__) for info in char_dict.values())


def note_visual_switch(task, target, since):
    """Record only a clear, independently recognized HUD result after a number key."""
    hub = getattr(task, '_gamelog_hub', None) or _HUB_SINGLETON
    if (not since or not isinstance(hub, GameLogHub) or not hub.running
            or not local_log_allowed(task) or not is_live_fusion_enabled()):
        return
    name = normalize_bp(target.name)
    known = _known_char_names()
    if name in known:
        hub.note_visual_switch(since, time.time(), name, known)


class _SwitchAliases:
    """Join independent HUD observations to possess events by occurrence time, never arrival order."""

    def __init__(self):
        self.pending = collections.deque(maxlen=16)
        self.aliases = {}
        self.votes = {}
        self.last_press = 0.0
        self.last_end = 0.0

    def observe(self, since, confirmed, target, known):
        if since <= self.last_end and since > self.last_press:
            # Two different inputs with overlapping evidence are not independent.
            if self.pending:
                self.pending.pop()
            self.last_press, self.last_end = since, max(self.last_end, confirmed)
        elif since > self.last_press and since <= confirmed:
            self.pending.append((since, confirmed, target, known))
            self.last_press, self.last_end = since, confirmed

    def update(self, history, now):
        # Let the complete write batch arrive. Nothing on the combat thread waits for it.
        while self.pending and self.pending[0][1] <= now - 0.75:
            start, end, target, known = self.pending.popleft()
            if now - start > HISTORY_SECONDS:
                continue
            matches = [ev for ev in history if ev['k'] == 'possess' and start <= ev['t'] <= end]
            if len(matches) != 1:
                continue
            raw = _raw_bp_key(matches[0]['bp'])
            if not raw or raw in BP_ALIASES or raw in known or raw in BP_ALIASES.values():
                continue
            old = self.votes.get(raw)
            if old is None:
                if len(self.votes) < 128:
                    self.votes[raw] = (target, start)
            elif old[0] != target:
                self.aliases.pop(raw, None)
                self.votes[raw] = (None, start)  # ambiguous for this session
            elif old[1] != start:
                self.aliases[raw] = target


class LiveCombatState:
    """In-memory live combat/task state aggregated from Client.log events."""

    def __init__(self):
        self.actors = {}
        self.player_eids = set()
        self.bp_to_eid = {}
        self.eid_to_bp = {}

        self.in_fight = None
        self.in_fight_at = 0.0
        self.last_monster_dead_at = 0.0

        self.in_liberation = False
        self.liberation_eid = None
        self.liberation_started_at = 0.0
        self.liberation_ended_at = 0.0
        self.last_liberation_duration = 0.0
        self.dungeon_freeze = False

        self.concerto_full_eid = None
        self.concerto_full_bp = ''
        self.concerto_full_at = 0.0
        self.concerto_consumed_at = 0.0

        self.break_active = False
        self.break_at = 0.0
        self.break_pressed_at = 0.0
        self.break_ended_at = 0.0

        self.active_eid = None
        self.active_bp = ''
        self.last_swap_at = 0.0
        self.last_swap_from_eid = None
        self.last_swap_to_eid = None
        self.last_possess_bp = ''
        self.last_possess_at = 0.0
        self.swap_cd_reset_at = 0.0
        self.party_refresh_seq = 0
        self.party_refresh_at = 0.0

        self.last_skill_request = None
        self.last_skill_cast = None    # (wall, eid, skill_id, name, how)
        self.last_skill_reject = None  # (wall, eid, skill_id, name, cur_skill, reason)

        self.dead_player_eids = set()
        self.dead_player_bps = set()
        self.last_player_dead_at = 0.0

        self.settlement_active = False
        self.settlement_at = 0.0
        self.dungeon_id = None
        self.dungeon_ended_at = 0.0

        self.open_views = set()
        self.blocking_views = set()
        self.month_card_open = False
        self.revive_popup_open = False

        self.camera_mode = ''
        self.camera_mode_at = 0.0
        self.player_airborne = {}  # eid -> bool

        self.loading = False
        self.black_screen = False
        self.instance_id = None
        self.area_id = None
        self.area_changed_at = 0.0

        self.login_state = ''
        self.login_success_at = 0.0

        self.interact_open = False
        self.interact_text = ''
        self.interact_at = 0.0
        self.last_calabash_at = 0.0

        self.last_log_wall = 0.0
        self.last_chunk_mono = 0.0
        self.events_processed = 0

        self.history = collections.deque(maxlen=HISTORY_LIMIT)
        self.aliases = {}
        self.scene_at = 0.0
        self.fight_at = 0.0
        self.month_card_at = self.loading_at = self.revive_popup_at = 0.0
        self.last_liberation_eid = self.break_eid = None
        self.airborne_at = {}
        self.death_at = {}
        self._break_change = self._con_change = self._ult_change = self._settle_change = 0.0
        self._spent = {}
        self._last_alive = {}

    def _reset_combat(self, t):
        self.fight_at = t
        self.break_active = self.settlement_active = self.in_liberation = False
        self._break_change = self._con_change = self._ult_change = self._settle_change = t
        self.last_possess_at = self.last_swap_at = self.last_liberation_duration = 0.0
        self.active_bp = self.last_possess_bp = self.concerto_full_bp = ''
        self.last_swap_to_eid = self.last_swap_from_eid = self.active_eid = None
        self.concerto_full_eid = self.liberation_eid = self.last_liberation_eid = None
        self.last_skill_request = self.last_skill_cast = self.last_skill_reject = None
        self._spent.clear()
        self._last_alive.clear()
        self.dead_player_bps.clear()
        self.dead_player_eids.clear()
        self.death_at.clear()
        self.airborne_at.clear()
        self.player_airborne.clear()
        self.revive_popup_open = self.dungeon_freeze = False

    def _register_players(self, actors):
        # The parser owns monster attribution. Publishing all historical monsters made
        # each small append progressively more expensive.
        for eid, info in actors.items():
            bp = info.get('bp') or ''
            if info.get('kind') != 'Player' or not bp:
                if eid in self.player_eids:
                    self._forget_player(eid)
                continue
            if self.eid_to_bp.get(eid) == bp:
                continue
            if eid in self.player_eids:
                self._forget_player(eid)
            if len(self.player_eids) >= 128:
                self._forget_player(next(iter(self.eid_to_bp)))
            self.player_eids.add(eid)
            self.eid_to_bp[eid] = bp
            self.bp_to_eid[normalize_bp(bp)] = eid
            self.actors[eid] = MappingProxyType(dict(info))

    def _forget_player(self, eid):
        bp = normalize_bp(self.eid_to_bp.pop(eid))
        if self.bp_to_eid.get(bp) == eid:
            self.bp_to_eid.pop(bp)
        self.actors.pop(eid, None)
        self.player_eids.discard(eid)
        self._spent.pop(eid, None)
        self._last_alive.pop(bp, None)
        self.player_airborne.pop(eid, None)
        self.airborne_at.pop(eid, None)
        self.dead_player_eids.discard(eid)
        self.dead_player_bps.discard(bp)
        self.death_at.pop(bp, None)

    def _alive(self, bp, t):
        key = normalize_bp(bp)
        if key and key in self.bp_to_eid:
            self._last_alive[key] = max(self._last_alive.get(key, 0), t)
        if key in self.death_at and self.death_at[key] <= t:
            self.dead_player_bps.discard(key)
            self.dead_player_eids.discard(self.bp_to_eid.get(key))
            del self.death_at[key]

    def apply(self, events, log_wall, actors, now_mono, *, read_mono=None):
        if actors:
            self._register_players(actors)
        if log_wall is not None:
            self.last_log_wall = log_wall
            self.last_chunk_mono = now_mono
        while self.history and self.history[0]['seen'] < now_mono - HISTORY_SECONDS:
            self.history.popleft()

        batch = collections.deque(maxlen=HISTORY_LIMIT) if events else None
        for ev in events:
            self.events_processed += 1
            k = ev['k']
            t = ev['t']
            w = ev.get('w')
            # Keep a private copy for delayed attribution. Nothing in the parser can
            # subsequently turn a published skill into a rejection.
            record = dict(ev, seq=self.events_processed, seen=read_mono or now_mono)
            if w is not None and w in self.eid_to_bp:
                record.setdefault('bp', self.eid_to_bp[w])
            if 'names' in record:
                record['names'] = tuple(record['names'])
            batch.append(record)
            if t < self.scene_at:
                continue
            if k == 'skill':
                skill = (t, w, ev.get('id'), ev.get('n', ''), ev.get('how', ''))
                if ev.get('requested'):
                    if self.last_skill_request is None or t >= self.last_skill_request[0]:
                        self.last_skill_request = skill
                elif self.last_skill_cast is None or t >= self.last_skill_cast[0]:
                    self.last_skill_cast = skill
                    self._alive(self.eid_to_bp.get(w), t)
            elif k == 'rej':
                self.last_skill_reject = (
                    t, w, ev.get('id'), ev.get('n', ''), ev.get('cur', ''), ev.get('why', ''),
                )
            elif k in ('stop', 'stop_end'):
                end = ev.get('t2') if k == 'stop' else t
                if ev.get('x') == 'd':
                    self.dungeon_freeze = end is None
                    continue
                if ev.get('x') != 'u' or t < self._ult_change:
                    continue
                if end is None:
                    self.in_liberation = True
                    self.liberation_eid = w
                    self._ult_change = self.liberation_started_at = t
                    self.last_liberation_duration = 0.0
                    self.last_liberation_eid = None
                else:
                    start = t if k == 'stop' else ev.get('t0')
                    if k == 'stop_end' and (not self.in_liberation or w != self.liberation_eid
                                            or start != self.liberation_started_at):
                        continue
                    self._ult_change = end
                    self.in_liberation = False
                    if start is not None and 0 < end - start <= MAX_ULT_SECONDS:
                        self.liberation_started_at = start
                        self.liberation_ended_at = end
                        self.last_liberation_duration = end - start
                        self.last_liberation_eid = w
            elif k == 'con' and t >= self._con_change and t > self._spent.get(w, 0):
                self.concerto_full_eid = w
                self.concerto_full_bp = self.eid_to_bp.get(w, '')
                self._con_change = self.concerto_full_at = t
            elif k == 'use':
                if w in self.player_eids:
                    self._spent[w] = max(t, self._spent.get(w, 0))
                self.concerto_consumed_at = max(t, self.concerto_consumed_at)
                if self.concerto_full_eid == w and t >= self._con_change:
                    self._con_change = t
                    self.concerto_full_eid = None
                    self.concerto_full_bp = ''
            elif k in ('swap', 'swap_exec', 'possess'):
                if t < max(self.last_possess_at, self.last_swap_at, self.fight_at):
                    continue
                if k == 'possess':
                    bp = ev.get('bp', '')
                    self.last_possess_bp = self.active_bp = bp
                    self.last_possess_at = t
                    self.active_eid = self.bp_to_eid.get(normalize_bp(bp))
                    self._alive(bp, t)
                else:
                    self.last_swap_at = t
                    self.last_swap_to_eid = self.active_eid = w
                    self.last_swap_from_eid = ev.get('from', ev.get('out'))
                    self.active_bp = self.eid_to_bp.get(w, '')
                    if self.active_bp != self.last_possess_bp:
                        self.last_possess_bp = ''
                        self.last_possess_at = 0.0
                    if k == 'swap_exec':
                        self._alive(self.active_bp, t)
                if t >= self._con_change and self.concerto_full_eid != self.active_eid:
                    self._con_change = t
                    self.concerto_full_eid = None
                    self.concerto_full_bp = ''
            elif k == 'swap_cd':
                self.swap_cd_reset_at = t
            elif k == 'team_refresh' and ev.get('phase') == 'end' and t > self.party_refresh_at:
                self.party_refresh_seq += 1
                self.party_refresh_at = t
                self.dead_player_eids.clear()
                self.dead_player_bps.clear()
                self.death_at.clear()
                self.revive_popup_open = False
            elif k == 'brk' and t >= self._break_change:
                self.break_active = True
                self.break_eid = w
                self._break_change = self.break_at = t
            elif k in ('brk_press', 'brk_end') and t >= self._break_change:
                if w is not None and self.break_eid is not None and w != self.break_eid:
                    continue
                self._break_change = t
                self.break_active = False
                if k == 'brk_press':
                    self.break_pressed_at = t
                else:
                    self.break_ended_at = t
            elif k == 'infight' and t >= max(self.in_fight_at, self.fight_at):
                val = bool(ev.get('v'))
                if val and self.in_fight is not True:
                    self._reset_combat(t)
                self.in_fight = val
                self.in_fight_at = t
                if not val:
                    self.break_active = self.in_liberation = False
                    self._break_change = self._ult_change = t
            elif k == 'cam' and t >= self.camera_mode_at:
                self.camera_mode = ev.get('mode', '')
                self.camera_mode_at = t
            elif k == 'cam_exit' and t >= self.camera_mode_at:
                if self.camera_mode == ev.get('mode'):
                    self.camera_mode = ''
                    self.camera_mode_at = t
            elif k == 'pos' and w in self.player_eids and t >= self.airborne_at.get(w, self.fight_at):
                self.player_airborne[w] = ev.get('new', '') == 'Air'
                self.airborne_at[w] = t
            elif k in ('dead', 'hp_zero'):
                self.last_monster_dead_at = t
            elif k == 'pdead' and t >= max(self.fight_at, self.party_refresh_at):
                if w in self.player_eids and not (w == self.active_eid and self.last_possess_at >= t):
                    bp = normalize_bp(self.eid_to_bp[w])
                    if t <= max(self._last_alive.get(bp, 0), self.death_at.get(bp, 0)):
                        continue
                    self.dead_player_eids.add(w)
                    self.dead_player_bps.add(bp)
                    self.death_at[bp] = t
                    self.last_player_dead_at = t
            elif k in ('settle', 'dungeon_end') and t >= self._settle_change:
                if k == 'dungeon_end':
                    self.dungeon_ended_at = t
                self.settlement_active = True
                self._settle_change = self.settlement_at = t
                self.in_liberation = self.break_active = False
                self._break_change = self._ult_change = t
            elif k == 'dungeon_info' and t >= self.fight_at:
                self.dungeon_id = ev.get('id')
                self._reset_combat(t)
            elif k == 'ui':
                name = ev.get('n', '')
                if name:
                    self.open_views.add(name)
                    if name in MONTH_CARD_VIEWS and t >= self.month_card_at:
                        self.month_card_at = t
                        self.month_card_open = True
                    elif name == INTERACT_VIEW:
                        self.interact_open = True
                        self.interact_at = t
                    elif name == LOADING_VIEW and t >= self.loading_at:
                        self.loading_at = t
                        self.loading = True
                    elif SETTLEMENT_VIEW_RE.fullmatch(name) and t >= self._settle_change:
                        self._settle_change = t
                        self.settlement_active = True
                        self.settlement_at = t
                    elif REVIVE_VIEW_RE.search(name) and t >= self.revive_popup_at:
                        self.revive_popup_at = t
                        self.revive_popup_open = True
            elif k == 'ui_close':
                name = ev.get('n', '')
                if name:
                    self.open_views.discard(name)
                    self.blocking_views.discard(name)
                    if name in MONTH_CARD_VIEWS and t >= self.month_card_at:
                        self.month_card_at = t
                        self.month_card_open = False
                    elif name == INTERACT_VIEW:
                        self.interact_open = False
                        self.interact_text = ''
                    elif name == LOADING_VIEW and t >= self.loading_at:
                        self.loading_at = t
                        self.loading = False
                    elif SETTLEMENT_VIEW_RE.fullmatch(name) and t >= self._settle_change:
                        self._settle_change = t
                        self.settlement_active = False
                    elif REVIVE_VIEW_RE.search(name) and t >= self.revive_popup_at:
                        self.revive_popup_at = t
                        self.revive_popup_open = False
            elif k == 'ui_block':
                name = ev.get('n', '')
                if name:
                    self.blocking_views.add(name)
            elif k == 'ui_block_set':
                self.blocking_views = set(ev.get('names') or ())
            elif k == 'load' and t >= self.loading_at:
                self.loading_at = t
                new_mode = ev.get('new', '')
                self.loading = new_mode == 'Loading'
                if new_mode == 'InGame':
                    self.black_screen = False
            elif k == 'black':
                self.black_screen = bool(ev.get('on'))
            elif k == 'scene':
                self.instance_id = ev.get('id')
                self.scene_at = t
                self._reset_combat(t)
                self.in_fight = None
                self.open_views.clear()
                self.blocking_views.clear()
                self.month_card_open = self.interact_open = self.black_screen = self.loading = False
                self.camera_mode = self.interact_text = ''
                self.area_id = None
            elif k == 'area':
                self.area_id = ev.get('enter')
                self.area_changed_at = t
            elif k == 'login_state':
                after = ev.get('after', '')
                self.login_state = after
                if 'Success' in after or after in ('EnterGame', 'InGame'):
                    self.login_success_at = t
            elif k == 'interact':
                self.interact_text = ev.get('text', '')
                self.interact_at = t
            elif k == 'calabash':
                self.last_calabash_at = max(self.last_calabash_at, t)

        if batch:
            published = time.monotonic()
            for record in batch:
                record['published'] = published
                self.history.append(MappingProxyType(record))

    def copy_snapshot(self):
        snap = LiveCombatState.__new__(LiveCombatState)
        snap.__dict__.update(self.__dict__)
        for key, value in self.__dict__.items():
            if isinstance(value, set):
                setattr(snap, key, frozenset(value))
            elif isinstance(value, dict):
                setattr(snap, key, MappingProxyType(value.copy()))
        snap.history = tuple(self.history)
        return snap

    def is_fresh(self, now_mono=None, max_age=STALE_LOG_SEC, now_wall=None):
        if self.last_chunk_mono <= 0 or self.last_log_wall <= 0:
            return False
        now = time.monotonic() if now_mono is None else now_mono
        wall = time.time() if now_wall is None else now_wall
        return 0 <= now - self.last_chunk_mono <= max_age and -0.1 <= wall - self.last_log_wall <= max_age

    def for_control(self, *, max_age=STALE_LOG_SEC):
        """Callers can shorten the stream lifetime. Individual flags expire independently."""
        now = time.time()
        if not self.is_fresh(now_wall=now, max_age=min(max_age, STALE_LOG_SEC)):
            return None
        result = self
        for flag, stamp, ttl in (
            ('in_liberation', self.liberation_started_at, MAX_ULT_SECONDS),
            ('break_active', self.break_at, MAX_CONTROL_LAG),
            ('settlement_active', self.settlement_at, 2.0),
            ('month_card_open', self.month_card_at, 2.0),
            ('revive_popup_open', self.revive_popup_at, 1.5),
            ('loading', self.loading_at, 1.0),
            ('interact_open', self.interact_at, MAX_CONTROL_LAG),
        ):
            if getattr(self, flag) and not -0.05 <= now - stamp <= ttl:
                if result is self:
                    result = LiveCombatState.__new__(LiveCombatState)
                    result.__dict__.update(self.__dict__)
                setattr(result, flag, False)
        return result

    def recent_event(self, kind, since, *, char=None, max_age=MAX_CONTROL_LAG):
        """Use event time for attribution and monotonic arrival for expiry."""
        now, mono = time.time(), time.monotonic()
        cutoff = max(since or 0, self.scene_at, now - max_age)
        if kind not in ('ui', 'ui_close', 'dungeon_end', 'load', 'area', 'scene', 'login_state'):
            cutoff = max(cutoff, self.fight_at)
        for ev in reversed(self.history):
            if mono - ev['seen'] > max_age:
                break
            if ev['k'] != kind or not cutoff <= ev['t'] <= now + 0.05:
                continue
            if kind == 'con' and (ev['t'] != self.concerto_full_at or ev.get('w') != self.concerto_full_eid):
                return None
            if kind in ('swap', 'swap_exec', 'possess'):
                if ev['t'] < max(self.last_swap_at, self.last_possess_at):
                    return None
                if char is not None and not self.matches_char(self.active_bp, char):
                    return None
            if char is None or self.matches_char(ev.get('bp'), char):
                return ev
        return None

    def matches_char(self, bp_name, char_or_name):
        if not bp_name or char_or_name is None:
            return False
        target = getattr(char_or_name, 'name', None) or str(char_or_name)
        key = normalize_bp(bp_name)
        return bool(key) and self.aliases.get(key, key) == normalize_bp(target)

    def matches_eid(self, eid, char):
        return self.matches_char(self.eid_to_bp.get(eid), char)

    def char_is_dead(self, char_or_name, since=0.0):
        return any(self.death_at.get(bp, 0) >= (since or 0) and self.matches_char(bp, char_or_name)
                   for bp in self.dead_player_bps)

    def char_is_airborne(self, char_or_name, since=0.0):
        if char_or_name is None:
            return None
        eid = self.bp_to_eid.get(normalize_bp(getattr(char_or_name, 'name', char_or_name)))
        if eid is None:
            eid = next((key for key in reversed(self.eid_to_bp) if self.matches_eid(key, char_or_name)), None)
        if eid is None or self.airborne_at.get(eid, 0) < (since or 0):
            return None
        return self.player_airborne.get(eid)

    def char_concerto_full(self, char_or_name=None, *, max_age=20.0):
        if self.concerto_full_eid is None or self.last_log_wall - self.concerto_full_at > max_age:
            return False
        return char_or_name is None or self.matches_char(self.concerto_full_bp, char_or_name)


class LogSubscription:
    """A bounded queue for either live events, replay lines, or both."""

    def __init__(self, hub, *, include_lines=False, include_events=True, replay_only=False, maxlen=4096):
        self._hub = hub
        self.source_folder = hub.folder
        self.source_shift = None
        self.replay_only = replay_only
        self._lock = threading.Lock()
        self._events = collections.deque(maxlen=maxlen) if include_events else None
        self._lines = collections.deque(maxlen=maxlen) if include_lines else None
        self._last_wall = None
        self._closed = False
        self.coverage_start = self.coverage_end = None
        self.dropped = 0
        self.gap = False

    def push(self, events, last_wall, lines):
        with self._lock:
            if self._closed:
                return
            for queue, items in ((self._events, events), (self._lines, lines)):
                if queue is not None and items:
                    self.dropped += max(0, len(queue) + len(items) - queue.maxlen)
                    queue.extend(items)
            if last_wall is not None:
                if self.source_shift is None:
                    self.source_shift = self._hub.clock_shift
                if self.coverage_start is None:
                    self.coverage_start = last_wall
                self.coverage_end = self._last_wall = last_wall

    def drain(self, *, with_gap=False):
        with self._lock:
            events = self._events
            if events is not None:
                self._events = collections.deque(maxlen=events.maxlen)
            last_wall, self._last_wall = self._last_wall, None
            if with_gap:
                interrupted = self.gap or bool(self.dropped)
                self.gap, self.dropped = False, 0
        result = list(events or ()), last_wall
        return (*result, interrupted) if with_gap else result

    def drain_lines(self):
        if self._lines is None:
            return []
        with self._lock:
            lines = self._lines
            self._lines = collections.deque(maxlen=lines.maxlen)
        return list(lines)

    def mark_gap(self):
        with self._lock:
            self.gap = True
            if self._events is not None:
                self._events.clear()
            self._last_wall = None

    def close(self):
        with self._lock:
            self._closed = True
        self._hub.unsubscribe(self)


class GameLogHub:
    """Singleton E-Core background Client.log watcher and state broadcaster."""

    def __init__(self, folder=None):
        self._explicit_folder = folder
        self._folder = None
        self._source = None
        self._lock = threading.Lock()
        self._state = LiveCombatState()
        self._snapshot = self._state.copy_snapshot()
        self._subscribers = set()
        self._aliases = _SwitchAliases()
        self._preroll = collections.deque()
        self._preroll_count = 0
        self._stop = threading.Event()
        self._watcher = None
        self._thread = None
        self._running = False
        self._active_until = 0.0
        self._clock_shift = 0
        self._log_format = None
        self._ecore_pinned = False
        self._ecore_count = 0
        self._scans = 0
        self._scan_us_sum = 0.0
        self._bytes_total = 0
        self._logged_ready = False
        self._signal_counts = collections.Counter()

    @property
    def running(self):
        thread = self._thread
        return self._running and thread is not None and thread.is_alive()

    @property
    def folder(self):
        return self._folder

    @property
    def clock_shift(self):
        return self._clock_shift

    def set_combat_active(self, active, *, ttl=5.0):
        """Shorten the fallback poll in combat, restoring the previous rate after ttl."""
        self._active_until = max(self._active_until, time.monotonic() + ttl) if active else 0.0

    def _poll_interval(self, now):
        if now < self._active_until:
            return ACTIVE_POLL_SEC
        return SUBSCRIBER_POLL_SEC if self._subscribers else IDLE_POLL_SEC

    def start(self, folder=None):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return not self._stop.is_set()
            if folder:
                self._explicit_folder = folder
            self._stop.clear()
            self._running = True
            self._thread = threading.Thread(target=self._run, name='GameLogHub', daemon=True)
            self._thread.start()
            return True

    def stop(self):
        with self._lock:
            self._stop.set()
            self._running = False
            thread = self._thread
            watcher = self._watcher
        if watcher is not None:
            watcher.signal_stop()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        # Never clear a shared stop signal while there is still an old reader.
        with self._lock:
            if thread is self._thread and thread is not None and not thread.is_alive():
                self._thread = None
        return thread is None or not thread.is_alive()

    def subscribe(self, *, include_lines=False, include_events=True, replay_only=False, maxlen=4096):
        sub = LogSubscription(self, include_lines=include_lines, include_events=include_events,
                              replay_only=replay_only, maxlen=maxlen)
        with self._lock:
            if include_lines and replay_only and self._preroll:
                sub.coverage_start = self._preroll[0][0]
                for at, lines in self._preroll:
                    sub.push((), at, lines)
            self._subscribers.add(sub)
        return sub

    def note_visual_switch(self, since, confirmed, name, known):
        with self._lock:
            self._aliases.observe(since, confirmed, name, known)

    def _reset_session(self):
        self._state = LiveCombatState()
        self._snapshot = self._state.copy_snapshot()
        self._log_format = None
        self._clock_shift = 0
        with self._lock:
            self._aliases = _SwitchAliases()
            self._preroll.clear()
            self._preroll_count = 0
            for sub in self._subscribers:
                sub.mark_gap()

    def _publish(self, events, at, lines):
        replay = [item for item in lines if gamelog._REPLAY_WANTED.search(item[1])]
        with self._lock:
            if at is not None:
                self._preroll.append((at, replay))
                self._preroll_count += len(replay)
                # Track the start of complete coverage, even for blocks with no matches.
                while (self._preroll and (self._preroll_count > 4096 or len(self._preroll) > 512
                                          or self._preroll[0][0] < at - 4.0)):
                    self._preroll_count -= len(self._preroll.popleft()[1])
            subs = tuple(self._subscribers)
        for sub in subs:
            if sub.source_folder is None:
                sub.source_folder = self._folder
            sub.push(events, at, replay if sub.replay_only else lines)

    def unsubscribe(self, sub):
        with self._lock:
            self._subscribers.discard(sub)

    def snapshot(self):
        """O(1) lock-free read of the latest immutable LiveCombatState snapshot."""
        return self._snapshot

    def count_signal(self, kind, outcome):
        # Also cover post-combat consumers such as chests, outside the recorder lifetime.
        with self._lock:
            self._signal_counts[f'{kind}/{outcome}'] += 1

    def status(self):
        info = gamelog_accel.engine_info()
        avg_us = round(self._scan_us_sum / self._scans, 1) if self._scans else 0.0
        return {
            'ready': bool(self.running and self._folder and self._log_format is not None),
            'running': self.running,
            'engine': info['name'],
            'engine_label': info['label'],
            'native': info['native'],
            'ecore_pinned': self._ecore_pinned,
            'ecore_count': self._ecore_count,
            'log_format': self._log_format or '',
            'scans': self._scans,
            'avg_scan_us': avg_us,
            'bytes_total': self._bytes_total,
            'events': self._snapshot.events_processed,
            'fresh': self._snapshot.is_fresh(),
            'signals': dict(self._signal_counts),
        }

    def _resolve_folder(self):
        if self._explicit_folder:
            if os.path.isfile(os.path.join(self._explicit_folder, gamelog.LOG_NAME)):
                return self._explicit_folder
            return None
        source = self._source
        if source and source[1]:
            return gamelog.log_dir_from_exe(source[1])
        return gamelog.find_log_dir()

    def _run(self):
        pin = pin_background_thread_to_ecores()
        self._ecore_pinned = bool(pin.get('pinned'))
        self._ecore_count = int(pin.get('ecore_count') or 0)
        try:
            while not self._stop.is_set():
                self._source = None if self._explicit_folder else _local_source()
                if not self._explicit_folder and not (is_live_fusion_enabled() and self._source):
                    self._stop.wait(0.5)
                    continue
                try:
                    folder = self._resolve_folder()
                    if folder:
                        self._follow(folder)
                        continue
                except (OSError, ValueError, OverflowError) as error:
                    logger.debug(f'Client.log 暂不可用，稍后重试 ({type(error).__name__})')
                self._stop.wait(RETRY_OPEN_SEC)
        finally:
            self._running = False

    def _follow(self, folder):
        live = gamelog.LiveLog(folder, 0.0, live_signals=True, lookback=1 << 16)
        watcher = self._watcher = _DirWatcher(folder)
        self._folder = folder
        self._log_format = live.mode
        self._clock_shift = live.clock_shift
        generation = live.generation
        prev_clock = time.time() - time.monotonic()
        try:
            if not self._logged_ready:
                self._logged_ready = True
                info = gamelog_accel.engine_info()
                sched = f'E-Core ({self._ecore_count} 核)' if self._ecore_pinned else 'ANY_CORE'
                logger.info(f"Client.log 后端已就绪 | 引擎={info['label']} | 调度={sched} "
                            f"| 格式={live.mode or 'unknown'} | 监听={'ReadDirectoryChangesW' if watcher.usable else 'Poll'}")
            while not self._stop.is_set():
                if not self._explicit_folder and (not is_live_fusion_enabled() or self._source != _local_source()):
                    break
                before = live.total_bytes
                events, at_wall, lines = live.read(include_lines=True)
                consumed = live.total_bytes - before
                self._bytes_total += consumed
                mono = time.monotonic()
                now = time.time()
                if self._state.last_chunk_mono and (
                        generation != live.generation or abs(now - mono - prev_clock) > 1
                        or live.clock_shift != self._clock_shift
                        or mono - self._state.last_chunk_mono > STALE_LOG_SEC):
                    self._reset_session()
                generation = live.generation
                prev_clock = now - mono
                self._log_format = live.mode
                self._clock_shift = live.clock_shift
                if at_wall is not None or events or live.actor_updates:
                    self._scans += 1
                    self._scan_us_sum += live.last_scan_us
                    # Corrupt or shifted future timestamps must not poison state watermarks.
                    controls = [event for event in events if event['t'] <= now + 0.1]
                    stamp = at_wall if at_wall is not None and at_wall <= now + 0.1 else None
                    if stamp is None and controls:
                        stamp = controls[-1]['t']
                    self._state.apply(controls, stamp, live.actor_updates, mono, read_mono=live.last_read_mono)
                    self._snapshot = self._state.copy_snapshot()
                    self._publish(controls, stamp, lines)
                with self._lock:
                    if self._aliases.pending:
                        self._aliases.update(self._state.history, now)
                        if self._state.aliases != self._aliases.aliases:
                            self._state.aliases = self._aliases.aliases.copy()
                            self._snapshot = self._state.copy_snapshot()
                if consumed >= gamelog.LIVE_CHUNK:
                    continue
                wait_sec = self._poll_interval(mono)
                if watcher.usable:
                    if watcher.wait(wait_sec):
                        break
                else:
                    self._stop.wait(wait_sec)
        finally:
            self._watcher = None
            self._folder = None
            self._reset_session()
            watcher.close()
            live.close()


_HUB_LOCK = threading.Lock()
_HUB_SINGLETON = None


def get_gamelog_hub(*, auto_start=True):
    """Return the global GameLogHub singleton, starting it lazily on local PC when enabled."""
    global _HUB_SINGLETON
    hub = _HUB_SINGLETON
    if hub is None:
        with _HUB_LOCK:
            if _HUB_SINGLETON is None:
                _HUB_SINGLETON = GameLogHub()
            hub = _HUB_SINGLETON
    if auto_start and not hub.running and is_live_fusion_enabled() and local_log_allowed():
        hub.start()
    return hub


def get_gamelog_hub_status():
    """Read-only status dict for diagnostics/UI without triggering hub startup."""
    hub = _HUB_SINGLETON
    if hub is None:
        info = gamelog_accel.engine_info()
        return {
            'ready': False,
            'running': False,
            'engine': info['name'],
            'engine_label': info['label'],
            'native': info['native'],
            'ecore_pinned': False,
            'ecore_count': 0,
            'log_format': '',
            'scans': 0,
            'avg_scan_us': 0.0,
            'bytes_total': 0,
            'events': 0,
            'fresh': False,
            'signals': {},
        }
    return hub.status()


def shutdown_gamelog_hub():
    global _HUB_SINGLETON
    with _HUB_LOCK:
        if _HUB_SINGLETON is not None and _HUB_SINGLETON.stop():
            _HUB_SINGLETON = None


atexit.register(shutdown_gamelog_hub)
