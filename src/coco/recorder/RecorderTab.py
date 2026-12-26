"""Local combat-axis replay adapted from coco-ww cd8c76e (RecorderTab.py)."""

from bisect import bisect_left, bisect_right
from collections import OrderedDict
from datetime import datetime
from functools import partial
import shutil
from time import monotonic

from PySide6.QtCore import (QAbstractTableModel, QModelIndex, QObject, QPointF, QRectF, Qt, QThread,
                            QThreadPool, QTimer, QUrl, Signal)
from PySide6.QtGui import QColor, QDesktopServices, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QHeaderView, QHBoxLayout, QLabel,
                               QSlider, QStackedWidget, QTableView, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ok import og
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import show_toast
from ok.ui.qt.kit.inputs import ComboBox
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.tabs import TabStrip
from ok.ui.qt.kit.theme import theme
from ok.ui.qt.widget.CustomTab import CustomTab
from src.coco.gui.compact import compact_card, compact_page, flow_row

from .diagnostics import (analyze_run, comparison_rows, counter_rows, diagnostic_text, team_names,
                          timing_environment, timing_rows)
from .hooks import recorder_for
from .gamelog import game_text, load_game_log
from .recording import recordings, run_directory
from .replay import CROP_NAME, FRAME_NAME, ReplayMedia, local_image, read_header, read_recording

REPLAY_FRAME_CACHE_LIMIT = 48
REPLAY_FRAME_CACHE_BYTES = 192 * 1024 * 1024


LANES = (('field', 'On field'), ('input', 'Inputs'), ('action', 'Actions'), ('read', 'Recognition'), ('log', 'Logs'),
         ('game', 'Game events'))
KINDS = dict(LANES) | {'note': 'Events'}
SLOT_COLORS = ('#3f86dc', '#a05bd1', '#d67d43')
MARK_COLORS = {'input': '#307ee5', 'action': '#1e9d81', 'read': '#a872d0', 'log': '#8592a3', 'game': '#b77c17'}


def tr(text):
    return og.app.tr(text) if getattr(og, 'app', None) is not None else text


def clock(seconds):
    return f'{int(seconds) // 60:02d}:{seconds % 60:06.3f}'


def recording_label(folder):
    return datetime.strptime(folder.name, '%Y%m%d_%H%M%S_%f').strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]


def comparison_label(folder, header, report, tr):
    items = [recording_label(folder), ' / '.join(map(tr, report.names.values())), header.get('team_dir')]
    if version := header.get('team_ver'):
        items.append(f'v{version}')
    items.extend((f'{report.duration:.2f} s', tr(report.reason) if report.reason else tr('Recording or interrupted')))
    return '  ·  '.join(str(item) for item in items if item)


def slot_name(team, slot):
    if slot is None:
        return tr('HUD hidden')
    return team.get(slot) or tr('Slot {slot}').format(slot=slot + 1)


def game_events(game, events, team, duration):
    fields = [e for e in events if e['kind'] == 'field']
    times = [e['t'] for e in fields]

    def active_slot(t):
        i = bisect_right(times, t) - 1
        return fields[i].get('slot') if i >= 0 else None

    presses = [(e['t'], int(e['key']) - 1) for e in events if e['kind'] == 'input'
               and e.get('action') in ('key', 'key down') and e.get('key') in ('1', '2', '3', '4')]
    game.assign(presses, active_slot, team)

    def name(entity):
        return game.name(entity, lambda slot: slot_name(team, slot))

    return [{'kind': 'game', 't': e['t'], 'message': game_text(e, name)}
            for e in game.shown() if 0 <= e['t'] <= duration]


def event_text(event, team):
    kind = event['kind']
    if kind == 'field':
        return slot_name(team, event.get('slot'))
    if kind == 'input':
        text = f"{tr(event['action'])}  {event['key']}"
        if 'duration' in event:
            text += f"  {event['duration']:.3f} s"
        return text
    if kind == 'action':
        return f"{slot_name(team, event['slot'])}  ·  {tr(event['action'])}"
    if kind == 'read':
        value = tr('No match') if event.get('value') is None else str(event['value'])
        return f"{tr(event['reader'])}  ·  {event['label']}  ·  {value}"
    if kind == 'log':
        return f"{event.get('level', '')}  {event.get('message', '')}"
    return tr(event.get('message', ''))


def _image(array):
    if array is None:
        return QImage()
    height, width = array.shape[:2]
    return QImage(array.data, width, height, array.strides[0], QImage.Format.Format_BGR888).copy()


