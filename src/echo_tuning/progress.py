"""Read-only display of the latest confirmed enhancement. No capture or policy calls."""

import ctypes
import math
import sys

from PySide6.QtCore import QAbstractAnimation, QEasingCurve, QPointF, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget

from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.theme import theme

from .policy import DAMAGE_TIERS, RATE_TIERS, XP_COST, XP_REFUND


STAT_LABELS = {
    '攻击百分比': '大攻击', '生命百分比': '大生命', '防御百分比': '大防御',
    '攻击': '小攻击', '生命': '小生命', '防御': '小防御',
    '共鸣解放伤害加成': '共鸣解放加成', '共鸣技能伤害加成': '共鸣技能加成',
}
_SHORT = {'暴击伤害': '暴伤', '共鸣效率': '共效', '普攻伤害加成': '普攻', '重击伤害加成': '重击',
          '共鸣解放伤害加成': '解放', '共鸣技能伤害加成': '技能'}


def format_amount(value):
    return f'{value / 10000:,.1f} 万' if value >= 100000 else f'{value:,.0f}'


def _motion_enabled():
    if sys.platform == 'win32':
        enabled = ctypes.c_int(1)
        # SPI_GETCLIENTAREAANIMATION reads the system preference without changing it.
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
        return bool(enabled.value)
    return True


def _color(action):
    colors = {'continue': ('#116abe', '#88caff'), 'lock': ('#087563', '#6cd5b9'),
              'discard': ('#98490a', '#ffbf74'), 'review': ('#98490a', '#ffbf74')}
    return QColor(colors.get(action, colors['continue'])[int(theme.is_dark())])


def _alpha(color, opacity):
    tint = QColor(color)
    tint.setAlphaF(opacity)
    return tint


def _font(painter, size, bold=False):
    font = painter.font()
    font.setPixelSize(size)
    font.setWeight(QFont.DemiBold if bold else QFont.Normal)
    painter.setFont(font)


def _value(name, value):
    return f"{value:g}" if name in ('生命', '防御', '攻击') else f"{value:g}%"


def _stat(name, value, rules, stats):
    """Display the observed roll, leaving the final decision and count to the policy."""
    grade = rules['stats'].get(name, 0)
    detail = f"{STAT_LABELS.get(name, name)} {_value(name, value)}"
    tag = ('无效词条', '有效词条', '必需项达标')[grade]
    if name in ('暴击', '暴击伤害'):
        tiers, key = (RATE_TIERS, 'rate') if name == '暴击' else (DAMAGE_TIERS, 'damage')
        if value in tiers:
            detail += f" · {tiers.index(value) + 1} 档"
        if grade and rules['mode'] == 'each' and value < tiers[rules[key] - 1]:
            grade, tag = 0, '未达档位'
        elif rules['mode'] == 'sum':
            pair = dict(stats)
            best = pair.get('暴击', RATE_TIERS[-1]) + pair.get('暴击伤害', DAMAGE_TIERS[-1]) / 2
            if round(best, 1) < rules['total']:
                grade, tag = 0, '总计不足'
            elif not {'暴击', '暴击伤害'} <= pair.keys():
                tag = '待补齐双暴'
    return _SHORT.get(name, STAT_LABELS.get(name, name)), _value(name, value), grade, detail, tag


def _label(role='body'):
    label = Label('', role, word_wrap=True)
    label.setTextFormat(Qt.PlainText)
    return label


