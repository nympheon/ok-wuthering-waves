"""Shared roster, planning and workshop actions for the three endgame modes."""
import html
import threading
from collections import Counter
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)
from shiboken6 import isValid

from ok import Logger, og
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import Pill, show_toast
from ok.ui.qt.kit.icons import icon
from ok.ui.qt.kit.inputs import ComboBox
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.tabs import TabStrip
from ok.ui.qt.kit.theme import theme
from ok.ui.qt.widget.CustomTab import CustomTab
from ok.util.config import Config
from src.coco.gui.compact import FlowLayout, compact_card, compact_page
from src.coco.gui.portraits import (
    ELEMENT_COLORS, HEAD_FOLDER, HEAD_SIZE, ROVER_BADGES, TEAM_HEAD_GAP, TEAM_HEAD_SIZE, dimmed, head_pixmap,
    screen_ratio, team_icon, team_strip,
)
from src.coco.thread_priority import set_background_thread_priority
from src.coco.endgame.axis_catalog import (
    KIND_ADVANCED, KIND_FILL, KIND_GENERIC, KIND_LABELS, KIND_NORMAL, KIND_WASTES_UPPER, KIND_WHEELCHAIR,
    KIND_NATIVE, MODE_MATRIX, MODE_TOWER, MODE_WASTES, build_catalog, catalog_stamp, refresh_workshop_codes,
)
from src.coco.endgame.characters import (
    ELEMENT_ZH, ROVER, ROVER_FORM_ZH, ROVER_FORMS, all_characters, matrix_stamina, member_zh, team_zh,
    zh_name,
)
from src.coco.endgame.planner import (
    COPY_LABELS, COPY_NONE, COPY_TO_3, COPY_TOWERS, MATRIX_LABELS, MATRIX_MAX_TEAMS, MATRIX_SINGULARITY,
    MATRIX_STABLE, NATIVE_PICK, TOWER_LABELS, WASTES_ALL_LEVELS, WASTES_ENDLESS, WASTES_UPPER, CopiedRow,
    PlanOptions, TeamPick, axis_fits_team, axis_id, current_axis_value, matrix_team_counts, parse_team_value,
    plan_mode, release_rank, same_team, slot_choices, slot_id, suggested_picks, team_value,
)
from src.coco.endgame.roster import load_book, save_book
from src.coco.endgame.settings import (
    COPY_CHOICES, COPY_FLOORS, OPTIONS_DEFAULT, STYLES, copy_teams_for_plan, for_style, is_auto,
    manual_picks, manual_teams, matrix_aids, matrix_stable, mode_option, mode_style, stored_copy_teams, style_from_label,
    style_label, tower_slots, wastes_level_picks, wastes_token_picks, with_mode_option, with_mode_style,
)
from src.coco.endgame.team_code import (
    CODE_DOWNLOAD, CODE_MISSING, CODE_LIVE, CODE_VARIANT, code_status, code_status_label, ensure_local_copy,
)
from src.coco.endgame.matrix_aid import AID_USES
from src.coco.endgame.matrix_buffs import BUFF_COUNT, load_titles, stored_choices, team_key, with_choice
from src.coco.endgame.matrix_cards import AID_GAIN, AID_TITLE
from src.coco.endgame.tower_run import load_effects
from src.coco.endgame.workshop_sync import sync_workshop
from src.coco.endgame.wastes_run import load_features, load_monsters, load_resist
from src.coco.endgame.wastes_tokens import (
    AUTO as TOKEN_AUTO, GOLD as TOKEN_GOLD, catalog as token_catalog, find_token, load_gold, pick_label,
    token_tip,
)
from src.coco.gui.TableRowDrag import TableRowDrag
from src.coco.endgame.MatrixTask import MatrixTask
from src.coco.endgame.TowerTask import TowerTask
from src.coco.endgame.WastesTask import WastesTask

from src.coco.gui.endgame_pickers import (
    CARD_CELL_QSS, SLOT_COLUMN, CHECK_GAP, MEMBER_ICON_SIZE, PICK_AUTO, PICK_COMBO_CHARS, TEAM_CELL_HEAD, VALUE_ROLE,
    AxisPicker, CellWidgetDelegate, CharTile, MemberPicker, PickChoice, PickCombo, PickDelegate,
    TeamChoice, TeamPicker, axis_tag, axis_text, issue_icon, kind_text, member_unit, special_icon,
)
from src.coco.gui.endgame_runs import RUN_CAPTIONS, EndgameRuns

logger = Logger.get_logger(__name__)

MODES = (MODE_TOWER, MODE_MATRIX, MODE_WASTES)
MODE_TABS = {MODE_TOWER: '深塔', MODE_MATRIX: '矩阵', MODE_WASTES: '海墟'}
PLAN_COLUMNS = ('位置', '共鸣链', '队伍(一二三号位)', '用哪份轴', '增幅', '提示')
SUGGEST_COLUMN = 1  # 按实际站位显示链数, 悬停可查看原推荐。
TEAM_COLUMN = 2  # 点开挑人
AXIS_COLUMN = 3  # 点开挑这队的轴; 右边小字是类别、要不要下载、这队一共几份
BUFF_COLUMN = 4  # 矩阵: 每队选哪张增幅回路; 海墟: 每队带哪个信物; 深塔藏起来
AID_CHOICE = '@aid'  # 「增幅」下拉里算力支援那一项(别的项是卡名或位置)
# 打法(每个本各选各的, 见 settings.mode_style): 下拉的悬停说明、自动打那张卡上的一行说明跟着换
STYLE_TIP = ('按配队表: 照下面的配队打, 手选的队、轴、信物照用\n'
             '全自动分析(测试): 不看手选, 打的时候读怪的属性、抗性和这期的 BUFF 现挑队; '
             '矩阵还会打差了重打或换队; 深塔先看每层的怪和各人剩的疲劳, 主C不逆抗性、命座高的先上\n'
             '矩阵两种打法都读怪、每局的分记下来给出分模型学')
BUFF_HEADERS = {MODE_MATRIX: '增幅', MODE_WASTES: '信物'}
WASTES_LEVEL_TIPS = {**{level: '禁忌海域' for level in range(1, 7)}, 7: '再生海域(复写到第 8 层)',
                     8: '再生海域(复写到第 8 层)', WASTES_ENDLESS: '按分算, 信物不限次数'}  # 9~11: 再生海域
HINT_COLUMN = 5
AID_HEAD = 20


def _row_team(row):
    """配队表这一行上的是谁(空着的 None): 拖动换位置以后核对别的行变没变。"""
    return team_value(row.entry.members, row.entry.rover_form) if isinstance(row, TeamPick) else None


