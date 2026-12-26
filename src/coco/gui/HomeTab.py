"""Home quick controls adapted from coco-ww cd8c76e (HomeTab.py)."""

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtWidgets import QHBoxLayout, QMenu, QVBoxLayout, QWidget

from ok import og
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.switch import Switch
from ok.ui.qt.kit.tabs import TabStrip
from ok.ui.qt.tasks.tasks_page import set_trigger_enabled, start_task, stop_task, task_active, task_status
from ok.ui.qt.widget.CustomTab import CustomTab
from ok.util.config import Config

from src.coco.endgame.axis_catalog import MODE_MATRIX, MODE_TOWER, MODE_WASTES
from src.coco.endgame.last_runs import LAST_RUNS_FILE, count_done, load_last_runs
from src.coco.endgame.planner import COPY_NONE, COPY_TO_2, COPY_TO_3, wastes_level_label
from src.coco.endgame.settings import SETTINGS_FILE, load_settings, matrix_stable, tower_copy, wastes_level_picks
from src.coco.gui.CombatAnalysisTab import CombatAnalysisTab
from src.coco.gui.EndgameTab import EndgameTab
from src.coco.keybar import SHOW as KEY_BAR_SHOW
from src.coco.recorder.recording import party_snapshot
from src.gui.CharacterCodeTab import CharacterCodeTab
from src.ocr import get_ocr_backend_status, ocr_model_summary


FARM_MODE = 'farm'
QUICK_TASKS = {
    FARM_MODE: ('FarmEchoTask', 'Farm 4C Echo'),
    MODE_TOWER: ('TowerTask', 'Auto Tower'),
    MODE_MATRIX: ('MatrixTask', 'Auto Matrix'),
    MODE_WASTES: ('WastesTask', 'Auto Wastes'),
}


