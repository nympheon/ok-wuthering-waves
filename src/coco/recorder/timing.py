"""Optional per-battle timing aggregates. All public durations are in seconds on input."""

import sys
from collections import Counter, defaultdict, deque
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache, wraps
from threading import Lock, get_ident
from time import monotonic, time
from weakref import ref

import cv2

from .diagnostics import SwitchTracker


# The first successful combat check loads the party before the recorder starts.
# Keep only that check's samples. Failed checks leave no data in the next run.
entry_timing = ContextVar('entry_timing', default=None)


def timing_for(executor, task=None):
    recorder = getattr(executor, '_axis_recording', None)
    if recorder is None:
        opening = entry_timing.get()
        if opening is not None and opening[0] is task and task is not None:
            return opening[1]
        return None
    run = recorder.run
    if (getattr(run, 'thread_id', None) == get_ident() and
            (task is None or run.task is task) and executor.current_task is run.scheduled_task):
        return getattr(run, 'timing', None)
    return None


def note_reuse(task, kind):
    timing = timing_for(getattr(task, 'executor', None), task)
    if timing is not None:
        timing.reuse(kind)


def note_count(task, key):
    timing = timing_for(getattr(task, 'executor', None), task)
    if timing is not None:
        timing.count(key)


def observe_log_state(task, state):
    timing = timing_for(getattr(task, 'executor', None), task)
    if timing is not None:
        timing.log_events(state)


def _session_count(kind, outcome):
    module = sys.modules.get('src.coco.gamelog_hub')
    hub = getattr(module, '_HUB_SINGLETON', None)
    if hub is not None and hub.running:
        hub.count_signal(kind, outcome)


def note_log_signal(task, kind, state, event_time, *, used=False):
    if used:
        _session_count(kind, 'used')
    timing = timing_for(getattr(task, 'executor', None), task)
    if timing is not None:
        timing.log_events(state)
        if used:
            timing.log_used(kind, event_time)


def note_log_visual(task, kind, since, *, char=None):
    """Only call after actually observing the target, before a log-driven handoff."""
    _session_count(kind, 'visual')
    timing = timing_for(getattr(task, 'executor', None), task)
    if timing is not None and since:
        timing.log_visual(kind, since, char)


def _signal_kind(event):
    k = event['k']
    if k == 'skill' and event.get('requested'):
        return 'skill_request'
    if k == 'infight':
        return 'fight_start' if event['v'] else 'fight_end'
    if k == 'stop':
        return 'liberation' if event['x'] == 'u' else 'dungeon_freeze'
    if k == 'ui':
        from src.coco.gamelog_hub import REVIVE_VIEW_RE, SETTLEMENT_VIEW_RE
        if REVIVE_VIEW_RE.search(event['n']):
            return 'revive'
        if SETTLEMENT_VIEW_RE.fullmatch(event['n']):
            return 'settlement'
    return _LOG_KINDS.get(k)


_LOG_KINDS = {'possess': 'switch', 'swap_exec': 'switch_exec', 'brk': 'break', 'con': 'concerto', 'calabash': 'echo',
              'dungeon_end': 'chest', 'cam': 'relock', 'settle': 'settlement',
              'pdead': 'fallen', 'rej': 'skill_cd', 'swap_cd': 'switch_cd', 'use': 'concerto_use',
              'skill': 'skill', 'skill_end': 'skill_end', 'brk_end': 'break_end'}


def wgc_readbacks(executor):
    """Optional native session counters, sampled at run boundaries without requesting a frame."""
    try:
        session = getattr(getattr(executor, 'method', None), 'session', None)
        stats = getattr(session, 'stats', None)
        if callable(stats):
            sample = stats()
            if isinstance(sample, dict):
                counters = {key: sample[key] for key in ('slow_readbacks', 'readback_timeouts', 'readback_bytes')
                            if isinstance(sample.get(key), int) and sample[key] >= 0}
                return id(session), counters
    except Exception:
        # The window may be closing or the capture session being replaced.
        pass
    return None


