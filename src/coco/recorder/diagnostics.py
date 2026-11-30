"""Combat replay diagnostics adapted from coco-ww 944d8d7 for EchoDesk's event format."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from statistics import mean, median


@dataclass
class Switch:
    start: float
    before: int | None
    after: int
    visible_start: float
    presses: int
    end: float = 0.0
    duration: float = 0.0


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
    slot = last_visible = pending = None
    field_since = hidden_since = None
    hidden_seconds = 0.0
    f_times = []
    for event in events:
        kind, t = event.get('kind'), event['t']
        if kind == 'log':
            level = event.get('level')
            report.warnings += level in ('WARN', 'WARNING')
            report.errors += level in ('ERROR', 'CRITICAL', 'FATAL')
        elif kind == 'field':
            if slot is not None:
                report.on_field[slot] += t - field_since
            elif hidden_since is not None:
                hidden_seconds += t - hidden_since
            slot = event.get('slot')
            field_since = t
            hidden_since = t if slot is None else None
            if slot is None:
                continue
            if slot != last_visible:
                report.entries[slot].append(t)
                last_visible = slot
            if pending and pending.after == slot:
                pending.end = t
                pending.duration = max(0.0, t - hidden_seconds - pending.visible_start)
                if pending.duration <= 4:
                    pending.presses = max(1, pending.presses)
                    report.switches.append(pending)
                pending = None
        elif kind == 'input' and event.get('action') in ('key', 'key down'):
            key = str(event.get('key', '')).lower()
            if key == 'f':
                # EchoDesk records "filename.py:line function". Manual inputs have no source.
                source = (event.get('source') or '').split()
                if source and source[-1] in ('f_break', 'break_press'):
                    f_times.append(t)
            elif key in ('1', '2', '3', '4'):
                target = int(key) - 1
                if target == last_visible:
                    continue
                visible_time = (hidden_since if hidden_since is not None else t) - hidden_seconds
                if pending is None or pending.after != target or visible_time - pending.visible_start > 4:
                    pending = Switch(t, last_visible, target, visible_time, 0)
                if hidden_since is None:
                    pending.presses += 1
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
    lines = [
        tr('{count} switches · {total:.2f} s total · {average:.2f} s average').format(
            count=len(report.switches), total=report.switch_total, average=report.switch_average),
    ]
    if report.switches:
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
    lines.append(tr('Warnings {warnings} · Errors {errors}').format(warnings=report.warnings, errors=report.errors))
    return '\n'.join(lines)


def comparison_rows(base, current, tr):
    slot_b = current.rotation_anchor()
    name_b = current.names.get(slot_b)
    slot_a = next((slot for slot, name in base.names.items() if name == name_b), base.rotation_anchor())
    laps_a, laps_b = base.rotations(slot_a), current.rotations(slot_b)
    rows = []

    def metric(label, a, b, fmt):
        delta = format(b - a, '+' + fmt) if a is not None and b is not None else '—'
        rows.append((label, format(a, fmt) if a is not None else '—', format(b, fmt) if b is not None else '—', delta))

    metric(tr('Duration (s)'), base.duration, current.duration, '.2f')
    rows.append((tr('Rotation anchor'), _name(base, slot_a, tr) if slot_a is not None else '—',
                 _name(current, slot_b, tr) if slot_b is not None else '—', '—'))
    metric(tr('Complete rotations'), len(laps_a), len(laps_b), 'd')
    metric(tr('Mean rotation (s)'), mean(laps_a) if laps_a else None, mean(laps_b) if laps_b else None, '.2f')
    metric(tr('Median rotation (s)'), median(laps_a) if laps_a else None, median(laps_b) if laps_b else None, '.2f')
    metric(tr('Total switch time (s)'), base.switch_total, current.switch_total, '.2f')
    metric(tr('Mean switch time (s)'), base.switch_average, current.switch_average, '.2f')
    metric(tr('Switches'), len(base.switches), len(current.switches), 'd')
    metric(tr('Automated F time (s, estimated)'), base.f_seconds, current.f_seconds, '.2f')
    metric(tr('Warnings / errors'), base.warnings + base.errors, current.warnings + current.errors, 'd')

    def field_stats(report):
        return {name: (report.on_field[slot], len(report.entries.get(slot, ()))) for slot, name in report.names.items()}

    stats_a, stats_b = field_stats(base), field_stats(current)
    field_value = tr('{seconds} s / {count} entries')
    for name in dict.fromkeys((*stats_a, *stats_b)):
        time_a, count_a = stats_a.get(name, (0, 0))
        time_b, count_b = stats_b.get(name, (0, 0))
        rows.append((tr('On field · {name}').format(name=tr(name)),
                     field_value.format(seconds=f'{time_a:.1f}', count=count_a),
                     field_value.format(seconds=f'{time_b:.1f}', count=count_b),
                     field_value.format(seconds=f'{time_b - time_a:+.1f}', count=f'{count_b - count_a:+d}')))
    return rows
