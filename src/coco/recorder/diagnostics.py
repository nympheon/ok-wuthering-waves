"""Combat replay diagnostics adapted from coco-ww 944d8d7 for EchoDesk's event format."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from statistics import mean, median


TIMINGS = {
    'combat_requested': 'Combat wait requested', 'combat_elapsed': 'Combat wait elapsed',
    'combat_overrun': 'Combat wait overrun', 'macro_requested': 'Macro wait requested',
    'macro_elapsed': 'Macro wait elapsed', 'macro_overrun': 'Macro wait overrun',
    'input': 'Input call', 'interval': 'Input interval', 'switch': 'Switch confirmation',
    'switch_prepare': 'Decision → first number key', 'switch_send': 'First number key call',
    'switch_hud': 'Key return → first visible HUD', 'switch_target': 'First key → target slot (full)',
    'switch_hidden': 'HUD hidden during switch',
    'frame': 'Frame capture', 'frame_decision': 'Frame return → switch decision', 'ocr': 'OCR',
    'load_chars': 'Party loading', 'portrait_scan': 'Full portrait scan (one slot)',
    'health_bar': 'Health bar detection', 'concerto': 'Concerto calculation',
    'cd_refresh': 'Cooldown refresh', 'f_break': 'F break action', 'relock': 'Target reacquisition',
    'media_copy': 'Recording frame copy',
}
REUSES = {'frame': 'Frame reuses', 'hud': 'HUD reuses', 'cooldown': 'Cooldown cache hits',
          'concerto': 'Repeated Concerto reads'}
COUNTS = {'switch_retries': 'Switch retries', 'switch_slow': 'Full switches over 4 s',
          'switch_unfinished': 'Unfinished switches', 'switch_timeouts': 'Switch timeouts',
          'switch_confirmed': 'Confirmed handoffs', 'switch_first': 'First-press handoffs',
          'relock_attempts': 'Lock-on attempts', 'relock_recovered': 'Lock-on recovered',
          'liberation_unconfirmed': 'Liberation response not observed', 'interrupted': 'Interrupted combat actions',
          'polls': 'Combat checks', 'frame_requests': 'Frame requests', 'frames_returned': 'Frames returned',
          'frame_noncontiguous': 'Non-contiguous frames', 'slow_readbacks': 'WGC slow readbacks',
          'readback_timeouts': 'WGC readback timeouts', 'last_readback_bytes': 'WGC last readback (bytes)',
          'log_settlement_hits': 'Client.log settlement hits', 'log_break_hits': 'Client.log break hits',
          'log_concerto_hits': 'Client.log concerto-full hits', 'log_liberation_hits': 'Client.log liberation hits',
          'log_switch_hits': 'Client.log switch hits', 'log_fallen_hits': 'Client.log fallen hits',
          'log_echo_hits': 'Client.log echo pickup hits'}
COUNTER_GROUPS = (('reuse', REUSES), ('counts', COUNTS))


def timing_environment(timing, tr):
    """Summarize only the settings and frame layout recorded for this battle."""
    runtime = timing.get('runtime') or {}
    parts = []
    for name, backend, threads in (('OpenCV', 'opencv_backend', 'opencv_threads'),
                                   ('OCR', 'ocr_mode', 'ocr_threads')):
        values = []
        if runtime.get(backend):
            values.append(runtime[backend])
        if runtime.get(threads) is not None:
            values.append(tr('{count} threads').format(count=runtime[threads]))
        if values:
            parts.append(' '.join([name, *values]))
    if runtime.get('gamelog_engine'):
        ec = runtime.get('gamelog_ecore')
        sched = f'E-Core {ec}' if ec else 'ANY'
        us = runtime.get('gamelog_scan_us')
        parts.append(f"Client.log {runtime['gamelog_engine']} ({sched}" + (f', {us:.1f}µs' if us else '') + ')')
    if capture := runtime.get('capture'):
        parts.append(capture)
    shape = runtime.get('shape')
    if shape and len(shape) >= 2:
        parts.append(' × '.join(map(str, (shape[1], shape[0], *shape[2:]))))
    if strides := runtime.get('strides'):
        parts.append(tr('Strides (bytes)') + ' ' + ' / '.join(map(str, strides)))
    if runtime.get('contiguous') is not None:
        parts.append(tr('Contiguous' if runtime['contiguous'] else 'Non-contiguous'))
    return '  ·  '.join(parts)


_LOG_SIGNALS = {
    'switch': 'Character switch',
    'switch_exec': 'Switch execution',
    'switch_cd': 'Switch cooldown reset',
    'break': 'Break opportunity',
    'break_end': 'Break window closed',
    'concerto': 'Full Concerto Energy',
    'concerto_use': 'Concerto Energy spent',
    'echo': 'Echo pickup',
    'chest': 'Dungeon chest',
    'relock': 'Target lock',
    'settlement': 'Settlement',
    'fallen': 'Fallen character',
    'skill_cd': 'Skill rejection',
    'skill_request': 'Skill request',
    'skill': 'Skill cast',
    'skill_end': 'Skill end',
    'fight_start': 'Combat start',
    'fight_end': 'Combat end',
    'liberation': 'Resonance Liberation',
    'dungeon_freeze': 'Dungeon time stop',
    'revive': 'Revive dialog',
}

_LOG_STAGES = {
    'read': 'Event → first read', 'publish': 'Read → snapshot', 'observe': 'Snapshot → task',
    'visual': 'Action → visual confirmation', 'lead': 'Log ahead of visual', 'late': 'Log behind visual',
    'used': 'Used', 'assisted': 'Log-assisted checks', 'stale': 'Outside observation window',
    'unpaired': 'No unique match', 'conflict': 'Conflicts', 'rate': 'Log ahead (%)',
}


def _log_rows(values, tr):
    for key, value in values.items():
        if key.startswith('log/') and key.count('/') == 2:
            _, signal, stage = key.split('/', 2)
            yield f"Client.log · {tr(_LOG_SIGNALS.get(signal, signal))} · {tr(_LOG_STAGES.get(stage, stage))}", value


def timing_rows(timing, tr):
    durations = timing.get('ms', {})
    rows = [(tr(label), durations[key]) for key, label in TIMINGS.items() if key in durations]
    rows.extend(_log_rows(durations, tr))
    fields = ('mean', 'p50', 'p95', 'p99', 'max')
    for label, row in rows:
        if isinstance(row, dict) and row.get('count', 0) and all(isinstance(row.get(k), (int, float)) for k in fields):
            yield (label, str(row['count']), *(f'{row[k]:.2f}' for k in fields))


def _first_press_rate(timing):
    counts = timing.get('counts', {})
    confirmed = counts.get('switch_confirmed')
    first = counts.get('switch_first')
    if confirmed and first is not None:
        return 100 * first / confirmed


def counter_rows(timing, tr):
    for group, names in COUNTER_GROUPS:
        counts = timing.get(group, {})
        for key, label in names.items():
            if counts.get(key) is not None:
                yield tr(label), str(counts[key])
    for label, count in _log_rows(timing.get('counts', {}), tr):
        yield label, str(count)
    # Only independent visual matches belong in the denominator.
    pairs = {}
    for key, row in timing.get('ms', {}).items():
        if key.startswith('log/') and key.endswith(('/lead', '/late')) and isinstance(row, dict):
            prefix, stage = key.rsplit('/', 1)
            pairs.setdefault(prefix, {})[stage] = row.get('count', 0)
    for prefix, counts in pairs.items():
        total = sum(counts.values())
        if total:
            yield from _log_rows({prefix + '/rate': f"{100 * counts.get('lead', 0) / total:.1f}"}, tr)
    rate = _first_press_rate(timing)
    if rate is not None:
        yield tr('First-press success (%)'), f'{rate:.1f}'


@dataclass
class Switch:
    start: float
    before: int | None
    after: int
    visible_start: float
    presses: int
    end: float = 0.0
    duration: float = 0.0


class SwitchTracker:
    """Measure from the first target key until its HUD confirmation, excluding hidden time."""

    def __init__(self):
        self.last_visible = self.pending = self.hidden_since = None
        self.hidden_seconds = 0.0

    def observe(self, event):
        t = event['t']
        if event['kind'] == 'switch_cancel':
            self.pending = None
        elif event['kind'] == 'field':
            slot = event.get('slot')
            if slot is None:
                if self.hidden_since is None:
                    self.hidden_since = t
                return
            if self.hidden_since is not None:
                self.hidden_seconds += t - self.hidden_since
                self.hidden_since = None
            self.last_visible = slot
            if self.pending and self.pending.after == slot:
                switch, self.pending = self.pending, None
                switch.end = t
                switch.duration = max(0.0, t - self.hidden_seconds - switch.visible_start)
                if switch.duration <= 4:
                    switch.presses = max(1, switch.presses)
                    return switch
        elif event['kind'] == 'input' and event.get('action') in ('key', 'key down'):
            key = str(event.get('key', ''))
            if key in ('1', '2', '3', '4'):
                target = int(key) - 1
                if target == self.last_visible:
                    self.pending = None
                    return
                visible = (self.hidden_since if self.hidden_since is not None else t) - self.hidden_seconds
                if not self.pending or self.pending.after != target:
                    self.pending = Switch(t, self.last_visible, target, visible, 0)
                if self.hidden_since is None:
                    self.pending.presses += 1


@dataclass
class RunDiagnostics:
    names: dict
    duration: float
    reason: str
    entries: dict = field(default_factory=lambda: defaultdict(list))
    on_field: Counter = field(default_factory=Counter)
    switches: list = field(default_factory=list)
    f_count: int = 0
    f_seconds: float = 0.0
    f_switch_count: int = 0
    f_switch_seconds: float = 0.0
    warnings: int = 0
    errors: int = 0
    timing: dict = field(default_factory=dict)
    logged: bool = False

    @property
    def switch_total(self):
        return sum(item.duration for item in self.switches)

    @property
    def switch_average(self):
        return self.switch_total / len(self.switches) if self.switches else 0.0

    def rotation_anchor(self):
        choices = [(len(times), slot) for slot, times in self.entries.items() if len(times) >= 2]
        return min(choices)[1] if choices else None

    def rotations(self, slot):
        times = self.entries.get(slot, ())
        return [end - start for start, end in zip(times, times[1:])]


def team_names(header):
    return {member['slot']: member['name'] for member in header.get('team', ())}


def _measure_f_clusters(report, times):
    # The upstream estimate groups presses within 450 ms and adds 120 ms for the final tap.
    # Keep this an estimate even when some input backends provide an individual key duration.
    windows = iter((item.start - 0.15, item.end + 0.25) for item in report.switches)
    window = next(windows, None)
    i = 0
    while i < len(times):
        start = i
        while i + 1 < len(times) and times[i + 1] - times[i] <= 0.45:
            i += 1
        duration = times[i] - times[start] + 0.12
        report.f_seconds += duration
        while window and window[1] < times[start]:
            window = next(windows, None)
        if window and window[0] <= times[i]:
            report.f_switch_count += i - start + 1
            report.f_switch_seconds += duration
        i += 1
    report.f_count = len(times)


def analyze_run(header, end, events):
    """Analyze the time-ordered output of replay.read_recording without reading any media."""
    duration = end['t'] if end else (events[-1]['t'] if events else 0.0)
    report = RunDiagnostics(team_names(header), duration, end.get('reason', '') if end else '')
    if end and isinstance(end.get('timing'), dict):
        report.timing = end['timing']
    report.logged = bool(header.get('recorded_logs'))
    switches = SwitchTracker()
    slot = field_since = None
    f_times = []
    for event in events:
        kind, t = event.get('kind'), event['t']
        last_visible = switches.last_visible
        if switch := switches.observe(event):
            report.switches.append(switch)
        if kind == 'log':
            report.logged = True
            level = event.get('level')
            report.warnings += level in ('WARN', 'WARNING')
            report.errors += level in ('ERROR', 'CRITICAL', 'FATAL')
        elif kind == 'field':
            if slot is not None:
                report.on_field[slot] += t - field_since
            slot = event.get('slot')
            field_since = t
            if slot is not None and slot != last_visible:
                report.entries[slot].append(t)
        elif kind == 'input' and event.get('action') in ('key', 'key down'):
            key = str(event.get('key', '')).lower()
            if key == 'f':
                # Only count F presses whose source identifies the automation method.
                source = (event.get('source') or '').split()
                if source and source[-1] in ('f_break', 'break_press'):
                    f_times.append(t)
    if slot is not None:
        report.on_field[slot] += max(0.0, duration - field_since)
    _measure_f_clusters(report, f_times)
    return report


def _name(report, slot, tr):
    if slot is None:
        return tr('Unknown')
    if slot in report.names:
        return tr(report.names[slot])
    return tr('Slot {slot}').format(slot=slot + 1)


def diagnostic_text(report, tr):
    lines = []
    if not report.switches:
        lines.append(tr('{count} switches').format(count=0))
    else:
        lines.append(tr('{count} switches · {total:.2f} s total · {average:.2f} s average').format(
            count=len(report.switches), total=report.switch_total, average=report.switch_average))
        lines.append(tr('Slowest switches'))
        for switch in sorted(report.switches, key=lambda item: item.duration, reverse=True)[:3]:
            lines.append(tr('{time:.1f} s · {before} → {after} · {duration:.2f} s · {presses} presses').format(
                time=switch.start, before=_name(report, switch.before, tr), after=_name(report, switch.after, tr),
                duration=switch.duration, presses=switch.presses))
    lines.append(tr('Automated F · {count} presses · about {seconds:.2f} s').format(
        count=report.f_count, seconds=report.f_seconds))
    if report.f_switch_count:
        lines.append(tr('During switches · {count} presses · about {seconds:.2f} s').format(
            count=report.f_switch_count, seconds=report.f_switch_seconds))
    if report.logged:
        lines.append(tr('Warnings {warnings} · Errors {errors}').format(warnings=report.warnings, errors=report.errors))
    return '\n'.join(lines)


def comparison_rows(base, current, tr):
    slot_b = current.rotation_anchor()
    name_b = current.names.get(slot_b)
    slot_a = next((slot for slot, name in base.names.items() if name == name_b), None)
    laps_a, laps_b = base.rotations(slot_a), current.rotations(slot_b)
    rows = []

    def metric(label, a, b, fmt):
        if a is not None and b is not None:
            rows.append((label, format(a, fmt), format(b, fmt), format(b - a, '+' + fmt)))

    metric(tr('Duration (s)'), base.duration, current.duration, '.2f')
    if laps_a and laps_b:
        rows.append((tr('Rotation anchor'), _name(base, slot_a, tr), _name(current, slot_b, tr), ''))
        metric(tr('Complete rotations'), len(laps_a), len(laps_b), 'd')
        metric(tr('Mean rotation (s)'), mean(laps_a), mean(laps_b), '.2f')
        metric(tr('Median rotation (s)'), median(laps_a), median(laps_b), '.2f')
    if base.switches and current.switches:
        metric(tr('Total switch time (s)'), base.switch_total, current.switch_total, '.2f')
        metric(tr('Mean switch time (s)'), base.switch_average, current.switch_average, '.2f')
    metric(tr('Switches'), len(base.switches), len(current.switches), 'd')
    metric(tr('Automated F time (s, estimated)'), base.f_seconds, current.f_seconds, '.2f')
    if base.logged and current.logged:
        metric(tr('Warnings / errors'), base.warnings + base.errors, current.warnings + current.errors, 'd')

    if base.timing and current.timing:
        for key, label in TIMINGS.items():
            a = base.timing.get('ms', {}).get(key)
            b = current.timing.get('ms', {}).get(key)
            if a and b and a.get('count', 0) and b.get('count', 0):
                for field_name, title in (('mean', tr('Mean (ms)')), ('p95', 'P95 (ms)'), ('p99', 'P99 (ms)')):
                    metric(f'{tr(label)} · {title}', a.get(field_name), b.get(field_name), '.2f')
        metric(tr('First-press success (%)'), _first_press_rate(base.timing), _first_press_rate(current.timing), '.1f')
        for group, names in COUNTER_GROUPS:
            counts_a, counts_b = base.timing.get(group, {}), current.timing.get(group, {})
            for key, label in names.items():
                metric(tr(label), counts_a.get(key), counts_b.get(key), 'd')

    def field_stats(report):
        return {name: (report.on_field[slot], len(report.entries.get(slot, ()))) for slot, name in report.names.items()}

    stats_a, stats_b = field_stats(base), field_stats(current)
    field_value = tr('{seconds} s / {count} entries')
    for name in stats_a:
        if name not in stats_b:
            continue
        time_a, count_a = stats_a[name]
        time_b, count_b = stats_b[name]
        rows.append((tr('On field · {name}').format(name=tr(name)),
                     field_value.format(seconds=f'{time_a:.1f}', count=count_a),
                     field_value.format(seconds=f'{time_b:.1f}', count=count_b),
                     field_value.format(seconds=f'{time_b - time_a:+.1f}', count=f'{count_b - count_a:+d}')))
    return rows
