"""Optional per-battle timing aggregates. All public durations are in seconds on input."""

from collections import Counter, defaultdict
from threading import Lock, get_ident

from .diagnostics import SwitchTracker


def timing_for(executor, task=None):
    recorder = getattr(executor, '_axis_recording', None)
    if recorder is None:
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


class CombatTiming:
    def __init__(self):
        self._durations = defaultdict(_Distribution)
        self._reuse = Counter(frame=0, hud=0, cooldown=0)
        self._switch = SwitchTracker()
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

    def event(self, event, when):
        with self._lock:
            if event['kind'] == 'input':
                if self._last_input is not None:
                    # The replay format rounds event timestamps to whole milliseconds.
                    self._durations['interval'].add(when - self._last_input)
                self._last_input = when
            if switch := self._switch.observe(event):
                self._durations['switch'].add(switch.duration)

    def summary(self):
        with self._lock:
            return {'ms': {name: values.summary() for name, values in self._durations.items()},
                    'reuse': dict(self._reuse)}