class _Band(QWidget):
    """The dial follows the interpolated arc. Text always shows the confirmed level."""

    def __init__(self):
        super().__init__()
        self.stage = 0
        self.progress = 0.
        self.action = 'ready'
        self.level_label = '强化等级'
        self.kicker, self.headline = _label('caption'), _label('title')
        self.reason, self.next_cost = _label(), _label('caption')
        box = QVBoxLayout(self)
        box.setSpacing(4)
        for label in (self.kicker, self.headline, self.reason, self.next_cost):
            box.addWidget(label)
        self.setMinimumHeight(108)
        self._inset(False)

    def _inset(self, compact):
        self.diameter = 68 if compact else 84
        self.layout().setContentsMargins(self.diameter + 22, 12, 12, 12)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if (self.diameter == 68) != (self.width() < 370):
            self._inset(self.width() < 370)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        color = _color(self.action)
        bg = QLinearGradient(0, 0, self.width(), 0)
        bg.setColorAt(0, _alpha(color, .12))
        bg.setColorAt(.8, _alpha(color, .015))
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(self.rect()), 11, 11)
        w, h = self.width(), self.height()
        p.setPen(QPen(_alpha(color, .09), 1))
        p.setBrush(Qt.NoBrush)
        for i in range(10):
            path = QPainterPath(QPointF(w * .65, h * .78 + i * 2))
            path.cubicTo(w * .86, h - i * 6, w * .84, i * 6, w + 4, h * .16 + i * 5)
            p.drawPath(path)
        center = QPointF(12 + self.diameter / 2, h / 2)
        radius = self.diameter / 2 - 5
        ring = QRectF(center.x() - radius, center.y() - radius, radius * 2, radius * 2)
        p.setPen(QPen(_alpha(color, .15), 5))
        p.setBrush(theme.color('surface'))
        p.drawEllipse(ring)
        p.setPen(QPen(color, 5, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(ring, 90 * 16, -round(self.progress * 72 * 16))
        angle = math.radians(self.progress * 72)
        p.setPen(QPen(theme.color('surface'), 1.5))
        p.setBrush(color)
        p.drawEllipse(center + QPointF(math.sin(angle) * radius, -math.cos(angle) * radius), 4.5, 4.5)
        p.setPen(color)
        _font(p, 19 if radius < 32 else 25, True)
        p.drawText(ring.translated(0, -6), Qt.AlignCenter, f"+{self.stage * 5}")
        p.setPen(theme.color('text_secondary'))
        _font(p, 10)
        p.drawText(ring.translated(0, 13), Qt.AlignCenter, self.level_label)


class _Track(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(91)
        self.setAccessibleName('已识别的强化进度')
        self.pending = '待开'
        self.progress = 0.
        self.rolls = []
        self.action = 'ready'

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        xstep = self.width() / 5
        color = _color(self.action)
        p.setPen(QPen(theme.color('border_strong'), 2))
        p.drawLine(QPointF(xstep / 2, 33), QPointF(xstep * 4.5, 33))
        p.setPen(QPen(color, 2))
        p.drawLine(QPointF(xstep / 2, 33), QPointF(xstep * max(.5, self.progress - .5), 33))
        for i in range(5):
            rect = QRectF(i * xstep, 0, xstep, self.height())
            current = i + 1 == len(self.rolls)
            roll = self.rolls[i] if i < len(self.rolls) else None
            selected = color if current else _color('continue')
            if roll and not roll[2]:
                selected = _color('discard')
            p.setPen(Qt.NoPen)
            if current:
                p.setBrush(_alpha(selected, .09))
                p.drawRoundedRect(rect.adjusted(1, 0, -1, 0), 8, 8)
            x = rect.center().x()
            p.setBrush(selected if roll else theme.color('surface'))
            p.setPen(QPen(selected if roll else theme.color('border_strong'), 2))
            radius = 9 if current else 7
            p.drawEllipse(QPointF(x, 33), radius, radius)
            if roll:
                p.setPen(QPen(theme.color('surface'), 1.8, Qt.SolidLine, Qt.RoundCap))
                if roll[2]:
                    p.drawLine(QPointF(x-3.5, 33), QPointF(x-1, 35.5))
                    p.drawLine(QPointF(x-1, 35.5), QPointF(x+4, 30.5))
                else:
                    p.drawLine(QPointF(x-3, 33), QPointF(x+3, 33))
            text = selected if current else theme.color('text_secondary')
            p.setPen(text)
            _font(p, 12, True)
            p.drawText(QRectF(rect.x(), 2, xstep, 18), Qt.AlignCenter, f"+{(i + 1) * 5}")
            _font(p, 11 if xstep < 64 else 12)
            p.drawText(QRectF(rect.x(), 45, xstep, 19), Qt.AlignCenter, roll[0] if roll else self.pending)
            if roll and not current:
                p.setPen(theme.color('text') if roll[2] else selected)
            _font(p, 11 if xstep < 64 else 13, True)
            p.drawText(QRectF(rect.x(), 64, xstep, 20), Qt.AlignCenter, roll[1] if roll else '')


def _card():
    card = Card(look="inset")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(12, 10, 12, 10)
    layout.setSpacing(7)
    return card, layout


class TuningProgress(QScrollArea):
    """A single animated presentation per detail view, including narrow desktop layouts."""

    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName('scrollContents')
        self.setWidget(content)
        body = QVBoxLayout(content)
        body.setAlignment(Qt.AlignTop)
        body.setContentsMargins(0, 0, 4, 0)
        body.setSpacing(10)
        panel = Card(look="inset")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(1, 1, 1, 9)
        layout.setSpacing(6)
        self.band = _Band()
        self.summary = _label('strong')
        self.summary.setContentsMargins(10, 3, 8, 0)
        self.track = _Track()
        for widget in (self.band, self.summary, self.track):
            layout.addWidget(widget)
        self.latest = _label()
        self.badge = Label('', 'caption')
        latest = QHBoxLayout()
        latest.setContentsMargins(10, 1, 8, 1)
        latest.addWidget(self.latest, 1)
        latest.addWidget(self.badge)
        layout.addLayout(latest)
        body.addWidget(panel)
        self.warning = _label('caption')
        self.warning.setProperty('tone', 'warning')
        self.warning.hide()
        body.addWidget(self.warning)

        self.cost, ledger = _card()
        self.counts = _label('strong')
        ledger.addWidget(self.counts)
        table = QGridLayout()
        table.setHorizontalSpacing(5)
        table.setVerticalSpacing(5)
        self.cells = []
        for i, items in enumerate((('资源', '已投入', '预计返还', '预计净耗'), ('调谐器', '', '', ''), ('经验', '', '', ''))):
            for col, text in enumerate(items):
                cell = Label(text, 'caption' if not i else 'strong' if col == 3 else 'body')
                cell.setAlignment((Qt.AlignRight if col else Qt.AlignLeft) | Qt.AlignVCenter)
                table.addWidget(cell, i, col)
                if not text:
                    self.cells.append(cell)
        ledger.addLayout(table)
        self.refund = _label('caption')
        ledger.addWidget(self.refund)
        self.expected, estimate = _card()
        estimate.addWidget(Label('每件成品预计消耗', 'strong'))
        metrics = QGridLayout()
        self.estimates = []
        self.estimate_labels = []
        for col, name in enumerate(('胚子', '净调谐器', '净经验')):
            label = Label(name, 'caption')
            metrics.addWidget(label, 0, col)
            self.estimate_labels.append(label)
            number = Label('', 'subtitle')
            self.estimates.append(number)
            metrics.addWidget(number, 1, col)
        estimate.addLayout(metrics)
        estimate.addWidget(Label('按当前成品要求估算，弃置后需自行回收。', 'caption', word_wrap=True))
        self.bottom = QGridLayout()
        self.bottom.setSpacing(10)
        self.bottom.addWidget(self.cost, 0, 0)
        self.bottom.addWidget(self.expected, 1, 0)
        body.addLayout(self.bottom)
        self._side_by_side = False
        self.task = self._shown = None
        self._paused = False
        self.timer = QTimer(self)
        self.timer.setInterval(180)
        self.timer.timeout.connect(self.refresh)
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(340)
        self.animation.setEasingCurve(QEasingCurve.OutCubic)
        self.animation.valueChanged.connect(self._draw)
        theme.changed.connect(self._theme_changed)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not hasattr(self, 'bottom'):
            return
        wide = self.viewport().width() >= 665
        if wide != self._side_by_side:
            self._side_by_side = wide
            self.bottom.addWidget(self.expected, 0 if wide else 1, 1 if wide else 0)

    def _theme_changed(self):
        self._shown = None
        if self.isVisible():
            self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def hideEvent(self, event):
        self.timer.stop()
        self.animation.stop()
        self._draw(self.band.stage)
        super().hideEvent(event)

    def _draw(self, progress):
        for widget in (self.band, self.track):
            widget.progress = progress
            widget.update()

    def bind(self, task):
        if self.task is not task:
            self.task, self._shown = task, None
            self.verticalScrollBar().setValue(0)
        self.refresh()

    def refresh(self):
        task = self.task
        status = getattr(task, 'tuning_status', None)
        paused = bool(getattr(task, 'paused', False) or getattr(getattr(task, 'executor', None), 'paused', False))
        visible = self.isVisible() and not self.window().isMinimized()
        running = bool(status and visible and task.enabled and task.running and not paused)
        if running and not self.timer.isActive():
            self.timer.start()
        if not running:
            self.timer.stop()
        if not running and self.animation.state() == QAbstractAnimation.State.Running:
            self.animation.stop()
            self._draw(self.band.stage)
        if not status:
            return
        warning = task.info.get('Error') or task.info.get('错误')
        if status['action'] == 'review':
            review = getattr(task, 'resource_status', None) or {}
            if review.get('action') == 'review' and review.get('reason') != status['reason']:
                warning = warning or review['reason']
            else:
                warning = warning or task.info.get('Warning')
        if not task.enabled:
            warning = warning or task.info.get('Log')
        warning = warning or ''
        if self.warning.text() != str(warning):
            self.warning.setText(str(warning))
            self.warning.setVisible(bool(warning))
        if self._shown is status and self._paused == paused:
            return
        last = self._shown
        self._shown, self._paused = status, paused
        self._present(status)
        stage = self.band.stage
        changed = last and (last['index'], last['stage']) != (status['index'], stage)
        self.animation.stop()
        if running and changed and stage and _motion_enabled():
            start = self.band.progress if last['index'] == status['index'] else 0.
            self.animation.setStartValue(float(start))
            self.animation.setEndValue(float(stage))
            self.animation.start()
        else:
            self._draw(stage)

    def _present(self, data):
        stage, rules, action = data['stage'], data['rules'], data['action']
        stats = data['stats']
        self.band.stage = stage
        self.track.action = self.band.action = action
        self.track.rolls = [_stat(name, value, rules, stats) for name, value in stats]
        self.track.setAccessibleDescription(' · '.join(s[3] for s in self.track.rolls))
        self.track.setToolTip('\n'.join(f"+{5 * i}   {s[3]} · {s[4]}" for i, s in enumerate(self.track.rolls, 1)))
        if rules['mode'] == 'sum':
            goal = f"双暴总计 ≥ {rules['total']:.1f}"
        else:
            if rules['rate'] == rules['damage'] and all(rules['stats'][k] for k in ('暴击', '暴击伤害')):
                goal = f"双暴各 ≥ {rules['rate']} 档"
            else:
                goal = ' · '.join(f"{label} ≥ {rules[key]} 档" for name, label, key in
                                  (('暴击', '暴击', 'rate'), ('暴击伤害', '暴伤', 'damage')) if rules['stats'][name])
        self.band.kicker.setText(f"第 {data['index']} 件" + (f"　·　{goal}" if goal else ""))
        headline = {'ready': '正在核对标记' if stage else '准备强化', 'continue': f'继续到 +{(stage + 1) * 5}',
                    'lock': '达标 · 已锁定', 'discard': '已标记弃置', 'review': '等待复核'}[action]
        self.band.headline.setStyleSheet(f'color: {_color(action).name()};')
        self.band.headline.setText(headline)
        observed = dict(stats)
        missing = [k for k, v in rules['stats'].items() if v == 2 and k not in observed]
        self.band.reason.setText(data['reason'])
        extra = ''
        if self._paused:
            review = getattr(self.task, 'resource_status', None) or {}
            extra = '已暂停 · 等待继续' if review.get('can_resume', True) else '已暂停 · 请停止并人工核对'
        elif action == 'continue' or (action == 'ready' and not stage):
            amount = XP_COST[stage] - (XP_COST[stage - 1] if stage else 0)
            extra = f'下一阶段需 10 个调谐器、{amount:,} 经验'
        self.band.next_cost.setText(extra)
        self.band.next_cost.setVisible(bool(extra))
        summary = f"有效 {data['valid']} / {data['minimum']}  ·  剩余 {5-stage} 孔"
        if missing:
            summary += '  ·  还缺' + '、'.join(_SHORT.get(k, STAT_LABELS.get(k, k)) for k in missing)
        self.summary.setText(summary)
        self.latest.setVisible(bool(self.track.rolls))
        self.badge.setVisible(bool(self.track.rolls))
        if self.track.rolls:
            _, _, grade, title, tag = self.track.rolls[-1]
            self.latest.setText(f'新增　{title}')
            self.badge.setText(tag)
            tone = _color('lock' if grade else 'discard')
            self.badge.setStyleSheet(f'color: {tone.name()}; background: rgba({tone.red()}, {tone.green()}, '
                                     f'{tone.blue()}, 26); border-radius: 6px; padding: 3px 7px;')
        self.counts.setText(f"本批用量　·　锁定 {data['successes']}　弃置 {data['failures']}")
        amounts = []
        for resource in ('tuners', 'xp'):
            spent, refund = data['spent_' + resource], data['refund_' + resource]
            amounts.extend((spent, refund, spent - refund))
        for cell, value in zip(self.cells, amounts):
            cell.setText(format_amount(value))
            cell.setToolTip(f'{value:,}')
        if action == 'lock':
            msg = '达标成品按投入全额计费。'
        elif stage and action == 'continue':
            msg = f'若此时回收，预计返还 {stage*3} 个调谐器和 {XP_REFUND[stage-1]:,} 经验。'
        else:
            msg = '仅计入已确认的用量和预计返还。'
        self.refund.setText(msg)
        estimate = data.get('estimate') or {}
        keys = ('bases', 'tuners', 'xp')
        self.expected.setVisible(any(estimate.get(key) is not None for key in keys))
        for key, label, cell in zip(keys, self.estimate_labels, self.estimates):
            known = estimate.get(key) is not None
            label.setVisible(known)
            cell.setVisible(known)
            cell.setText(format_amount(estimate[key]) if known else '')
