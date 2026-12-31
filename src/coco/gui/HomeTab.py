"""Quick controls for the current party, auto combat and the five on-demand tasks."""

from datetime import datetime
from functools import partial
from pathlib import Path

from PySide6.QtCore import QPoint, QSignalBlocker, QSize, QTimer, Qt
from PySide6.QtWidgets import QBoxLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu, QSizePolicy, QVBoxLayout, QWidget

from ok import og
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.feedback import Pill
from ok.ui.qt.kit.icons import icon
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.switch import Switch
from ok.ui.qt.kit.theme import theme
from ok.ui.qt.tasks.tasks_page import set_trigger_enabled, start_task, stop_task, task_active, task_status
from ok.ui.qt.widget.CustomTab import CustomTab

from src.coco.endgame.axis_catalog import MODE_MATRIX, MODE_TOWER, MODE_WASTES
from src.coco.endgame.last_runs import LAST_RUNS_FILE, count_done, load_last_runs
from src.coco.endgame.planner import COPY_NONE, COPY_TO_2, COPY_TO_3, WASTES_ENDLESS
from src.coco.endgame.settings import SETTINGS_FILE, load_settings, matrix_stable, tower_copy, wastes_level_picks
from src.coco.f_key_start import F_START_KEY
from src.coco.gui.CombatAnalysisTab import CombatAnalysisTab
from src.coco.gui.EndgameTab import EndgameTab
from src.coco.gui.compact import compact_page, flow_row
from src.coco.gui.portraits import team_icon
from src.coco.keybar import SHOW as KEY_BAR_SHOW
from src.coco.recorder.recording import party_snapshot
from src.gui.CharacterCodeTab import CharacterCodeTab
from src.ocr import get_ocr_backend_status, ocr_model_summary


DAILY_MODE = 'daily'
FARM_MODE = 'farm'
QUICK_TASKS = {
    DAILY_MODE: ('DailyTask', 'Daily', 'calendar'),
    FARM_MODE: ('FarmEchoTask', 'Farm 4C Echo', 'scan'),
    MODE_TOWER: ('TowerTask', 'Auto Tower', 'layers'),
    MODE_MATRIX: ('MatrixTask', '终焉矩阵', 'grid'),
    MODE_WASTES: ('WastesTask', 'Whimpering Wastes', 'pulse'),
}
COMBAT_OPTIONS = (
    ('Auto Target', 'Auto Target', 'Turn off to enable auto combat only when manually target enemy using middle click'),
    ('Use Liberation', 'Open-world Liberation', 'Applies to the next open-world fight.'),
    (F_START_KEY, 'Start with F', 'Press F in a focused challenge or dungeon to start combat before an enemy is visible.'),
    ('Switch to Healer before and after Combat', 'Switch to healer', 'Switch to Healer before and after Combat'),
)


def _file_mtime(path):
    try:
        return Path(path).stat().st_mtime_ns
    except OSError:
        return None


def _divider():
    line = QFrame()
    line.setObjectName('navSeparator')
    line.setFixedHeight(1)
    return line


class _Glyph(QLabel):
    """A theme-aware icon tile for the home page."""

    def __init__(self, name, tone='accent'):
        super().__init__()
        self.name = name
        self.tone = tone
        self.setFixedSize(34, 34)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        theme.changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        color = theme.color(self.tone)
        self.setStyleSheet(f'background: rgba({color.red()}, {color.green()}, {color.blue()}, 26); border-radius: 9px;')
        self.setPixmap(icon(self.name, self.tone).pixmap(QSize(19, 19), self.devicePixelRatioF()))