def _file_mtime(path):
    try:
        return Path(path).stat().st_mtime_ns
    except OSError:
        return None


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
        self._endgame_settings_cache = (None, None)
        self._last_runs_cache = (None, None)

        # Compact live status card: Party + active code source + OCR backend pill
        status_body = QWidget()
        status_layout = QVBoxLayout(status_body)
        status_layout.setContentsMargins(0, 0, 0, 0)
        status_layout.setSpacing(6)
        party_row = QHBoxLayout()
        self.team = Label('', 'body', word_wrap=True)
        self.team.setTextFormat(Qt.TextFormat.PlainText)
        party_row.addWidget(self.team, 1)
        self.ocr_status = Label('', 'caption')
        self.ocr_status.setTextFormat(Qt.TextFormat.PlainText)
        party_row.addWidget(self.ocr_status, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        status_layout.addLayout(party_row)
        self.add_card(self.tr('Party & Runtime Status'), status_body)

        # Quick action cards row: Daily + Auto Combat + Quick Farm/Endgame
        cards = QHBoxLayout()
        daily_card, self.daily_status, self.daily_details, self.daily_button = self._card(
            'Daily', self._toggle_daily, lambda: self._settings('DailyTask'))
        cards.addWidget(daily_card, 1)

        combat_card, self.combat_status, self.combat_details, self.combat_button = self._card(
            'Auto Combat', self._toggle_combat, lambda: self._settings('AutoCombatTask'))
        key_bar_row = QHBoxLayout()
        key_bar_label = Label(self.tr(KEY_BAR_SHOW), 'secondary')
        key_bar_tip = self.tr('战斗时在游戏画面上显示当前角色这一段按哪些键（仅支持宿主机原生 PC 窗口）')
        key_bar_label.setToolTip(key_bar_tip)
        self.key_bar_toggle = Switch(False, combat_card)
        self.key_bar_toggle.setToolTip(key_bar_tip)
        self.key_bar_toggle.toggled.connect(self._toggle_key_bar)
        key_bar_row.addWidget(key_bar_label)
        key_bar_row.addWidget(self.key_bar_toggle)
        key_bar_row.addStretch(1)
        combat_card.layout().addLayout(key_bar_row)
        cards.addWidget(combat_card, 1)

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
        cards.addWidget(farm_card, 1)
        self.addLayout(cards)

        tools = QHBoxLayout()
        code_btn = Button(self.tr('Character Code'), 'code')
        code_btn.clicked.connect(lambda: self._open_tab(CharacterCodeTab))
        tools.addWidget(code_btn)
        dashboard = Button(self.tr('Live Dashboard'), 'pulse')
        dashboard.clicked.connect(lambda: self._open_analysis(replay=False))
        tools.addWidget(dashboard)
        replay = Button(self.tr('Combat Replay'), 'play')
        replay.clicked.connect(lambda: self._open_analysis(replay=True))
        tools.addWidget(replay)
        tools.addStretch()
        self.addLayout(tools)

        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.refresh)
        self.quick_tabs.current_changed.connect(self._on_quick_mode_changed)
        # Settings can enable the overlay while Home is hidden and its refresh timer is stopped.
        self._key_bar_timer = QTimer(self)
        self._key_bar_timer.timeout.connect(self._ensure_key_bar)
        self._key_bar_timer.start(1000)
        self._ensure_key_bar()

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

    def refresh(self):
        window = getattr(og, 'main_window', None)
        executor = self.executor or getattr(og, 'executor', None)
        current = getattr(executor, 'current_task', None)
        auto, farm = self._task('AutoCombatTask'), self._task('FarmEchoTask')
        daily = self._task('DailyTask')
        members = party_snapshot(current) or party_snapshot(auto) or party_snapshot(farm)
        if members:
            parts = []
            for member in members:
                name = self.tr(member['name'])
                source = member.get('code_source')
                parts.append(f'{name} [{source}]' if source else name)
            self.team.setText('  ·  '.join(parts))
        else:
            self.team.setText(self.tr('Party not recognized yet'))
        self._show_ocr_status()
        self._show_daily(daily, window, executor)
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

    def _show_ocr_status(self):
        info = get_ocr_backend_status()
        if not info['ready']:
            self.ocr_status.setText(self.tr('OCR: Initializing'))
            self.ocr_status.setToolTip('')
        else:
            label = {'ECORE_ONLY': 'OCR: CPU (E-Core)', 'MIXED': 'OCR: CPU (mixed scheduling)'}
            self.ocr_status.setText(self.tr(label.get(info['scheduling_mode'], 'OCR: CPU')))
            self.ocr_status.setToolTip(f"{info['device_name']}\n{ocr_model_summary(info, self.tr)}")

    def _show_daily(self, task, window, executor):
        self.daily_button.setEnabled(task is not None and window is not None)
        active = task is not None and task_active(task)
        paused = task is not None and task.enabled and task.paused
        status = task_status(task, executor) if task is not None and executor is not None else None
        self.daily_status.setText(status[0] if status else self.tr('Ready'))
        self.daily_button.setText(self.tr('Stop' if active else 'Resume' if paused else 'Start'))
        self.daily_button.set_icon('stop' if active else 'play')
        if task is None:
            self.daily_details.clear()
            return
        details = []
        info = getattr(task, 'info', None) or {}
        if (stamina := info.get('current_stamina')) is not None:
            details.append(f"{self.tr('Stamina')}: {stamina}")
        for key in ('Daily Activity', 'Task Progress'):
            if info.get(key):
                details.append(f'{self.tr(key)}: {info[key]}')
        self.daily_details.setText('  ·  '.join(details))

    def _show_combat(self, task, current):
        self.combat_button.setEnabled(task is not None)
        enabled = task is not None and task.enabled
        active = enabled and current is task and getattr(task, '_in_combat', False)
        self.combat_status.setText(self.tr('In combat' if active else 'Enabled' if enabled else 'Disabled'))
        self.combat_button.setText(self.tr('Disable' if enabled else 'Enable'))
        self.combat_button.set_icon('stop' if enabled else 'play')
        keys = ('Auto Target', 'Use Liberation', 'Start Combat with F')
        options = [self.tr(key) for key in keys if task is not None and task.config.get(key, False)]
        f_start = getattr(task, '_f_key_start', None)
        if f_start is not None and getattr(f_start, 'listen_failed', False):
            options.append(self.tr('F-key hook failed'))
        key_bar = getattr(getattr(og, 'my_app', None), 'key_bar', None)
        if key_bar is not None and getattr(getattr(key_bar, '_watch', None), 'last_error', None):
            options.append(self.tr('Key bar error'))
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
        options = self._cached_endgame_settings()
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

    def _toggle_daily(self):
        if (task := self._task('DailyTask')) is not None:
            if task_active(task):
                stop_task(task)
            else:
                start_task(task, self)
            self.refresh()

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