class AxisTimeline(QWidget):
    seek_requested = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(128)
        self.setAccessibleName(tr('Combat timeline'))
        self.duration = 0.0
        self.cursor = 0.0
        self.team = {}
        self.events = {}

    def set_data(self, duration, team, events):
        self.duration = duration
        self.team = team
        self.events = {kind: [] for kind, _ in LANES}
        for event in events:
            kind = event['kind']
            if kind in self.events:
                self.events[kind].append(event)
        self.update()

    def set_cursor(self, seconds):
        self.cursor = seconds
        self.update()

    def _start(self):
        return max(self.fontMetrics().horizontalAdvance(tr(label)) for _, label in LANES) + 16

    def paintEvent(self, event):
        painter = QPainter(self)
        margin = self._start()
        width = max(1, self.width() - margin - 3)
        step = self.height() / len(LANES)
        duration = max(self.duration, 0.001)
        lane = theme.color('surface_alt')
        text = theme.color('text_secondary')
        for row, (kind, label) in enumerate(LANES):
            y = row * step
            painter.fillRect(QRectF(margin, y + 1, width, step - 2), lane)
            painter.setPen(text)
            painter.drawText(QRectF(0, y, margin - 6, step), Qt.AlignmentFlag.AlignVCenter, tr(label))
            events = self.events.get(kind, ())
            if kind == 'field':
                for i, field in enumerate(events):
                    slot = field.get('slot')
                    start = field['t']
                    end = events[i + 1]['t'] if i + 1 < len(events) else self.duration
                    if slot is None:
                        continue
                    color = QColor(SLOT_COLORS[slot % len(SLOT_COLORS)])
                    rect = QRectF(margin + width * start / duration, y + 2, max(2, width * (end - start) / duration), step - 4)
                    painter.fillRect(rect, color)
                    name = slot_name(self.team, slot)
                    if painter.fontMetrics().horizontalAdvance(name) + 8 < rect.width():
                        painter.setPen(QColor('#ffffff'))
                        painter.drawText(rect.adjusted(4, 0, -4, 0), Qt.AlignmentFlag.AlignVCenter, name)
            else:
                painter.setPen(QPen(QColor(MARK_COLORS[kind]), 2))
                marks = {int(margin + width * tick['t'] / duration) for tick in events}
                for x in marks:
                    painter.drawLine(x, round(y + 4), x, round(y + step - 4))
        if self.duration:
            x = int(margin + width * self.cursor / duration)
            painter.setPen(QPen(theme.color('accent'), 2))
            painter.drawLine(x, 0, x, self.height())

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._seek(event.position().x())

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self._seek(event.position().x())

    def _seek(self, x):
        margin = self._start()
        ratio = (x - margin) / max(1, self.width() - margin - 3)
        self.seek_requested.emit(self.duration * min(1.0, max(0.0, ratio)))


class FrameView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(245, 190)
        self.image = QImage()
        self.mark = None
        self.zoom = 1.0
        self.offset = QPointF()
        self.drag = None
        self.message = tr('No recorded image at this time')

    def set_zoom(self, zoom):
        self.zoom = zoom
        self.drag = None
        self.offset = QPointF()
        cursor = Qt.CursorShape.OpenHandCursor if zoom > 1 else Qt.CursorShape.ArrowCursor
        self.setCursor(cursor)
        self.update()

    def _display_size(self):
        return self.image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio) * self.zoom

    def mousePressEvent(self, event):
        if self.zoom > 1 and event.button() == Qt.MouseButton.LeftButton:
            self.drag = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            offset = self.offset + event.position() - self.drag
            size = self._display_size()
            x = max(0, (size.width() - self.width()) / 2)
            y = max(0, (size.height() - self.height()) / 2)
            self.offset = QPointF(max(-x, min(x, offset.x())), max(-y, min(y, offset.y())))
            self.drag = event.position()
            self.update()

    def mouseReleaseEvent(self, event):
        if self.drag is not None:
            self.drag = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor('#181d26'))
        if self.image.isNull():
            painter.setPen(QColor('#cfdae7'))
            painter.drawText(self.rect().adjusted(8, 8, -8, -8),
                             Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.message)
            return
        size = self._display_size()
        x = (self.width() - size.width()) / 2 + self.offset.x()
        y = (self.height() - size.height()) / 2 + self.offset.y()
        rect = QRectF(x, y, size.width(), size.height())
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawImage(rect, self.image)
        if not self.mark or not self.mark.get('frame_size'):
            return
        source_width, source_height = self.mark['frame_size']
        regions = self.mark.get('boxes') or []
        if not regions and self.mark.get('region'):
            regions = [{'rect': self.mark['region']}]
        painter.setPen(QPen(QColor('#36e0a9'), 2))
        for region in regions:
            left, top, width, height = region['rect']
            painter.drawRect(QRectF(x + left * size.width() / source_width, y + top * size.height() / source_height,
                                    width * size.width() / source_width, height * size.height() / source_height))


class EventModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.events = []
        self.team = {}

    def set_data(self, events, team):
        self.beginResetModel()
        self.events = events
        self.team = team
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.events)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 3

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return tr(('Time', 'Type', 'Event')[section])
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return None
        event = self.events[index.row()]
        if index.column() == 0:
            return clock(event['t'])
        if index.column() == 1:
            return tr(KINDS.get(event['kind'], 'Events'))
        return event_text(event, self.team)


