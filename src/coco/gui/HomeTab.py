"""Home quick controls adapted from coco-ww cd8c76e (HomeTab.py)."""

from datetime import datetime

from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QMenu, QVBoxLayout

from ok import og
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.tabs import TabStrip
from ok.ui.qt.shell.run_bar import game_display_name
from ok.ui.qt.tasks.tasks_page import set_trigger_enabled, start_task, stop_task, task_active, task_status
from ok.ui.qt.widget.CustomTab import CustomTab
from ok.util.config import Config

from src.coco.endgame.axis_catalog import MODE_MATRIX, MODE_TOWER, MODE_WASTES
from src.coco.endgame.last_runs import count_done, load_last_runs
from src.coco.endgame.planner import COPY_NONE, COPY_TO_2, COPY_TO_3, wastes_level_label
from src.coco.endgame.settings import load_settings, matrix_stable, tower_copy, wastes_level_picks
from src.coco.gui.DashboardTab import DashboardTab
from src.coco.gui.EndgameTab import EndgameTab
from src.coco.keybar import SHOW as KEY_BAR_SHOW
from src.coco.recorder.RecorderTab import AxisRecorderTab
from src.coco.recorder.recording import party_snapshot


FARM_MODE = 'farm'
QUICK_TASKS = {
    FARM_MODE: ('FarmEchoTask', 'Farm 4C Echo'),
    MODE_TOWER: ('TowerTask', 'Auto Tower'),
    MODE_MATRIX: ('MatrixTask', 'Auto Matrix'),
    MODE_WASTES: ('WastesTask', 'Auto Wastes'),
}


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
        connection = QHBoxLayout()
        text = QVBoxLayout()
        self.connection = Label('', 'title')
        self.connection_detail = Label('', 'secondary')
        text.addWidget(self.connection)
        text.addWidget(self.connection_detail)
        connection.addLayout(text, 1)
        connect = Button(self.tr('Game connection'), 'gamepad')
        connect.clicked.connect(self._connection)
        connection.addWidget(connect)
        self.executor_button = Button(self.tr('Start'), 'power', variant='primary')
        self.executor_button.clicked.connect(self._toggle_executor)
        connection.addWidget(self.executor_button)
        self.addLayout(connection)

        self.team = Label('', 'body', word_wrap=True)
        self.team.setTextFormat(Qt.TextFormat.PlainText)
        self.add_card(self.tr('Party'), self.team)

        cards = QHBoxLayout()
        combat_card, self.combat_status, self.combat_details, self.combat_button = self._card(
            'Auto Combat', self._toggle_combat, lambda: self._settings('AutoCombatTask'))
        self.key_bar_toggle = QCheckBox(self.tr(KEY_BAR_SHOW), combat_card)
        self.key_bar_toggle.setToolTip(self.tr('战斗时在游戏画面上显示当前角色这一段按哪些键'))
        self.key_bar_toggle.toggled.connect(self._toggle_key_bar)
        combat_card.layout().addWidget(self.key_bar_toggle, alignment=Qt.AlignmentFlag.AlignLeft)
        self.quick_settings = Config('EchoDeskHome', {'quick_mode': FARM_MODE})
        self.active_quick_mode = None
        farm_card, self.farm_status, self.farm_details, self.farm_button = self._card(
            None, self._toggle_quick_task, self._open_quick_settings)
        self.quick_tabs = TabStrip()
        for mode, (_, label) in QUICK_TASKS.items():
            self.quick_tabs.add_tab(mode, self.tr(label))
        mode = self.quick_settings.get('quick_mode', FARM_MODE)
        self.quick_tabs.set_current(mode if mode in QUICK_TASKS else FARM_MODE)
        farm_card.layout().insertWidget(0, self.quick_tabs)
        self.farm_target = Button(self.tr('Farm target'), 'chevron-down')
        self.farm_target.clicked.connect(self._open_quick_target)
        farm_card.layout().addWidget(self.farm_target, alignment=Qt.AlignmentFlag.AlignLeft)
        cards.addWidget(combat_card, 1)
        cards.addWidget(farm_card, 1)
        self.addLayout(cards)

        tools = QHBoxLayout()
        dashboard = Button(self.tr('Combat Dashboard'), 'pulse')
        dashboard.clicked.connect(lambda: self._open_tab(DashboardTab))
        tools.addWidget(dashboard)
        replay = Button(self.tr('Combat Replay'), 'play')
        replay.clicked.connect(lambda: self._open_tab(AxisRecorderTab))
        tools.addWidget(replay)
        tools.addStretch()
        self.addLayout(tools)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.refresh)
        self.quick_tabs.current_changed.connect(self._on_quick_mode_changed)
        if ensure := getattr(getattr(og, 'my_app', None), 'ensure_key_bar', None):
            ensure()

    def _card(self, title, trigger, settings):
        card = Card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        if title:
            layout.addWidget(Label(self.tr(title), 'subtitle'))
        status = Label('', 'body')
        layout.addWidget(status)
        details = Label('', 'secondary', word_wrap=True)
        details.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(details, 1)
        actions = QHBoxLayout()
        button = Button('', 'play', variant='primary')
        button.clicked.connect(trigger)
        actions.addWidget(button)
        options = Button(self.tr('Settings'), 'gear')
        options.clicked.connect(settings)
        actions.addWidget(options)
        actions.addStretch()
        layout.addLayout(actions)
        return card, status, details, button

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

    @staticmethod
    def _run_bar():
        return getattr(getattr(og, 'main_window', None), 'run_bar', None)

    def refresh(self):
        window = getattr(og, 'main_window', None)
        run_bar = self._run_bar()
        if run_bar is not None:
            self.executor_button.setText(run_bar.executor_button.text())
            self.executor_button.setEnabled(run_bar.executor_button.isEnabled())
            self.executor_button.set_hint(run_bar.hotkey())
        else:
            self.executor_button.setEnabled(False)
        manager = getattr(og, 'device_manager', None)
        device = manager.get_preferred_device() if manager else None
        self.connection.setText(game_display_name(getattr(og, 'config', None) or {}))
        if not device:
            self.connection_detail.setText(self.tr('No game selected'))
        else:
            details = [self.tr('Connected') if device.get('connected') else self.tr('Disconnected')]
            if device.get('resolution'):
                details.append(str(device['resolution']))
            self.connection_detail.setText('  ·  '.join(details))
        executor = self.executor or getattr(og, 'executor', None)
        current = getattr(executor, 'current_task', None)
        auto, farm = self._task('AutoCombatTask'), self._task('FarmEchoTask')
        members = party_snapshot(current) or party_snapshot(auto) or party_snapshot(farm)
        self.team.setText('  ·  '.join(self.tr(member['name']) for member in members)
                          or self.tr('Party not recognized yet'))
        self._show_combat(auto, current)
        quick_tasks = {mode: self._task(name) for mode, (name, _) in QUICK_TASKS.items()}
        active = [mode for mode, task in quick_tasks.items() if task is not None and task_active(task)]
        running = next((mode for mode in active if quick_tasks[mode] is current), active[0] if active else None)
        if running != self.active_quick_mode:
            self.active_quick_mode = running
            if running is not None:
                self.quick_tabs.set_current(running)
        mode = self.quick_tabs.current_key()
        task = quick_tasks[mode]
        self._show_quick_status(task, window, executor)
        if mode == FARM_MODE:
            self._show_farm(task)
        else:
            self._show_endgame(mode, task)

    def _show_combat(self, task, current):
        self.combat_button.setEnabled(task is not None)
        enabled = task is not None and task.enabled
        active = enabled and current is task and getattr(task, '_in_combat', False)
        self.combat_status.setText(self.tr('In combat' if active else 'Enabled' if enabled else 'Disabled'))
        self.combat_button.setText(self.tr('Disable' if enabled else 'Enable'))
        self.combat_button.set_icon('stop' if enabled else 'play')
        keys = ('Auto Target', 'Use Liberation', 'Start Combat with F')
        options = [self.tr(key) for key in keys if task is not None and task.config.get(key, False)]
        self.combat_details.setText('  ·  '.join(options))
        basic = self._basic_config()
        self.key_bar_toggle.setEnabled(basic is not None)
        checked = bool(basic.get(KEY_BAR_SHOW)) if basic is not None else False
        if self.key_bar_toggle.isChecked() != checked:
            self.key_bar_toggle.blockSignals(True)
            self.key_bar_toggle.setChecked(checked)
            self.key_bar_toggle.blockSignals(False)

    def _show_quick_status(self, task, window, executor):
        self.farm_button.setEnabled(task is not None and window is not None)
        self.farm_target.setEnabled(task is not None)
        active = task is not None and task_active(task)
        paused = task is not None and task.enabled and task.paused
        status = task_status(task, executor) if task is not None and executor is not None else None
        self.farm_status.setText(status[0] if status else self.tr('Ready'))
        self.farm_button.setText(self.tr('Stop' if active else 'Resume' if paused else 'Start'))
        self.farm_button.set_icon('stop' if active else 'play')

    def _show_farm(self, task):
        self.farm_target.setText(self.tr('Farm target'))
        self.farm_target.set_icon('chevron-down')
        if task is None:
            self.farm_details.clear()
            return
        target = task.config.get('Teleport to Boss')
        boss = task.config.get('Boss', 'Other')
        configs = [self.tr(target)] if target and target != 'No' else []
        if teleport := getattr(task, 'TELEPORT_CHOICES', {}).get(target):
            from src.coco.boss_book import LIST_POSITION, name_from_option
            _, name_key, position_key = teleport
            option = task.config.get(name_key)
            if option == LIST_POSITION:
                configs.append(f"#{task.config.get(position_key)}")
            elif option:
                configs.append(name_from_option(option))
        if boss and boss != 'Other':
            configs.append(self.tr(boss))
        if (count := task.info.get('Echo Count')) is not None:
            configs.append(self.tr('{count} Echoes').format(count=count))
        if (rate := task.info.get('Echo per Hour')) is not None:
            configs.append(self.tr('{rate} per hour').format(rate=rate))
        self.farm_details.setText('  ·  '.join(configs))

    def _show_endgame(self, mode, task):
        self.farm_target.setText(self.tr('Endgame Settings'))
        self.farm_target.set_icon('chevron-right')
        if task is None:
            self.farm_details.clear()
            return
        options = load_settings()
        if mode == MODE_TOWER:
            copy_label = {COPY_NONE: '三座塔 12 层', COPY_TO_2: '残响、回音第 3–4 层 + 深境之塔',
                          COPY_TO_3: '残响、回音第 4 层 + 深境之塔'}
            target = task.config.get(task.CONFIG_ONLY) or copy_label[tower_copy(options)]
        elif mode == MODE_MATRIX:
            target = task.config.get(task.CONFIG_SUB, '奇点扩张') if matrix_stable(options) else '奇点扩张'
            if limit := task.config.get(task.CONFIG_MAX):
                target += f' · 最多 {limit} 队'
        else:
            target = '、'.join(wastes_level_label(level) for level in wastes_level_picks(options))
        details = [target] if target else []
        if task.config.get(task.CONFIG_REHEARSAL, False):
            details.append(self.tr('Formation only'))
        if task_active(task) and getattr(task, 'running', False):
            done = count_done(mode, getattr(task, 'results', ()))
            total = getattr(task, 'planned', 0)
            progress = f'{done}/{total}' if total else str(done)
            details.append(self.tr('Progress {count}').format(count=progress))
        elif record := load_last_runs().get(mode):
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
        self.farm_details.setText('  ·  '.join(details))

    def _on_quick_mode_changed(self, mode):
        self.quick_settings['quick_mode'] = mode
        self.refresh()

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

    def _toggle_executor(self):
        if (run_bar := self._run_bar()) is not None:
            run_bar.refresh()
            run_bar.toggle_executor()

    def _basic_config(self):
        executor = self.executor or getattr(og, 'executor', None)
        global_config = getattr(executor, 'global_config', None)
        return global_config.get_config('Basic Options') if global_config is not None else None

    def _toggle_key_bar(self, checked):
        basic = self._basic_config()
        if basic is None:
            return
        basic[KEY_BAR_SHOW] = bool(checked)
        settings_page = getattr(getattr(og, 'main_window', None), 'settings_page', None)
        if settings_page is not None:
            for section in getattr(settings_page, 'sections', ()):
                if section.has_key(KEY_BAR_SHOW):
                    for form in getattr(section, 'forms', ()):
                        form.update_config()

    def _toggle_combat(self):
        if (task := self._task('AutoCombatTask')) is not None:
            set_trigger_enabled(task, not task.enabled)
            self.refresh()

    def _toggle_quick_task(self):
        name, _ = QUICK_TASKS[self.quick_tabs.current_key()]
        if (task := self._task(name)) is not None:
            if task_active(task):
                stop_task(task)
            else:
                start_task(task, self)
            self.refresh()

    def _open_quick_target(self):
        if self.quick_tabs.current_key() == FARM_MODE:
            self._farm_menu()
        else:
            self._open_quick_settings()

    def _open_quick_settings(self):
        mode = self.quick_tabs.current_key()
        if mode == FARM_MODE:
            self._settings('FarmEchoTask')
        elif (window := og.main_window) is not None and (tab := window.findChild(EndgameTab)) is not None:
            tab.show_mode(mode)
            window.switch_to(tab)

    def _connection(self):
        if (run_bar := self._run_bar()) is not None:
            run_bar.open_popover()

    def _settings(self, class_name):
        if (task := self._task(class_name)) is not None and og.main_window is not None:
            og.main_window.show_task(task)

    @staticmethod
    def _open_tab(tab_class):
        window = og.main_window
        if window is not None and (tab := window.findChild(tab_class)) is not None:
            window.switch_to(tab)
