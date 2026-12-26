"""Optional per-battle timing aggregates. All public durations are in seconds on input."""

import sys
from collections import Counter, defaultdict
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cache, wraps
from threading import Lock, get_ident
from time import monotonic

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
    hidden_since: float | None = None
    hidden: float = 0.0


class CombatTiming:
    def __init__(self):
        self._durations = defaultdict(_Distribution)
        self._reuse = Counter(frame=0, hud=0, cooldown=0, concerto=0)
        self._counts = Counter(switch_retries=0, switch_slow=0, switch_unfinished=0, frame_noncontiguous=0)
        self._layout = {}
        self._switch = SwitchTracker()
        self._decision = self._attempt = None
        self._await_handoff = False
        self._last_input = None
        # The UI can stop recording while the executor is still in a timed call.
        self._lock = Lock()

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

    def frame_layout(self, image):
        with self._lock:
            if not image.flags.c_contiguous:
                self._counts['frame_noncontiguous'] += 1
            # Only record the layout. Retaining a view would keep a whole 4K frame alive.
            self._layout = dict(shape=list(image.shape), strides=list(image.strides),
                                contiguous=bool(image.flags.c_contiguous))

    def decide(self, target, *, await_handoff=False):
        with self._lock:
            if self._decision is None or self._decision[0] != target:
                self._decision = target, monotonic()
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
                self._counts['switch_retries'] += 1
                return
            self._counts['switch_unfinished'] += 1
            self._attempt = None
        if self._switch.last_visible == target:
            return
        self._attempt = _SwitchAttempt(target, when, returned)
        if self._switch.hidden_since is not None:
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
            if switch := self._switch.observe(event):
                self._durations['switch'].add(switch.duration)

    def summary(self):
        with self._lock:
            counts = dict(self._counts)
            if self._attempt is not None:
                counts['switch_unfinished'] += 1
            return {'ms': {name: values.summary() for name, values in self._durations.items()},
                    'reuse': dict(self._reuse), 'counts': counts, 'runtime': dict(self._layout)}
