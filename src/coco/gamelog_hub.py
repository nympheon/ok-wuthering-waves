"""Unified, E-Core-pinned read-only Client.log live hub and combat state snapshot.

Owns a single shared read-only handle on <GameDir>/Client/Saved/Logs/Client.log,
decodes/filters incremental updates via AVX2+GFNI C DLL (releasing the GIL, with
pure-Python fallback), and broadcasts parsed events + O(1) LiveCombatState snapshots
to KeyBar, AxisRecorder, combat tasks, endgame tasks, and MapOverlay.

Never reads game process memory and never persists raw log lines or secrets.
"""
import atexit
import collections
import ctypes
from ctypes import wintypes
import os
import re
import threading
import time

from ok import Logger
from ok.util.GlobalConfig import BASIC_GROUP_GAME
from src.coco import gamelog_accel
from src.coco.recorder import gamelog
from src.coco.thread_priority import ecore_topology, pin_background_thread_to_ecores

logger = Logger.get_logger(__name__)

FUSION_ENABLED_KEY = 'Client.log 实时融合加速'
ACTIVE_POLL_SEC = 0.025   # 25 ms adaptive wakeup while combat/task is active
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
_DYNAMIC_BP_ALIASES = {}
_BP_ALIAS_LOCK = threading.Lock()


def add_gamelog_settings(basic):
    """Register the Client.log live fusion master toggle under Basic Options -> Game."""
    basic.default_config[FUSION_ENABLED_KEY] = True
    basic.config_description[FUSION_ENABLED_KEY] = (
        '只读磁盘 Client.log 并以本机 AVX2+GFNI 加速解析，融合结算停手、月卡、大招时停、协奏满、破弱、切人与阵亡判定（云游戏自动禁用）'
    )
    basic.config_type[FUSION_ENABLED_KEY] = {'group': BASIC_GROUP_GAME}


def is_live_fusion_enabled():
    """Read the Basic Options toggle without requiring GUI initialization."""
    try:
        from ok import og
        app = getattr(og, 'app', None)
        basic = getattr(app, 'basic_options', None)
        if basic is not None and hasattr(basic, 'get'):
            return bool(basic.get(FUSION_ENABLED_KEY, True))
    except Exception:
        pass
    return True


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
    if key in BP_ALIASES:
        return BP_ALIASES[key]
    return _DYNAMIC_BP_ALIASES.get(key, key)


def learn_bp_alias(bp_name, char_or_name):
    """Dynamically bind an unseen game blueprint name to a visually confirmed EchoDesk char."""
    if not bp_name or char_or_name is None:
        return False
    raw_key = _raw_bp_key(bp_name)
    target = getattr(char_or_name, 'name', None) or str(char_or_name)
    target_key = normalize_bp(target)
    if not raw_key or not target_key or raw_key == target_key or raw_key in BP_ALIASES:
        return False
    with _BP_ALIAS_LOCK:
        if _DYNAMIC_BP_ALIASES.get(raw_key) == target_key:
            return False
        _DYNAMIC_BP_ALIASES[raw_key] = target_key
    return True


