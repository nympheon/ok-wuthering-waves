"""Compact task progress above ok-script's existing info table. No device access."""
from time import monotonic

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QScrollArea, QVBoxLayout

from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.labels import Label


_PHASES = {'restart': '准备挑战', 'combat': '战斗中', 'pickup': '搜索声骸', 'recover': '复活与返回',
           'failed': '连续恢复失败', 'finished': '刷取完成'}
_TIMES = {'combat': '战斗', 'pickup': '搜索', 'restart': '重开', 'recover': '复活'}


def _line(*parts):
    return '  ·  '.join(str(part) for part in parts if part is not None and part != '')


def task_snapshot(task):
    resource = getattr(task, 'resource_status', None)
    farm = getattr(task, 'farm_status', None)
    if isinstance(resource, dict) and resource.get('action') == 'review':
        return resource
    if isinstance(farm, dict) and farm.get('phase'):
        return farm
    if isinstance(resource, dict) and resource.get('step'):
        return resource


def progress_lines(data, *, paused=False, stopped=False, now=None):
    phase = data.get('phase')
    action = data.get('action')
    if phase:
        title = _line(_PHASES[phase], data.get('boss'))
        counts = _line(*(f'{label} {data[key]}' for key, label in (
            ('echoes', '已吸收'), ('uncertain', '未确认'), ('per_hour', '每小时确认'),
            ('deaths', '倒地'), ('recovered', '已返回')) if data.get(key) is not None))
        rounds = ''
        if data.get('completed') is not None:
            rounds = f"已完成 {data['completed']}"
            if data.get('total') is not None:
                rounds += f" / {data['total']}"
        times = dict(data.get('times', {}))
        if phase in _TIMES and not paused and not stopped:
            elapsed = (monotonic() if now is None else now) - data['since']
            times[phase] = times.get(phase, 0) + max(0, elapsed)
        duration = _line(*(f'{label} {times[key]:.0f} 秒' for key, label in _TIMES.items() if key in times))
        if phase not in ('finished', 'failed'):
            if stopped:
                title = '已停止'
            elif paused:
                title = _line('已暂停', title)
        return title, rounds, counts, duration

    review = action == 'review'
    state = '已确认' if action == 'confirmed' else '已停止' if stopped else '已暂停' if paused or review else ''
    title = _line(state, data.get('account'), data['step'])
    reason = data.get('reason')
    last = data.get('last')
    confirmed = f'上次确认  {last}' if last not in ('', None, reason) else ''
    instruction = ''
    if review and not stopped and data.get('can_resume', True):
        instruction = '已发送操作，继续后只核对结果。' if data.get('sent') else '尚未操作。'
        instruction += '请恢复原账号和页面，选择继续或停止。'
    return title, _line(data.get('target'), reason), confirmed, instruction


class TaskProgress(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setWidgetResizable(True)
        panel = Card(look='inset')
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(4)
        self.labels = []
        for role in ('strong', 'body', 'caption', 'body'):
            label = Label('', role, word_wrap=True)
            label.setTextFormat(Qt.PlainText)
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            layout.addWidget(label)
            self.labels.append(label)
        self.setWidget(panel)
        self._task = None

    def bind(self, task, snapshot):
        if self._task is not task:
            self._task = task
            self.verticalScrollBar().setValue(0)
        lines = progress_lines(snapshot, paused=task.paused, stopped=not task.enabled)
        for label, text in zip(self.labels, lines):
            if label.text() != text:
                label.setText(text)
            label.setVisible(bool(text))
        width = max(120, self.viewport().width())
        height = self.widget().layout().heightForWidth(width)
        self.setFixedHeight(min(174, max(58, height + 4)))