class _TaskRow(QWidget):
    def __init__(self, name, glyph, run, configure, tr, extra=None):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(12)
        layout.addWidget(_Glyph(glyph, 'accent' if glyph in ('calendar', 'scan') else 'success'))
        text = QVBoxLayout()
        text.setSpacing(2)
        self.title = Label(name, 'strong', word_wrap=True)
        self.details = Label('', 'caption', word_wrap=True)
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.hide()
        text.addWidget(self.title)
        text.addWidget(self.details)
        layout.addLayout(text, 1)
        if extra is not None:
            layout.addWidget(extra)
        self.status = Pill()
        self._translate = tr
        self.settings = Button(tr('Settings'), size='small')
        self.button = Button('', 'play', variant='tonal', size='small')
        self.settings.clicked.connect(configure)
        self.button.clicked.connect(run)
        self.settings.setAccessibleName(f'{name} · {self.settings.text()}')
        layout.addWidget(self.status)
        layout.addWidget(self.settings)
        layout.addWidget(self.button)

    def update_task(self, task, executor, window, details):
        tr = self._translate
        enabled = task is not None and window is not None
        self.button.setEnabled(enabled)
        self.settings.setEnabled(enabled)
        active = task is not None and task_active(task)
        paused = task is not None and task.enabled and task.paused
        status = task_status(task, executor) if task is not None and executor is not None else None
        text, tone, tip = status or (tr('Ready'), 'neutral', '')
        self.status.setVisible(task is not None and executor is not None)
        self.status.setText(text)
        self.status.set_tone(tone)
        self.status.setToolTip(tip)
        action = tr('Stop' if active else 'Resume' if paused else 'Start')
        if self.button.text() != action:
            self.button.setText(action)
            self.button.set_icon('stop' if active else 'play')
            self.button.set_variant('primary' if active else 'tonal')
            self.button.setAccessibleName(f'{self.title.text()} · {action}')
        self.details.setText(details)
        self.details.setVisible(bool(details))