def timed_task_method(key, *, only_success=False):
    """Time an existing task operation without adding any recognition calls."""
    def decorate(method):
        @wraps(method)
        def timed(task, *args, **kwargs):
            timing = timing_for(getattr(task, 'executor', None), task)
            if timing is None:
                return method(task, *args, **kwargs)
            start = monotonic()
            result = method(task, *args, **kwargs)
            if not only_success or result:
                timing.measure(key, monotonic() - start)
            return result
        return timed
    return decorate


class _Distribution:
    """Whole-run percentiles from a bounded histogram, without retaining individual calls."""

    def __init__(self):
        self.count = 0
        self.total = self.maximum = 0.0
        self.bins = Counter()

    def add(self, seconds):
        ms = max(0.0, seconds * 1000)
        self.count += 1
        self.total += ms
        self.maximum = max(self.maximum, ms)
        # Microsecond floor and three significant digits keep even long fights compact.
        self.bins[float(f'{round(ms, 3):.3g}')] += 1

    def summary(self):
        result = {'count': self.count, 'mean': round(self.total / self.count, 3),
                  'max': round(self.maximum, 3)}
        seen = 0
        for value, count in sorted(self.bins.items()):
            seen += count
            for p in (50, 95, 99):
                if seen * 100 >= self.count * p:
                    result.setdefault(f'p{p}', min(value, result['max']))
        return result


@cache
def _opencv_backend():
    for line in cv2.getBuildInformation().splitlines():
        if line.strip().startswith('Parallel framework:'):
            return line.partition(':')[2].strip()
    return ''


def runtime_info(executor):
    details = {'opencv_threads': cv2.getNumThreads(), 'opencv_backend': _opencv_backend()}
    # Do not initialize an OCR engine or start a capture for diagnostics.
    provider = sys.modules.get('src.ocr')
    if provider is not None:
        status = provider.get_ocr_backend_status()
        if status['ready']:
            details.update(ocr_mode=status['scheduling_mode'], ocr_threads=status['threads'])
    log_hub = sys.modules.get('src.coco.gamelog_hub')
    if log_hub is not None:
        log_status = log_hub.get_gamelog_hub_status()
        if log_status.get('ready'):
            details.update(
                gamelog_engine=log_status['engine_label'],
                gamelog_ecore=log_status['ecore_count'] if log_status['ecore_pinned'] else 0,
                gamelog_scan_us=log_status['avg_scan_us'],
            )
    method = getattr(executor, 'method', None)
    if method is not None:
        details['capture'] = type(method).__name__
    return details


@dataclass
class _SwitchAttempt:
    target: int
    sent: float
    returned: float | None
    saw_hud: bool = False
    retried: bool = False
    hidden_since: float | None = None
    hidden: float = 0.0


