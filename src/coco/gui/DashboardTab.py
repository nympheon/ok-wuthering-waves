"""Live combat dashboard adapted from coco-ww cd8c76e (DashboardTab.py and live.py)."""

from statistics import median
from time import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QPlainTextEdit, QVBoxLayout

from ok import og
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.feedback import Pill
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.switch import Switch
from ok.ui.qt.tasks.tasks_page import set_trigger_enabled
from ok.ui.qt.widget.CustomTab import CustomTab

from src.coco.gui.compact import compact_card, compact_page, flow_row
from src.coco.recorder.RecorderTab import AxisRecorderTab, AxisTimeline, clock, slot_name
from src.coco.recorder.hooks import recorder_for
from src.coco.recorder.recording import party_snapshot


def repeated_rotations(changes):
    # Find the shortest repeating swap order covering the longest suffix.
    slots = [slot for _, slot in changes]
    count = len(slots)
    candidates = []
    for period in range(2, min(16, (count - 1) // 2) + 1):
        start = count - period
        while start > 0 and slots[start - 1] == slots[start - 1 + period]:
            start -= 1
        if (count - 1 - start) // period >= 2:
            candidates.append((start, period))
    if not candidates:
        return []
    start, period = min(candidates)
    return [changes[i + period][0] - changes[i][0] for i in range(start, count - period, period)]


class DashboardTab(CustomTab):
    icon = 'pulse'

    @property
    def name(self):
        return 'Combat Dashboard'

    def __init__(self):
        super().__init__()
        compact_page(self)
        header = QVBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.task = Label('', 'subtitle', word_wrap=True)
        self.task.setTextFormat(Qt.TextFormat.PlainText)
        self.status = Pill()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        controls.addWidget(self.status)
        controls.addWidget(self.task, 1)
        self.recorder_toggle = Switch(False, self)
        self.recorder_toggle.setToolTip(self.tr('Enable or disable Combat Axis Recorder'))
        self.recorder_toggle.toggled.connect(self._toggle_recorder)
        controls.addWidget(Label(self.tr('Recorder'), 'secondary'))
        controls.addWidget(self.recorder_toggle)
        settings = Button(self.tr('Recorder settings'), 'gear')
        settings.clicked.connect(self._settings)
        replay = Button(self.tr('Combat Replay'), 'play')
        replay.clicked.connect(self._replay)
        header.addLayout(controls)
        self.notice = Label('', 'secondary', word_wrap=True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.hide()
        header.addWidget(self.notice)
        header.addLayout(flow_row(settings, replay))
        compact_card(self, '', header)

        self.stats = QGridLayout()
        self.stats.setSpacing(8)
        self.metrics = []
        self.duration = self._metric(self.tr('Elapsed'))
        self.switches = self._metric(self.tr('Switches'))
        self.switch_delay = self._metric(self.tr('Switch delay · median of last 20'))
        self.input_count = self._metric(self.tr('Inputs'))
        self.rotation = self._metric(self.tr('Latest rotation'))
        self._arrange_metrics()
        self.addLayout(self.stats)

        self.party = Label('', 'body', word_wrap=True)
        self.party.setTextFormat(Qt.TextFormat.PlainText)
        self.party_card = compact_card(self, self.tr('Party'), self.party)
        self.timeline = AxisTimeline(self)
        self.timeline_card = compact_card(self, self.tr('Last 30 seconds'), self.timeline)
        self.logs = QPlainTextEdit()
        self.logs.setReadOnly(True)
        self.logs.setMinimumHeight(140)
        self.logs.document().setMaximumBlockCount(80)
        self.logs_card = compact_card(self, self.tr('Combat logs'), self.logs, stretch=1)

        self._last_log = None
        self._last_static_key = None
        self.timer = QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self.refresh)

    def _metric(self, title):
        card = Card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(4)
        layout.addWidget(Label(title, 'secondary', word_wrap=True))
        value = Label('', 'subtitle')
        card.hide()
        layout.addWidget(value)
        self.metrics.append(card)
        return value

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange_metrics()

    def _arrange_metrics(self):
        width = self.viewport().width() - self.vBoxLayout.contentsMargins().left() * 2
        minimum = self.fontMetrics().horizontalAdvance('00:00.000') + 52
        columns = 5 if width >= 5 * minimum else 3 if width >= 3 * minimum else 2
        visible = [c for c in self.metrics if not c.isHidden()]
        columns = min(columns, len(visible))
        key = columns, tuple(visible)
        if key == getattr(self, '_metric_layout', None):
            return
        self._metric_layout = key
        for card in self.metrics:
            self.stats.removeWidget(card)
        for index, card in enumerate(visible):
            self.stats.addWidget(card, index // columns, index % columns)
        for index in range(5):
            self.stats.setColumnStretch(index, int(index < columns))

    def _set_metrics(self, elapsed='', switches='', delay='', inputs='', rotation=''):
        labels = self.duration, self.switches, self.switch_delay, self.input_count, self.rotation
        for card, label, value in zip(self.metrics, labels, (elapsed, switches, delay, inputs, rotation)):
            label.setText(value)
            card.setVisible(bool(value))
        self._arrange_metrics()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh(self):
        executor = self.executor or getattr(og, 'executor', None)
        recorder = recorder_for(executor)
        recorder_owner = getattr(recorder, 'owner', None)
        self.recorder_toggle.setEnabled(recorder_owner is not None)
        want_checked = bool(recorder_owner and recorder_owner.enabled)
        if self.recorder_toggle.isChecked() != want_checked:
            self.recorder_toggle.blockSignals(True)
            self.recorder_toggle.setChecked(want_checked)
            self.recorder_toggle.blockSignals(False)
        current = getattr(executor, 'current_task', None)
        running = current if getattr(current, 'running', False) else None
        auto = executor.get_task_by_class_name('AutoCombatTask') if executor else None
        snapshot = recorder.snapshot() if recorder is not None else None
        paused = executor is None or executor.paused
        if snapshot and snapshot['error']:
            status, tone = self.tr('Recording error'), 'danger'
        elif paused:
            status, tone = self.tr('Executor paused'), 'warning'
        elif recorder is None or not recorder.owner.enabled:
            status, tone = self.tr('Recorder disabled'), 'neutral'
        elif snapshot and not snapshot['end']:
            status, tone = self.tr('Recording'), 'success'
        else:
            status, tone = self.tr('Waiting for combat'), 'accent'
        task_name = snapshot['header']['task'] if snapshot and not snapshot['end'] else getattr(running, 'name', '')
        self.task.setText(self.tr(task_name) if task_name else self.tr('Combat Dashboard'))
        self.status.setText(status)
        self.status.set_tone(tone)
        notice = (snapshot and snapshot['error']) or (self.tr('Last recording') if snapshot and snapshot['end'] else '')
        self.notice.setText(notice)
        self.notice.setVisible(bool(notice))

        self.timeline_card.setVisible(bool(snapshot and snapshot['events']))
        if not snapshot:
            self._last_static_key = None
            party_task = running if getattr(running, 'chars', None) else auto
            slot = next((char.index for char in getattr(party_task, 'chars', ())
                         if char is not None and char.is_current_char), None)
            self._show_party(party_snapshot(party_task), slot, {})
            self.timeline.set_data(0, {}, ())
            self.timeline.set_cursor(0)
            self._show_logs(())
            started = getattr(running, 'combat_start', 0)
            measuring = getattr(running, '_in_combat', False) and started and not paused
            self._set_metrics(clock(max(0, time() - started)) if measuring else '')
            return
        if snapshot['end']:
            static_key = (snapshot['header'].get('date'), snapshot['end'].get('t'), len(snapshot['logs']))
            if self._last_static_key == static_key:
                return
            self._last_static_key = static_key
        else:
            self._last_static_key = None
        elapsed = snapshot['elapsed']
        delays = snapshot['switch_delays']
        rotations = repeated_rotations(snapshot['switches'])
        self._set_metrics(clock(elapsed), str(snapshot.get('confirmed_switches', len(delays))),
                          f'{median(delays) * 1000:.0f} ms' if delays else '',
                          str(snapshot['counts'].get('input', 0)), f'{rotations[-1]:.2f} s' if rotations else '')
        members = snapshot['header']['team']
        self._show_party(members, snapshot['active'], snapshot['field_times'])
        team = {member['slot']: self.tr(member['name']) for member in members}
        start = max(0, elapsed - 30)
        recent = [dict(event, t=event['t'] - start) for event in snapshot['events']
                  if event['kind'] != 'field' and event['t'] >= start]
        fields = snapshot['field']
        before = next((slot for at, slot in reversed(fields) if at <= start), None)
        recent.extend([{'kind': 'field', 't': 0, 'slot': before}]
                      + [{'kind': 'field', 't': at - start, 'slot': slot} for at, slot in fields if at > start])
        self.timeline.set_data(elapsed - start, team, recent)
        self.timeline.set_cursor(elapsed - start)
        self._show_logs(snapshot['logs'])

    def _show_party(self, team, active, elapsed):
        lines = []
        for member in team:
            slot = member['slot']
            prefix = '●' if slot == active else '○'
            details = [self.tr(member['name']), self.tr(member['role'])]
            if member.get('code_source'):
                details.append(member['code_source'])
            if slot in elapsed:
                details.append(f'{elapsed[slot]:.1f} s')
            if slot == active:
                details.append(self.tr('On field'))
            lines.append(f'{prefix}  {slot + 1}    ' + '  ·  '.join(part for part in details if part))
        if active is not None and not any(member['slot'] == active for member in team):
            lines.append(slot_name({}, active))
        self.party_card.setVisible(bool(lines))
        self.party.setText('\n'.join(lines))

    def _toggle_recorder(self, checked):
        recorder = recorder_for(self.executor or getattr(og, 'executor', None))
        if recorder is not None:
            set_trigger_enabled(recorder.owner, bool(checked))
            self.refresh()

    def _show_logs(self, events):
        self.logs_card.setVisible(bool(events))
        if events == self._last_log:
            return
        self._last_log = events
        bar = self.logs.verticalScrollBar()
        follow = bar.value() == bar.maximum()
        self.logs.setPlainText('\n'.join(f"{clock(event['t'])}  {event['level']}  {event['message']}" for event in events))
        if follow:
            bar.setValue(bar.maximum())

    def _settings(self):
        recorder = recorder_for(self.executor)
        if recorder is not None and og.main_window is not None:
            og.main_window.show_task(recorder.owner)

    def _replay(self):
        parent = self.parentWidget()
        while parent is not None:
            if callable(getattr(parent, 'show_replay', None)):
                parent.show_replay()
                return
            parent = parent.parentWidget()
        window = og.main_window
        if window is not None and (tab := window.findChild(AxisRecorderTab)) is not None:
            window.switch_to(tab)