class _CombatOptions(QWidget):
    """Keep each option together, reflowing the existing switches on resize."""

    def __init__(self, tr, callback):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(20)
        self.grid.setVerticalSpacing(10)
        self.switches = {}
        self.columns = 0
        for key, label, hint in COMBAT_OPTIONS:
            control = Switch()
            control.toggled.connect(partial(callback, key))
            self.switches[key] = control
            row = _option(tr(label), tr(hint), control)
            self.grid.addWidget(row, len(self.switches) - 1, 0, Qt.AlignmentFlag.AlignLeft)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        rows = [self.grid.itemAt(i).widget() for i in range(self.grid.count())]
        gap = self.grid.horizontalSpacing()
        cols = next(n for n in (4, 2, 1) if n == 1 or
                    sum(max(w.sizeHint().width() for w in rows[i::n]) for i in range(n))
                    + (n - 1) * gap <= self.width())
        if self.columns != cols:
            self.columns = cols
            for row in rows:
                self.grid.removeWidget(row)
            for i, row in enumerate(rows):
                self.grid.addWidget(row, i // cols, i % cols, Qt.AlignmentFlag.AlignLeft)


def _option(title, tip, control):
    box = QWidget()
    label = Label(title, 'body')
    control.setAccessibleName(title)
    control.setToolTip(tip)
    label.setToolTip(tip)
    layout = QHBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(9)
    layout.addWidget(label)
    layout.addWidget(control)
    return box


class HomeTab(CustomTab):
    icon = 'grid'

    @property
    def name(self):
        return 'Home'

    @property
    def add_after_default_tabs(self):
        return False

    def __init__(self):
        super().__init__()
        compact_page(self)
        self._endgame_settings_cache = (None, None)
        self._last_runs_cache = (None, None)
        self._party = None

        header = QHBoxLayout()
        header.addWidget(Label(self.tr('Home'), 'title'), 1)
        self.ocr_status = Label('', 'caption')
        header.addWidget(self.ocr_status)
        self.addLayout(header)
        self.combat_card = self._combat_card()
        self.add_widget(self.combat_card)
        self.add_widget(self._party_card())

        card = Card()
        rows = QVBoxLayout(card)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        self.quick_card = card
        self.dividers = {}
        self.task_rows = {}
        self.farm_target = Button(self.tr('Farm target'), 'chevron-down', variant='subtle', size='small')
        self.farm_target.clicked.connect(self._farm_menu)
        for mode, (task_name, label, glyph) in QUICK_TASKS.items():
            if self.task_rows:
                self.dividers[mode] = _divider()
                rows.addWidget(self.dividers[mode])
            row = _TaskRow(self.tr(label), glyph, partial(self._toggle_task, task_name),
                           partial(self._open_task_settings, mode), self.tr, self.farm_target if mode == FARM_MODE else None)
            self.task_rows[mode] = row
            rows.addWidget(row)
        self.add_widget(card)
        dashboard = Button(self.tr('Live Dashboard'), 'pulse', variant='subtle')
        dashboard.clicked.connect(lambda: self._open_analysis(replay=False))
        replay = Button(self.tr('Combat Replay'), 'history', variant='subtle')
        replay.clicked.connect(lambda: self._open_analysis(replay=True))
        self.addLayout(flow_row(dashboard, replay))
        self.vBoxLayout.addStretch(1)

        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.refresh)
        self._key_bar_timer = QTimer(self)
        self._key_bar_timer.timeout.connect(self._ensure_key_bar)
        self._key_bar_timer.start(1000)
        self._ensure_key_bar()

    def _combat_card(self):
        card = Card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 13, 16, 13)
        layout.setSpacing(12)
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(_Glyph('bolt'))
        top.addWidget(Label(self.tr('Auto Combat'), 'subtitle'))
        self.combat_status = Pill()
        top.addWidget(self.combat_status)
        top.addStretch()
        self.key_bar_toggle = Switch()
        self.key_bar_toggle.toggled.connect(self._toggle_key_bar)
        top.addWidget(_option(self.tr('Key overlay'), self.tr('Show the current combo over the game on the host PC.'),
                              self.key_bar_toggle))
        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch()
        self.combat_settings = Button(self.tr('Detailed settings'), 'gear')
        self.combat_settings.clicked.connect(lambda: self._settings('AutoCombatTask'))
        self.combat_button = Button('', 'play', variant='primary')
        self.combat_button.clicked.connect(self._toggle_combat)
        actions.addWidget(self.combat_settings)
        actions.addWidget(self.combat_button)
        self.combat_header = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.combat_header.setSpacing(12)
        self.combat_header.addLayout(top, 1)
        self.combat_header.addLayout(actions)
        layout.addLayout(self.combat_header)
        self.combat_details = Label('', 'secondary', word_wrap=True)
        self.combat_details.hide()
        layout.addWidget(self.combat_details)
        layout.addWidget(_divider())
        self.options = _CombatOptions(self.tr, self._set_combat_option)
        layout.addWidget(self.options)
        return card

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_header()

    def _fit_header(self):
        header = self.combat_header
        width = (self.viewport().width() - self.vBoxLayout.contentsMargins().left()
                 - self.vBoxLayout.contentsMargins().right() - 32)
        required = header.itemAt(0).sizeHint().width() + header.itemAt(1).sizeHint().width() + header.spacing()
        direction = QBoxLayout.Direction.TopToBottom if required > width else QBoxLayout.Direction.LeftToRight
        if header.direction() != direction:
            header.setDirection(direction)
            header.setStretch(0, 0 if direction == QBoxLayout.Direction.TopToBottom else 1)

    def _party_card(self):
        card = Card()
        row = QHBoxLayout(card)
        row.setContentsMargins(16, 12, 16, 12)
        row.setSpacing(10)
        self.party_icon = _Glyph('users', 'success')
        row.addWidget(self.party_icon)
        self.portraits = QLabel()
        row.addWidget(self.portraits)
        text = QVBoxLayout()
        text.setSpacing(3)
        self.party_label = Label(self.tr('Current party'), 'caption', word_wrap=True)
        self.team = Label('', 'strong', word_wrap=True)
        self.team.setTextFormat(Qt.TextFormat.PlainText)
        text.addWidget(self.party_label)
        text.addWidget(self.team)
        row.addLayout(text, 1)
        code = Button(self.tr('Character Code'), 'code')
        code.clicked.connect(lambda: self._open_tab(CharacterCodeTab))
        self.workshop = Button(self.tr('Team Workshop'), 'download', variant='tonal')
        self.workshop.clicked.connect(self._open_workshop)
        row.addWidget(code)
        row.addWidget(self.workshop)
        return card

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def _task(self, class_name):
        executor = self.executor or getattr(og, 'executor', None)
        return executor.get_task_by_class_name(class_name) if executor is not None else None

    def _cached_endgame_settings(self):
        mtime = _file_mtime(SETTINGS_FILE)
        if self._endgame_settings_cache[0] != mtime or self._endgame_settings_cache[1] is None:
            self._endgame_settings_cache = (mtime, load_settings())
        return self._endgame_settings_cache[1]

    def _cached_last_runs(self):
        mtime = _file_mtime(LAST_RUNS_FILE)
        if self._last_runs_cache[0] != mtime or self._last_runs_cache[1] is None:
            self._last_runs_cache = (mtime, load_last_runs())
        return self._last_runs_cache[1]

    def refresh_after_restore(self, paths):
        self._endgame_settings_cache = self._last_runs_cache = (None, None)
        self.refresh()

    def refresh(self):
        window = getattr(og, 'main_window', None)
        executor = self.executor or getattr(og, 'executor', None)
        current = getattr(executor, 'current_task', None)
        auto = self._task('AutoCombatTask')
        self._show_party(party_snapshot(current) or party_snapshot(auto) or party_snapshot(self._task('FarmEchoTask')))
        self._show_ocr_status()
        self._show_combat(auto, current)
        ready = bool(getattr(executor, 'onetime_tasks', None) or getattr(executor, 'trigger_tasks', None))
        self.combat_card.setVisible(auto is not None or not ready)
        self.combat_status.setVisible(auto is not None)
        visible = False
        for mode, row in self.task_rows.items():
            task = self._task(QUICK_TASKS[mode][0])
            show = task is not None or not ready
            row.setVisible(show)
            if mode in self.dividers:
                self.dividers[mode].setVisible(show and visible)
            visible |= show
            if task is None:
                details = ''
            elif mode == DAILY_MODE:
                details = self._daily_details(task)
            elif mode == FARM_MODE:
                details = self._farm_details(task)
            else:
                details = self._endgame_details(mode, task)
            row.update_task(task, executor, window, details)
        self.quick_card.setVisible(visible)
        self.farm_target.setEnabled(self._task('FarmEchoTask') is not None)

    def _show_party(self, members):
        from src.char.CharFactory import char_dict

        team = tuple(member['class'] for member in members)
        registered = {info['cls'].__name__ for info in char_dict.values()}
        complete = len(team) == len(set(team)) == 3 and registered.issuperset(team)
        self._party = team if complete else None
        self.workshop.setText(self.tr('Party workshop') if complete else self.tr('Team Workshop'))
        self.party_icon.setVisible(bool(members) and not complete)
        self.party_label.setVisible(bool(members))
        if not complete:
            self.portraits.clear()
        self.portraits.setVisible(complete)
        if complete:
            ratio = self.devicePixelRatioF()
            self.portraits.setPixmap(team_icon(team, ratio=ratio).pixmap(QSize(100, 32), ratio))

        sources = {'原生': 'Native', '队伍代码': 'Team Code', '打本变体': 'Endgame variant'}
        title = self.tr('Current party')
        names = [self.tr(m['name']) for m in members]
        codes = [self.tr(sources.get(m.get('code_source'), m.get('code_source') or '')) for m in members]
        if codes and len(set(codes)) == 1 and codes[0]:
            title += '  ·  ' + codes[0]
        else:
            names = [f'{name} [{src}]' if src else name for name, src in zip(names, codes)]
        self.party_label.setText(title)
        self.team.setText('  ·  '.join(names) if names else self.tr('Party not recognized yet'))

    def _open_workshop(self):
        window = og.main_window
        if window is not None and (tab := window.findChild(CharacterCodeTab)) is not None:
            tab.open_workshop_for_team(self._party)

    def _set_combat_option(self, key, enabled):
        if (task := self._task('AutoCombatTask')) is None:
            return
        task.config[key] = enabled
        detail = getattr(getattr(og.main_window, 'tasks_page', None), 'detail', None)
        if detail is not None and detail.task is task and detail.form is not None:
            detail.form.update_config()

    def _show_combat(self, task, current):
        self.combat_button.setEnabled(task is not None)
        self.combat_settings.setEnabled(task is not None and og.main_window is not None)
        enabled = task is not None and task.enabled
        active = enabled and current is task and getattr(task, '_in_combat', False)
        self.combat_status.setText(self.tr('In combat' if active else 'Enabled' if enabled else 'Disabled'))
        self.combat_status.set_tone('success' if active else 'accent' if enabled else 'neutral')
        action = self.tr('Disable' if enabled else 'Enable')
        if self.combat_button.text() != action:
            self.combat_button.setText(action)
            self.combat_button.set_icon('stop' if enabled else 'play')
            self._fit_header()
        for key, switch in self.options.switches.items():
            switch.setEnabled(task is not None)
            with QSignalBlocker(switch):
                switch.setChecked(bool(task is not None and task.config.get(key, False)))
        errors = []
        if getattr(getattr(task, '_f_key_start', None), 'listen_failed', False):
            errors.append(self.tr('F-key hook failed'))
        key_bar = getattr(getattr(og, 'my_app', None), 'key_bar', None)
        if getattr(getattr(key_bar, '_watch', None), 'last_error', None):
            errors.append(self.tr('Key bar error'))
        self.combat_details.setText('  ·  '.join(errors))
        self.combat_details.setVisible(bool(errors))
        basic = self._basic_config()
        self.key_bar_toggle.setEnabled(basic is not None)
        with QSignalBlocker(self.key_bar_toggle):
            self.key_bar_toggle.setChecked(bool(basic and basic.get(KEY_BAR_SHOW)))

    def _show_ocr_status(self):
        info = get_ocr_backend_status()
        if not info['ready']:
            self.ocr_status.setText(self.tr('OCR: Initializing'))
            self.ocr_status.setToolTip('')
        else:
            label = {'ECORE_ONLY': 'OCR: CPU (E-Core)', 'MIXED': 'OCR: CPU (mixed scheduling)'}
            self.ocr_status.setText(self.tr(label.get(info['scheduling_mode'], 'OCR: CPU')))
            self.ocr_status.setToolTip(f"{info['device_name']}\n{ocr_model_summary(info, self.tr)}")

    def _daily_details(self, task):
        details = []
        info = getattr(task, 'info', None) or {}
        if (stamina := info.get('current_stamina')) is not None:
            details.append(f"{self.tr('Stamina')}: {stamina}")
        for key in ('Daily Activity', 'Task Progress'):
            if info.get(key) not in (None, ''):
                details.append(f'{self.tr(key)}: {info[key]}')
        return '  ·  '.join(details)

    def _farm_details(self, task):
        target = task.config.get('Teleport to Boss')
        boss = task.config.get('Boss', 'Other')
        configs = [self.tr(target)] if target and target != 'No' else []
        if teleport := getattr(task, 'TELEPORT_CHOICES', {}).get(target):
            from src.coco.boss_book import LIST_POSITION, name_from_option
            _, name_key, position_key = teleport
            option = task.config.get(name_key)
            if option == LIST_POSITION:
                if task.config.get(position_key) is not None:
                    configs.append(f"#{task.config[position_key]}")
            elif option:
                configs.append(name_from_option(option))
        if boss and boss != 'Other':
            configs.append(self.tr(boss))
        if (count := task.info.get('Echo Count')) is not None:
            configs.append(self.tr('{count} Echoes').format(count=count))
        if (rate := task.info.get('Echo per Hour')) is not None:
            configs.append(self.tr('{rate} per hour').format(rate=rate))
        return '  ·  '.join(configs)

    def _endgame_details(self, mode, task):
        options = self._cached_endgame_settings()
        if mode == MODE_TOWER:
            copy_label = {COPY_NONE: 'All 12 floors', COPY_TO_2: 'Side towers 3–4 + Hazard Tower',
                          COPY_TO_3: 'Side towers 4 + Hazard Tower'}
            target = task.config.get(task.CONFIG_ONLY) or self.tr(copy_label[tower_copy(options)])
        elif mode == MODE_MATRIX:
            stable = matrix_stable(options) and task.config.get(task.CONFIG_SUB) == '稳态协议'
            target = self.tr('Stable Protocol' if stable else 'Singularity Expansion')
            if limit := task.config.get(task.CONFIG_MAX):
                target += ' · ' + self.tr('Up to {count} teams').format(count=limit)
        else:
            target = ' · '.join(self.tr('Endless') if level == WASTES_ENDLESS else
                                self.tr('Floor {level}').format(level=level) for level in wastes_level_picks(options))
        details = [target] if target else []
        if task.config.get(task.CONFIG_REHEARSAL, False):
            details.append(self.tr('Formation only'))
        if task_active(task) and getattr(task, 'running', False):
            done = count_done(mode, getattr(task, 'results', ()))
            # Matrix plans map slots to candidates and can change as a run progresses.
            total = 0 if mode == MODE_MATRIX else getattr(task, 'planned', 0)
            progress = f'{done}/{total}' if total else str(done)
            details.append(self.tr('Progress {count}').format(count=progress))
        elif record := self._cached_last_runs().get(mode):
            try:
                date = datetime.fromtimestamp(float(record['time'])).strftime('%Y-%m-%d')
                done = record['done']
                count = f"{done}/{record['total']}" if mode != MODE_MATRIX else str(done)
            except (KeyError, TypeError, ValueError, OSError, OverflowError):
                pass
            else:
                details.append(self.tr('Last run {date} · {count}').format(date=date, count=count))
                if record.get('rehearsal'):
                    details.append(self.tr('Last run formed teams only'))
        return '  ·  '.join(details)

    def _farm_menu(self):
        task = self._task('FarmEchoTask')
        if task is None:
            return
        menu = QMenu(self)
        for key in ('Teleport to Boss', 'Boss'):
            options = task.config_type[key]['options']
            self._farm_options(menu.addMenu(self.tr(key)), task, key, options)
        current = task.config.get('Teleport to Boss')
        if teleport := getattr(task, 'TELEPORT_CHOICES', {}).get(current):
            _, key, _ = teleport
            self._farm_options(menu.addMenu(self.tr(key)), task, key, task.config_type[key]['options'])
        menu.exec(self.farm_target.mapToGlobal(QPoint(0, self.farm_target.height())))
        menu.deleteLater()

    def _farm_options(self, menu, task, key, options):
        for value in options:
            action = menu.addAction(self.tr(value))
            action.setCheckable(True)
            action.setChecked(task.config.get(key) == value)
            action.triggered.connect(lambda _checked, option=value: self._set_farm_config(task, key, option))

    def _set_farm_config(self, task, key, value):
        task.config[key] = value
        self.refresh()

    def _basic_config(self):
        executor = self.executor or getattr(og, 'executor', None)
        global_config = getattr(executor, 'global_config', None)
        return global_config.get_config('Basic Options') if global_config is not None else None

    def _ensure_key_bar(self):
        app = getattr(og, 'my_app', None)
        if getattr(app, 'key_bar', None) is not None:
            self._key_bar_timer.stop()
            return
        basic = self._basic_config()
        if basic is not None and basic.get(KEY_BAR_SHOW) and (ensure := getattr(app, 'ensure_key_bar', None)):
            if ensure() is not None:
                self._key_bar_timer.stop()

    def _toggle_key_bar(self, checked):
        basic = self._basic_config()
        if basic is None:
            return
        basic[KEY_BAR_SHOW] = bool(checked)
        if checked:
            self._ensure_key_bar()
        window = getattr(og, 'main_window', None)
        setting_tab = getattr(window, 'setting_tab', None)
        settings_page = (setting_tab.page() if setting_tab is not None and callable(getattr(setting_tab, 'is_built', None))
                         and setting_tab.is_built() else getattr(window, 'settings_page', None))
        if settings_page is not None:
            for section in getattr(settings_page, 'sections', ()):
                if section.has_key(KEY_BAR_SHOW):
                    for form in getattr(section, 'forms', ()):
                        form.update_config()

    def _toggle_task(self, name):
        if (task := self._task(name)) is not None:
            if task_active(task):
                stop_task(task)
            else:
                if name == "MatrixTask":
                    from src.coco.gui.MatrixAidDialog import ask_matrix_aid
                    if not ask_matrix_aid(task, self):
                        return
                start_task(task, self)
            self.refresh()

    def _toggle_combat(self):
        if (task := self._task('AutoCombatTask')) is not None:
            set_trigger_enabled(task, not task.enabled)
            self.refresh()

    def _open_task_settings(self, mode):
        if mode in (DAILY_MODE, FARM_MODE):
            self._settings(QUICK_TASKS[mode][0])
        elif (window := og.main_window) is not None and (tab := window.findChild(EndgameTab)) is not None:
            tab.show_mode(mode)
            window.switch_to(tab)

    def _settings(self, class_name):
        if (task := self._task(class_name)) is not None and og.main_window is not None:
            og.main_window.show_task(task)

    @staticmethod
    def _open_tab(tab_class):
        window = og.main_window
        if window is not None and (tab := window.findChild(tab_class)) is not None:
            window.switch_to(tab)

    @staticmethod
    def _open_analysis(*, replay=False):
        window = og.main_window
        if window is None:
            return
        if (tab := window.findChild(CombatAnalysisTab)) is not None:
            if replay:
                tab.show_replay()
            else:
                tab.show_dashboard()
            window.switch_to(tab)