class _DirWatcher:
    """Overlapped Win32 ReadDirectoryChangesW watcher for immediate NTFS flush wakeups."""

    def __init__(self, folder):
        self._dir_handle = None
        self._dir_event = None
        self._stop_event = None
        self._buf = None
        self._ov = None
        self._pending = False
        self._k32 = None
        if os.name != 'nt' or not folder or not os.path.isdir(folder):
            return
        try:
            k32 = ctypes.WinDLL('kernel32', use_last_error=True)
            k32.CreateFileW.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
            ]
            k32.CreateFileW.restype = wintypes.HANDLE
            k32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
            k32.CreateEventW.restype = wintypes.HANDLE
            k32.SetEvent.argtypes = [wintypes.HANDLE]
            k32.SetEvent.restype = wintypes.BOOL
            k32.ResetEvent.argtypes = [wintypes.HANDLE]
            k32.ResetEvent.restype = wintypes.BOOL
            k32.CancelIo.argtypes = [wintypes.HANDLE]
            k32.CancelIo.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            k32.CloseHandle.restype = wintypes.BOOL
            k32.WaitForMultipleObjects.argtypes = [
                wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD,
            ]
            k32.WaitForMultipleObjects.restype = wintypes.DWORD
            k32.ReadDirectoryChangesW.argtypes = [
                wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
                ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID, wintypes.LPVOID,
            ]
            k32.ReadDirectoryChangesW.restype = wintypes.BOOL

            invalid = wintypes.HANDLE(-1).value
            # FILE_LIST_DIRECTORY (1), FILE_SHARE_READ|WRITE|DELETE (7),
            # OPEN_EXISTING (3), FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OVERLAPPED (0x42000000)
            hdir = k32.CreateFileW(folder, 0x0001, 0x7, None, 3, 0x42000000, None)
            if not hdir or hdir == invalid:
                return
            hevt = k32.CreateEventW(None, True, False, None)
            hstop = k32.CreateEventW(None, True, False, None)
            if not hevt or not hstop:
                if hevt:
                    k32.CloseHandle(hevt)
                if hstop:
                    k32.CloseHandle(hstop)
                k32.CloseHandle(hdir)
                return

            class _OVERLAPPED(ctypes.Structure):
                _fields_ = [
                    ('Internal', ctypes.c_size_t),
                    ('InternalHigh', ctypes.c_size_t),
                    ('Offset', wintypes.DWORD),
                    ('OffsetHigh', wintypes.DWORD),
                    ('hEvent', wintypes.HANDLE),
                ]

            self._k32 = k32
            self._dir_handle = hdir
            self._dir_event = hevt
            self._stop_event = hstop
            self._buf = ctypes.create_string_buffer(4096)
            self._ov = _OVERLAPPED()
            self._ov.hEvent = hevt
            self._arm()
        except Exception:
            self.close()

    @property
    def usable(self):
        return self._dir_handle is not None

    def _arm(self):
        if not self._dir_handle or self._pending:
            return
        self._k32.ResetEvent(self._dir_event)
        self._ov.Internal = 0
        self._ov.InternalHigh = 0
        returned = wintypes.DWORD(0)
        # FILE_NOTIFY_CHANGE_FILE_NAME (0x1) | SIZE (0x8) | LAST_WRITE (0x10)
        ok = self._k32.ReadDirectoryChangesW(
            self._dir_handle, self._buf, len(self._buf), False, 0x19,
            ctypes.byref(returned), ctypes.byref(self._ov), None,
        )
        self._pending = bool(ok)

    def wait(self, timeout_sec):
        if not self._dir_handle:
            return False
        if not self._pending:
            self._arm()
        handles = (wintypes.HANDLE * 2)(self._stop_event, self._dir_event)
        rc = self._k32.WaitForMultipleObjects(2, handles, False, max(1, int(timeout_sec * 1000)))
        if rc == 0:  # stop_event
            return True
        if rc == 1:  # dir_event fired
            self._pending = False
            self._arm()
        return False

    def signal_stop(self):
        if self._k32 and self._stop_event:
            self._k32.SetEvent(self._stop_event)

    def close(self):
        k32 = self._k32
        if not k32:
            return
        if self._dir_handle:
            try:
                k32.CancelIo(self._dir_handle)
            except Exception:
                pass
            k32.CloseHandle(self._dir_handle)
            self._dir_handle = None
        if self._dir_event:
            k32.CloseHandle(self._dir_event)
            self._dir_event = None
        if self._stop_event:
            k32.CloseHandle(self._stop_event)
            self._stop_event = None
        self._pending = False
        self._k32 = None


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

    def apply(self, events, log_wall, actors, now_mono):
        if actors:
            for eid, info in actors.items():
                self.actors[eid] = info
                if info.get('kind') == 'Player':
                    self.player_eids.add(eid)
                    bp = info.get('bp') or ''
                    if bp:
                        self.eid_to_bp[eid] = bp
                        self.bp_to_eid[normalize_bp(bp)] = eid
        if log_wall is not None:
            self.last_log_wall = max(self.last_log_wall, log_wall)
            self.last_chunk_mono = now_mono

        for ev in events:
            self.events_processed += 1
            k = ev.get('k')
            t = ev.get('t', 0.0)
            w = ev.get('w')
            if k == 'skill':
                self.last_skill_cast = (t, w, ev.get('id'), ev.get('n', ''), ev.get('how', ''))
            elif k == 'rej':
                self.last_skill_reject = (
                    t, w, ev.get('id'), ev.get('n', ''), ev.get('cur', ''), ev.get('why', ''),
                )
            elif k == 'stop':
                kind = ev.get('x')
                ended = ev.get('t2') is not None
                if kind == 'u':
                    if not ended:
                        self.in_liberation = True
                        self.liberation_eid = w
                        self.liberation_started_at = t
                    else:
                        self.in_liberation = False
                        self.liberation_ended_at = ev['t2']
                        self.last_liberation_duration = max(0.0, ev['t2'] - t)
                elif kind == 'd':
                    self.dungeon_freeze = not ended
            elif k == 'stop_end':
                kind = ev.get('x')
                if kind == 'u':
                    self.in_liberation = False
                    self.liberation_ended_at = t
                    t0 = ev.get('t0') or self.liberation_started_at
                    if t0 and t >= t0:
                        self.last_liberation_duration = max(0.0, t - t0)
                elif kind == 'd':
                    self.dungeon_freeze = False
            elif k == 'con':
                self.concerto_full_eid = w
                self.concerto_full_bp = self.eid_to_bp.get(w, '')
                self.concerto_full_at = t
            elif k == 'use':
                self.concerto_consumed_at = t
                if self.concerto_full_eid == w:
                    self.concerto_full_eid = None
                    self.concerto_full_bp = ''
            elif k == 'swap':
                self.last_swap_at = t
                self.last_swap_to_eid = w
                if ev.get('out') is not None:
                    self.last_swap_from_eid = ev['out']
                self.active_eid = w
                if w in self.eid_to_bp:
                    self.active_bp = self.eid_to_bp[w]
                if self.concerto_full_eid is not None and self.concerto_full_eid != w:
                    self.concerto_full_eid = None
                    self.concerto_full_bp = ''
            elif k == 'swap_exec':
                self.last_swap_at = t
                self.last_swap_from_eid = ev.get('from')
                self.last_swap_to_eid = w
                self.active_eid = w
                if w in self.eid_to_bp:
                    self.active_bp = self.eid_to_bp[w]
                if self.concerto_full_eid is not None and self.concerto_full_eid != w:
                    self.concerto_full_eid = None
                    self.concerto_full_bp = ''
                self.settlement_active = False
            elif k == 'possess':
                bp = ev.get('bp', '')
                if bp:
                    self.last_possess_bp = bp
                    self.last_possess_at = t
                    self.active_bp = bp
                    eid = self.bp_to_eid.get(normalize_bp(bp))
                    if eid is not None:
                        self.active_eid = eid
            elif k == 'swap_cd':
                self.swap_cd_reset_at = t
            elif k == 'team_refresh':
                if ev.get('phase') == 'end':
                    self.party_refresh_seq += 1
                    self.party_refresh_at = t
                    self.dead_player_eids.clear()
                    self.dead_player_bps.clear()
                    self.revive_popup_open = False
            elif k == 'brk':
                self.break_active = True
                self.break_at = t
            elif k == 'brk_press':
                self.break_pressed_at = t
                self.break_active = False
            elif k == 'brk_end':
                self.break_active = False
                self.break_ended_at = t
            elif k == 'infight':
                val = bool(ev.get('v'))
                self.in_fight = val
                self.in_fight_at = t
                if val:
                    self.settlement_active = False
                else:
                    self.break_active = False
                    self.in_liberation = False
            elif k == 'cam':
                self.camera_mode = ev.get('mode', '')
                self.camera_mode_at = t
            elif k == 'cam_exit':
                if self.camera_mode == ev.get('mode'):
                    self.camera_mode = ''
                    self.camera_mode_at = t
            elif k == 'pos':
                if w is not None:
                    self.player_airborne[w] = ev.get('new', '') == 'Air'
            elif k == 'dead' or k == 'hp_zero':
                self.last_monster_dead_at = t
            elif k == 'pdead':
                if w in self.player_eids:
                    self.dead_player_eids.add(w)
                    bp = self.eid_to_bp.get(w, '')
                    if bp:
                        self.dead_player_bps.add(normalize_bp(bp))
                    self.last_player_dead_at = t
            elif k == 'settle':
                self.settlement_active = True
                self.settlement_at = t
                self.in_liberation = False
                self.break_active = False
            elif k == 'dungeon_end':
                self.dungeon_ended_at = t
                self.settlement_active = True
                self.settlement_at = max(self.settlement_at, t)
                self.in_liberation = False
                self.break_active = False
            elif k == 'dungeon_info':
                self.dungeon_id = ev.get('id')
                self.settlement_active = False
                self.dead_player_eids.clear()
                self.dead_player_bps.clear()
                self.revive_popup_open = False
            elif k == 'ui':
                name = ev.get('n', '')
                if name:
                    self.open_views.add(name)
                    if name in MONTH_CARD_VIEWS:
                        self.month_card_open = True
                    elif name == INTERACT_VIEW:
                        self.interact_open = True
                        self.interact_at = t
                    elif name == LOADING_VIEW:
                        self.loading = True
                    elif SETTLEMENT_VIEW_RE.search(name):
                        self.settlement_active = True
                        self.settlement_at = t
                    elif REVIVE_VIEW_RE.search(name):
                        self.revive_popup_open = True
            elif k == 'ui_close':
                name = ev.get('n', '')
                if name:
                    self.open_views.discard(name)
                    self.blocking_views.discard(name)
                    if name in MONTH_CARD_VIEWS:
                        self.month_card_open = False
                    elif name == INTERACT_VIEW:
                        self.interact_open = False
                        self.interact_text = ''
                    elif name == LOADING_VIEW:
                        self.loading = False
                    elif SETTLEMENT_VIEW_RE.search(name):
                        self.settlement_active = False
                    elif REVIVE_VIEW_RE.search(name):
                        self.revive_popup_open = False
            elif k == 'ui_block':
                name = ev.get('n', '')
                if name:
                    self.blocking_views.add(name)
            elif k == 'ui_block_set':
                self.blocking_views = set(ev.get('names') or ())
            elif k == 'load':
                new_mode = ev.get('new', '')
                self.loading = new_mode == 'Loading'
                if new_mode == 'InGame':
                    self.black_screen = False
            elif k == 'black':
                self.black_screen = bool(ev.get('on'))
            elif k == 'scene':
                self.instance_id = ev.get('id')
                self.settlement_active = False
                self.in_liberation = False
                self.break_active = False
                self.dead_player_eids.clear()
                self.dead_player_bps.clear()
                self.revive_popup_open = False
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
                self.last_calabash_at = t

    def copy_snapshot(self):
        snap = LiveCombatState.__new__(LiveCombatState)
        snap.__dict__.update(self.__dict__)
        snap.open_views = frozenset(self.open_views)
        snap.blocking_views = frozenset(self.blocking_views)
        snap.dead_player_eids = frozenset(self.dead_player_eids)
        snap.dead_player_bps = frozenset(self.dead_player_bps)
        snap.player_eids = frozenset(self.player_eids)
        snap.player_airborne = dict(self.player_airborne)
        return snap

    def is_fresh(self, now_mono=None, max_age=STALE_LOG_SEC, now_wall=None):
        if self.last_chunk_mono <= 0 or self.last_log_wall <= 0:
            return False
        now = time.monotonic() if now_mono is None else now_mono
        if (now - self.last_chunk_mono) > max_age:
            return False
        wall = time.time() if now_wall is None else now_wall
        # Guard against reading an old Client.log left on disk after the game closed.
        return abs(wall - self.last_log_wall) <= max(max_age + 15.0, 20.0)

    def matches_char(self, bp_name, char_or_name):
        if not bp_name or char_or_name is None:
            return False
        target = getattr(char_or_name, 'name', None) or str(char_or_name)
        return normalize_bp(bp_name) == normalize_bp(target)

    def char_is_dead(self, char_or_name):
        if char_or_name is None or not self.dead_player_bps:
            return False
        target = getattr(char_or_name, 'name', None) or str(char_or_name)
        target_norm = normalize_bp(target)
        return any(normalize_bp(bp) == target_norm for bp in self.dead_player_bps)

    def char_is_airborne(self, char_or_name):
        if char_or_name is None:
            return None
        target = getattr(char_or_name, 'name', None) or str(char_or_name)
        target_norm = normalize_bp(target)
        eid = self.bp_to_eid.get(target_norm)
        if eid is None:
            for raw_eid, raw_bp in self.eid_to_bp.items():
                if normalize_bp(raw_bp) == target_norm:
                    eid = raw_eid
                    break
        if eid is None:
            return None
        return self.player_airborne.get(eid)

    def char_concerto_full(self, char_or_name=None, *, max_age=20.0):
        if self.concerto_full_eid is None:
            return False
        if self.last_log_wall - self.concerto_full_at > max_age:
            return False
        if char_or_name is None:
            return True
        if self.concerto_full_bp:
            return self.matches_char(self.concerto_full_bp, char_or_name)
        return self.concerto_full_eid == self.active_eid