class _FrameReader(QObject):
    """Read one independent JPEG. Qt disconnects the receiver if the page is destroyed."""
    decoded = Signal(int, int, object)

    def read(self, folder, name, generation, index):
        image = _image(local_image(folder, name, FRAME_NAME))
        self.decoded.emit(generation, index, image)


class AxisRecorderTab(CustomTab):
    icon = 'play'

    @property
    def name(self):
        return 'Combat Replay'

    def __init__(self):
        super().__init__()
        compact_page(self)
        self.root = run_directory()
        self.folder = None
        self.file_stamp = None
        self.media = None
        self.events = []
        self.team = {}
        self.duration = self.position = 0.0
        self.selected_event = None
        self.paths = []
        self.headers = {}
        self.report = None
        self.baseline_override = None
        self.baseline_cache = None
        self.comparison_stamp = None
        self.comparison_text = ''
        self._play_origin = 0.0
        self._last_tick = 0.0
        self._decode_generation = 0
        self._frame_cache = OrderedDict()
        self._frame_cache_bytes = 0
        self._prefetch_targets = []
        self._prefetching = None
        self._prefetch_pool = QThreadPool(self)
        self._prefetch_pool.setMaxThreadCount(1)
        self._prefetch_pool.setThreadPriority(QThread.Priority.LowPriority)
        self._reader = _FrameReader()
        self._reader.decoded.connect(self._on_frame_decoded, Qt.ConnectionType.QueuedConnection)

        summary = QVBoxLayout()
        summary.setContentsMargins(0, 0, 0, 0)
        summary.setSpacing(8)
        controls = QHBoxLayout()
        controls.setSpacing(8)
        controls.addWidget(Label(self.tr('Recording (B)'), 'strong'))
        self.run_picker = ComboBox(parent=self)
        self.run_picker.setAccessibleName(self.tr('Recording (B)'))
        self.run_picker.setMinimumContentsLength(12)
        self.run_picker.setSizeAdjustPolicy(ComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.run_picker.currentIndexChanged.connect(self._load)
        controls.addWidget(self.run_picker, 1)
        for title, icon, action in (('Refresh', 'refresh', self.refresh), ('Local folder', 'folder', self._open_folder),
                                    ('Recorder settings', 'gear', self._settings), ('Delete', 'trash', self._delete_current)):
            button = Button('', icon, variant='subtle')
            button.setAccessibleName(self.tr(title))
            button.setToolTip(self.tr(title))
            button.clicked.connect(action)
            controls.addWidget(button)
            if icon == 'trash':
                self.delete_button = button
        summary.addLayout(controls)
        self.status = Label('', 'body', word_wrap=True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        summary.addWidget(self.status)
        self.diagnostics_label = Label('', 'caption', word_wrap=True)
        self.diagnostics_label.setTextFormat(Qt.TextFormat.PlainText)
        self.diagnostics_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.diagnostics_toggle = Button('', 'chevron-down', size='small', variant='subtle')
        self.diagnostics_toggle.setAccessibleName(self.tr('Slowest switches'))
        self.diagnostics_toggle.setToolTip(self.tr('Slowest switches'))
        self.diagnostics_toggle.setCheckable(True)
        self.diagnostics_toggle.toggled.connect(self._update_diagnostics)
        diagnostic_row = QHBoxLayout()
        diagnostic_row.addWidget(self.diagnostics_label, 1)
        diagnostic_row.addWidget(self.diagnostics_toggle)
        summary.addLayout(diagnostic_row)
        compact_card(self, '', summary)

        self.playback_panel = QWidget(self)
        viewer = QVBoxLayout(self.playback_panel)
        viewer.setContentsMargins(0, 0, 0, 0)
        viewer.setSpacing(8)
        self.viewer = viewer
        self.frame_row = QHBoxLayout()
        self.frame_view = FrameView(self)
        self.frame_row.addWidget(self.frame_view, 3)
        self.sidebar = QWidget(self)
        sidebar = QVBoxLayout(self.sidebar)
        sidebar.setContentsMargins(0, 0, 0, 0)
        self.sidebar.hide()
        self.zoom = ComboBox(parent=self)
        self.zoom.setAccessibleName(self.tr('Image zoom'))
        self.zoom.addItem(self.tr('Fit to view'), 1.0)
        for value in (1.5, 2.0, 3.0):
            self.zoom.addItem(f'{value:g}×', value)
        self.zoom.currentIndexChanged.connect(lambda _index: self.frame_view.set_zoom(self.zoom.currentData()))
        self.details = Label('', 'secondary', word_wrap=True)
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        sidebar.addWidget(self.details)
        self.crop = QLabel()
        self.crop.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sidebar.addWidget(self.crop)
        sidebar.addStretch()
        viewer.addLayout(self.frame_row)

        self.timeline = AxisTimeline(self)
        self.timeline.seek_requested.connect(self._seek_from_user)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.setAccessibleName(self.tr('Seek recording'))
        self.slider.valueChanged.connect(lambda value: self._seek_from_user(value / 1000))
        seek_bar = QHBoxLayout()
        seek_bar.addWidget(self.slider, 1)
        self.position_text = Label('', 'mono')
        seek_bar.addWidget(self.position_text)
        viewer.addLayout(seek_bar)

        self.play = Button(self.tr('Play'), 'play', variant='primary')
        self.play.clicked.connect(self._play_pause)
        self._navigation = []
        for label, direction, callback in (('Previous frame', -1, self._step_frame), ('Next frame', 1, self._step_frame),
                                            ('Previous event', -1, self._step_event), ('Next event', 1, self._step_event)):
            button = Button(self.tr(label))
            button.clicked.connect(lambda checked=False, step=direction, move=callback: move(step))
            self._navigation.append(button)
        self.speed = ComboBox(parent=self)
        self.speed.setAccessibleName(self.tr('Playback speed'))
        for value in (0.25, 0.5, 1, 1.5, 2):
            self.speed.addItem(f'{value:g}×', value)
        self.speed.setCurrentIndex(2)
        self.speed.currentIndexChanged.connect(self._reset_play_clock)
        viewer.addLayout(flow_row(self.play, self.speed, *self._navigation, self.zoom))
        viewer.addWidget(self.timeline)
        viewer.addWidget(self.sidebar)

        self.page_tabs = TabStrip('underline')
        self.page_tabs.add_tab('events', self.tr('Playback'))
        self.page_tabs.add_tab('compare', self.tr('Compare recordings'))
        self.timing_tab = self.page_tabs.add_tab('timing', self.tr('Timing performance'))
        self.timing_tab.hide()
        self.page_tabs.set_current('events')
        self.timing_summary = Label('', 'caption', word_wrap=True)
        self.timing_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.timing_summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.timing_summary.hide()
        page_header = QVBoxLayout()
        page_header.setSpacing(6)
        page_header.addWidget(self.page_tabs)
        page_header.addWidget(self.timing_summary)
        self.addLayout(page_header)

        self.pages = QStackedWidget()
        self.event_page = event_page = QWidget()
        event_layout = QVBoxLayout(event_page)
        event_layout.setContentsMargins(0, 4, 0, 0)
        self.event_filter = ComboBox(parent=event_page)
        self.event_filter.setAccessibleName(self.tr('Event type'))
        self.event_filter.addItem(self.tr('All events'), None)
        for kind, text in KINDS.items():
            self.event_filter.addItem(self.tr(text), kind)
        self.event_filter.currentIndexChanged.connect(self._update_events)
        event_layout.addWidget(self.event_filter, 0, Qt.AlignmentFlag.AlignLeft)
        self.model = EventModel(self)
        self.table = QTableView()
        self.table.setMinimumHeight(165)
        self.table.setModel(self.model)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.selectionModel().currentRowChanged.connect(self._event_row)
        event_layout.addWidget(self.table)
        self.pages.addWidget(self.playback_panel)
        self._arrange_playback()

        compare_page = QWidget()
        compare_layout = QVBoxLayout(compare_page)
        compare_layout.setContentsMargins(0, 4, 0, 0)
        compare_bar = QHBoxLayout()
        compare_bar.addWidget(QLabel(self.tr('Baseline (A)')))
        self.baseline = ComboBox(parent=compare_page)
        self.baseline.setAccessibleName(self.tr('Baseline (A)'))
        self.baseline.setSizeAdjustPolicy(ComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.baseline.setMinimumContentsLength(12)
        self.baseline.currentIndexChanged.connect(self._choose_baseline)
        compare_bar.addWidget(self.baseline, 1)
        compare_layout.addLayout(compare_bar)
        refresh_compare = Button(self.tr('Refresh comparison'), 'refresh')
        refresh_compare.clicked.connect(self._refresh_comparison)
        self.copy_compare = Button(self.tr('Copy comparison'))
        self.copy_compare.setEnabled(False)
        self.copy_compare.clicked.connect(lambda: QApplication.clipboard().setText(self.comparison_text))
        compare_layout.addLayout(flow_row(refresh_compare, self.copy_compare))
        self.compare_hint = Label('', 'secondary', word_wrap=True)
        self.compare_hint.setTextFormat(Qt.TextFormat.PlainText)
        compare_layout.addWidget(self.compare_hint)
        self.compare_table = QTableWidget(0, 4)
        self.compare_columns = [self.tr('Metric'), self.tr('Baseline (A)'), self.tr('Current (B)'),
                                self.tr('Change (B − A)')]
        self.compare_table.setHorizontalHeaderLabels(self.compare_columns)
        self.compare_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.compare_table.verticalHeader().hide()
        self.compare_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.compare_table.horizontalHeader().setStretchLastSection(True)
        self.compare_table.setMinimumHeight(260)
        compare_layout.addWidget(self.compare_table)
        self.pages.addWidget(compare_page)
        self.timing_table = QTableWidget(0, 7)
        durations = (self.tr('Mean (ms)'), 'P50 (ms)', 'P95 (ms)', 'P99 (ms)', self.tr('Max (ms)'))
        self.timing_table.setHorizontalHeaderLabels([
            self.tr('Metric'), self.tr('Samples'), *(title.replace(' (ms)', '\n(ms)') for title in durations)])
        self.timing_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.timing_table.setToolTip(self.tr(
            'Timings can overlap. Switch confirmation excludes hidden HUD time and samples over 4 s. '
            'The full switch includes both.'))
        self.timing_table.verticalHeader().hide()
        self.timing_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.timing_table.horizontalHeader().setStretchLastSection(True)
        self.timing_page = QWidget()
        timing_layout = QVBoxLayout(self.timing_page)
        timing_layout.setContentsMargins(0, 0, 0, 0)
        timing_layout.addWidget(self.timing_table, 3)
        self.counter_table = QTableWidget(0, 2)
        self.counter_table.setHorizontalHeaderLabels([self.tr('Counters'), self.tr('Value')])
        self.counter_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.counter_table.verticalHeader().hide()
        self.counter_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.counter_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        timing_layout.addWidget(self.counter_table, 2)
        self.pages.addWidget(self.timing_page)
        self.page_tabs.current_changed.connect(self._on_page_tab_changed)
        self.pages.currentChanged.connect(self._on_page_index_changed)
        self.add_widget(self.pages, stretch=1)

        self.shortcuts = []
        for key, handler in ((Qt.Key.Key_Space, self._play_pause),
                             (Qt.Key.Key_Left, lambda: self._step_frame(-1)),
                             (Qt.Key.Key_Right, lambda: self._step_frame(1))):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(handler)
            self.shortcuts.append(shortcut)

        self.player = QTimer(self)
        self.player.setInterval(33)
        self.player.timeout.connect(self._play_tick)
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(2000)
        self.refresh_timer.timeout.connect(self.refresh)

    def _on_page_tab_changed(self, key):
        index = self.page_tabs.keys().index(key)
        if self.pages.currentIndex() != index:
            self.pages.setCurrentIndex(index)
        else:
            self._update_comparison()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._arrange_playback()

    def _arrange_playback(self):
        # Keep transport controls directly below the image at both widths.
        width = self.viewport().width()
        side_by_side = width >= max(740, self.fontMetrics().horizontalAdvance('M') * 62)
        if side_by_side != getattr(self, '_side_by_side', None):
            self._side_by_side = side_by_side
            if side_by_side:
                self.frame_row.addWidget(self.event_page, 2)
            else:
                self.viewer.addWidget(self.event_page)
            self.frame_view.setMinimumHeight(206 if side_by_side else 190)

    def _update_diagnostics(self):
        lines = self.status.toolTip().splitlines()
        expanded = self.diagnostics_toggle.isChecked()
        self.diagnostics_toggle.setVisible(len(lines) > 2)
        self.diagnostics_toggle.set_icon('chevron-up' if expanded else 'chevron-down')
        concise = f'{lines[0]}  ·  {lines[-1]}' if len(lines) > 1 else ''.join(lines)
        self.diagnostics_label.setText('\n'.join(lines) if expanded else concise)
        self.diagnostics_label.setVisible(bool(lines))

    def _on_page_index_changed(self, index):
        key = self.page_tabs.keys()[index]
        self._pause()
        self._update_buttons()
        self.timing_summary.setVisible(key == 'timing' and bool(self.timing_summary.text()))
        if self.page_tabs.current_key() != key:
            self.page_tabs.set_current(key)
        self._update_comparison()

    def _show_timing(self, timing):
        rows = list(timing_rows(timing, self.tr))
        counters = list(counter_rows(timing, self.tr))
        summary = timing_environment(timing, self.tr)
        self.timing_summary.setText(summary)
        self.timing_summary.setVisible(bool(summary) and self.page_tabs.current_key() == 'timing')
        has_timing = bool(rows or counters or summary)
        if not has_timing and self.page_tabs.current_key() == 'timing':
            self.page_tabs.set_current('events')
        self.timing_tab.setVisible(has_timing)
        for table, content in ((self.timing_table, rows), (self.counter_table, counters)):
            table.setVisible(bool(content))
            table.setRowCount(len(content))
            for row, values in enumerate(content):
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if column:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    table.setItem(row, column, item)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.refresh_timer.start()

    def hideEvent(self, event):
        self._pause()
        self.refresh_timer.stop()
        self._release_media()
        super().hideEvent(event)

    def refresh(self):
        try:
            paths = recordings(self.root)
        except OSError:
            paths = []
        self.paths = paths
        self.headers = {path: self.headers[path] for path in paths if path in self.headers}
        selected = self.run_picker.currentData()
        existing = [self.run_picker.itemData(i) for i in range(self.run_picker.count())]
        list_changed = existing != paths
        if list_changed:
            self.run_picker.blockSignals(True)
            self.run_picker.clear()
            for path in paths:
                self.run_picker.addItem(recording_label(path), path)
            self.run_picker.setCurrentIndex(paths.index(selected) if selected in paths else (0 if paths else -1))
            self.run_picker.blockSignals(False)
        self._load(list_changed=list_changed)

    def _load(self, _index=None, *, list_changed=True):
        folder = self.run_picker.currentData()
        if folder is None:
            if self.folder is not None:
                self._reset()
            self.status.setText(self.tr('No local recordings. Use recorder settings to enable automatic recording.'))
            self._update_diagnostics()
            if list_changed:
                self._fill_baselines()
            self._update_buttons()
            return
        try:
            stamp = (folder / 'events.jsonl').stat().st_mtime_ns
            game_file = folder / 'events.game.json'
            stamp = (stamp, game_file.stat().st_mtime_ns if game_file.is_file() else None)
            if self.folder == folder and self.file_stamp == stamp:
                if list_changed:
                    self._fill_baselines()
                return
            header, end, events = read_recording(folder)
        except (OSError, UnicodeError):
            self._reset()
            self.status.setText(self.tr('The selected recording could not be read.'))
            self._fill_baselines()
            self._update_buttons()
            return
        if folder != self.folder:
            self._reset(switching=True)
        else:
            self._release_media()
        self.folder, self.file_stamp = folder, stamp
        if header:
            self.headers[folder] = header
        self.report = analyze_run(header, end, events)
        self._show_timing(self.report.timing)
        diag = diagnostic_text(self.report, self.tr)
        self.status.setToolTip(diag)
        self._update_diagnostics()
        self.media = ReplayMedia(folder, events, end is not None)
        self.events = [event for event in events if event.get('kind') in KINDS]
        self.team = {slot: self.tr(name) for slot, name in self.report.names.items()}
        self.duration = self.report.duration
        caption = [self.tr(header.get('mode', '')), self.tr(header.get('task', '')), ' · '.join(self.team.values()),
                   self.tr(end.get('reason', '')) if end else self.tr('Recording or interrupted')]
        game = load_game_log(folder / 'events.jsonl')
        if game:
            caption.append(game.summary())
            self.events.extend(game_events(game, events, self.team, self.duration))
            self.events.sort(key=lambda event: event['t'])
        if end and (dropped := end.get('dropped_frames')):
            caption.append(self.tr('{count} dropped frames').format(count=dropped))
        if self.media.pending:
            caption.append(self.tr('Video will be available after recording ends'))
        elif not self.media.frames:
            caption.append(self.tr('Events only'))
        self.status.setText('  ·  '.join(item for item in caption if item))
        self.timeline.set_data(self.duration, self.team, self.events)
        self.slider.blockSignals(True)
        self.slider.setRange(0, round(self.duration * 1000))
        self.slider.blockSignals(False)
        self._update_events()
        self._seek(self.position)
        self._update_buttons()
        self._fill_baselines()

    def _release_media(self):
        self._decode_generation += 1
        self._prefetch_targets.clear()
        self._frame_cache.clear()
        self._frame_cache_bytes = 0
        self.frame_view.image = QImage()
        if self.media is not None:
            self.media.close()
        self.media = self.file_stamp = None

    def _reset(self, *, switching=False):
        self._pause()
        self._release_media()
        self.folder = None
        self.report = self.baseline_override = self.comparison_stamp = None
        self.status.setToolTip('')
        self._update_diagnostics()
        if not switching:
            self._show_timing({})
        self.events, self.team = [], {}
        self.duration = self.position = 0.0
        self.selected_event = None
        self.timeline.set_data(0, {}, [])
        self.slider.setRange(0, 0)
        self._update_events()
        self._seek(0)

    def _fill_baselines(self):
        # Rebuild after choosing B, also when new runs appear while B stays selected (coco-ww ceec915).
        candidates = [path for path in self.paths if path != self.folder] if self.folder else []
        names = self.report.names.values() if self.report else ()
        team = sorted(names)
        same_team = []
        labels = []
        for path in candidates:
            header = self.headers.get(path)
            if header is None:
                header = read_header(path)
                if header:
                    self.headers[path] = header
            members = team_names(header).values()
            if team and sorted(members) == team:
                same_team.append(path)
            label = recording_label(path)
            if members:
                label += '  ·  ' + ' / '.join(map(self.tr, members))
            labels.append((path, label))

        # Prefer the closest older same-team run even when reviewing a run from the middle of the list.
        previous = next((path for path in same_team if path < self.folder), None)
        if self.baseline_override not in candidates:
            self.baseline_override = None
        selected = self.baseline_override or previous or next(iter(same_team or candidates), None)
        existing = [(self.baseline.itemData(i), self.baseline.itemText(i)) for i in range(self.baseline.count())]
        self.baseline.blockSignals(True)
        if existing != labels:
            self.baseline.clear()
            for path, label in labels:
                self.baseline.addItem(label, path)
        self.baseline.setCurrentIndex(candidates.index(selected) if selected else -1)
        self.baseline.blockSignals(False)
        self._update_comparison()

    def _choose_baseline(self, _index):
        self.baseline_override = self.baseline.currentData()
        self._update_comparison()

    def _refresh_comparison(self):
        self.baseline_cache = self.comparison_stamp = None
        self.file_stamp = None
        self.refresh()

    def _baseline_report(self, folder, stamp):
        if self.baseline_cache and self.baseline_cache[:2] == (folder, stamp):
            return self.baseline_cache[2:]
        header, end, events = read_recording(folder)
        report = analyze_run(header, end, events)
        self.baseline_cache = folder, stamp, header, report
        return header, report

    def _update_comparison(self, _index=None):
        if self.pages.currentIndex() != 1:
            return
        baseline = self.baseline.currentData()
        message = self.tr('Select a second recording to compare.')
        if baseline and self.report:
            try:
                baseline_stamp = (baseline / 'events.jsonl').stat().st_mtime_ns
                stamp = self.folder, self.file_stamp, baseline, baseline_stamp
                if self.comparison_stamp == stamp:
                    return
                header, a = self._baseline_report(baseline, baseline_stamp)
            except (OSError, UnicodeError):
                message = self.tr('The baseline recording could not be read.')
            else:
                label_a = comparison_label(baseline, header, a, self.tr)
                label_b = comparison_label(self.folder, self.headers.get(self.folder, {}), self.report, self.tr)
                lines = [f'{self.compare_columns[1]}  ·  {label_a}', f'{self.compare_columns[2]}  ·  {label_b}']
                self.compare_hint.setText('\n'.join(lines))
                rows = comparison_rows(a, self.report, self.tr)
                lower_better = {self.tr('Mean rotation (s)'), self.tr('Median rotation (s)'),
                                self.tr('Total switch time (s)'), self.tr('Mean switch time (s)'),
                                self.tr('Automated F time (s, estimated)'), self.tr('Warnings / errors')}
                self.compare_table.setRowCount(len(rows))
                for row, values in enumerate(rows):
                    for column, value in enumerate(values):
                        item = QTableWidgetItem(value)
                        if column == 3 and values[0] in lower_better and value != '—' and float(value):
                            item.setForeground(theme.color('success' if float(value) < 0 else 'danger'))
                        self.compare_table.setItem(row, column, item)
                self.comparison_text = '\n'.join([*lines, '', '\t'.join(self.compare_columns),
                                                  *('\t'.join(row) for row in rows)])
                self.copy_compare.setEnabled(True)
                self.comparison_stamp = stamp
                return
        self.compare_table.setRowCount(0)
        self.comparison_stamp = None
        self.comparison_text = ''
        self.copy_compare.setEnabled(False)
        self.compare_hint.setText(message)

    def _update_events(self, _index=None):
        kind = self.event_filter.currentData()
        self.model.set_data([event for event in self.events if kind is None or kind == event['kind']], self.team)

    def _update_buttons(self):
        playback = self.folder is not None and self.pages.currentIndex() == 0
        self.pages.setVisible(self.folder is not None)
        self.page_tabs.setVisible(self.folder is not None)
        self.play.setEnabled(playback and self.duration > 0)
        self.delete_button.setEnabled(self.folder is not None)
        frames = bool(self.media and self.media.frames)
        self.frame_view.setVisible(frames)
        self.zoom.setVisible(frames)
        for shortcut in self.shortcuts:
            shortcut.setEnabled(playback)
        for button in self._navigation[:2]:
            button.setVisible(frames)
        for button in self._navigation[2:]:
            button.setEnabled(bool(self.events))

    def _delete_current(self):
        folder = self.folder
        if folder is None:
            return
        dialog = Dialog(
            self.window(),
            self.tr('Delete recording'),
            self.tr('Permanently delete recording {name}?').format(name=recording_label(folder)),
            ok_text=self.tr('Delete'),
            danger=True,
        )
        try:
            if not dialog.exec():
                return
        finally:
            dialog.deleteLater()
        self._reset()
        try:
            shutil.rmtree(folder)
        except OSError as error:
            show_toast(self.window(), str(error), title=self.tr('Error'), tone='danger')
        self.refresh()

    def _event_row(self, index, _previous):
        if index.isValid():
            self._pause()
            self.selected_event = self.model.events[index.row()]
            self._seek(self.selected_event['t'])

    def _seek_from_user(self, seconds):
        self._pause()
        self.selected_event = None
        self._seek(seconds)

    def _seek(self, seconds):
        self.position = max(0, min(seconds, self.duration))
        self.timeline.set_cursor(self.position)
        self.slider.blockSignals(True)
        self.slider.setValue(round(self.position * 1000))
        self.slider.blockSignals(False)
        self.position_text.setText(f'{clock(self.position)}  /  {clock(self.duration)}')
        frame_index = self.media.frame_at(self.position) if self.media else -1
        if self.media is None:
            self.frame_view.image = QImage()
        elif self.media.frame_index != frame_index or frame_index < 0:
            self.media.frame_index = frame_index
            if frame_index < 0:
                self.frame_view.image = QImage()
            elif frame_index in self._frame_cache:
                self._frame_cache.move_to_end(frame_index)
                self.frame_view.image = self._frame_cache[frame_index]
                self._prefetch_neighbors(frame_index)
            else:
                image, _frame = self.media.frame(frame_index)
                qimg = _image(image)
                self._cache_frame(frame_index, qimg)
                self.frame_view.image = qimg
                self._prefetch_neighbors(frame_index)
        if self.media and self.media.video_unavailable:
            self.frame_view.message = self.tr('Video unavailable. Open video.mp4 in the recording folder.')
        elif self.media and self.media.pending:
            self.frame_view.message = self.tr('Video will be available after recording ends')
        else:
            self.frame_view.message = self.tr('No recorded image at this time')
        self.frame_view.mark = self.selected_event if self.selected_event and self.selected_event['kind'] == 'read' else None
        self.frame_view.update()
        self._show_details()

    def _cache_frame(self, index, qimg):
        if qimg.isNull() or qimg.sizeInBytes() > REPLAY_FRAME_CACHE_BYTES:
            return
        previous = self._frame_cache.pop(index, None)
        if previous is not None:
            self._frame_cache_bytes -= previous.sizeInBytes()
        self._frame_cache[index] = qimg
        self._frame_cache_bytes += qimg.sizeInBytes()
        while (len(self._frame_cache) > REPLAY_FRAME_CACHE_LIMIT
               or self._frame_cache_bytes > REPLAY_FRAME_CACHE_BYTES):
            _, evicted = self._frame_cache.popitem(last=False)
            self._frame_cache_bytes -= evicted.sizeInBytes()

    def _prefetch_neighbors(self, center):
        media = self.media
        if media is None or media.video_path is not None:
            # VideoCapture has one cursor, owned by the GUI thread.
            return
        # A seek replaces all queued work. At most one decoded frame can await delivery.
        self._prefetch_targets = [i for delta in (1, 2, 3, -1, 4, 5, -2)
                                  if 0 <= (i := center + delta) < len(media.frames) and i not in self._frame_cache]
        self._prefetch_next()

    def _prefetch_next(self):
        if self._prefetching is not None or not self._prefetch_targets:
            return
        index = self._prefetch_targets[0]
        self._prefetching = (self._decode_generation, index)
        name = self.media.frames[index]['file']
        self._prefetch_pool.start(partial(self._reader.read, self.media.folder, name, *self._prefetching))

    def _on_frame_decoded(self, generation, index, qimg):
        if self._prefetching != (generation, index):
            return
        self._prefetching = None
        if generation == self._decode_generation and index in self._prefetch_targets:
            self._prefetch_targets.remove(index)
            self._cache_frame(index, qimg)
        self._prefetch_next()

    def _show_details(self):
        event = self.selected_event
        self.sidebar.setVisible(bool(event))
        if not event:
            self.details.clear()
            self.crop.clear()
            return
        details = [event_text(event, self.team), event.get('source')]
        for box in event.get('boxes') or ():
            details.append(f"{box['name']}   {box['confidence']:.3f}   {box['rect']}")
        if event.get('point'):
            details.append(str(event['point']))
        self.details.setText('\n'.join(item for item in details if item))
        image = _image(local_image(self.folder, event.get('crop'), CROP_NAME)) if self.folder else QImage()
        if image.isNull():
            self.crop.clear()
        else:
            ratio = max(1.0, float(self.devicePixelRatioF()))
            pixmap = QPixmap.fromImage(image).scaled(
                round(270 * ratio), round(130 * ratio),
                Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
            )
            pixmap.setDevicePixelRatio(ratio)
            self.crop.setPixmap(pixmap)

    def _step_frame(self, direction):
        if self.media and self.media.frames:
            index = self.media.frame_at(self.position)
            step = min(len(self.media.frames) - 1, max(0, index + direction))
            self._seek_from_user(self.media.times[step])

    def _step_event(self, direction):
        events = self.model.events
        if not events:
            return
        current = self.table.currentIndex()
        if self.selected_event is not None and current.isValid():
            row = current.row() + direction
        else:
            times = [event['t'] for event in events]
            row = bisect_right(times, self.position) if direction > 0 else bisect_left(times, self.position) - 1
        self.table.selectRow(min(len(events) - 1, max(0, row)))

    def _reset_play_clock(self, _index=None):
        self._play_origin, self._last_tick = self.position, monotonic()

    def _play_pause(self):
        if self.player.isActive():
            self._pause()
            return
        self.selected_event = None
        if self.position >= self.duration:
            self._seek(0.0)
        self._reset_play_clock()
        self.play.setText(self.tr('Pause'))
        self.play.set_icon('pause')
        self.player.start()

    def _pause(self):
        self.player.stop()
        self.play.setText(self.tr('Play'))
        self.play.set_icon('play')

    def _play_tick(self):
        seconds = self._play_origin + (monotonic() - self._last_tick) * self.speed.currentData()
        self._seek(seconds)
        if seconds >= self.duration:
            self._pause()

    def _open_folder(self):
        self.root.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.root)))

    def _settings(self):
        recorder = recorder_for(self.executor)
        if recorder is not None and og.main_window is not None:
            og.main_window.show_task(recorder.owner)