class EndgameTab(EndgameRuns, CustomTab):
    # 后台线程干完活, 把(回调, 结果, 异常)交回界面线程
    background_done = Signal(object, object, object)

    def __init__(self):
        super().__init__()
        compact_page(self)
        self.background_done.connect(lambda done, result, error: done(result, error))
        self.options = Config('EndgameTab', dict(OPTIONS_DEFAULT))
        self.book = load_book()  # 用谁、命座三个本共用
        self.catalog = None
        self.catalog_stamp = None
        self._has_workshop_cache = False
        self.catalog_loading = False
        self._catalog_pending = False
        self.syncing = False  # 正在后台跟工坊的更新(_sync_workshop)
        self.busy = False
        self.plan = None
        self.tiles = {}
        self._tile_search_keys = {}
        self.copy_pickers = {}
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.setInterval(300)
        self.save_timer.timeout.connect(self._save_and_replan)
        self.tower_timer = QTimer(self)
        self.tower_timer.setInterval(500)
        self.tower_timer.timeout.connect(self._refresh_visible_mode_state)
        self.wastes_cache = None  # (本期金色信物, 每格怪的抗性, 海域特性, 放大镜里的怪): 自动海墟打本时存的, 用到时读, 打完/再打开这页重读
        self.tower_cache = None  # 深塔每层的怪和深境干扰: 自动深塔开打前读到存的, 同上
        self._tower_active = False
        self._wastes_active = False
        self.axis_picker = AxisPicker(self)
        self.axis_picker.chosen.connect(self._on_pick_chosen)
        self.team_picker = TeamPicker(self)
        self.team_picker.chosen.connect(self._on_team_chosen)
        self.team_picker.removed.connect(self._on_team_removed)
        self.suggested = {}  # {位置键: TeamPick}: 不算手选的、程序自己排的(提示「跟着换了」、建议那格悬停用)
        self._axis_groups = (None, {})  # (哪次配队, {(三个人, 漂泊者形态): 这队能用的轴}): 同一次配队的几格共用
        self._team_rows = (None, None, [])  # 配队结果、可用轴范围、选人面板「现成的队」
        self._buff_titles = {}  # 子模式 -> 增幅回路卡名(_show_plan 每次重读)

        # 三个本各一个页签; 用人三个本共用, 下面的配队、自动打跟着页签换成那个本的
        self.mode_tabs = TabStrip('underline')
        for mode in MODES:
            self.mode_tabs.add_tab(mode, MODE_TABS[mode])
        stored_mode = self.options.get('mode', MODE_TOWER)
        self.mode_tabs.set_current(stored_mode if stored_mode in MODES else MODE_TOWER)
        self._active_task = None
        self._plan_selection = {}
        self._build_run_header()
        compact_card(self, '', self._build_roster_card())
        compact_card(self, '推荐配队', self._build_plan_card())
        self.tower_card = compact_card(self, '自动深塔', self._build_tower_run_card())
        self.matrix_card = compact_card(self, '自动矩阵', self._build_matrix_run_card())
        self.wastes_card = compact_card(self, '自动海墟', self._build_wastes_run_card())
        self._mode_buttons = {MODE_TOWER: self.tower_button, MODE_MATRIX: self.matrix_button,
                              MODE_WASTES: self.wastes_button}
        for button in self._mode_buttons.values():
            self.mode_bar.addWidget(button)
        self._sync_mode_options()
        self._refresh_roster_view()
        self._update_mode_view()
        self.mode_tabs.current_changed.connect(self._on_mode_changed)

    @property
    def name(self):
        return 'Auto Endgame'

    @property
    def icon(self):
        return icon('layers')

    def refresh_after_restore(self, paths):
        if any(path.name == 'endgame_roster.json' for path in paths):
            self.save_timer.stop()
            self.book = load_book()
            self._refresh_roster_view()
        if Path(self.options.config_file).resolve() in paths:
            self.options = Config('EndgameTab', dict(OPTIONS_DEFAULT))
            mode = self.options.get('mode')
            with QSignalBlocker(self.mode_tabs):
                self.mode_tabs.set_current(mode if mode in MODES else MODE_TOWER)
            with QSignalBlocker(self.stable_check):
                self.stable_check.setChecked(matrix_stable(self.options))
            with QSignalBlocker(self.per_floor_check):
                self.per_floor_check.setChecked(bool(self.options.get('copy_per_floor')))
            with QSignalBlocker(self.copy_combo):
                value = self.options.get('tower_copy', COPY_TO_3)
                self.copy_combo.setCurrentIndex(COPY_CHOICES.index(value) if value in COPY_CHOICES else 0)
            self._sync_mode_options()
            self._update_mode_view()
        self._refresh_copy_pickers()
        self._sync_tower_options()
        self._sync_matrix_options()
        self._sync_wastes_options()
        self.catalog_stamp = None
        self._load_catalog()

    def _build_run_header(self):
        self.run_header = QWidget(self)
        row = QHBoxLayout(self.run_header)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.run_state = Pill()
        self.run_progress = Label('', 'strong', word_wrap=True)
        self.run_progress.setTextFormat(Qt.TextFormat.PlainText)
        self.run_stop = Button(self.tr('Stop'), 'stop', variant='danger')
        self.run_stop.clicked.connect(self._stop_displayed_task)
        row.addWidget(self.run_state)
        row.addWidget(self.run_progress, 1)
        row.addWidget(self.run_stop)
        self.add_widget(self.run_header)
        self.run_header.hide()
        self.mode_bar = QHBoxLayout()
        self.mode_bar.setSpacing(8)
        self.mode_bar.addWidget(self.mode_tabs, 1)
        self.addLayout(self.mode_bar)

    def _refresh_run_header(self):
        """Keep the stop action tied to the running task even when browsing another mode."""
        from ok.ui.qt.tasks.tasks_page import task_active
        tasks = [(MODE_TOWER, self._tower_task()), (MODE_MATRIX, self._matrix_task()),
                 (MODE_WASTES, self._wastes_task())]
        active = [(mode, task) for mode, task in tasks if task is not None and task_active(task)]
        current = getattr(self.executor or getattr(og, 'executor', None), 'current_task', None)
        mode, task = next((pair for pair in active if pair[1] is current), active[0] if active else (None, None))
        self._active_task = task
        self.run_header.setVisible(task is not None)
        if task is not None:
            running = bool(task.running)
            self.run_state.setText(self.tr('Running') if running else self.tr('Queued'))
            self.run_state.set_tone('success' if running else 'accent')
            info = getattr(task, 'info', None) or {}
            name = MODE_TABS[mode]
            message = info.get(task.name) or info.get('自动' + name)
            self.run_progress.setText(f'{name}  ·  {message}' if message else name)
        for key, candidate in tasks:
            button = self._mode_buttons[key]
            button.setVisible(task is None and key == self._current_mode())
            if task is None:
                paused = candidate is not None and candidate.enabled and candidate.paused
                label = self.tr('Resume') if paused else '开始自动' + MODE_TABS[key]
                if button.text() != label:
                    button.setText(label)

    def _stop_displayed_task(self):
        from ok.ui.qt.tasks.tasks_page import stop_task, task_active
        task = self._active_task
        if task is not None and task_active(task):
            try:
                stop_task(task)
            except Exception as error:
                show_toast(self.window(), str(error), title='出错了', tone='danger')
        self._refresh_visible_mode_state()

    # ---------------- 用人(用谁、几链, 三个本共用) ----------------

    def _build_roster_card(self):
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        top = QHBoxLayout()
        top.addWidget(Label('用人', 'strong'))
        self.roster_summary = Label('', role='secondary', word_wrap=True)
        top.addWidget(self.roster_summary, 1)
        self.roster_toggle_button = Button('展开编辑', icon='chevron-down', variant='subtle')
        self.roster_toggle_button.clicked.connect(lambda: self._set_roster_expanded(not self._roster_expanded))
        top.addWidget(self.roster_toggle_button)
        layout.addLayout(top)

        self.roster_body = QWidget(box)
        body_layout = QVBoxLayout(self.roster_body)
        body_layout.setContentsMargins(0, 4, 0, 0)
        body_layout.setSpacing(6)
        controls = QHBoxLayout()
        self.roster_search = QLineEdit(self.roster_body)
        self.roster_search.setPlaceholderText('搜索角色名 / 英文名…')
        self.roster_search.setClearButtonEnabled(True)
        self.roster_search.textChanged.connect(self._apply_tile_filter)
        controls.addWidget(self.roster_search, 1)
        self.only_owned_check = QCheckBox('只看用的')
        self.only_owned_check.toggled.connect(self._apply_tile_filter)
        controls.addWidget(self.only_owned_check)
        all_button = Button('全都用', icon='check')
        all_button.setToolTip('列表里的角色全都用(再把不用的点掉)')
        all_button.clicked.connect(lambda: self._confirm_set_all_owned(True))
        controls.addWidget(all_button)
        clear_button = Button('清空', icon='x')
        clear_button.setToolTip('全不用(漂泊者除外); 命座不清')
        clear_button.clicked.connect(lambda: self._confirm_set_all_owned(False))
        controls.addWidget(clear_button)
        body_layout.addLayout(controls)
        body_layout.addWidget(Label('点头像切换用不用, 下拉填共鸣链; 深塔、矩阵、海墟共用', role='caption'))
        grid = QWidget(self.roster_body)
        self.tile_grid = grid
        self.tile_layout = FlowLayout(grid, spacing=6)
        ratio = screen_ratio(self)
        for form in ROVER_FORMS:
            title = ROVER_FORM_ZH[form]
            tooltip = f'漂泊者·{ELEMENT_ZH[form]}({title})\n点一下切换用不用; 四种形态的共鸣链分开记'
            self._tile_search_keys[(ROVER, form)] = f'{title} 漂泊者 {ELEMENT_ZH[form]} rover'.casefold()
            self._add_tile((ROVER, form), title, tooltip, head_pixmap(ROVER, HEAD_SIZE, ratio, form), grid)
        rank = release_rank()
        # 新角色排前面
        for info in sorted(all_characters().values(), key=lambda item: -rank.get(item.class_name, 0)):
            if info.class_name == ROVER:
                continue
            kind = f'{info.element_zh}{info.role_zh}'
            tooltip = f'{info.zh_name}({kind})\n点一下切换用不用' if kind else info.zh_name
            self._tile_search_keys[info.class_name] = f'{info.zh_name} {info.class_name} {kind}'.casefold()
            self._add_tile(info.class_name, info.zh_name, tooltip, head_pixmap(info.class_name, HEAD_SIZE, ratio),
                           grid)
        body_layout.addWidget(grid)
        layout.addWidget(self.roster_body)
        # 已有角色配置时默认折叠，把推荐配队与开始按钮提到首屏
        roster = self._roster()
        has_owned = any(name != ROVER for name in roster.owned_classes())
        self._roster_expanded = not has_owned
        self._set_roster_expanded(self._roster_expanded)
        return box

    def _set_roster_expanded(self, expanded):
        self._roster_expanded = bool(expanded)
        self.roster_body.setVisible(self._roster_expanded)
        self.roster_toggle_button.setText('收起' if self._roster_expanded else '展开编辑')
        self.roster_toggle_button.set_icon('chevron-up' if self._roster_expanded else 'chevron-down')

    def _confirm_set_all_owned(self, owned):
        title = '确认全都用' if owned else '确认清空角色'
        message = ('将列表中所有角色（含漂泊者各形态）设为使用？' if owned
                   else '取消勾选除漂泊者外的所有角色？（已填的共鸣链会保留）')
        dialog = Dialog(self.window(), title, message, ok_text='全都用' if owned else '清空', danger=not owned)
        try:
            if dialog.exec():
                self._set_all_owned(owned)
        finally:
            dialog.deleteLater()

    def _add_tile(self, key, title, tooltip, pixmap, parent):
        tile = CharTile(key, title, tooltip, pixmap, self._on_owned, self._on_chain, parent)
        self.tiles[key] = tile
        self.tile_layout.addWidget(tile)

    def _roster(self):
        """用的人(三个本配队用的都是它); 是拷贝, 要改用谁去改 self.book。"""
        return self.book.roster()

    def _tile_state(self, key):
        if isinstance(key, tuple):
            return self.book.uses(ROVER, key[1]), self.book.chain(ROVER, key[1])
        return self.book.uses(key), self.book.chain(key)

    def _refresh_roster_view(self):
        for key, tile in self.tiles.items():
            tile.set_state(*self._tile_state(key))
        roster = self._roster()
        owned = [name for name in roster.owned_classes() if name != ROVER]
        forms = roster.owned_rover_forms()
        blank = (sum(1 for name in owned if roster.chain(name) is None)
                 + sum(1 for form in forms if roster.chain(ROVER, form) is None))
        chains = f'还有 {blank} 个没填命座' if blank else '命座都填了'
        self.roster_summary.setText(f'用 {len(owned)} 个角色 + 漂泊者 {len(forms)} 种形态, {chains}')
        self._apply_tile_filter()
        self._refresh_copy_pickers()

    def _apply_tile_filter(self):
        only_owned = self.only_owned_check.isChecked()
        query = self.roster_search.text().strip().casefold() if hasattr(self, 'roster_search') else ''
        for key, tile in self.tiles.items():
            visible = (not only_owned or self._tile_state(key)[0])
            if visible and query:
                visible = query in self._tile_search_keys.get(key, str(key).casefold())
            tile.setVisible(visible)
        # 格子少了卡片要跟着变矮: 让外面的布局重新问一次高度
        self.tile_layout.invalidate()
        self.tile_grid.updateGeometry()

    def _on_owned(self, key, owned):
        """点头像: 切换用不用(三个本共用)。"""
        if isinstance(key, tuple):
            self.book.set_rover_used(key[1], owned)
        else:
            self.book.set_used(key, owned)
        self._roster_changed()

    def _on_chain(self, key, chain):
        """填命座(三个本共用)。"""
        if isinstance(key, tuple):
            self.book.set_chain(ROVER, chain, key[1])
        else:
            self.book.set_chain(key, chain)
        self._roster_changed()

    def _set_all_owned(self, owned):
        """全都用 / 全不用; 清空不动漂泊者(剧情都会给), 也不动命座(没勾的人命座也记着)。"""
        for key in self.tiles:
            if isinstance(key, tuple):
                if owned:
                    self.book.set_rover_used(key[1], True)
            else:
                self.book.set_used(key, owned)
        self._roster_changed()

    def _roster_changed(self):
        self._refresh_roster_view()
        self.save_timer.start()

    def _flush_roster_save(self):
        if self.save_timer.isActive():
            self.save_timer.stop()
            try:
                save_book(self.book)
            except OSError as e:
                show_toast(self.window(), f'角色库存不了: {e}', title='出错了', tone='danger')

    def _save_and_replan(self):
        try:
            save_book(self.book)
        except OSError as e:
            show_toast(self.window(), f'角色库存不了: {e}', title='出错了', tone='danger')
        self._replan()

    # ---------------- 配队 ----------------

    def _build_plan_card(self):
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        row = FlowLayout()
        # 打法和这两个开关每个本各存各的(_sync_mode_options 照当前页签摆好)
        self.style_combo = ComboBox([style_label(style) for style in STYLES])
        self.style_combo.setToolTip(STYLE_TIP)
        self.style_combo.currentTextChanged.connect(self._on_style_changed)
        row.addWidget(self.style_combo)
        self.refresh_button = Button(self.tr('Refresh primary workshop'), icon='refresh')
        self.refresh_button.setToolTip('联网拉一次工坊里所有队伍代码的列表(只拉列表, 不下载代码)')
        self.refresh_button.clicked.connect(self._refresh_workshop)
        row.addWidget(self.refresh_button)
        self.download_button = Button('下载要用的轴', icon='download')
        self.download_button.hide()
        self.download_button.setToolTip('把下面配队要用、本地还没有的工坊轴下到存档库。\n'
                                        '只进 configs/custom_team_variants, 不动正在生效的队伍代码; 打本时临时用它, 打完照旧')
        self.download_button.clicked.connect(self._download_needed)
        row.addWidget(self.download_button)
        layout.addLayout(row)

        opts_row = FlowLayout(spacing=CHECK_GAP)
        self.advanced_check = QCheckBox('允许进阶/椰果轴')
        self.advanced_check.setToolTip('默认只用轮椅轴和普通轴; 进阶/椰果轴吃操作和练度, 打开后也参与配队')
        self.advanced_check.toggled.connect(self._on_options_changed)
        opts_row.addWidget(self.advanced_check)
        self.generic_check = QCheckBox('没有现成的队时按定位凑')
        self.generic_check.setToolTip('主C + 副C + 辅助凑一队; 凑不齐一套的, 剩下的人三个一队凑数, 尽量多出队。\n'
                                      '用内置代码打, 分数最低, 只在没别的队可用时上')
        self.generic_check.toggled.connect(self._on_options_changed)
        opts_row.addWidget(self.generic_check)
        self.stable_check = QCheckBox('打稳态协议')  # 只有矩阵有; 低难度、会复写, 默认不打
        self.stable_check.setToolTip('稳态协议会复写, 一般不用打; 勾上才排稳态的队, 自动矩阵才能选它')
        self.stable_check.setChecked(matrix_stable(self.options))
        self.stable_check.toggled.connect(self._on_stable_changed)
        opts_row.addWidget(self.stable_check)
        layout.addLayout(opts_row)
        self.auto_notice = Label(self.tr('Automatic analysis ignores manual choices without deleting them.'),
                                 'caption', word_wrap=True)
        layout.addWidget(self.auto_notice)
        self.tower_box = self._build_tower_box()
        layout.addWidget(self.tower_box)
        self.wastes_box = self._build_wastes_box()
        layout.addWidget(self.wastes_box)
        self.catalog_label = Label('', role='caption', word_wrap=True)  # 平时藏着, 见 _set_status
        self.catalog_label.setVisible(False)
        layout.addWidget(self.catalog_label)
        self.plan_table = QTableWidget(0, len(PLAN_COLUMNS))
        self.plan_table.setHorizontalHeaderLabels(list(PLAN_COLUMNS))
        self.plan_table.horizontalHeaderItem(SUGGEST_COLUMN).setText(self.tr('Resonance Chains'))
        self.plan_table.verticalHeader().setVisible(False)
        self.plan_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.plan_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.plan_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.plan_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.plan_table.setIconSize(QSize(TEAM_HEAD_SIZE * 3 + TEAM_HEAD_GAP * 2, TEAM_HEAD_SIZE))
        self.plan_table.setWordWrap(False)
        self.plan_table.setStyleSheet(CARD_CELL_QSS)
        delegate = CellWidgetDelegate(self.plan_table)
        self.plan_table.setItemDelegate(delegate)
        header = self.plan_table.horizontalHeader()
        header.moveSection(SUGGEST_COLUMN, TEAM_COLUMN)
        for column in range(HINT_COLUMN):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(HINT_COLUMN, QHeaderView.ResizeMode.Stretch)
        self.plan_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.plan_table.horizontalScrollBar().rangeChanged.connect(self._fit_plan_table)
        layout.addWidget(self.plan_table)
        self.row_drag = delegate.drag = TableRowDrag(self.plan_table, self._drag_rows)
        self.row_drag.moved.connect(self._on_row_moved, Qt.ConnectionType.QueuedConnection)  # 要重建表, 等松开的事件走完
        details = QHBoxLayout()
        self.plan_summary = Label('', 'strong', word_wrap=True)
        self.plan_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.plan_details = Label('', 'secondary', word_wrap=True)
        self.plan_details.setTextFormat(Qt.TextFormat.PlainText)
        self.plan_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.plan_details.hide()
        self.details_button = Button(self.tr('Team details'), 'chevron-down', variant='subtle')
        self.details_button.setCheckable(True)
        self.details_button.toggled.connect(self._toggle_details)
        details.addWidget(self.plan_summary, 1)
        details.addWidget(self.details_button)
        layout.addLayout(details)
        layout.addWidget(self.plan_details)
        self.plan_table.currentCellChanged.connect(self._selected_row_changed)
        bottom = FlowLayout()
        self.add_team_buttons = {}  # 只有矩阵有: 稳态、奇点各一个
        for sub, text in ((MATRIX_STABLE, '稳态加一队'), (MATRIX_SINGULARITY, '奇点加一队')):
            button = Button(text, icon='plus')
            button.setToolTip(f'{MATRIX_LABELS[sub]}最后一队后面加一队; 删队在「队伍」那格点开')
            button.clicked.connect(lambda _checked=False, sub=sub: self._add_matrix_team(sub))
            bottom.addWidget(button)
            self.add_team_buttons[sub] = button
        self.excluded_button = Button('看不能用的轴', icon='chevron-down')
        self.excluded_button.hide()
        self.excluded_button.clicked.connect(self._toggle_excluded)
        bottom.addWidget(self.excluded_button)
        self.auto_button = Button('全部改回自动', icon='reset')
        self.auto_button.setToolTip('清掉这个玩法里自己挑的人、轴(矩阵加的队、海墟挑的信物也去掉), 全部交回自动排')
        self.auto_button.clicked.connect(self._clear_manual)
        bottom.addWidget(self.auto_button)
        layout.addLayout(bottom)
        self.excluded_table = QTableWidget(0, 4)
        self.excluded_table.setHorizontalHeaderLabels(['队伍', '轴', '作者', '为什么不用'])
        self.excluded_table.verticalHeader().setVisible(False)
        self.excluded_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.excluded_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        excluded_header = self.excluded_table.horizontalHeader()
        for column in range(3):
            excluded_header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        excluded_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.excluded_table.setMinimumHeight(220)
        self.excluded_table.setVisible(False)
        layout.addWidget(self.excluded_table)
        return box

    def _build_tower_box(self):
        """深塔才有: 残响、回音之塔复写到第几层, 复写的层上期是谁打的(那些人这期照样扣疲劳)。"""
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        row = FlowLayout()
        row.addWidget(QLabel('复写'))
        self.copy_combo = ComboBox([COPY_LABELS[choice] for choice in COPY_CHOICES])
        copy_value = self.options.get('tower_copy', COPY_TO_3)
        self.copy_combo.setCurrentIndex(COPY_CHOICES.index(copy_value) if copy_value in COPY_CHOICES else 0)
        self.copy_combo.setToolTip('上期结算时印记够 30、残响和回音之塔 1~3 层都满印记的话, 新一期这两座塔的 1~3 层自动复写'
                                   '(只够 24 印记时复写 1~2 层)。\n没打过或者想全部重打选最后一项')
        self.copy_combo.currentIndexChanged.connect(self._on_copy_changed)
        row.addWidget(self.copy_combo)
        self.per_floor_check = QCheckBox('每层的队不一样')
        self.per_floor_check.setToolTip('复写的几层上期用的不是同一支队时勾上, 每层分别填')
        self.per_floor_check.setChecked(bool(self.options.get('copy_per_floor', False)))
        self.per_floor_check.toggled.connect(self._on_copy_changed)
        row.addWidget(self.per_floor_check)
        layout.addLayout(row)
        for tower in COPY_TOWERS:
            self._add_copy_picker(layout, box, tower, None, '')
            for floor in COPY_FLOORS:
                self._add_copy_picker(layout, box, tower, floor, f'{TOWER_LABELS[tower]} {floor} 层复写的队')
        return box

    def _build_wastes_box(self):
        """海墟才有: 打哪几层(禁忌海域 1~6、再生海域 7~11、无尽湍渊), 勾了的才排队、才打。"""
        box = QWidget()
        row = FlowLayout(box, spacing=CHECK_GAP)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel('打哪几层'))
        self.level_checks = {}
        for level in WASTES_ALL_LEVELS:
            check = QCheckBox('无尽湍渊' if level == WASTES_ENDLESS else str(level))
            check.setToolTip(WASTES_LEVEL_TIPS.get(level, '再生海域'))
            check.toggled.connect(self._on_levels_changed)
            row.addWidget(check)
            self.level_checks[level] = check
        return box

    def _on_stable_changed(self, checked):
        self.options['matrix_stable'] = bool(checked)
        self._update_mode_view()
        self._replan()

    def _visible_slot(self, slot):
        """这格在配队表里有没有: 不打稳态协议时稳态那几格没有(挑的人留着, 「全部改回自动」不数也不清)。"""
        return matrix_stable(self.options) or not slot.startswith(slot_id((MODE_MATRIX, MATRIX_STABLE, '')))

    def _add_copy_picker(self, layout, parent, tower, floor, label):
        picker = MemberPicker(label, parent)
        picker.changed.connect(lambda: self._on_copy_team_changed(tower, floor))
        self.copy_pickers[(tower, floor)] = picker
        layout.addWidget(picker)

    def _current_mode(self):
        mode = self.mode_tabs.current_key()
        return mode if mode in MODES else MODE_TOWER

    def _tower_copy(self):
        index = self.copy_combo.currentIndex()
        return COPY_CHOICES[index] if 0 <= index < len(COPY_CHOICES) else COPY_NONE

    def _stored_copy_teams(self):
        """{塔: {'1': [类名或 None ×3], …}} 的拷贝(按框的位置存); 改完整个赋回 options 才会存盘(Config 只认换了值)。"""
        return stored_copy_teams(self.options)

    @staticmethod
    def _tower_slots(teams, tower):
        return tower_slots(teams, tower)

    def _copy_teams_for_plan(self):
        return copy_teams_for_plan(self.options, per_floor=self.per_floor_check.isChecked())

    def _member_choices(self):
        """复写的层上期是谁打的: 用人里勾的人。"""
        ratio = screen_ratio(self)
        rank = release_rank()
        names = sorted(self._roster().owned_classes(), key=lambda name: (-rank.get(name, 0), name))
        return [(name, zh_name(name), QIcon(head_pixmap(name, MEMBER_ICON_SIZE, ratio))) for name in names]

    def _refresh_copy_pickers(self):
        if not self.copy_pickers:
            return
        choices = self._member_choices()
        teams = self._stored_copy_teams()
        for (tower, floor), picker in self.copy_pickers.items():
            slots = self._tower_slots(teams, tower) if floor is None else tuple(teams[tower][str(floor)])
            picker.set_choices(choices, slots)

    def _update_tower_box(self):
        self.tower_box.setVisible(self._current_mode() == MODE_TOWER)
        depth = self._tower_copy()
        copying = depth != COPY_NONE
        per_floor = self.per_floor_check.isChecked()
        self.per_floor_check.setVisible(copying)
        for (tower, floor), picker in self.copy_pickers.items():
            if floor is None:
                picker.label.setText(f'{TOWER_LABELS[tower]} 1~{depth} 层复写的队')
                picker.setVisible(copying and not per_floor)
            else:
                picker.setVisible(copying and per_floor and floor <= depth)

    def _on_copy_changed(self, *_args):
        self.options['tower_copy'] = self._tower_copy()
        self.options['copy_per_floor'] = self.per_floor_check.isChecked()
        self._update_tower_box()
        self._replan()

    def _on_copy_team_changed(self, tower, floor):
        teams = self._stored_copy_teams()
        slots = list(self.copy_pickers[(tower, floor)].slots())
        for number in (COPY_FLOORS if floor is None else (floor,)):
            teams[tower][str(number)] = list(slots)
        self.options['copy_teams'] = teams
        # 别的行(不分层那行 / 分层的几行)跟着同步; 等这个下拉的信号走完再重建, 不在它自己的信号里清空它
        QTimer.singleShot(0, self._refresh_copy_pickers)
        self._replan()

    def _plan_options(self):
        """排配队用的选项(和打本任务用的 settings.plan_options 一样, 按这个本的打法改过, 见 settings.for_style)。"""
        mode = self._current_mode()
        gold, resist, features, monsters = self._wastes_cache() if mode == MODE_WASTES else ((), {}, {}, {})
        effects = self._tower_effects() if mode == MODE_TOWER else {}
        plan = PlanOptions(allow_advanced=self.advanced_check.isChecked(),
                           allow_generic=self.generic_check.isChecked(),
                           tower_copy=self._tower_copy(),
                           copy_teams=self._copy_teams_for_plan(),
                           manual=self._manual_picks(),
                           teams=self._manual_teams(),
                           matrix_teams=self._matrix_counts(),
                           matrix_stable=matrix_stable(self.options),
                           matrix_aids=matrix_aids(self.options),
                           wastes_levels=wastes_level_picks(self.options),
                           wastes_tokens=wastes_token_picks(self.options),
                           wastes_gold=tuple(gold),
                           wastes_resist=resist,
                           wastes_features=features,
                           wastes_monsters=monsters,
                           tower_effects=effects)
        return for_style(plan, is_auto(self.options, mode))

    def _tower_effects(self):
        """深塔每层的怪和深境干扰: 自动深塔开打前读到存下的, 第一次用时读(打完、再打开这页清掉重读)。"""
        if self.tower_cache is None:
            self.tower_cache = load_effects()
        return self.tower_cache

    def _wastes_cache(self):
        """(本期金色信物, 每格怪的抗性, 海域特性, 放大镜里的怪): 自动海墟打本时读到存下的, 第一次用时读(打完、再打开这页
        清掉重读)。"""
        if self.wastes_cache is None:
            self.wastes_cache = (load_gold(), load_resist(), load_features(), load_monsters())
        return self.wastes_cache

    def _manual_picks(self):
        """自己指定的 {位置: 轴} 的拷贝; 改完整个赋回 options 才会存盘(Config 只认换了值)。"""
        return manual_picks(self.options)

    def _manual_teams(self):
        """自己挑的 {位置: 三个人(team_value)} 的拷贝; 改完整个赋回 options 才会存盘。"""
        return manual_teams(self.options)

    def _row_for(self, key):
        return next((row for row in self.plan.rows if row.key == key), None) if self.plan is not None else None

    def _on_team_chosen(self, key, value):
        """选人面板: '' = 交回自动(连这格指定的轴一起清掉); 别的是挑的三个人(planner.team_value)。
        换了人以后原来指定的轴不是这队的就清掉; 「原代码」留着(新的这队照样内置代码打)。"""
        slot = slot_id(key)
        teams, manual = self._manual_teams(), self._manual_picks()
        team = parse_team_value(value) if value else None
        if team is not None:
            teams[slot] = value
            axis = manual.get(slot)
            if axis and axis != NATIVE_PICK and not axis_fits_team(axis, *team):
                manual.pop(slot)
        else:
            teams.pop(slot, None)
            manual.pop(slot, None)
            self._drop_aid(slot)
        self.options['manual_teams'] = teams
        self.options['manual_picks'] = manual
        # 重排会把整张表连这一格一起重建, 等面板的信号走完再排
        QTimer.singleShot(0, self._replan)

    def _on_pick_chosen(self, key, value):
        """选轴面板选了一行: '' = 这队交回自动挑轴, NATIVE_PICK = 原代码, 别的是轴 id。
        面板里列的是这一格现在这队的轴: 这格还没挑过人的, 把现在这队记成挑了的(交回自动时这格本来就是自动的除外)。"""
        slot = slot_id(key)
        manual = self._manual_picks()
        had_pick = slot in manual
        if value:
            manual[slot] = value
        else:
            manual.pop(slot, None)
        if value or had_pick:
            self._pin_team(key)
        self.options['manual_picks'] = manual
        QTimer.singleShot(0, self._replan)

    def _pin_team(self, key):
        """这格还没挑过人的, 把现在这队记成挑了的。"""
        teams, row = self._manual_teams(), self._row_for(key)
        if slot_id(key) not in teams and isinstance(row, TeamPick):
            teams[slot_id(key)] = team_value(row.entry.members, row.entry.rover_form)
            self.options['manual_teams'] = teams

    def _clear_manual(self):
        """「全部改回自动」: 只清这个玩法里挑的人和指定的轴; 矩阵的队数也回到默认(稳态 3 队、奇点能凑几队凑几队)。
        不打稳态协议时表里没有的稳态那几格不清(再勾上「打稳态协议」照旧)。"""
        mode = self._current_mode()
        prefix = f'{mode}|'

        def kept(slot):
            return not slot.startswith(prefix) or not self._visible_slot(slot)

        self.options['manual_picks'] = {slot: axis for slot, axis in self._manual_picks().items() if kept(slot)}
        self.options['manual_teams'] = {slot: team for slot, team in self._manual_teams().items() if kept(slot)}
        if mode == MODE_MATRIX:
            self.options['matrix_aids'] = {}
            self.options['matrix_teams'] = {} if matrix_stable(self.options) else {
                sub: count for sub, count in self._matrix_counts().items() if sub == MATRIX_STABLE}
        if mode == MODE_WASTES:
            self.options['wastes_tokens'] = {}
        self._replan()

    def _matrix_counts(self):
        """矩阵加过、删过队的子模式排几队 {子模式: 队数}(拷贝)。"""
        return matrix_team_counts(self.options.get('matrix_teams'))

    def _matrix_rows(self, sub):
        """配队表里这个子模式现在有几队。"""
        if self.plan is None or self.plan.mode != MODE_MATRIX:
            return 0
        return sum(1 for row in self.plan.rows if row.key[1] == sub)

    def _add_matrix_team(self, sub):
        """「稳态加一队」「奇点加一队」: 这个子模式最后一队后面加一队(能自动排的自动排上, 排不上的空着等挑人)。"""
        if self.plan is None or self.plan.mode != MODE_MATRIX:
            return
        counts = self._matrix_counts()
        counts[sub] = min(MATRIX_MAX_TEAMS, self._matrix_rows(sub) + 1)
        self.options['matrix_teams'] = counts
        self._replan()

    def _on_team_removed(self, key):
        """选人面板「删掉这队」: 这个子模式少一队, 后面几队挑的人、指定的轴、算力支援往前挪一格。"""
        _mode, sub, number = key
        rows = self._matrix_rows(sub)
        if rows <= 1:
            return
        prefix = slot_id((MODE_MATRIX, sub, ''))

        def shifted(picks):
            result = {}
            for slot, value in picks.items():
                index = int(slot[len(prefix):]) if slot.startswith(prefix) and slot[len(prefix):].isdigit() else None
                if index == number:
                    continue
                result[f'{prefix}{index - 1}' if index is not None and index > number else slot] = value
            return result

        self.options['manual_teams'] = shifted(self._manual_teams())
        self.options['manual_picks'] = shifted(self._manual_picks())
        self._save_aids(shifted(matrix_aids(self.options)))
        counts = self._matrix_counts()
        counts[sub] = rows - 1
        self.options['matrix_teams'] = counts
        QTimer.singleShot(0, self._replan)

    # ---- 拖动换位置 ----

    def _drag_rows(self, row):
        """这一行能在哪几行里拖(第一行, 最后一行): 矩阵同一个子模式的几队; 不能拖的(全自动分析不看手选)None。"""
        plan = self.plan
        if plan is None or plan.mode != MODE_MATRIX or not 0 <= row < len(plan.rows) \
                or is_auto(self.options, MODE_MATRIX):
            return None
        sub = plan.rows[row].key[1]
        rows = [index for index, item in enumerate(plan.rows) if item.key[1] == sub]
        return (rows[0], rows[-1]) if len(rows) > 1 else None

    def _on_row_moved(self, source, target):
        """拖着把第 source 行挪到第 target 行, 中间的几行顺着挪一格: 人、轴、算力支援跟着走(增幅按队里的人存, 不用动)。
        挪动的几行都记成手选, 别的行照旧自动排; 自动排的跟着变了样, 就把这个子模式的每一行都记住。"""
        plan, rows = self.plan, self._drag_rows(source)
        if rows is None or self._drag_rows(target) != rows or source == target:
            return
        first, last = rows
        order = list(range(first, last + 1))
        order.insert(target - first, order.pop(source - first))
        places = {plan.rows[first + index].key: plan.rows[old] for index, old in enumerate(order)}  # 位置 -> 原来哪行
        stored = self._manual_teams(), self._manual_picks(), matrix_aids(self.options)
        self._place_rows({key: row for key, row in places.items() if row.key != key}, *stored)
        try:
            after = plan_mode(MODE_MATRIX, self.catalog, self._roster(), self._plan_options())
            now = {row.key: _row_team(row) for row in after.rows}
            if any(now.get(key) != _row_team(row) for key, row in places.items()):
                self._place_rows(places, *stored)
                after = plan_mode(MODE_MATRIX, self.catalog, self._roster(), self._plan_options())
        except Exception as e:  # noqa: BLE001 排不出来时 _replan 会写在页面上
            logger.error('endgame: check after moving a row failed', e)
            self._replan()
            return
        self.plan = after  # 「建议」不算手选, 换顺序不用重算
        self._show_plan(after)

    def _place_rows(self, places, teams, picks, aids):
        """把 places {位置键: 原来的那行} 记成手选; teams、picks、aids 是挪之前存的。"""
        new_teams, new_picks, new_aids = dict(teams), dict(picks), dict(aids)
        for key, row in places.items():
            slot, old = slot_id(key), slot_id(row.key)
            team = teams.get(old) or (team_value(row.entry.members, row.entry.rover_form)
                                      if isinstance(row, TeamPick) else None)
            for store, value in ((new_teams, team), (new_picks, picks.get(old)), (new_aids, aids.get(old))):
                store.pop(slot, None)
                if value:
                    store[slot] = value
        self.options['manual_teams'], self.options['manual_picks'] = new_teams, new_picks
        self._save_aids(new_aids)

    def _on_options_changed(self, *_args):
        """两个开关改的是当前这个本的。"""
        mode = self._current_mode()
        stored = with_mode_option(self.options, mode, 'allow_advanced', self.advanced_check.isChecked())
        stored[mode]['allow_generic'] = self.generic_check.isChecked()
        self.options['mode_options'] = stored
        self._replan()

    def _sync_mode_options(self):
        """开关照当前这个本存的摆好(没单独存过的照老的共用值)。"""
        mode = self._current_mode()
        for check, key in ((self.advanced_check, 'allow_advanced'), (self.generic_check, 'allow_generic')):
            check.blockSignals(True)
            check.setChecked(mode_option(self.options, mode, key))
            check.blockSignals(False)
        self.style_combo.blockSignals(True)
        self.style_combo.setCurrentText(style_label(mode_style(self.options, mode)))
        self.style_combo.blockSignals(False)
        chosen = set(wastes_level_picks(self.options))
        for level, check in self.level_checks.items():
            check.blockSignals(True)
            check.setChecked(level in chosen)
            check.blockSignals(False)

    def _on_levels_changed(self, *_args):
        self.options['wastes_levels'] = [level for level, check in self.level_checks.items() if check.isChecked()]
        self._replan()

    def _update_mode_view(self):
        """只属于某个本的东西跟着页签显示: 深塔的复写、矩阵打不打稳态和加队、增幅、海墟打哪几层和信物、各本的自动打。"""
        mode = self._current_mode()
        self._update_tower_box()
        self.tower_card.setVisible(mode == MODE_TOWER)
        self.matrix_card.setVisible(mode == MODE_MATRIX)
        self.wastes_card.setVisible(mode == MODE_WASTES)
        self.wastes_box.setVisible(mode == MODE_WASTES)
        self.plan_table.setColumnHidden(BUFF_COLUMN, mode not in BUFF_HEADERS)
        if mode in BUFF_HEADERS:
            self.plan_table.horizontalHeaderItem(BUFF_COLUMN).setText(BUFF_HEADERS[mode])
        stable = matrix_stable(self.options)
        self.stable_check.setVisible(mode == MODE_MATRIX)
        self.matrix_sub_combo.setVisible(stable)  # 不打稳态协议: 只剩奇点扩张, 不用选
        self._update_style_view()
        self._refresh_run_header()

    def _update_style_view(self):
        """跟着打法: 全自动分析不看手选, 藏起「全部改回自动」、两个开关、矩阵加队、矩阵的增幅默认和避开怪抗; 自动打那张卡的说明跟着换。"""
        mode = self._current_mode()
        auto = is_auto(self.options, mode)
        stable = matrix_stable(self.options)
        for sub, button in self.add_team_buttons.items():
            button.setVisible(mode == MODE_MATRIX and not auto and (stable or sub != MATRIX_STABLE))
        self.auto_button.setVisible(not auto)
        self.auto_notice.setVisible(auto)
        for check in (self.advanced_check, self.generic_check):  # 全自动分析不看这两个开关(settings.for_style)
            check.setVisible(not auto)
        for card_mode, label in ((MODE_TOWER, self.tower_caption), (MODE_MATRIX, self.matrix_caption),
                                 (MODE_WASTES, self.wastes_caption)):
            label.setText(RUN_CAPTIONS[card_mode][mode_style(self.options, card_mode)])
        for widget in self.matrix_plan_widgets:
            widget.setVisible(not is_auto(self.options, MODE_MATRIX))

    def _on_style_changed(self, label):
        """打法改的是当前这个本的; 配队表跟着重排(全自动分析不看手选, 深塔按怪的抗性排)。label 是下拉里显示的名字。"""
        mode = self._current_mode()
        style = style_from_label(label)
        if style is None or mode_style(self.options, mode) == style:
            return
        self.options['mode_options'] = with_mode_style(self.options, mode, style)
        self._update_style_view()
        self._replan()

    def _on_mode_changed(self, mode):
        self.options['mode'] = mode
        self._sync_mode_options()
        self._update_mode_view()
        self._replan()

    def show_mode(self, mode):
        """从首页对应任务的设置按钮跳转，沿用手动切换页签的保存和重排逻辑。"""
        if mode in MODES and mode != self._current_mode():
            self.mode_tabs.set_current(mode)

    def _refresh_visible_mode_state(self):
        mode = self._current_mode()
        if mode == MODE_TOWER:
            self._refresh_tower_state()
        elif mode == MODE_MATRIX:
            self._refresh_matrix_state()
        else:
            self._refresh_wastes_state()
        self._refresh_run_header()

    def showEvent(self, event):
        super().showEvent(event)
        self._load_catalog()
        self._sync_workshop()
        self._sync_tower_options()
        self._sync_matrix_options()
        self._sync_wastes_options()
        self._refresh_visible_mode_state()
        if self.wastes_cache is not None:  # 藏着的时候可能打过海墟: 读到的金色信物、抗性重读
            self.wastes_cache = None
            if self._current_mode() == MODE_WASTES:
                self._replan()
        if self.tower_cache is not None:  # 藏着的时候可能打过深塔: 读到的怪和干扰重读
            self.tower_cache = None
            if self._current_mode() == MODE_TOWER:
                self._replan()
        self.tower_timer.start()

    def hideEvent(self, event):
        super().hideEvent(event)
        self.tower_timer.stop()

    def _run_in_background(self, work, done):
        def runner():
            set_background_thread_priority()
            try:
                result, error = work(), None
            except Exception as e:  # noqa: BLE001 交回界面线程显示
                result, error = None, e
            self.background_done.emit(done, result, error)

        threading.Thread(target=runner, name='endgame_tab', daemon=True).start()

    def _load_catalog(self):
        if self.busy:  # Manual refresh and downloads always refresh the catalog on completion.
            return
        if self.catalog_loading:
            self._catalog_pending = True
            return
        self.catalog_loading = True
        previous = self.catalog_stamp
        if previous is None:
            self._set_status('正在读轴目录…')

        def work():
            stamp = catalog_stamp()
            return None if stamp == previous else (stamp, build_catalog())

        def done(result, error):
            self.catalog_loading = False
            if self._catalog_pending:
                self._catalog_pending = False
                self._load_catalog()
                return
            if self.busy:
                return
            if error is not None:
                logger.error('endgame: build catalog failed', error)
                self._set_status(f'读轴目录出错: {error}')
                return
            if result is not None:
                self.catalog_stamp, self.catalog = result
                self._has_workshop_cache = self.catalog_stamp[0] is not None
                self._replan()
            # 即便后台读到的是旧指纹，工坊也可能在回调排队期间刚好同步完成。
            self._reload_if_changed()

        self._run_in_background(work, done)

    def _reload_if_changed(self):
        """工坊索引缓存的内容变了就重读目录(正在读、正在下载的等它完, 完了会再来看)。"""
        if not self.catalog_loading and not self.busy and self.catalog_stamp != catalog_stamp():
            self._load_catalog()

    def _sync_workshop(self):
        """打开这页时在后台跟上工坊的更新, 不用玩家点刷新(几分钟内拉过的不拉); 连不上照用上次的。正在自动打的时候不拉。"""
        from ok.ui.qt.tasks.tasks_page import task_active
        if self.syncing or any(task is not None and task_active(task)
                               for task in (self._tower_task(), self._matrix_task(), self._wastes_task())):
            return
        self.syncing = True

        def done(_result, _error):
            self.syncing = False
            self._reload_if_changed()

        self._run_in_background(sync_workshop, done)

    def _set_status(self, text):
        """配队表上面那行: 只在读目录、拉索引、下载、出错、还没拉过工坊索引时有字, 平时藏起来。"""
        self.catalog_label.setText(text)
        self.catalog_label.setVisible(bool(text))

    def _catalog_summary(self):
        return '' if self._has_workshop_cache else f'还没拉过工坊索引, 点「{self.refresh_button.text()}」'

    def _replan(self):
        if self.catalog is None:
            return
        try:
            mode, roster, options = self._current_mode(), self._roster(), self._plan_options()
            self.plan = plan_mode(mode, self.catalog, roster, options)
            self.suggested = suggested_picks(mode, self.catalog, roster, options, self.plan)
        except Exception as e:  # noqa: BLE001 配队出错只影响这页显示
            logger.error('endgame: plan failed', e)
            self._set_status(f'配队出错: {e}')
            return
        self._set_status(self._catalog_summary())
        self._show_plan(self.plan)

    def _show_plan(self, plan):
        table = self.plan_table
        ratio = screen_ratio(self)
        self.axis_picker.close_popover()  # 两个面板都挂在表里的格子上, 格子马上要删了
        self.team_picker.close_popover()
        self.row_drag.cancel()
        self.row_drag.set_cards(plan.mode == MODE_MATRIX)
        self._buff_titles = {}  # 增幅回路卡名(打本时读到的), 每次重建表重读
        previous = self._plan_selection.get(plan.mode)
        selected = next((i for i, row in enumerate(plan.rows) if row.key == previous), 0)
        scroll = table.verticalScrollBar().value()
        table.setRowCount(0)  # 连上次的下拉格子一起清掉, 整张表重建
        table.setRowCount(len(plan.rows))
        for row, item in enumerate(plan.rows):
            if isinstance(item, CopiedRow):
                self._show_copied_row(table, row, item, ratio)
                continue
            notes = self._row_notes(plan, item) if isinstance(item, TeamPick) else [item.reason]
            values = {SLOT_COLUMN: self._slot_text(item), HINT_COLUMN: ';  '.join(notes)}
            for column in range(len(PLAN_COLUMNS)):
                if column == SUGGEST_COLUMN:
                    table.setItem(row, column, self._suggest_item(item, ratio))
                    continue
                cell = QTableWidgetItem(values.get(column, ''))
                effect = self._tower_effects().get(slot_id(item.key)) if column == SLOT_COLUMN and plan.mode == MODE_TOWER else None
                if effect is not None:
                    cell.setToolTip(effect.summary())
                if column == SLOT_COLUMN and (not isinstance(item, TeamPick) or item.issues):
                    cell.setIcon(issue_icon(ratio))
                    cell.setToolTip('\n'.join(filter(None, (cell.toolTip(), *notes))))
                if column == SLOT_COLUMN and self._drag_rows(row) is not None:
                    cell.setToolTip('\n'.join(filter(None, (cell.toolTip(), '按住这一行拖动换位置'))))
                if column == HINT_COLUMN and notes:
                    cell.setToolTip('\n'.join(notes))
                    if isinstance(item, TeamPick) and item.issues:
                        cell.setForeground(theme.color('warning'))
                table.setItem(row, column, cell)
            table.setCellWidget(row, TEAM_COLUMN, self._team_combo(item, ratio))
            table.setCellWidget(row, AXIS_COLUMN, self._pick_combo(item))
            if isinstance(item, TeamPick) and item.key[0] == MODE_MATRIX:
                table.setCellWidget(row, BUFF_COLUMN, self._buff_combo(item))
            elif isinstance(item, TeamPick) and item.key[0] == MODE_WASTES:
                table.setCellWidget(row, BUFF_COLUMN, self._token_combo(item))
            for column in (TEAM_COLUMN, AXIS_COLUMN, BUFF_COLUMN):
                if table.cellWidget(row, column) is not None:
                    self.row_drag.watch(table.cellWidget(row, column))
        table.resizeRowsToContents()
        if plan.rows:
            table.setCurrentCell(selected, 0)
            if previous == plan.rows[selected].key:
                table.verticalScrollBar().setValue(scroll)
        else:
            self._selected_row_changed(-1)
        self._fit_plan_columns()
        self.row_drag.refresh()
        prefix = f'{plan.mode}|'
        manual = list(self._manual_picks()) + list(self._manual_teams()) + list(wastes_token_picks(self.options))
        manual_count = len({slot for slot in manual if slot.startswith(prefix) and self._visible_slot(slot)})
        counts = [sub for sub in self._matrix_counts() if matrix_stable(self.options) or sub != MATRIX_STABLE]
        self.auto_button.setText(f'全部改回自动({manual_count})' if manual_count else '全部改回自动')
        self.auto_button.setEnabled(bool(manual_count) or (plan.mode == MODE_MATRIX and bool(counts)))
        self.excluded_button.setVisible(bool(plan.excluded))
        if not plan.excluded:
            self.excluded_table.hide()
            self.excluded_button.set_icon('chevron-down')
        self.excluded_button.setText(f'查看排除项（{len(plan.excluded)}）' if self.excluded_table.isHidden()
                                     else f'收起排除项（{len(plan.excluded)}）')
        excluded = self.excluded_table
        excluded.setRowCount(len(plan.excluded))
        for row, candidate in enumerate(plan.excluded):
            entry = candidate.entry
            values = (team_zh(entry.members, entry.rover_form), entry.title, entry.author, candidate.excluded)
            for column, value in enumerate(values):
                excluded.setItem(row, column, QTableWidgetItem(value))
        self._show_code_availability(plan.entries_in_use())

    def _show_code_availability(self, entries):
        count = 0
        missing = []
        for entry in entries:
            status = code_status(entry)
            if status == CODE_DOWNLOAD:
                count += 1
            elif status == CODE_MISSING:
                missing.append(team_zh(entry.members, entry.rover_form))
        self.download_button.setVisible(count > 0)
        self.download_button.setText(f'下载所需轴（{count}）' if count else '')
        self.download_button.setEnabled(count > 0 and not self.busy)
        if not self.busy:
            self._set_status('缺少队伍代码 · ' + '、'.join(dict.fromkeys(missing)) + '。请刷新工坊索引或重新选轴。'
                             if missing else self._catalog_summary())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'plan_table'):
            self._fit_plan_columns()

    def _fit_plan_table(self, *_args):
        """配队表有几行就多高, 整页一起滚, 表里不另外上下滚; 窗口窄到要左右滚时给滚动条留出高度。"""
        table = self.plan_table
        height = (table.horizontalHeader().sizeHint().height() + 2 * table.frameWidth()
                  + sum(table.rowHeight(row) for row in range(table.rowCount())))
        bar = table.horizontalScrollBar()
        if bar.maximum() > bar.minimum():
            height += bar.sizeHint().height()
        table.setFixedHeight(height)

    def _fit_plan_columns(self):
        # The selected row always shows full names, code origin and any hidden warnings.
        table = self.plan_table
        width = self.viewport().width() - 96
        unit = table.fontMetrics().horizontalAdvance('队')
        table.setColumnHidden(SUGGEST_COLUMN, width < 51 * unit)
        table.setColumnHidden(HINT_COLUMN, width < 72 * unit)
        compact = width < 72 * unit
        header = table.horizontalHeader()
        header.setStretchLastSection(compact)
        for column, share in ((TEAM_COLUMN, .28), (AXIS_COLUMN, .30), (BUFF_COLUMN, .12)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed if compact
                                        else QHeaderView.ResizeMode.ResizeToContents)
            if compact:
                minimum = 100 if column == BUFF_COLUMN else 139
                table.setColumnWidth(column, max(minimum, int(width * share)))
        for row in range(table.rowCount()):
            combo = table.cellWidget(row, TEAM_COLUMN)
            if combo is not None and hasattr(combo, 'portrait'):
                show = table.columnWidth(TEAM_COLUMN) >= 18 * unit
                if show == combo.itemIcon(0).isNull():
                    combo.setItemIcon(0, combo.portrait if show else QIcon())
        self._fit_plan_table()

    def _toggle_details(self, expanded):
        self.details_button.set_icon('chevron-up' if expanded else 'chevron-down')
        self.plan_details.setVisible(expanded and bool(self.plan_details.text()))

    def _selected_row_changed(self, row, *_args):
        if self.plan is None or not 0 <= row < len(self.plan.rows):
            self.plan_summary.clear()
            self.plan_details.clear()
            self.plan_details.hide()
            self.details_button.setEnabled(False)
            return
        item = self.plan.rows[row]
        self._plan_selection[self.plan.mode] = item.key
        if isinstance(item, TeamPick):
            entry = item.entry
            team = team_zh(item.order, entry.rover_form, entry.play_modes)
            summary = [item.slot, team, self._chains(item.order, entry.rover_form),
                       kind_text(entry), code_status_label(entry)]
            notes = self._row_notes(self.plan, item)
            if notes:
                summary.append(notes[0])
            text = ['  ·  '.join(part for part in (entry.title, entry.author, entry.version) if part),
                    self._chain_tip(item.order, entry.rover_form), *notes]
            suggested = self.suggested.get(item.key)
            if suggested and suggested.entry != entry:
                text.append(self.tr('Suggested') + ' · ' + axis_text(suggested.entry))
            for other in self.plan.excluded:
                if same_team(other.entry, entry.members, entry.rover_form):
                    text.append(f'{other.entry.title} · {other.excluded}')
        else:
            hint = self.plan_table.item(row, HINT_COLUMN).text()
            summary = [item.slot, self.plan_table.item(row, AXIS_COLUMN).text(), hint]
            text = []
        self.plan_summary.setText('  ·  '.join(filter(None, summary)))
        self.plan_details.setText('\n'.join(filter(None, text)))
        self.details_button.setEnabled(bool(text))
        self._toggle_details(self.details_button.isChecked())

    def _chains(self, members, rover_form=None):
        """按号位的命座, 如 '2·0·?链'(? = 没填)。"""
        values = (self.book.chain(name, rover_form) for name in members)
        return '·'.join('?' if chain is None else str(chain) for chain in values) + '链'

    def _chain_tip(self, members, rover_form=None, label='命座'):
        parts = []
        for name in members:
            chain = self.book.chain(name, rover_form)
            parts.append(f'{member_zh(name, rover_form)} ' + ('没填命座' if chain is None else f'{chain}链'))
        return f'{label}: ' + '、'.join(parts)

    def _slot_text(self, item):
        """位置那格: 选了「原代码」的标「(原代码)」, 挑了人或指定了轴的标「(手选)」。全自动分析不看手选, 都不标。"""
        if is_auto(self.options, self._current_mode()):
            return item.slot
        slot = slot_id(item.key)
        if self._manual_picks().get(slot) == NATIVE_PICK:
            return f'{item.slot} (原代码)'
        if (isinstance(item, TeamPick) and item.manual) or slot in self._manual_teams():
            return f'{item.slot} (手选)'
        return item.slot

    def _row_notes(self, plan, item):
        """提示那格: 有问题的(疲劳不够、重人、指定的没了)在前, 再是扣多少疲劳、要注意的、提示。"""
        entry = item.entry
        notes = list(item.issues)
        if item.cost:
            notes.append(f'每人扣 {item.cost} 点疲劳')
        notes += list(item.warnings) + list(item.all_hints)
        suggested = self.suggested.get(item.key)
        slot = slot_id(item.key)
        own_pick = slot in self._manual_picks() or slot in self._manual_teams()  # 这格自己选过(含「原代码」)
        if not own_pick and suggested is not None \
                and not same_team(suggested.entry, entry.members, entry.rover_form):
            notes.append('别的格子手选了, 这格跟着换了')
        if item.manual and not entry.runs_custom_code:
            unusable = sum(1 for candidate in plan.excluded
                           if same_team(candidate.entry, entry.members, entry.rover_form))
            if unusable:
                notes.append(f'这队有 {unusable} 份轴用不了(看「不能用的轴」)')
        return notes

    def _suggest_item(self, item, ratio):
        """按实际队伍站位展示共鸣链，悬停对比原推荐。"""
        if not isinstance(item, TeamPick):
            return QTableWidgetItem('')
        entry = item.entry
        cell = QTableWidgetItem(self._chains(item.order, entry.rover_form))
        cell.setData(VALUE_ROLE, team_value(entry.members, entry.rover_form))
        tip = [team_zh(item.order, entry.rover_form, entry.play_modes), f'{axis_text(entry)} · {kind_text(entry)}']
        suggested = self.suggested.get(item.key)
        if suggested is not None and not same_team(suggested.entry, entry.members, entry.rover_form):
            own = suggested.entry
            tip.append(f'不算手选的话程序排: {team_zh(suggested.order, own.rover_form, own.play_modes)}')
        cell.setToolTip('\n'.join(tip))
        return cell

    def _team_combo(self, item, ratio):
        """「队伍」那格: 这格上的三个人(按号位); 点开是选人面板, 挑了马上重排。"""
        combo = PickCombo(lambda box, row=item: self._open_team_picker(box, row))
        combo.setIconSize(QSize(TEAM_CELL_HEAD * 3 + TEAM_HEAD_GAP * 2, TEAM_CELL_HEAD))
        if isinstance(item, TeamPick):
            entry = item.entry
            combo.portrait = team_icon(item.order, entry.rover_form, ratio, TEAM_CELL_HEAD)
            combo.addItem(combo.portrait, team_zh(item.order, entry.rover_form, entry.play_modes))
            combo.setToolTip(self._chain_tip(item.order, entry.rover_form) + '\n点开换人')
        else:
            combo.addItem('挑人')
            combo.setToolTip('这格没排上队, 点开自己挑三个人')
        return combo

    def _manual_blocked(self):
        """全自动分析不看手选: 点了要挑的格子只提示一下。"""
        if not is_auto(self.options, self._current_mode()):
            return False
        show_toast(self.window(), '全自动分析不看手选的, 要自己挑先把打法换回「按配队表」', title='没改')
        return True

    def _open_team_picker(self, anchor, item=None, key=None, label=None):
        """打开选人面板: item = 配队表的一行(也可以不给行, 给 key 和 label)。"""
        plan = self.plan
        if plan is None or self._manual_blocked():
            return
        if item is not None:
            key, label = item.key, item.slot
            self.plan_table.setCurrentCell(plan.rows.index(item), TEAM_COLUMN)
        current = []
        if isinstance(item, TeamPick):
            current = [member_unit(name, item.entry.rover_form) for name in item.order]
        slot = slot_id(key)
        picked = slot in self._manual_picks() or slot in self._manual_teams()
        deletable = key[0] == MODE_MATRIX and self._matrix_rows(key[1]) > 1
        self.team_picker.open_for(anchor, key, label, self._team_units(), current, self._team_choices(plan, slot),
                                  self._used_elsewhere(plan, key), self._unit_tip, picked, deletable,
                                  screen_ratio(self))

    def _team_units(self):
        """选人面板里能挑的人: 用人里勾的人, 漂泊者按形态分开; 顺序和「用人」那里一样(漂泊者在前, 新角色在前)。"""
        roster = self._roster()
        rank = release_rank()
        infos = all_characters()
        names = sorted((name for name in roster.owned_classes() if name != ROVER and name in infos),
                       key=lambda name: (-rank.get(name, 0), name))
        return [(ROVER, form) for form in roster.owned_rover_forms()] + [(name, None) for name in names]

    def _unit_tip(self, unit):
        name, form = unit
        chain = self.book.chain(name, form)
        return f'{member_zh(name, form)} · ' + ('没填命座' if chain is None else f'{chain}链')

    def _used_elsewhere(self, plan, key):
        """同一批位置里被占了的人 {类名: 「哪一格在用」}: 矩阵稳态、奇点各算各的(奶位有两点疲劳, 用满两次才标),
        给算力支援献祭的也标; 海墟每层的上下半; 深塔按疲劳能重复上, 不标。"""
        if key[0] == MODE_TOWER:
            return {}
        group = key[:2]
        used, uses = {}, Counter()
        for row in plan.picks:
            if row.key != key and row.key[:len(group)] == group:
                for name in row.entry.members:
                    used.setdefault(name, f'{row.slot}在用')
                    uses[name] += 1
        if key[0] == MODE_MATRIX:
            used = {name: slot for name, slot in used.items() if uses[name] >= matrix_stamina(name)}
            if key[1] == MATRIX_SINGULARITY:
                used |= {name: f'给第 {to[2]} 队献祭' for to, names in plan.aids.items() for name in names}
        return used

    def _team_choices(self, plan, slot):
        """选人面板下面「现成的队」: 有轴的队和内置标准队, 每队一行, 分高的在前; 同一次配队算一次。"""
        scope = slot.rsplit('|', 1)[-1] if slot.startswith(f'{MODE_WASTES}|') else None
        if self._team_rows[0] is plan and self._team_rows[1] == scope:
            return self._team_rows[2]
        groups = {}
        for candidate in slot_choices(plan.choices, slot):
            entry = candidate.entry
            if entry.runs_custom_code or entry.kind == KIND_NATIVE:
                groups.setdefault((tuple(entry.members), entry.rover_form), []).append(candidate)
        rows = []
        for (members, form), group in groups.items():
            if ROVER in members and form is None:  # 认不出漂泊者形态的存不了「用谁」
                continue
            best = group[0]
            entry = best.entry
            axes = sum(1 for candidate in group if candidate.entry.runs_custom_code)
            detail = axis_text(entry) + (f'  · 共 {axes} 份轴' if axes > 1 else '')
            rows.append(TeamChoice(value=team_value(members, form), order=best.order, rover_form=form,
                                   units=frozenset(member_unit(name, form) for name in members),
                                   title=f'{team_zh(best.order, form, entry.play_modes)}  {self._chains(best.order, form)}',
                                   detail=detail, tag=entry.kind_label, tip=self._choice_tip(best)))
        self._team_rows = (plan, scope, rows)
        return rows

    def _team_axes(self, entry, key):
        """这队(同样三个人、同一个漂泊者形态)能用的轴, 分高的在前; 只算跑自定义代码的(内置代码收进「原代码」)。"""
        plan = self.plan
        if plan is None:
            return []
        if self._axis_groups[0] is not plan:
            groups = {}
            for candidate in plan.choices:
                axis = candidate.entry
                if axis.runs_custom_code:
                    form = axis.rover_form if ROVER in axis.members else None
                    groups.setdefault((tuple(axis.members), form), []).append(candidate)
            self._axis_groups = (plan, groups)
        form = entry.rover_form if ROVER in entry.members else None
        return slot_choices(self._axis_groups[1].get((tuple(entry.members), form), []), slot_id(key))

    def _pick_choice(self, candidate):
        entry = candidate.entry
        form = entry.rover_form
        team = team_zh(candidate.order, form, entry.play_modes)
        chains = self._chains(candidate.order, form)
        if entry.runs_custom_code:
            byline = ' '.join(part for part in (entry.author, entry.version) if part)
            title = f'{entry.title}  ({byline})' if byline else entry.title
            why = '只给海墟上半手选, 自动排不挑它' if entry.kind == KIND_WASTES_UPPER else '这个包有更新的版本, 自动排不挑它'
            newer = (why,) if candidate.superseded else ()
            detail = '  ·  '.join((f'{team}  {chains}',) + candidate.warnings + newer)
            tag = f'{kind_text(entry)} · {code_status_label(entry)}'
        else:
            title = f'{team}  {chains}'
            detail = '  ·  '.join((axis_text(entry),) + candidate.warnings)
            tag = entry.kind_label
        words = [entry.title, entry.author, entry.version, team, axis_text(entry), kind_text(entry), entry.source_label,
                 code_status_label(entry)]
        words += [member_zh(name, form) for name in entry.members] + [zh_name(name) for name in entry.members]
        words += list(entry.members)
        return PickChoice(value=axis_id(entry), title=title, detail=detail, tag=tag, tip=self._choice_tip(candidate),
                          order=candidate.order, rover_form=form, team=(entry.team_key, form),
                          units=frozenset(member_unit(name, form) for name in entry.members),
                          kind=entry.style or entry.kind,
                          local=code_status(entry) in (CODE_LIVE, CODE_VARIANT), search=' '.join(words).casefold())

    def _choice_tip(self, candidate):
        entry = candidate.entry
        if entry.runs_custom_code and entry.details is not None:
            return self._details_tip(candidate)
        lines = [entry.title if entry.runs_custom_code else axis_text(entry)]
        byline = ' '.join(part for part in (entry.author, entry.version) if part)
        if byline and entry.runs_custom_code:
            lines.append(byline)
        lines.append(f'{kind_text(entry)} · {code_status_label(entry)}')
        lines.append(self._chain_tip(candidate.order, entry.rover_form))
        lines += list(candidate.warnings) + list(candidate.hints)
        description = entry.description.strip() if entry.runs_custom_code else ''
        if description:
            lines.append(description[:300] + ('…' if len(description) > 300 else ''))
        return '\n'.join(lines)

    def _details_tip(self, candidate):
        """带配置的轴: 跟工坊列表一样的卡片(头像、号位、样本链数、共效、武器、场景、说明), 下面是这页自己的几行。
        卡片里的链数是作者的样本, 下面「你的命座」是角色库里填的, 分开写免得看混。"""
        # 角色代码页在函数里引用本页(头像), 这边也到用时再引, 两个模块谁先加载都行
        from src.gui.CharacterCodeTab import details_card_text
        entry = candidate.entry
        byline = ' '.join(part for part in (entry.author, entry.version) if part)
        lines = [' · '.join(part for part in (byline, kind_text(entry), code_status_label(entry)) if part),
                 self._chain_tip(candidate.order, entry.rover_form, '你的命座')]
        lines += list(candidate.warnings) + list(candidate.hints)
        extra = '<br>'.join(html.escape(line).replace('\n', '<br>') for line in lines if line)
        return details_card_text(entry.details, notes_limit=300) + f"<p style='margin:8px 0 0 0;'>{extra}</p>"

    def _buff_combo(self, item):
        """矩阵「增幅」那格: 这队选哪张增幅回路, 按队里的人存(哪队打第几队是打的时候当场挑的)。
        卡名是自动矩阵在增幅回路页读到的, 还没读过就只写第几个; 选的时候知道卡名就存卡名, 换期以后对不上的打的时候用默认。
        奇点扩张按配队表打的最后多一项算力支援(按位置存, 选了弹窗挑献祭谁); 用不上时(疲劳不满、次数没了)照上面选的卡。"""
        sub = item.key[1]
        if is_auto(self.options, MODE_MATRIX):  # 全自动分析: 增幅也交给程序挑, 手选的留着, 换回按配队表又用上
            combo = ComboBox()
            combo.addItem('自动', None)
            combo.setToolTip('打的时候按这队的模态和伤害构成挑')
            combo.setEnabled(False)
            return combo
        if sub not in self._buff_titles:
            self._buff_titles[sub] = load_titles(sub)
        titles = self._buff_titles[sub]
        key = team_key(sub, item.candidate.members, item.entry.rover_form)
        combo = ComboBox()
        combo.addItem('默认', None)
        for position in range(1, BUFF_COUNT + 1):
            title = titles[position - 1] if position <= len(titles) else ''
            combo.addItem(f'{position} {title}' if title else f'第 {position} 个', title or position)
        stored = stored_choices(self.options).get(key)
        if isinstance(stored, int):
            index = stored
        elif stored:
            index = combo.findData(stored)
            if index < 0:  # 存的卡名这期没有(换期了): 照样列出来, 打的时候用默认
                combo.addItem(f'{stored}(这期没有)', stored)
                index = combo.count() - 1
        else:
            index = 0
        tip = '这队选哪张增幅回路; 默认: 用「自动矩阵」里设的第几个'
        if sub == MATRIX_SINGULARITY:
            offered = self.plan.aids.get(item.key) if self.plan is not None else None
            combo.setIconSize(QSize(AID_HEAD * 3 + TEAM_HEAD_GAP * 2, AID_HEAD))
            if offered:
                combo.addItem(team_icon(offered, None, screen_ratio(self), AID_HEAD), AID_TITLE, AID_CHOICE)
                index = combo.count() - 1
                tip = ('献祭' + '、'.join(member_zh(name) for name in offered)
                       + f', 这队伤害提升 {round((AID_GAIN - 1) * 100)}%\n再选一次「{AID_TITLE}」换人')
            else:
                combo.addItem(f'{AID_TITLE}…', AID_CHOICE)
                tip += f'\n{AID_TITLE}: 献祭三个限定五星, 这队伤害提升 {round((AID_GAIN - 1) * 100)}%, 每期 {AID_USES} 次'
        combo.setCurrentIndex(index)
        combo.settled = index  # 现在生效的那一项: 挑献祭的人时点了取消就退回它
        combo.setToolTip(tip)
        combo.currentIndexChanged.connect(lambda _index: self._on_buff_changed(item, key, combo))
        # 已经是算力支援的再点一次也要弹(换人), currentIndexChanged 不会发; 等下拉收起来再弹
        combo.activated.connect(lambda _index: combo.currentData() == AID_CHOICE and QTimer.singleShot(
            0, lambda: self._pick_aid(item, combo)))
        return combo

    def _on_buff_changed(self, item, key, combo):
        value = combo.currentData()
        if value == AID_CHOICE:
            return  # 挑了献祭谁才算(_pick_aid)
        self.options['matrix_buffs'] = with_choice(self.options, key, value)
        dropped = combo.itemData(combo.settled) == AID_CHOICE
        combo.settled = combo.currentIndex()
        if dropped:  # 不献祭了: 放回去的人要重新排
            self._drop_aid(slot_id(item.key))
            QTimer.singleShot(0, self._replan)

    def _pick_aid(self, item, combo):
        """「增幅」选了算力支援: 弹窗挑献祭谁。定了就把这队记成手选(献祭的人是给这队留的); 取消退回原来那项。"""
        plan = self.plan
        if plan is None or not isValid(combo) or self._row_for(item.key) is not item:
            return  # 弹之前表已经重建了
        picked = self._ask_aid(plan, item)
        if picked:
            self._pin_team(item.key)
            # 只留表上还在用的几队的, 换过队、删过队剩下的顺便清掉
            self._save_aids({slot_id(key): names for key, names in plan.aids.items()} | {slot_id(item.key): picked})
            self._replan()
        elif isValid(combo):
            combo.blockSignals(True)
            combo.setCurrentIndex(combo.settled)
            combo.blockSignals(False)

    def _ask_aid(self, plan, item):
        """弹窗挑这队献祭哪三个人; 取消、次数用完了返回 ()。"""
        others = [key for key in sorted(plan.aids) if key != item.key]
        if len(others) >= AID_USES:
            taken = '、'.join(str(key[2]) for key in others)
            show_toast(self.window(), f'{AID_TITLE}每期只能用 {AID_USES} 次, 第 {taken} 队已经选了', title='没改')
            return ()
        blocked, used = {}, {}
        for row in plan.picks:
            if row.key[1] != MATRIX_SINGULARITY:
                continue
            where = '这队自己要用' if row.key == item.key else f'第 {row.key[2]} 队手选了' if row.manual else ''
            for name in row.entry.members:
                if where:
                    blocked[name] = where
                else:
                    used[name] = f'第 {row.key[2]} 队'
        blocked |= {name: f'给第 {key[2]} 队献祭了' for key in others for name in plan.aids[key]}
        from src.coco.gui.MatrixAidDialog import AidPickDialog  # 那边引用本页的头像
        dialog = AidPickDialog(self, f'第 {item.key[2]} 队', self.book, self._roster().owned_classes(),
                               plan.aids.get(item.key, ()), blocked, used)
        try:
            return dialog.members if dialog.exec() else ()
        finally:
            dialog.deleteLater()

    def _save_aids(self, aids):
        self.options['matrix_aids'] = {slot: list(names) for slot, names in aids.items()}

    def _drop_aid(self, slot):
        aids = matrix_aids(self.options)
        if aids.pop(slot, None):
            self._save_aids(aids)

    def _token_combo(self, item):
        """海墟「信物」那格: 这队带哪个。「自动 · X」= 配队时挑的(按这队的伤害构成, 难的层先挑, 金色、紫色每个 2 次);
        名字照游戏里的全名, 金色是这期的名字(还不知道这期是哪三个就不列); 一种颜色一组, 中间隔开。
        选了的存名字, 次数先留给它; 存的这期没有了: 照样列出来, 打的时候按自动挑。"""
        slot = slot_id(item.key)
        combo = ComboBox()
        auto = item.token.name if item.token is not None else '不换'
        combo.addItem(f'自动 · {auto}', TOKEN_AUTO)
        tier = None
        tokens = token_catalog(self._wastes_cache()[0])
        for token in tokens:
            if token.tier == TOKEN_GOLD and not token.title:
                continue
            if token.tier != tier:
                combo.insertSeparator(combo.count())
                tier = token.tier
            combo.addItem(token.name, token.name)
            combo.setItemData(combo.count() - 1, token_tip(token), Qt.ItemDataRole.ToolTipRole)
        stored = wastes_token_picks(self.options).get(slot, TOKEN_AUTO)
        index = combo.findData(stored) if stored else 0
        if index < 0:  # 以前按位置存的金色(「黄金信物2」)、OCR 那样的半截名字: 按名字对
            found = find_token(stored, tokens)
            index = combo.findData(found.name) if found is not None else -1  # 这期还不知道名字的金色没列, 找不到
        if index < 0:
            combo.addItem(f'{pick_label(stored)}(这期没有)', stored)
            index = combo.count() - 1
        combo.setCurrentIndex(index)
        tip = [token_tip(item.token)] if item.token is not None else []
        combo.setToolTip('\n'.join(tip + ['金色、紫色一期每个只能用 2 次, 自动挑的时候难的层先用']))
        combo.currentIndexChanged.connect(lambda _index: self._on_token_changed(slot, combo.currentData()))
        combo.setEnabled(not is_auto(self.options, MODE_WASTES))  # 全自动分析: 信物也交给程序挑
        return combo

    def _on_token_changed(self, slot, value):
        picks = wastes_token_picks(self.options)
        if value:
            picks[slot] = value
        else:
            picks.pop(slot, None)
        self.options['wastes_tokens'] = picks
        # 别的层的次数跟着变, 整张表重排; 等这个下拉的信号走完再重建
        QTimer.singleShot(0, self._replan)

    def _pick_combo(self, item):
        """「用哪份轴」那格: 这队现在用哪份轴(没指定的写「自动」, 这队不止一份的写一共几份); 点开是这队的几份轴,
        选了马上重排。"""
        combo = PickCombo(lambda box, row=item: self._open_axis_picker(box, row))
        combo.setSizeAdjustPolicy(ComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(PICK_COMBO_CHARS)
        combo.setMaximumWidth(280)
        stored = self._manual_picks().get(slot_id(item.key))
        if not isinstance(item, TeamPick):
            combo.addItem('原代码 · 没排上队' if stored == NATIVE_PICK else '自动')
            combo.setToolTip('这格没排上队, 先在「队伍」那格挑人')
            return combo
        picked = item.candidate
        if stored == NATIVE_PICK:
            text = '原代码(不用轴)'
        elif stored:
            text = axis_text(picked.entry)
        else:
            text = f'自动 · {axis_text(picked.entry)}'
        combo.addItem(text)
        combo.set_tag(axis_tag(picked.entry, 0 if stored == NATIVE_PICK else len(self._team_axes(picked.entry, item.key))))
        combo.setToolTip(self._choice_tip(picked))
        return combo

    def _open_axis_picker(self, combo, item):
        plan = self.plan
        if plan is None or self._manual_blocked():
            return
        self.plan_table.setCurrentCell(plan.rows.index(item), AXIS_COLUMN)
        picked = item.candidate if isinstance(item, TeamPick) else None
        # 以前存的轴 id 不带标题: 换成排上的那份的 id, 下拉里才勾得上
        stored = current_axis_value(self._manual_picks().get(slot_id(item.key), PICK_AUTO), picked)
        axes = self._team_axes(picked.entry, item.key) if picked is not None else []
        upper = item.key[0] == MODE_WASTES and item.key[2] == WASTES_UPPER  # 海墟上半: 「自动」默认内置代码
        if upper:
            auto_detail = '上半默认用内置代码打这队' if picked is not None else '交回自动排: 上半默认挑内置代码的队'
        elif picked is None:
            auto_detail = '交回自动排: 按分数挑, 避开别的格子用掉的人和疲劳'
        elif axes:
            best = next((candidate for candidate in axes if not candidate.superseded), axes[0])  # 自动不挑有新版的
            auto_detail = f'这队自动用的那份(轮椅轴优先): {axis_text(best.entry)}'
        else:
            auto_detail = '这队没有现成的轴, 内置代码打'
        if picked is not None:
            native_detail = '这队不用轴, 内置角色逻辑打'
        else:
            native_detail = '内置角色逻辑打, 这格用谁程序挑, 避开别的格子用掉的人和疲劳' + (
                '(先挑内置标准队, 没有再按定位凑)' if self.generic_check.isChecked() else '(只挑内置标准队)')
        self.axis_picker.open_for(combo, item.key, item.slot, [self._pick_choice(candidate) for candidate in axes],
                                  stored, auto_detail, native_detail, screen_ratio(self))

    @staticmethod
    def _show_copied_row(table, row, item, ratio):
        """复写的层: 灰字, 不用打; 写清楚扣了谁多少疲劳。"""
        team = QTableWidgetItem(team_zh(item.members) if item.members else '没填')
        if item.members:
            team.setIcon(team_icon(item.members, None, ratio))
        fatigue = f'每人扣 {item.cost} 点疲劳' if item.members else ''
        notes = [part for part in (fatigue, item.note) if part]
        values = {SLOT_COLUMN: item.slot, TEAM_COLUMN: team, AXIS_COLUMN: '复写(不用打)',
                  HINT_COLUMN: ';  '.join(notes)}
        for column in range(len(PLAN_COLUMNS)):
            value = values.get(column, '')
            cell = value if isinstance(value, QTableWidgetItem) else QTableWidgetItem(value)
            cell.setForeground(theme.color('text_tertiary'))
            if column == HINT_COLUMN and notes:
                cell.setToolTip('\n'.join(notes))
            table.setItem(row, column, cell)

    def _toggle_excluded(self):
        visible = self.excluded_table.isHidden() and bool(self.plan and self.plan.excluded)
        self.excluded_table.setVisible(visible)
        count = len(self.plan.excluded) if self.plan else 0
        self.excluded_button.setText(f'收起排除项（{count}）' if visible else f'查看排除项（{count}）')
        self.excluded_button.set_icon('chevron-up' if visible else 'chevron-down')

    def _set_busy(self, busy, text=None):
        self.busy = busy
        self.refresh_button.setEnabled(not busy)
        self.download_button.setEnabled(not busy and not self.download_button.isHidden())
        if text:
            self._set_status(text)
        if not busy:
            self.catalog_stamp = None
            self._load_catalog()

    def _refresh_workshop(self):
        if self.busy:
            return
        self._set_busy(True, '正在拉工坊索引…')

        def done(count, error):
            self._set_busy(False)
            if error is not None:
                show_toast(self.window(), f'工坊连不上: {error}', title='刷新失败', tone='danger')
                return
            show_toast(self.window(), f'工坊里有 {count} 份队伍代码', title='刷新好了', tone='success')

        self._run_in_background(refresh_workshop_codes, done)

    def _download_needed(self):
        if self.busy or self.plan is None:
            return
        needed = [entry for entry in self.plan.entries_in_use() if code_status(entry) == CODE_DOWNLOAD]
        if not needed:
            return
        self._set_busy(True, f'正在下载 {len(needed)} 份轴到存档库…')

        def work():
            from concurrent.futures import ThreadPoolExecutor

            def _fetch(entry):
                try:
                    return entry, ensure_local_copy(entry), None
                except Exception as e:  # noqa: BLE001 一份失败不影响别的
                    return entry, None, e

            if len(needed) <= 1:
                results = [_fetch(entry) for entry in needed]
            else:
                with ThreadPoolExecutor(max_workers=min(4, len(needed)), thread_name_prefix='EndgameFetch') as pool:
                    results = list(pool.map(_fetch, needed))
            return results

        def done(results, error):
            self._set_busy(False)
            if error is not None:
                show_toast(self.window(), str(error), title='下载失败', tone='danger')
                return
            failed = [f'{entry.title}: {problem}' for entry, _copy, problem in results if problem is not None]
            ok_count = len(results) - len(failed)
            if failed:
                show_toast(self.window(), f'下好 {ok_count} 份, 失败 {len(failed)} 份:\n' + '\n'.join(failed),
                           title='下载', tone='warning', duration=0)
            else:
                show_toast(self.window(), f'下好 {ok_count} 份, 都放在存档库里, 正在生效的队伍代码没动',
                           title='下载好了', tone='success')

        self._run_in_background(work, done)