class CombatTiming:
    def __init__(self):
        self._durations = defaultdict(_Distribution)
        self._reuse = Counter(frame=0, hud=0, cooldown=0, concerto=0)
        self._counts = Counter(switch_retries=0, switch_slow=0, switch_unfinished=0, frame_noncontiguous=0,
                               switch_confirmed=0, switch_first=0, switch_timeouts=0,
                               polls=0, frame_requests=0, frames_returned=0,
                               relock_attempts=0, relock_recovered=0, liberation_unconfirmed=0, interrupted=0)
        self._latest_frame = None
        self._layout = {}
        self.switch_tracker = SwitchTracker()
        self._decision = self._attempt = None
        self._await_handoff = False
        self._last_input = None
        # The UI can stop recording while the executor is still in a timed call.
        self._lock = Lock()
        self._log_started = monotonic()
        self._log_last = None
        self._last_used = {}
        self._log_samples = defaultdict(lambda: deque(maxlen=512))
        self._log_visual = defaultdict(lambda: deque(maxlen=256))
        self._log_used = defaultdict(lambda: deque(maxlen=512))

    def log_events(self, state):
        """Compare only observed arrivals. File timestamps alone cannot establish a speedup."""
        history = state.history
        if not history or history[-1] is self._log_last:
            return
        observed = monotonic()
        clock = time() - observed
        with self._lock:
            new = []
            for event in reversed(history):
                if event is self._log_last or event['seen'] < self._log_started:
                    break
                new.append(event)
            self._log_last = history[-1]
            for event in reversed(new):
                kind = _signal_kind(event)
                if kind is None:
                    continue
                if kind == 'relock' and event.get('mode') != 'LockOn':
                    continue
                lag = event['seen'] + clock - event['t']
                if lag < -0.05 or lag > 6.0:
                    self._counts[f'log/{kind}/stale'] += 1
                    continue
                self._durations[f'log/{kind}/read'].add(lag)
                self._durations[f'log/{kind}/publish'].add(event['published'] - event['seen'])
                self._durations[f'log/{kind}/observe'].add(observed - event['published'])
                bp = event.get('bp')
                if bp:
                    from src.coco.gamelog_hub import normalize_bp
                    bp = normalize_bp(bp)
                    bp = state.aliases.get(bp, bp)
                self._log_samples[kind].append((event['t'], observed, bp))
                if kind == 'chest':
                    self._log_samples['settlement'].append((event['t'], observed, bp))

    def log_used(self, kind, stamp):
        with self._lock:
            if self._last_used.get(kind) == stamp:
                return
            self._last_used[kind] = stamp
            self._counts[f'log/{kind}/used'] += 1
            self._log_used[kind].append(stamp)

    def log_visual(self, kind, since, char):
        from src.coco.gamelog_hub import normalize_bp
        name = normalize_bp(getattr(char, 'name', char))
        now = monotonic()
        with self._lock:
            observations = self._log_visual[kind]
            if observations and observations[-1][0] == since:
                return
            self._durations[f'log/{kind}/visual'].add(time() - since)
            observations.append((since, time(), now, name))

    def _compare_log(self, counts, ms):
        # Compare at summary time so delayed events can still be paired. Samples with
        # ambiguous causes or a log-triggered visual check are never credited as savings.
        for kind, visuals in self._log_visual.items():
            earlier, later = _Distribution(), _Distribution()
            samples = self._log_samples[kind]
            for since, until, observed, name in visuals:
                candidates = [(t, arrival, bp) for t, arrival, bp in samples if since <= t <= until]
                if kind == 'concerto' and len(candidates) > 1:
                    # Other party members can fill their rings in the same interval.
                    candidates = [event for event in candidates if event[2] == name]
                if not candidates and kind == 'switch':
                    candidates = [(t, arrival, bp) for t, arrival, bp in self._log_samples['switch_exec']
                                  if since <= t <= until]
                if len(candidates) != 1 or (kind == 'concerto' and not name):
                    counts[f'log/{kind}/unpaired'] += 1
                    continue
                t, arrival, bp = candidates[0]
                if name and name != bp:
                    reason = 'conflict' if bp else 'unpaired'
                    counts[f'log/{kind}/{reason}'] += 1
                    continue
                if t in self._log_used[kind] and arrival <= observed:
                    counts[f'log/{kind}/assisted'] += 1
                    continue
                if arrival < observed:
                    earlier.add(observed - arrival)
                else:
                    later.add(arrival - observed)
            for label, dist in (('lead', earlier), ('late', later)):
                if dist.count:
                    ms[f'log/{kind}/{label}'] = dist.summary()

    def measure(self, key, seconds):
        with self._lock:
            self._durations[key].add(seconds)

    def wait(self, key, requested, elapsed):
        with self._lock:
            self._durations[key + '_requested'].add(requested)
            self._durations[key + '_elapsed'].add(elapsed)
            self._durations[key + '_overrun'].add(elapsed - requested)

    def reuse(self, kind):
        with self._lock:
            self._reuse[kind] += 1

    def count(self, key):
        with self._lock:
            self._counts[key] += 1

    def frame_return(self, image, requested, returned):
        with self._lock:
            self._counts['frame_requests'] += 1
            self._durations['frame'].add(returned - requested)
            self._latest_frame = None
            if image is not None:
                self._counts['frames_returned'] += 1
                # Do not retain the pixels or infer source-frame times from the clock here.
                try:
                    self._latest_frame = ref(image), returned
                except TypeError:
                    pass  # Backends without weak references cannot prove frame identity.

    def frame_layout(self, image):
        with self._lock:
            if not image.flags.c_contiguous:
                self._counts['frame_noncontiguous'] += 1
            # Only record the layout. Retaining a view would keep a whole 4K frame alive.
            self._layout = dict(shape=list(image.shape), strides=list(image.strides),
                                contiguous=bool(image.flags.c_contiguous))

    def decide(self, target, *, await_handoff=False, frame=None):
        with self._lock:
            if self._decision is None or self._decision[0] != target:
                now = monotonic()
                self._decision = target, now
                if frame is not None and self._latest_frame and self._latest_frame[0]() is frame:
                    self._durations['frame_decision'].add(now - self._latest_frame[1])
            self._await_handoff = await_handoff

    def finish_switch(self):
        with self._lock:
            self._decision = None
            self._await_handoff = False
            if self._attempt is not None:
                self._counts['switch_unfinished'] += 1
                self._attempt = None

    def _press(self, target, when, returned):
        if self._attempt is not None:
            if self._attempt.target == target:
                self._attempt.retried = True
                self._counts['switch_retries'] += 1
                return
            self._counts['switch_unfinished'] += 1
            self._attempt = None
        if self.switch_tracker.last_visible == target:
            return
        self._attempt = _SwitchAttempt(target, when, returned)
        if self.switch_tracker.hidden_since is not None:
            self._attempt.hidden_since = when
        if self._decision is not None and self._decision[0] == target:
            self._durations['switch_prepare'].add(when - self._decision[1])
        if returned is not None:
            self._durations['switch_send'].add(returned - when)

    def observe_hud(self, slot, when, *, confirmed=False):
        with self._lock:
            self._hud(slot, when, confirmed=confirmed)

    def _hud(self, slot, when, *, confirmed=False):
        attempt = self._attempt
        if attempt is None:
            return
        if slot is None:
            if attempt.hidden_since is None:
                attempt.hidden_since = when
            return
        if attempt.hidden_since is not None:
            attempt.hidden += when - attempt.hidden_since
            attempt.hidden_since = None
        if not attempt.saw_hud and attempt.returned is not None:
            self._durations['switch_hud'].add(when - attempt.returned)
            attempt.saw_hud = True
        # Shared macros need several consistent frames when the party count is uncertain.
        if slot == attempt.target and (confirmed or not self._await_handoff):
            if confirmed:
                self._counts['switch_confirmed'] += 1
                if not attempt.retried:
                    self._counts['switch_first'] += 1
            elapsed = when - attempt.sent
            self._durations['switch_target'].add(elapsed)
            self._durations['switch_hidden'].add(attempt.hidden)
            if elapsed > 4:
                self._counts['switch_slow'] += 1
            self._attempt = None

    def event(self, event, when, returned=None):
        with self._lock:
            if event['kind'] == 'input':
                if self._last_input is not None:
                    # The replay format rounds event timestamps to whole milliseconds.
                    self._durations['interval'].add(when - self._last_input)
                self._last_input = when
                key = str(event.get('key', ''))
                if event.get('action') in ('key', 'key down') and key in ('1', '2', '3', '4'):
                    self._press(int(key) - 1, when, returned)
            elif event['kind'] == 'field':
                self._hud(event.get('slot'), when)
            # Keep the legacy statistic (visible time only, up to four seconds).
            if switch := self.switch_tracker.observe(event):
                self._durations['switch'].add(switch.duration)
                return switch

    def summary(self):
        with self._lock:
            counts = dict(self._counts)
            if self._attempt is not None:
                counts['switch_unfinished'] += 1
            ms = {name: values.summary() for name, values in self._durations.items()}
            extra = Counter()
            self._compare_log(extra, ms)
            counts.update(extra)
            return {'ms': ms, 'reuse': dict(self._reuse), 'counts': counts, 'runtime': dict(self._layout)}