class LogSubscription:
    """Thread-safe queue subscription to GameLogHub events and raw replay lines."""

    def __init__(self, hub, *, include_lines=False, maxlen=4096):
        self._hub = hub
        self._include_lines = include_lines
        self._lock = threading.Lock()
        self._events = collections.deque(maxlen=maxlen)
        self._lines = collections.deque(maxlen=maxlen) if include_lines else None
        self._last_wall = None
        self._closed = False

    def push(self, events, last_wall, lines):
        with self._lock:
            if self._closed:
                return
            if events:
                self._events.extend(events)
            if self._lines is not None and lines:
                self._lines.extend(lines)
            if last_wall is not None:
                self._last_wall = last_wall

    def drain(self):
        with self._lock:
            events = list(self._events)
            self._events.clear()
            last_wall = self._last_wall
            self._last_wall = None
            return events, last_wall

    def drain_lines(self):
        if self._lines is None:
            return []
        with self._lock:
            lines = list(self._lines)
            self._lines.clear()
            return lines

    def close(self):
        with self._lock:
            self._closed = True
        self._hub.unsubscribe(self)


class GameLogHub:
    """Singleton E-Core background Client.log watcher and state broadcaster."""

    def __init__(self, folder=None):
        self._explicit_folder = folder
        self._folder = None
        self._lock = threading.Lock()
        self._state = LiveCombatState()
        self._snapshot = self._state.copy_snapshot()
        self._subscribers = set()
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

    @property
    def running(self):
        return self._running and self._thread is not None and self._thread.is_alive()

    @property
    def folder(self):
        return self._folder

    @property
    def clock_shift(self):
        return self._clock_shift

    def set_combat_active(self, active, *, ttl=5.0):
        """Switch between 25ms active combat poll (auto-decays after ttl) and 150ms idle poll."""
        self._active_until = (time.monotonic() + ttl) if active else 0.0

    def _is_active_poll(self, now_mono=None):
        now = time.monotonic() if now_mono is None else now_mono
        return now < self._active_until or bool(self._subscribers)

    def start(self, folder=None):
        with self._lock:
            if folder:
                self._explicit_folder = folder
            if self._running and self._thread is not None and self._thread.is_alive():
                return True
            self._stop.clear()
            self._running = True
            self._thread = threading.Thread(target=self._run, name='GameLogHub', daemon=True)
            self._thread.start()
            return True

    def stop(self):
        self._stop.set()
        watcher = self._watcher
        if watcher is not None:
            watcher.signal_stop()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        self._running = False
        self._thread = None

    def subscribe(self, *, include_lines=False, maxlen=4096):
        sub = LogSubscription(self, include_lines=include_lines, maxlen=maxlen)
        with self._lock:
            self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub):
        with self._lock:
            self._subscribers.discard(sub)

    def snapshot(self):
        """O(1) lock-free read of the latest immutable LiveCombatState snapshot."""
        return self._snapshot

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
        }

    def _resolve_folder(self):
        if self._explicit_folder:
            if os.path.isfile(os.path.join(self._explicit_folder, gamelog.LOG_NAME)):
                return self._explicit_folder
            return None
        return gamelog.find_log_dir()

    def _run(self):
        pin = pin_background_thread_to_ecores()
        self._ecore_pinned = bool(pin.get('pinned'))
        self._ecore_count = int(pin.get('ecore_count') or 0)
        live = None
        watcher = None
        try:
            while not self._stop.is_set():
                if not is_live_fusion_enabled() and not self._subscribers:
                    if live is not None:
                        live.close()
                        live = None
                    if watcher is not None:
                        watcher.close()
                        watcher = None
                        self._watcher = None
                    self._stop.wait(0.5)
                    continue

                if live is None:
                    folder = self._resolve_folder()
                    if not folder:
                        self._stop.wait(RETRY_OPEN_SEC)
                        continue
                    try:
                        # Use wall0=0.0 so event['t'] is exact Unix wall epoch!
                        live = gamelog.LiveLog(folder, 0.0, live_signals=True, lookback=1 << 16)
                    except OSError:
                        self._stop.wait(RETRY_OPEN_SEC)
                        continue
                    self._folder = folder
                    self._log_format = live.mode
                    self._clock_shift = live.clock_shift
                    watcher = _DirWatcher(folder)
                    self._watcher = watcher
                    if not self._logged_ready:
                        self._logged_ready = True
                        info = gamelog_accel.engine_info()
                        topo = ecore_topology()
                        sched = (
                            f"E-Core ({self._ecore_count} 核)" if self._ecore_pinned
                            else f"ANY_CORE ({topo['total_cores']} 核)"
                        )
                        logger.info(
                            f"Client.log 后端已就绪 | 引擎={info['label']} | 调度={sched} "
                            f"| 格式={live.mode or 'unknown'} | 监听={'ReadDirectoryChangesW' if watcher.usable else 'Poll'}"
                        )

                try:
                    events, at_wall, lines = live.read(include_lines=True)
                except (OSError, ValueError):
                    live.close()
                    live = None
                    if watcher is not None:
                        watcher.close()
                        watcher = None
                        self._watcher = None
                    self._stop.wait(RETRY_OPEN_SEC)
                    continue

                if at_wall is not None or events:
                    now_mono = time.monotonic()
                    self._scans += 1
                    self._scan_us_sum += live.last_scan_us
                    self._bytes_total = live.total_bytes
                    self._log_format = live.mode
                    self._state.apply(events, at_wall, live.actors, now_mono)
                    self._snapshot = self._state.copy_snapshot()
                    with self._lock:
                        subs = tuple(self._subscribers)
                    for sub in subs:
                        sub.push(events, at_wall, lines)

                wait_sec = ACTIVE_POLL_SEC if self._is_active_poll() else IDLE_POLL_SEC
                if watcher is not None and watcher.usable:
                    if watcher.wait(wait_sec):
                        break
                else:
                    self._stop.wait(wait_sec)
        finally:
            if live is not None:
                live.close()
            if watcher is not None:
                watcher.close()
            self._watcher = None
            self._running = False


_HUB_LOCK = threading.Lock()
_HUB_SINGLETON = None


def get_gamelog_hub(*, auto_start=True):
    """Return the global GameLogHub singleton, starting it lazily on local PC when enabled."""
    global _HUB_SINGLETON
    if _HUB_SINGLETON is None:
        with _HUB_LOCK:
            if _HUB_SINGLETON is None:
                _HUB_SINGLETON = GameLogHub()
    if auto_start and is_live_fusion_enabled() and not _HUB_SINGLETON.running:
        _HUB_SINGLETON.start()
    return _HUB_SINGLETON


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
        }
    return hub.status()


def shutdown_gamelog_hub():
    global _HUB_SINGLETON
    with _HUB_LOCK:
        hub = _HUB_SINGLETON
        _HUB_SINGLETON = None
    if hub is not None:
        hub.stop()


atexit.register(shutdown_gamelog_hub)
