import difflib
import json
import re
import threading
from functools import cmp_to_key
from pathlib import Path
from PySide6.QtCore import QCollator, QEvent, QLocale, QPointF, QRect, Qt, QSize, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import (
    QColor, QDesktopServices, QFont, QFontMetrics, QKeySequence, QPainter, QPalette, QShortcut, QTextCursor,
    QTextFormat,
)
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem,
    QPlainTextEdit, QSizePolicy, QSplitter, QStackedWidget, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
    QTextEdit, QVBoxLayout, QWidget,
)
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.icons import icon
from ok.ui.qt.kit.inputs import ComboBox
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.popover import Popover
from ok.ui.qt.kit.tabs import TabStrip
from ok.ui.qt.kit.theme import theme
from ok import Logger, og
from ok.ui.qt.tasks.EditTaskTab import CodeEditor
from ok.ui.qt.tasks.PythonHighlighter import PythonHighlighter
from ok.ui.qt.widget.CustomTab import CustomTab
from src.char.CharFactory import char_dict, request_char_reload
from src.char.CustomCharLoader import (
    TEAM_CODE_MODE_BUILTIN, TEAM_CODE_MODE_IMPORT, TEAM_CODE_STATE_NONE, changed_import_members,
    create_custom_team, team_runs_custom_code, delete_custom_team, drifted_team_members, export_custom_team,
    get_english_char_name, get_team_key, inspect_team_archive, list_custom_teams,
    normalize_custom_teams, normalize_team, read_builtin_char_code, read_team_char_code, read_team_manifest,
    save_team_code_as_import, switch_all_teams_code_mode, switch_team_code_mode, team_code_state,
    team_revision, team_version_lock, check_team_revision, read_folder_char_code,
)
from src.char.TeamDetails import (
    bump_version, guess_rover_form, load_export_drafts, parse_legacy_description, read_details,
    rover_form_element, save_export_draft,
)
from src.coco.team_variants import (
    activate_team_variant, delete_team_variant, import_active_team_variant, is_pending_variant,
    list_team_variants, list_variant_teams, store_team_variant, get_variant_folder,
)
from src.char.Workshop import (
    download_workshop_archive, fetch_all_workshop_teams, fetch_workshop_codes, fetch_workshop_source,
    workshop_team_url,
)
from src.char.WorkshopSource import upload_instructions_url
from src.coco.characters.portraits import character_portrait
from src.coco.gui.compact import compact_page
from src.team_storage import TeamChanged, replace_team_files
from ok.util.config import Config
from src.gui.team_code_details import (
    TranslatedDialog, ExportTeamDialog, ImportTeamDialog, TeamInfoDialog, TeamSelectionDialog,
    WorkshopSettingsDialog, MemberCard, confirmation_dialog, details_card_text, run_dialog,
    self_named, show_info_bar, team_display_order, team_head_pixmap, team_variant_label, format_workshop_local_time,
    resolve_editor_conflict, add_code_differences, translate_ui,
)
from src.gui.workshop_dialog import WorkshopBrowser, WORKSHOP_HEAD_SIZE, WORKSHOP_UNTAGGED


BASE_CHAR_URL = "https://raw.githubusercontent.com/ok-oldking/ok-wuthering-waves/refs/heads/master/src/char/BaseChar.py"
logger = Logger.get_logger(__name__)

# The team list marks each team with a haloed dot, and both switch buttons wear the
# color of the state they switch to, so the buttons double as the legend for the
# dots. Switching always moves a whole team, so a team is blue exactly when its
# members run imported code; a never imported team runs built in code and looks alike.
TEAM_CODE_STATE_COLORS = {
    # state: (light theme, dark theme)
    TEAM_CODE_MODE_IMPORT: ("#0F6CBD", "#479EF5"),
    TEAM_CODE_MODE_BUILTIN: ("#D13438", "#F1707B"),
}
STATE_DOT_SIZE = 14
STATE_DOT_CORE_SIZE = 8
STATE_DOT_HALO_ALPHA = 60
TEAM_CODE_STATE_ROLE = Qt.UserRole + 1
TEAM_ORDER_ROLE = Qt.UserRole + 2  # 三个类名, 主C在最前
TEAM_NAMES_ROLE = Qt.UserRole + 3  # 和上面一一对应的界面语言名字
TEAM_GROUP_START_ROLE = Qt.UserRole + 4  # 这一行换了主C(或进入仅保存分组), 上面画一条分隔线
TEAM_SAVED_ONLY_ROLE = Qt.UserRole + 5  # 仅在本地存档库存在、尚未激活的队伍

# 队伍列表一行的尺寸: 圆点 | 主C头像(大一号) 队友头像 x2 | 主C名 / 队友名
TEAM_ROW_HEIGHT = 44
TEAM_DIVIDER_HEIGHT = 9
TEAM_MAIN_HEAD_SIZE = 38
TEAM_MATE_HEAD_SIZE = 32
TEAM_HEAD_GAP = 3


def _state_colors(state):
    custom = state in (TEAM_CODE_MODE_IMPORT, "custom", "edited")
    return TEAM_CODE_STATE_COLORS[TEAM_CODE_MODE_IMPORT if custom else TEAM_CODE_MODE_BUILTIN]


def team_state_color(state):
    """Return the color of `state` in the current theme."""
    light, dark = _state_colors(state)
    return QColor(dark if theme.is_dark() else light)


def _pinyin_sort_name(name):
    # 系统的拼音排序把「长离」的长读成 zhang, 会排到最后去
    return name.replace("长", "常").replace("長", "常")


def team_list_rows(teams, name_of):
    """队伍列表的顺序: 同一个主C的队挨在一起, 主C按拼音(其他语言按字母)排, 组里再按队友排。

    返回 [(team, 三个类名, 三个显示名)], 主C在最前。name_of 把类名换成界面语言的名字。"""
    collator = QCollator(QLocale(QLocale.Chinese, QLocale.China))
    collator.setCaseSensitivity(Qt.CaseInsensitive)

    def compare(left, right):
        for left_name, right_name in zip(left[2], right[2]):
            result = collator.compare(_pinyin_sort_name(left_name), _pinyin_sort_name(right_name))
            if result:
                return result
        return (left[1] > right[1]) - (left[1] < right[1])

    rows = []
    for team in teams:
        order = team_display_order(team)
        rows.append((team, order, [name_of(class_name) for class_name in order]))
    return sorted(rows, key=cmp_to_key(compare))


def team_matches_search(query, class_names, names):
    """搜索框: 空格或逗号隔开的几个词都要能在这队的角色名里找到, 中英文名都认。"""
    text = "\n".join([*names, *class_names, *(get_english_char_name(name) for name in class_names)]).casefold()
    return all(word in text for word in re.split(r"[\s,，、]+", query.casefold()) if word)


class TeamListDelegate(QStyledItemDelegate):
    """队伍列表的一行: 代码状态圆点、三个头像、主C名(粗)和队友名(小灰字); 换主C的地方上面留一条分隔线。

    条目自己的文字还是「主C, 副C, 辅助」(队伍说明窗口和读屏用它), 这里不画出来。"""

    def sizeHint(self, option, index):
        divider = TEAM_DIVIDER_HEIGHT if index.data(TEAM_GROUP_START_ROLE) else 0
        return QSize(100, TEAM_ROW_HEIGHT + divider)

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        text_color = opt.palette.color(QPalette.Text)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        if index.data(TEAM_GROUP_START_ROLE):
            line = QColor(text_color)
            line.setAlpha(40)
            painter.fillRect(QRect(opt.rect.left() + 8, opt.rect.top() + TEAM_DIVIDER_HEIGHT // 2,
                                   opt.rect.width() - 16, 1), line)
            opt.rect.setTop(opt.rect.top() + TEAM_DIVIDER_HEIGHT)
        # 选中、悬停的底色照旧交给主题画
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        rect = opt.rect
        if opt.state & QStyle.State_Selected:
            # 主题的选中底色很淡, 深色下几乎看不出来, 再盖一层浅蓝
            selected = team_state_color(TEAM_CODE_MODE_IMPORT)
            selected.setAlpha(45)
            painter.setPen(Qt.NoPen)
            painter.setBrush(selected)
            painter.drawRoundedRect(rect.adjusted(2, 1, -2, -1), 6, 6)
        self._paint_dot(painter, rect, index.data(TEAM_CODE_STATE_ROLE), text_color)
        x = rect.left() + 13 + STATE_DOT_SIZE
        for position, class_name in enumerate(index.data(TEAM_ORDER_ROLE) or ()):
            size = TEAM_MATE_HEAD_SIZE if position else TEAM_MAIN_HEAD_SIZE
            painter.drawPixmap(QPointF(x, rect.top() + (rect.height() - size) / 2),
                               team_head_pixmap(class_name, size, widget=opt.widget))
            x += size + TEAM_HEAD_GAP
        self._paint_names(painter, opt, x + 6, text_color, index.data(TEAM_NAMES_ROLE) or (),
                          saved_only=bool(index.data(TEAM_SAVED_ONLY_ROLE)))
        painter.restore()

    @staticmethod
    def _paint_dot(painter, rect, state, text_color):
        # snap the core onto device pixels so it stays crisp at any scale factor
        ratio = painter.device().devicePixelRatioF()
        radius = STATE_DOT_CORE_SIZE / 2
        x = round((rect.left() + 7 + STATE_DOT_SIZE / 2 - radius) * ratio) / ratio + radius
        y = round((rect.top() + rect.height() / 2 - radius) * ratio) / ratio + radius
        if state is None:
            ring = QColor(text_color)
            ring.setAlpha(90)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(ring)
            painter.drawEllipse(QPointF(x, y), radius, radius)
            return
        color = team_state_color(state)
        halo = QColor(color)
        halo.setAlpha(STATE_DOT_HALO_ALPHA)
        painter.setPen(Qt.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(QPointF(x, y), STATE_DOT_SIZE / 2, STATE_DOT_SIZE / 2)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(x, y), radius, radius)

    @staticmethod
    def _paint_names(painter, opt, x, color, names, *, saved_only=False):
        """左栏拉窄了就截断, 全名看悬停提示。"""
        main_font = QFont(opt.font)
        main_font.setBold(True)
        mate_font = QFont(opt.font)
        if mate_font.pixelSize() > 0:
            mate_font.setPixelSize(max(10, mate_font.pixelSize() - 1))
        else:
            mate_font.setPointSizeF(max(7.0, mate_font.pointSizeF() - 0.75))
        mate_color = QColor(color)
        mate_color.setAlpha(160)
        mates = " · ".join(names[1:])
        if saved_only:
            mates = f"{mates} · {translate_ui('Saved')}" if mates else translate_ui("Saved")
        lines = [(names[0] if names else "", main_font, color), (mates, mate_font, mate_color)]
        heights = [QFontMetrics(font).height() for _text, font, _color in lines]
        width = max(0, opt.rect.right() - x - 4)
        y = opt.rect.top() + (opt.rect.height() - sum(heights)) // 2
        for (text, font, line_color), height in zip(lines, heights):
            painter.setFont(font)
            painter.setPen(line_color)
            painter.drawText(QRect(x, y, width, height), Qt.AlignLeft | Qt.AlignVCenter | Qt.TextSingleLine,
                             QFontMetrics(font).elidedText(text, Qt.ElideRight, width))
            y += height


TEAM_DOT_CUSTOM = "custom"
TEAM_DOT_EDITED = "edited"


def team_dot_state(team, state):
    """圆点按实际在跑的代码画: 导入的、或者直接写在队伍目录里和内置不一样的, 都算自定义(蓝);
    只有真在跑内置代码才红。state 仍是 team_code_state 的结果, 切换按钮照旧只认它。

    内置模式下的内置代码副本比现在的内置代码旧了也跑现在的内置代码, 照样红; 副本被手改过、跑的是改过的代码才蓝。"""
    if state == TEAM_CODE_MODE_IMPORT:
        return state
    if state == TEAM_CODE_MODE_BUILTIN:
        return TEAM_DOT_EDITED if team_runs_custom_code(team) else state
    return TEAM_DOT_CUSTOM if team_runs_custom_code(team) else state


def team_state_tooltip(state):
    if state == TEAM_DOT_CUSTOM:
        return translate_ui("Custom code is in effect without an imported copy")
    if state == TEAM_DOT_EDITED:
        return translate_ui("Edited code is in effect in built-in mode")
    if state == TEAM_CODE_MODE_IMPORT:
        return translate_ui("Imported code is in effect")
    if state == TEAM_CODE_MODE_BUILTIN:
        return translate_ui("Built in code is in effect")
    return translate_ui("Never imported code, skipped by Switch All")


class WorkshopDialog(WorkshopBrowser):
    def __init__(self, codes=None, team_name=None, parent=None, team=None):
        super().__init__(codes, team_name, parent, team, fetch_source=fetch_workshop_source)


class _TeamMenu(Popover):
    """Keep the actions inside the window, above the team list's bottom button."""

    def __init__(self, anchor):
        super().__init__(anchor)
        self.rows = QVBoxLayout(self)
        self.rows.setContentsMargins(7, 7, 7, 7)
        self.rows.setSpacing(4)
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(20)
        shadow.setOffset(0, 4)
        shadow.setColor(QColor(0, 0, 0, 42))
        self.setGraphicsEffect(shadow)
        anchor.clicked.connect(lambda: self.toggle(anchor))
        anchor.destroyed.connect(self.deleteLater)
        self.closed.connect(lambda: anchor.set_icon("chevron-up"))

    def action(self, text, callback, symbol=None, variant="subtle"):
        button = Button(text, icon=symbol, variant=variant, parent=self)
        button.setAccessibleName(text)
        button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        button.layout().setStretch(0, 0)  # Left-align the kit button's icon and label.
        button.layout().setSpacing(9)
        if variant == "danger":
            button.setStyleSheet("Button:!hover:!focus {background: transparent; border-color: transparent;}")
        button.clicked.connect(self.close_popover)
        button.clicked.connect(callback)
        self.rows.addWidget(button)
        return button

    def separator(self):
        line = QFrame(self)
        line.setObjectName("navSeparator")
        line.setFixedHeight(1)
        self.rows.addWidget(line)
        return line

    def popup(self, anchor, above=True, gap=5):
        self.setFixedWidth(max(anchor.width(), self.rows.minimumSize().width()))
        super().popup(anchor, above, gap)
        anchor.set_icon("chevron-down")

    def eventFilter(self, watched, event):
        if watched is self._anchor and event.type() in (QEvent.Hide, QEvent.Move, QEvent.Resize):
            self.close_popover()
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key_Up, Qt.Key_Down):
            actions = [w for w in self.findChildren(Button) if w.isVisible() and w.isEnabled()]
            current = self.focusWidget()
            offset = 1 if key == Qt.Key_Down else -1
            index = actions.index(current) if current in actions else (-1 if offset == 1 else 0)
            actions[(index + offset) % len(actions)].setFocus()
        elif key in (Qt.Key_Return, Qt.Key_Enter) and isinstance(self.focusWidget(), Button):
            self.focusWidget().click()
        else:
            super().keyPressEvent(event)


class _TeamHeader(QWidget):
    """Move the version selector and its action together when the editor narrows."""

    def __init__(self, portrait, member, versions, delete, info, ask, parent):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._compact = False
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(0, 0, 0, 0)
        self._row = QHBoxLayout()
        self._outer.addLayout(self._row)
        self._versions = QWidget(self)
        controls = QHBoxLayout(self._versions)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(6)
        controls.addWidget(versions, 1)
        controls.addWidget(delete)
        self._row.addWidget(portrait)
        self._row.addWidget(member)
        self._row.addWidget(self._versions, 1)
        self._row.addStretch(0)
        self._row.addWidget(info)
        self._row.addWidget(ask)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.width() < 550
        if compact != self._compact:
            self._compact = compact
            if compact:
                self._outer.addWidget(self._versions)
            else:
                self._row.insertWidget(2, self._versions, 1)


class VariantDeleteDialog(TranslatedDialog):
    def __init__(self, variants, parent):
        super().__init__(parent)
        self.set_dialog_title(self.tr("Delete Saved Versions"))
        self.body.addWidget(Label(self.tr("Select the saved versions to delete permanently."),
                                  'body', self.panel, word_wrap=True))
        self.version_list = QListWidget(self.panel)
        self.version_list.setMinimumHeight(200)
        for variant_id, manifest in variants:
            item = QListWidgetItem(team_variant_label(manifest))
            item.setData(Qt.UserRole, variant_id)
            item.setCheckState(Qt.Unchecked)
            item.setToolTip(str(manifest.get("description") or item.text()))
            self.version_list.addItem(item)
        self.body.addWidget(self.version_list)
        self.ok_button.setText(self.tr("Delete Selected"))
        self.ok_button.set_variant("danger")
        self.ok_button.setEnabled(False)
        self.version_list.itemChanged.connect(lambda: self.ok_button.setEnabled(bool(self.selected_ids())))

    def selected_ids(self):
        items = (self.version_list.item(row) for row in range(self.version_list.count()))
        return [item.data(Qt.UserRole) for item in items if item.checkState() == Qt.Checked]


class CharacterCodeTab(CustomTab):
    current_team_loaded = Signal(object)
    workshop_job_done = Signal(object, object, object)

    def __init__(self):
        super().__init__()
        self.current_team_loaded.connect(self._on_current_team_loaded)
        self.workshop_job_done.connect(self._finish_workshop_job, Qt.QueuedConnection)
        self.workshop_busy = False
        self._workshop_job = None
        self.workshop_dialog = None
        self.characters = self._unique_characters()
        self.char_by_name = {char_cls.__name__: char_cls for char_cls in self.characters}
        self.current_team = None
        self.current_char_cls = None
        self.current_team_row = -1
        self.current_member_index = -1
        self.clean_code = ""
        self._editor_revision = None
        self.loading_editor = False
        self.suppress_selection_guard = False
        self.current_code_state = TEAM_CODE_STATE_NONE
        self.show_char_feature_image = False
        self._default_char_tab = None
        self._diff_timer = QTimer(self)
        self._diff_timer.setSingleShot(True)
        self._diff_timer.setInterval(150)
        self._diff_timer.timeout.connect(self._highlight_changed_lines)

        self.sub_tabs = TabStrip('underline')
        self.sub_tabs.add_tab('teams', self.tr('Team Code'))
        self.sub_tabs.add_tab('defaults', self.tr('Default Character Code'))
        self.sub_tabs.set_current('teams')
        self.add_widget(self.sub_tabs)

        self.page_stack = QStackedWidget(self.view)
        teams_page = QWidget(self.page_stack)
        teams_layout = QVBoxLayout(teams_page)
        teams_layout.setContentsMargins(0, 4, 0, 0)

        splitter = QSplitter(Qt.Horizontal, teams_page)
        splitter.setChildrenCollapsible(False)
        left = QWidget(splitter)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 8, 0)
        compact_page(self)
        left_layout.setSpacing(8)
        heading = QHBoxLayout()
        heading.addWidget(Label(self.tr("Teams"), "subtitle"), 1)
        self.create_team_button = Button(self.tr("Create Team"), icon="plus", size="small")
        self.create_team_button.clicked.connect(self._create_team)
        heading.addWidget(self.create_team_button)
        left_layout.addLayout(heading)
        self.team_search = QLineEdit(left)
        self.team_search.setPlaceholderText(
            translate_ui("Search characters, e.g. {name}").format(name=self.tr(get_english_char_name("Mornye"))))
        self.team_search.setClearButtonEnabled(True)
        self.team_search.textChanged.connect(self._apply_team_filter)
        left_layout.addWidget(self.team_search)
        self.team_list = QListWidget(left)
        self.team_list.setMinimumWidth(222)
        self.team_list.setMaximumWidth(340)
        self.team_search.setMaximumWidth(self.team_list.maximumWidth())
        self.team_list.setItemDelegate(TeamListDelegate(self.team_list))
        self.team_list.currentRowChanged.connect(self._team_selected)
        left_layout.addWidget(self.team_list, 1)
        legend = Label(self.tr("● Blue: imported/custom active  ·  ● Red: built-in active"), "caption", left)
        legend.setWordWrap(True)
        left_layout.addWidget(legend)
        self.workshop_button = Button(self.tr("Workshop"), icon="layers", variant="tonal")
        self.workshop_button.clicked.connect(self._open_workshop)
        self.manage_button = Button(self.tr("Manage teams"), "chevron-up")
        self.manage_menu = _TeamMenu(self.manage_button)
        for button in (self.workshop_button, self.manage_button):
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            left_layout.addWidget(button)

        management = self.manage_menu.action
        self.import_team_button = management(self.tr("Import Team"), self._import_team, "folder")
        self.export_team_button = management(self.tr("Export Selected"), self._export_team, "export")
        self.export_current_button = None
        if (getattr(og, "app", None) and getattr(og.app, "config", {}).get("debug", False)
                and (Path.cwd() / ".git").is_dir()):
            self.export_current_button = management(self.tr("Export Current"), self._export_current_team, "export")
        self.manage_menu.separator()
        self.upload_team_button = management(self.tr("Upload Team"), self._open_upload_team, "github")
        self.workshop_settings_button = management(self.tr("Workshop Settings"), self._configure_workshop, "gear")
        self.switch_separator = self.manage_menu.separator()
        self.switch_all_button = management(translate_ui("Switch All to Built In Code"), self._switch_all_code_mode)
        self.switch_all_button.setToolTip(translate_ui("Switch every team between imported and built in code"))
        self.delete_separator = self.manage_menu.separator()
        self.delete_team_button = management(self.tr("Delete Team"), self._delete_team, "trash", "danger")

        right = QWidget(splitter)
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(8, 0, 0, 0)
        right_layout.setSpacing(8)
        self.char_image_label = QLabel()
        self.char_image_label.setFixedSize(40, 40)
        self.char_image_label.setAlignment(Qt.AlignCenter)
        self.member_combo = ComboBox(parent=right)
        self.member_combo.setAccessibleName(self.tr("Character Code"))
        self.member_combo.setSizeAdjustPolicy(ComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.member_combo.setMinimumWidth(108)
        self.member_combo.setMaximumWidth(180)
        self.member_combo.currentIndexChanged.connect(self._member_selected)
        self.team_info_button = Button(icon="info", size="small")
        self.team_info_button.setToolTip(self.tr("Team Info"))
        self.team_info_button.setAccessibleName(self.tr("Team Info"))
        self.team_info_button.clicked.connect(self._show_team_info)
        self.team_info_button.hide()
        self.ask_ai_button = Button(icon="chat", size="small")
        self.ask_ai_button.setToolTip(self.tr("Ask AI"))
        self.ask_ai_button.setAccessibleName(self.tr("Ask AI"))
        self.ask_ai_button.clicked.connect(self._copy_ask_ai_template)
        self.variant_combo = ComboBox(parent=right)
        self.variant_combo.setAccessibleName(translate_ui("Team versions"))
        self.variant_combo.setPlaceholderText(translate_ui("Team versions"))
        self.variant_combo.setSizeAdjustPolicy(ComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.variant_combo.setMinimumWidth(115)
        self.variant_combo.currentIndexChanged.connect(self._variant_selected)
        self.delete_variant_button = Button(translate_ui("Delete Saved Versions"), "trash", size="small")
        self.delete_variant_button.setAccessibleName(self.delete_variant_button.text())
        self.delete_variant_button.setToolTip("选择要删除的本地存档，保留当前生效的版本")
        self.delete_variant_button.clicked.connect(self._delete_variants)
        right_layout.addWidget(_TeamHeader(self.char_image_label, self.member_combo, self.variant_combo,
                                           self.delete_variant_button, self.team_info_button, self.ask_ai_button, right))

        editor_card = Card(right)
        editor_card_layout = QVBoxLayout(editor_card)
        editor_card_layout.setContentsMargins(6, 6, 6, 6)
        self.editor = CodeEditor(editor_card)
        self.editor.setMinimumHeight(260)
        self.editor.setLineWrapMode(QPlainTextEdit.NoWrap)
        font = self.editor.font()
        font.setFamily("Consolas")
        font.setPointSize(10)
        self.editor.setFont(font)
        self.highlighter = PythonHighlighter(self.editor.document())
        self.editor.textChanged.connect(self._editor_text_changed)
        save_shortcut = QShortcut(QKeySequence("Ctrl+S"), self.editor)
        save_shortcut.setContext(Qt.WidgetShortcut)
        save_shortcut.activated.connect(self._save_current)
        editor_card_layout.addWidget(self.editor, 1)
        right_layout.addWidget(editor_card, 1)

        bottom = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.reset_button = Button(self.tr("Reset to Built In"), icon="refresh")
        self.reset_button.clicked.connect(self._switch_code_mode)
        self.save_button = Button(self.tr("Save"), icon="check", variant="primary")
        self.save_button.clicked.connect(self._save_current)
        bottom.addWidget(self.status_label, 1)
        bottom.addWidget(self.reset_button)
        bottom.addWidget(self.save_button)
        right_layout.addLayout(bottom)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        teams_layout.addWidget(splitter, 1)
        self.page_stack.addWidget(teams_page)

        self._defaults_holder = QWidget(self.page_stack)
        self._defaults_layout = QVBoxLayout(self._defaults_holder)
        self._defaults_layout.setContentsMargins(0, 4, 0, 0)
        self.page_stack.addWidget(self._defaults_holder)
        self.add_widget(self.page_stack, stretch=1)
        self.sub_tabs.current_changed.connect(self._on_sub_tab_changed)

        self._saved_only = set()
        self._set_editor_enabled(False)
        normalize_custom_teams()
        self._refresh_team_list()
        theme.changed.connect(self._refresh_theme)

    def refresh_after_restore(self, paths):
        if not any("custom_teams" in path.parts or "custom_team_variants" in path.parts for path in paths):
            return
        if self._has_unsaved_changes():
            self.status_label.setText(self.tr("Team files changed on disk."))
            return
        self._refresh_team_list()

    def _on_sub_tab_changed(self, key):
        if key == 'defaults':
            if self._default_char_tab is None:
                from src.coco.gui.DefaultCharacterTab import DefaultCharacterTab
                self._default_char_tab = DefaultCharacterTab()
                self._default_char_tab.executor = self.executor
                self._defaults_layout.addWidget(self._default_char_tab)
            else:
                self._default_char_tab.executor = self.executor
            self.page_stack.setCurrentWidget(self._defaults_holder)
        else:
            self.page_stack.setCurrentIndex(0)

    def _team_row(self, team):
        """队伍在列表里的行号, 没有就是 -1。列表按主C分组排, 和 list_custom_teams 的顺序对不上。"""
        for row in range(self.team_list.count() if team else 0):
            if normalize_team(self.team_list.item(row).data(Qt.UserRole)) == team:
                return row
        return -1

    def _apply_team_filter(self, *_args):
        """按搜索框藏掉对不上的队, 分隔线按剩下的重画; 正在编辑的队伍不受影响。"""
        query = self.team_search.text()
        previous_group = None
        for row in range(self.team_list.count()):
            item = self.team_list.item(row)
            order = item.data(TEAM_ORDER_ROLE) or ()
            names = item.data(TEAM_NAMES_ROLE) or ()
            matched = team_matches_search(query, order, names)
            item.setHidden(not matched)
            if matched:
                saved_only = bool(item.data(TEAM_SAVED_ONLY_ROLE))
                group = (saved_only, order[0] if order else "")
                item.setData(TEAM_GROUP_START_ROLE, previous_group not in (None, group))
                previous_group = group
        # 有没有分隔线行高不一样, 要重新排一遍
        self.team_list.scheduleDelayedItemsLayout()
        current = self.team_list.currentItem()
        if current is not None and not current.isHidden():
            self.team_list.scrollToItem(current)
        else:
            self.team_list.scrollToTop()

    _filter_team_list = _apply_team_filter

    def _refresh_theme(self):
        self.team_list.viewport().update()
        self._update_switch_all_button()
        self._update_code_mode_button()
        if self.current_char_cls is not None:
            self._highlight_changed_lines()

    @property
    def name(self):
        return self.tr("Character Code")

    @property
    def icon(self):
        return icon("code")

    def _unique_characters(self):
        return sorted({info["cls"] for info in char_dict.values()},
                      key=lambda cls: get_english_char_name(cls).casefold())

    def _refresh_team_list(self, selected_team=None):
        selected_team = normalize_team(selected_team) if selected_team else self.current_team
        teams = list_custom_teams()
        states = {team: team_code_state(team) for team in teams}
        name_of = lambda name: self.tr(get_english_char_name(name))
        self.team_list.blockSignals(True)
        self.team_list.clear()
        for team, order, names in team_list_rows(teams, name_of):
            item = QListWidgetItem(", ".join(names))
            item.setData(Qt.UserRole, list(team))
            item.setData(TEAM_ORDER_ROLE, order)
            item.setData(TEAM_NAMES_ROLE, names)
            item.setData(TEAM_SAVED_ONLY_ROLE, False)
            self._mark_team_state(item, states[team])
            self.team_list.addItem(item)
        self._append_saved_teams(teams)
        selected_row = self._team_row(selected_team)
        if selected_row >= 0:
            # 刚新建、导入的队伍被搜索词挡住时把搜索清掉, 不然看着像没成功
            if selected_team != self.current_team and self.team_list.item(selected_row).isHidden():
                self.team_search.clear()
        elif self.team_list.count():
            visible = [row for row in range(self.team_list.count()) if not self.team_list.item(row).isHidden()]
            if not visible:
                self.team_search.clear()
            selected_row = visible[0] if visible else 0
        self.team_list.blockSignals(False)
        if selected_row >= 0:
            self.team_list.setCurrentRow(selected_row)
        else:
            self.current_team = None
            self.current_char_cls = None
            self.current_team_row = -1
            self.current_member_index = -1
            self.member_combo.clear()
            self._set_editor_enabled(False)
            self._update_team_info_button()
            self._update_char_image()
            self._refresh_variants()
        self._update_switch_all_button(states)
        self._update_code_mode_button()

    def _append_saved_teams(self, live=None):
        # Append inactive teams without touching the currently edited document or its undo history.
        present = {tuple(self.team_list.item(i).data(Qt.UserRole)) for i in range(self.team_list.count())}
        self._saved_only = set(list_variant_teams()) - set(live if live is not None else list_custom_teams())
        name_of = lambda name: self.tr(get_english_char_name(name))
        for team, order, names in team_list_rows(self._saved_only - present, name_of):
            label = ", ".join(names)
            item = QListWidgetItem(f"{label} · {self.tr('Saved')}")
            item.setData(Qt.UserRole, list(team))
            item.setData(TEAM_ORDER_ROLE, order)
            item.setData(TEAM_NAMES_ROLE, names)
            item.setData(TEAM_SAVED_ONLY_ROLE, True)
            item.setToolTip(item.text())
            self.team_list.addItem(item)
        self._apply_team_filter()

    @staticmethod
    def _mark_team_state(item, state):
        state = team_dot_state(item.data(Qt.UserRole), state)
        item.setData(TEAM_CODE_STATE_ROLE, state)
        item.setToolTip(f"{item.text()}\n{team_state_tooltip(state)}")

    def _refresh_team_state_marker(self):
        """Patch the marker of the current row after a single team switch.

        Rebuilding the whole list would drop the scroll position and re-run
        every team on disk, while this only re-reads the states once."""
        teams = list_custom_teams()
        states = {team: team_code_state(team) for team in teams}
        team = self.current_team
        row = self._team_row(team) if team in states else -1
        if row >= 0:
            item = self.team_list.item(row)
            if item is not None:
                self._mark_team_state(item, states[team])
        self._update_switch_all_button(states)

    def _team_selected(self, row):
        if self.suppress_selection_guard:
            return
        if not self._guard_unsaved_changes():
            self.suppress_selection_guard = True
            self.team_list.setCurrentRow(self.current_team_row)
            self.suppress_selection_guard = False
            return
        item = self.team_list.item(row)
        if item is None:
            return
        team = normalize_team(item.data(Qt.UserRole))
        selected_member = self.current_char_cls.__name__ if team == self.current_team and self.current_char_cls else None
        self.current_team = team
        self.current_team_row = row
        self.member_combo.blockSignals(True)
        self.member_combo.clear()
        if team in self._saved_only:
            self.member_combo.blockSignals(False)
            self.current_char_cls = None
            self.current_member_index = -1
            self.clean_code = ""
            self._set_editor_enabled(False)
            self.status_label.setText(translate_ui("Team versions"))
            self.team_info_button.hide()
            self._update_char_image()
            self._refresh_variants()
            return
        for class_name in team_display_order(team):
            self.member_combo.addItem(self.tr(get_english_char_name(class_name)), userData=class_name)
        member_index = max(self.member_combo.findData(selected_member), 0)
        self.member_combo.setCurrentIndex(member_index)
        self.member_combo.blockSignals(False)
        self._set_editor_enabled(True)
        self._member_selected(member_index)
        self._refresh_variants()

    def _refresh_variants(self):
        team = self.current_team
        variants = []
        self.variant_combo.blockSignals(True)
        self.variant_combo.clear()
        if team is not None:
            label = team_variant_label(read_team_manifest(team))
            self.variant_combo.addItem(translate_ui("Team versions") if team in self._saved_only
                                       else translate_ui("Active: {version}").format(version=label))
            try:
                variants = list_team_variants(team, include_pending=True)
            except OSError as error:
                logger.warning(f"Cannot list saved versions for {team}: {error}")
        for variant_id, manifest in variants:
            label = team_variant_label(manifest)
            if is_pending_variant(variant_id):
                label = self.tr("Pending activation") + " · " + label
            self.variant_combo.addItem(label, userData=variant_id)
            self.variant_combo.setItemData(self.variant_combo.count() - 1, label, Qt.ToolTipRole)
        self.variant_combo.setCurrentIndex(0 if team is not None else -1)
        self.variant_combo.blockSignals(False)
        self.variant_combo.setToolTip(self.variant_combo.currentText() or translate_ui("Team versions"))
        self.variant_combo.setEnabled(bool(variants))
        self.delete_variant_button.setEnabled(bool(variants))
        self.delete_variant_button.setVisible(bool(variants))

    def _variant_selected(self, index):
        if index <= 0 or self.current_team is None:
            return
        team = self.current_team
        variant_id = self.variant_combo.itemData(index)
        label = self.variant_combo.itemText(index)
        self._activate_variant(team, variant_id, label, confirm=is_pending_variant(variant_id))

    def _activate_variant(self, team, variant_id, label, *, confirm):
        try:
            with team_version_lock:
                folder = get_variant_folder(team, variant_id)
                expected = team_revision(team)
                candidate = team_revision(team, folder)
                if confirm:
                    codes = {name: read_folder_char_code(folder, team, name) for name in team}
                    current = {name: read_team_char_code(team, name) for name in team}
            if confirm:
                dialog = confirmation_dialog(self.tr("Activate this saved version?"), label, self.window())
                add_code_differences(dialog, current, codes)
                if not run_dialog(dialog):
                    self._refresh_variants()
                    return
        except (ValueError, OSError) as error:
            self._refresh_variants()
            show_info_bar(self.window(), str(error), title=self.tr("Error"), error=True)
            return
        editor_before = self._editor_revision
        if not self._settle_unsaved_changes(defer_discard=True):
            self._refresh_variants()
            return
        first = team in self._saved_only
        try:
            if team == self.current_team and self._editor_revision != editor_before:
                expected = self._editor_revision
            activate_team_variant(team, variant_id, expected_revision=expected, expected_variant=candidate)
            self.clean_code = self.editor.toPlainText()
            self._refresh_team_list(team)
            self._reload_live_team_code(team)
        except Exception as error:
            self._refresh_variants()
            show_info_bar(self.window(), str(error), title=self.tr("Error"), error=True)
            return
        message = (self.tr("Team imported.") if first else
                   translate_ui("Activated {version}. The previous version was saved.").format(version=label))
        show_info_bar(self.window(), message, title=self.tr("Success"))
        return True

    def _delete_variants(self):
        team = self.current_team
        if team is None:
            return
        try:
            variants = list_team_variants(team, include_pending=True)
            if not variants:
                return
            dialog = VariantDeleteDialog(variants, self.window())
            try:
                if not dialog.exec():
                    return
                selected = dialog.selected_ids()
            finally:
                dialog.deleteLater()
            for variant_id in selected:
                delete_team_variant(team, variant_id)
        except OSError as error:
            show_info_bar(self.window(), str(error), title=self.tr("Error"), error=True)
        else:
            show_info_bar(self.window(), translate_ui("{count} versions deleted.").format(count=len(selected)),
                          title=self.tr("Success"))
        if team in self._saved_only and not list_team_variants(team, include_pending=True):
            self._refresh_team_list()
        else:
            self._refresh_variants()

    def _update_team_info_button(self):
        """The author's description belongs to the imported code, so it hides while built in code
        is in effect; a team created here has none. Teams imported before code modes existed
        never got imported copies and still show it."""
        visible = self.current_team is not None and self.current_code_state != TEAM_CODE_MODE_BUILTIN
        if visible:
            visible = bool(str(read_team_manifest(self.current_team).get("description") or "").strip())
        self.team_info_button.setVisible(visible)

    def _show_team_info(self):
        item = self.team_list.currentItem()
        if self.current_team is None or item is None:
            return
        from src.coco.endgame.axis_catalog import manifest_details
        manifest = read_team_manifest(self.current_team)
        try:
            # 新版导出窗口出来之前导入的队伍 team.json 里没有配置, 工坊里同一份(名称+作者+版本)补过的照样显示卡片
            details = manifest_details(self.current_team, manifest)
        except Exception as e:  # noqa: BLE001 找不到就显示原说明
            logger.warning(f"team info details lookup failed: {e}")
            details = None
        run_dialog(TeamInfoDialog(manifest, item.text(), self.window(), details=details))

    def _member_selected(self, index):
        if index < 0 or self.current_team is None or self.suppress_selection_guard:
            return
        if not self._guard_unsaved_changes():
            self.suppress_selection_guard = True
            self.member_combo.setCurrentIndex(self.current_member_index)
            self.suppress_selection_guard = False
            return
        self.current_char_cls = self.char_by_name.get(self.member_combo.itemData(index))
        self.current_member_index = index
        self._load_editor_code()
        self._update_char_image()
        self._update_code_mode_button()

    def _set_editor_enabled(self, enabled):
        self.editor.setReadOnly(not enabled)
        self.delete_separator.setVisible(enabled)
        self.delete_team_button.setVisible(enabled)
        self.export_team_button.setVisible(enabled)
        for widget in (self.member_combo, self.delete_team_button,
                       self.export_team_button, self.ask_ai_button, self.reset_button, self.save_button):
            widget.setEnabled(enabled)
        if not enabled:
            self.loading_editor = True
            self.editor.clear()
            self.clean_code = ""
            self.loading_editor = False
            self.status_label.setText(self.tr("Create or import a team to edit character code."))
            self.reset_button.setText(self.tr("Reset to Built In"))
            self._set_switch_icon(self.reset_button, TEAM_CODE_MODE_BUILTIN)

    def _load_editor_code(self):
        if self.current_team is None or self.current_char_cls is None:
            return
        with team_version_lock:
            self._editor_revision = team_revision(self.current_team)
            code = read_team_char_code(self.current_team, self.current_char_cls)
        self.loading_editor = True
        self.editor.setPlainText(code)
        self.clean_code = code
        self.loading_editor = False
        self.status_label.setText("")
        self._highlight_changed_lines()

    def _editor_text_changed(self):
        if self.loading_editor:
            return
        self._diff_timer.start()
        self.status_label.setText(self.tr("Unsaved changes") if self._has_unsaved_changes() else "")
        self._update_reset_enabled()

    def _has_unsaved_changes(self):
        return self.current_team is not None and self.editor.toPlainText() != self.clean_code

    def _confirm_discard_changes(self):
        box = confirmation_dialog(self.tr("Unsaved Changes"), self.tr("Discard unsaved character code changes?"), self.window())
        return bool(run_dialog(box))

    def _guard_unsaved_changes(self):
        """Ask before unsaved code gets dropped and return whether to go on.

        Discarding puts the saved code back into the editor right away, so the
        reloads that follow do not ask a second time."""
        if not self._has_unsaved_changes():
            return True
        if not self._confirm_discard_changes():
            return False
        self._load_editor_code()
        return True

    def _create_team(self):
        defaults = self._detected_team()
        if len(defaults) != 3:
            defaults = self.characters[:3]
        dialog = TeamSelectionDialog(self.characters, defaults, self.window())
        try:
            if not dialog.exec():
                return
            team = normalize_team(dialog.selected_names())
        finally:
            dialog.deleteLater()
        try:
            create_custom_team(team)
            self._reload_live_team_code(team)
            self._refresh_team_list(team)
            show_info_bar(self.window(), self.tr("Team created."), title=self.tr("Success"))
        except Exception as e:
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)

    def _delete_team(self):
        if self.current_team is None:
            return
        team = self.current_team
        display_team = team_display_order(team)
        team_name = ", ".join(self.tr(get_english_char_name(name)) for name in display_team)
        message = self.tr("Permanently delete the team {team}?").format(team=team_name)
        if self.variant_combo.count() > 1:
            message += "\n\n" + translate_ui("Saved versions will be available when you add this team again.")
        box = confirmation_dialog(self.tr("Delete Team"), message, self.window())
        if not run_dialog(box):
            return
        try:
            delete_custom_team(team)
            self._reload_live_team_code(team)
            self.current_team = None
            self.current_char_cls = None
            self._refresh_team_list()
            show_info_bar(self.window(), self.tr("Team deleted."), title=self.tr("Success"))
        except Exception as e:
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)

    def _detected_team(self):
        if self.executor is None:
            return []
        tasks = list(getattr(self.executor, "onetime_tasks", [])) + list(getattr(self.executor, "trigger_tasks", []))
        for task in tasks:
            chars = getattr(task, "chars", None)
            if not chars or len(chars) != 3 or any(char is None for char in chars):
                continue
            classes = []
            for char in chars:
                info = char_dict.get(getattr(char, "char_name", None))
                if info is None:
                    break
                classes.append(info["cls"])
            if len(classes) == 3 and len(set(classes)) == 3:
                return classes
        return []

    def _resolve_conflict(self):
        name = self.current_char_cls.__name__
        draft = self.editor.toPlainText()
        current = read_team_char_code(self.current_team, self.current_char_cls)
        choice = resolve_editor_conflict(self.window(), name, current, draft)
        if choice == "reload":
            self._load_editor_code()
            self._refresh_variants()
            self._update_code_mode_button()
        elif choice == "draft":
            filename, _ = QFileDialog.getSaveFileName(
                self.window(), self.tr("Save draft as…"), name + "-draft.py", "Python (*.py)")
            if not filename:
                return
            path = Path(filename).resolve()
            root = Path(Config.config_folder).resolve()
            if any(path.is_relative_to(root / name) for name in ("custom_teams", "custom_team_variants")):
                raise TeamChanged(self.tr("Team files changed on disk."))
            with replace_team_files({path: draft.encode("utf-8")}):
                pass
            self.status_label.setText(self.tr("The draft was saved separately. The active team was not changed."))

    def _save_current(self):
        """Save the editor and return whether it was written.

        Saving always makes the whole team's current code its imported code: a
        never imported team gets its first imported code, and a team running
        built in code first confirms replacing the imported code it keeps."""
        if self.current_team is None or self.current_char_cls is None:
            return False
        team = self.current_team
        code = self.editor.toPlainText()
        codes = {self.current_char_cls.__name__: code}
        try:
            check_team_revision(team, self._editor_revision)
            state = team_code_state(team)
            if state == TEAM_CODE_MODE_BUILTIN and not self._confirm_replace_import(team, codes):
                return False
            with team_version_lock:
                save_team_code_as_import(team, codes, expected_revision=self._editor_revision)
                self._editor_revision = team_revision(team)
            pending = self._reload_live_team_code(team)
            self.clean_code = code
            self.status_label.setText(self.tr("Team character code saved."))
            message = self.tr("Team character code saved.")
            if pending:
                message += " " + self._reload_notice()
            if state == TEAM_CODE_STATE_NONE:
                message += " " + translate_ui("The whole team's current code is now its imported code.")
            show_info_bar(self.window(), message, title=self.tr("Success"))
            self.logger.info(f"已将角色 {self.current_char_cls.__name__} 的代码保存为队伍 {team} 的导入代码")
        except TeamChanged:
            try:
                self._resolve_conflict()
            except (OSError, ValueError) as error:
                show_info_bar(self.window(), str(error), title=self.tr("Error"), error=True)
            return False
        except Exception as e:
            self.logger.error(f"保存队伍角色代码失败：{e}")
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)
            return False
        self._update_code_mode_button()
        self._refresh_team_state_marker()
        return True

    def _confirm_replace_import(self, team, codes):
        changed = changed_import_members(team, codes)
        if not changed:
            return True
        names = ", ".join(self.tr(get_english_char_name(name)) for name in changed)
        box = confirmation_dialog(
            translate_ui("Replace Imported Code"),
            translate_ui("This team runs built in code. Saving makes the whole team's current code its imported code "
                         "and replaces the imported code of: {names}").format(names=names),
            self.window(),
        )
        box.ok_button.setText(self.tr("Save"))
        box.cancel_button.setText(translate_ui("Cancel"))
        return bool(run_dialog(box))

    @staticmethod
    def _switch_all_target(states):
        """Return (target, switchable teams). Only teams owning imported code can
        switch, and they decide which way the global button points."""
        switchable = [team for team, state in states.items() if state != TEAM_CODE_STATE_NONE]
        if switchable and all(states[team] == TEAM_CODE_MODE_IMPORT for team in switchable):
            return TEAM_CODE_MODE_BUILTIN, switchable
        return TEAM_CODE_MODE_IMPORT, switchable

    @staticmethod
    def _set_switch_icon(button, target_mode):
        """Color a switch button like the dot of the state it switches to, which
        turns the two buttons into the legend for the team list dots."""
        light, dark = _state_colors(target_mode)
        button.setIcon(icon("refresh", QColor(dark if theme.is_dark() else light)))

    def _update_switch_all_button(self, states=None):
        if states is None:
            states = {team: team_code_state(team) for team in list_custom_teams()}
        target, switchable = self._switch_all_target(states)
        self._set_switch_icon(self.switch_all_button, target)
        self.switch_all_button.setText(
            translate_ui("Switch All to Built In Code") if target == TEAM_CODE_MODE_BUILTIN
            else translate_ui("Switch All to Imported Code"))
        self.switch_all_button.setAccessibleName(self.switch_all_button.text())
        self.switch_all_button.setEnabled(bool(switchable))
        self.switch_all_button.setVisible(bool(switchable))
        self.switch_separator.setVisible(bool(switchable))

    def _update_code_mode_button(self):
        if self.current_team is None or self.current_char_cls is None:
            return
        state = team_code_state(self.current_team)
        self.current_code_state = state
        if state == TEAM_CODE_MODE_IMPORT:
            target = TEAM_CODE_MODE_BUILTIN
            self.reset_button.setText(translate_ui("Switch to Built In Code"))
        elif state == TEAM_CODE_MODE_BUILTIN:
            target = TEAM_CODE_MODE_IMPORT
            self.reset_button.setText(translate_ui("Switch to Imported Code"))
        else:
            target = TEAM_CODE_MODE_BUILTIN
            self.reset_button.setText(translate_ui("Reset to Built In"))
        self._set_switch_icon(self.reset_button, target)
        self._update_reset_enabled()
        self._update_team_info_button()

    def _update_reset_enabled(self):
        """A never imported team has nothing to switch; its button only resets the
        editor, which is pointless while the editor already holds the built in code."""
        if self.current_team is None or self.current_char_cls is None:
            return
        enabled = True
        if self.current_code_state == TEAM_CODE_STATE_NONE:
            enabled = self.editor.toPlainText() != read_builtin_char_code(self.current_char_cls)
        self.reset_button.setEnabled(enabled)

    def _settle_unsaved_changes(self, *, defer_discard=False):
        """Let the user save or drop unsaved editor code before a switch rewrites it.
        Returns whether the switch may go on."""
        if not self._has_unsaved_changes():
            return True
        action = self._confirm_switch_changes()
        if action == "save":
            return self._save_current()
        if action == "discard":
            if not defer_discard:
                self._load_editor_code()
            return True
        return False

    def _switch_all_code_mode(self):
        if not self._settle_unsaved_changes():
            return
        states = {team: team_code_state(team) for team in list_custom_teams()}
        target, switchable = self._switch_all_target(states)
        if not switchable:
            show_info_bar(self.window(), translate_ui("No team has imported code to switch."),
                          title=self.tr("Team"))
            return
        content = (translate_ui("Switch all teams to built in code?")
                   if target == TEAM_CODE_MODE_BUILTIN
                   else translate_ui("Switch all teams to imported code?"))
        box = confirmation_dialog(translate_ui("Switch All Team Code"), content, self.window())
        box.ok_button.setText(translate_ui("Switch"))
        box.cancel_button.setText(translate_ui("Cancel"))
        if not run_dialog(box):
            return
        try:
            summary = switch_all_teams_code_mode(target)
        except Exception as e:
            self.logger.error(f"批量切换队伍代码模式失败：{e}")
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)
            return
        target_text = translate_ui("built in code") if target == TEAM_CODE_MODE_BUILTIN else translate_ui("imported code")
        for team in summary["switched"]:
            self._reload_live_team_code(team)
        self._refresh_team_list()
        if self.current_team is not None and self.current_char_cls is not None:
            self._load_editor_code()
        self.logger.info(f"已批量将队伍代码模式切换为 {target}，成功 {len(summary['switched'])} 队，"
                         f"有本地修改 {len(summary['drifted'])} 队，失败 {len(summary['failed'])} 队")
        parts = [translate_ui("Switched {count} teams to {target}.").format(
            count=len(summary["switched"]), target=target_text)]
        skipped = len(states) - len(switchable)
        if skipped:
            parts.append(translate_ui("Skipped {count} teams that never imported code.").format(count=skipped))
        if summary["drifted"]:
            parts.append(translate_ui(
                "Skipped {count} teams whose current code is not kept as imported code, switch them one by one."
            ).format(count=len(summary["drifted"])))
        if summary["failed"]:
            parts.append(translate_ui("Failed {count} teams.").format(count=len(summary["failed"])))
            title = translate_ui("Partially Completed") if summary["switched"] else self.tr("Error")
        else:
            title = self.tr("Success")
        show_info_bar(self.window(), " ".join(parts), title=title, error=bool(summary["failed"]))

    def _switch_code_mode(self):
        if self.current_team is None or self.current_char_cls is None:
            return
        team = self.current_team
        state = team_code_state(team)
        if state == TEAM_CODE_STATE_NONE:
            self._reset_to_builtin_code()
            return
        target = TEAM_CODE_MODE_BUILTIN if state == TEAM_CODE_MODE_IMPORT else TEAM_CODE_MODE_IMPORT
        if not self._settle_unsaved_changes():
            return
        # saving from built in code lands the team on imported code already
        if team_code_state(team) == target:
            return
        target_text = translate_ui("built in code") if target == TEAM_CODE_MODE_BUILTIN else translate_ui("imported code")
        expected = team_revision(team)
        drifted = drifted_team_members(team)
        keep_drifted = False
        if drifted:
            names = ", ".join(self.tr(get_english_char_name(name)) for name in drifted)
            action = self._confirm_switch_changes(
                translate_ui("Switch Character Code"),
                translate_ui("The current code of {names} is neither the built in nor the imported code of this team "
                             "and is lost when switching.").format(names=names),
                translate_ui("Keep as Imported Code and Switch"),
            )
            if action == "cancel":
                return
            keep_drifted = action == "save"
        else:
            content = (translate_ui("Switch the whole team to built in code?")
                       if target == TEAM_CODE_MODE_BUILTIN
                       else translate_ui("Switch the whole team to imported code?"))
            box = confirmation_dialog(translate_ui("Switch Character Code"), content, self.window())
            box.ok_button.setText(translate_ui("Switch"))
            box.cancel_button.setText(translate_ui("Cancel"))
            if not run_dialog(box):
                return
        try:
            switch_team_code_mode(team, target, keep_drifted=keep_drifted, expected_revision=expected)
            pending = self._reload_live_team_code(team)
            message = translate_ui("Switched to {target}.").format(target=target_text)
            if pending:
                message += " " + self._reload_notice()
            show_info_bar(self.window(), message, title=self.tr("Success"))
            self.logger.info(f"已将角色代码切换为 {target} 模式，队伍 {team}")
        except Exception as e:
            self.logger.error(f"切换队伍角色代码模式失败：{e}")
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)
        self._load_editor_code()
        self._update_code_mode_button()
        self._refresh_team_state_marker()

    def _confirm_switch_changes(self, title=None, content=None, save_text=None):
        box = confirmation_dialog(
            title or translate_ui("Unsaved Changes"),
            content or translate_ui("Save the current character code changes before switching?"),
            self.window(),
        )
        box.ok_button.setText(save_text or translate_ui("Save and Switch"))
        box.cancel_button.setText(translate_ui("Cancel"))
        discard_button = box.add_button("discard", translate_ui("Discard and Switch"))
        buttons = [box.ok_button, discard_button, box.cancel_button]
        # Size the panel for all three translated action labels.
        text_width = max(box.title_label.sizeHint().width(), box.message_label.sizeHint().width()) + 48
        button_width = max(button.sizeHint().width() for button in buttons) * len(buttons) + 96
        box._width = max(440, text_width, button_width)
        box.panel.setFixedWidth(box._width)
        try:
            if box.exec():
                return "save"
            return "discard" if box.choice == "discard" else "cancel"
        finally:
            box.deleteLater()

    def _reset_to_builtin_code(self):
        """Put the built in code of the current character into the editor. Nothing
        is written; saving it afterwards works like saving any other edit."""
        if self.current_char_cls is None:
            return
        box = confirmation_dialog(
            translate_ui("Reset Character Code"),
            translate_ui("Reset this character to built in code for this team?"),
            self.window())
        if not run_dialog(box):
            return
        self.editor.setPlainText(read_builtin_char_code(self.current_char_cls))

    def _export_team(self):
        if self.current_team is None:
            return
        self._export_team_codes(self.current_team)

    def _export_current_team(self):
        if self.executor is None:
            self._on_current_team_loaded(None)
            return
        tasks = list(getattr(self.executor, "onetime_tasks", [])) + list(getattr(self.executor, "trigger_tasks", []))
        task = next((item for item in tasks if callable(getattr(item, "load_chars", None))), None)
        if task is None:
            self._on_current_team_loaded(None)
            return
        self.export_current_button.setEnabled(False)
        try:
            job = self.executor.submit(lambda: self._load_current_team(task), name="detect current team")
            job.future.add_done_callback(self.current_team_loaded.emit)
        except Exception as e:
            self.export_current_button.setEnabled(True)
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)

    @staticmethod
    def _load_current_team(task):
        if task.next_frame() is None or not task.load_chars():
            return None
        chars = getattr(task, "chars", ())
        if len(chars) != 3 or any(char is None for char in chars):
            return None
        classes = [char_dict.get(getattr(char, "char_name", None), {}).get("cls") for char in chars]
        if None in classes or len(set(classes)) != 3:
            return None
        return normalize_team(classes)

    def _on_current_team_loaded(self, future):
        if self.export_current_button is not None:
            self.export_current_button.setEnabled(True)
        try:
            team = future.result() if future is not None else None
        except Exception as e:
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)
            return
        if not team:
            show_info_bar(self.window(), self.tr("No current team detected."), title=self.tr("Error"), error=True)
            return
        self._export_team_codes(team, allow_builtin=True)

    def _export_team_codes(self, team, allow_builtin=False):
        if team == self.current_team and self._has_unsaved_changes():
            show_info_bar(self.window(), self.tr("Save changes before exporting."), title=self.tr("Error"), error=True)
            return
        default_name = "_".join(get_english_char_name(name).replace(" ", "_") for name in team)
        dialog = ExportTeamDialog(team, self._export_prefill(team, default_name), self.window())
        try:
            if not dialog.exec():
                return
            values = dialog.values()
        finally:
            dialog.deleteLater()
        destination = QFileDialog.getExistingDirectory(self.window(), self.tr("Choose Export Folder"))
        if not destination:
            return
        try:
            path = export_custom_team(team, destination, **values, allow_builtin=allow_builtin)
            show_info_bar(self.window(), self.tr("Team exported to {path}").format(path=path), title=self.tr("Success"))
        except Exception as e:
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)
            return
        try:
            save_export_draft(get_team_key(team), values)
        except Exception as e:  # noqa: BLE001 记不下来只是下次不预填
            logger.warning(f"save team export draft failed: {e}")

    def _export_prefill(self, team, default_name):  # noqa: C901
        """导出窗口预填: 上次导出这队填的 > 本地 team.json 的配置 > 工坊里同一份代码(名称+作者+版本)的配置
        > 从它的旧说明里认 > 空的。

        作者记全局上次填的; 版本号在上一版上加 0.0.1; 命座没认出来的从自动打本的角色库补, 漂泊者形态按队友猜。
        """
        class_names = list(normalize_team(team))
        drafts = load_export_drafts()
        prefill = {"name": default_name, "author": str(drafts.get("author") or ""), "version": "1.0.0"}
        details = None
        draft = (drafts.get("teams") or {}).get(get_team_key(class_names))
        if isinstance(draft, dict):
            details = read_details({"details": draft.get("details")}, class_names)
            if details is not None:
                prefill["name"] = str(draft.get("name") or default_name)
                prefill["version"] = bump_version(draft.get("version")) or "1.0.0"
        if details is None:
            try:
                manifest = read_team_manifest(class_names)
            except Exception as e:  # noqa: BLE001
                logger.debug(f"export prefill read manifest failed: {e}")
                manifest = {}
            description = str(manifest.get("description") or "")
            try:
                from src.coco.endgame.axis_catalog import manifest_details
                details = manifest_details(class_names, manifest)
            except Exception as e:  # noqa: BLE001 找不到就从旧说明里认
                logger.debug(f"export prefill workshop details failed: {e}")
                details = read_details(manifest, class_names)
            if details is None and description.strip():
                details = parse_legacy_description(description, class_names)
                if not details.get("slot_known"):
                    # 旧说明没写号位: 先按 主C→副C→辅助 摆, 作者自己调
                    by_name = {member["char"]: member for member in details["members"]}
                    details["members"] = [by_name[name] for name in team_display_order(class_names)]
            if details is not None:
                prefill["name"] = self_named(manifest.get("name"), class_names) or default_name
                prefill["version"] = bump_version(manifest.get("version")) or "1.0.0"
                prefill["author"] = prefill["author"] or str(manifest.get("author") or "")
        if details is None:
            details = {"members": [{"char": name} for name in team_display_order(class_names)]}
        details = json.loads(json.dumps(details, ensure_ascii=False))
        try:
            from src.coco.endgame.roster import load_roster
            roster = load_roster()
        except Exception as e:  # noqa: BLE001 没有角色库就不补
            logger.debug(f"export prefill roster failed: {e}")
            roster = None
        for member in details.get("members") or []:
            if member.get("char") == "Rover" and not member.get("form"):
                member["form"] = guess_rover_form(class_names)
            if member.get("chain") is None and roster is not None:
                form = rover_form_element(member.get("form")) if member.get("char") == "Rover" else None
                chain = roster.chain(member.get("char"), form)
                if chain is not None:
                    member["chain"] = chain
        prefill["details"] = details
        return prefill

    def _import_team(self):
        archive_path, _filter = QFileDialog.getOpenFileName(
            self.window(), self.tr("Import Team"), "", self.tr("Zip files (*.zip)"))
        if not archive_path:
            return
        self._preview_and_import_archive(archive_path)

    def _configure_workshop(self):
        dialog = WorkshopSettingsDialog(self.window())
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _set_workshop_busy(self, busy):
        self.workshop_busy = busy
        self.workshop_button.setEnabled(not busy)
        self.workshop_settings_button.setEnabled(not busy)
        self.workshop_button.setText(translate_ui("Loading Workshop…") if busy else self.tr("Workshop"))

    def _run_workshop_job(self, work, done):
        self._workshop_job = done
        self._set_workshop_busy(True)
        complete = self.workshop_job_done

        def runner():
            try:
                result, error = work(), None
            except Exception as exc:
                result, error = None, exc
            try:
                complete.emit(done, result, error)
            except RuntimeError:
                # The tab can be destroyed while a download is in flight.
                pass

        threading.Thread(target=runner, name="character-workshop", daemon=True).start()

    @Slot(object, object, object)
    def _finish_workshop_job(self, done, result, error):
        if self._workshop_job is not done:
            return
        self._workshop_job = None
        self._set_workshop_busy(False)
        done(result, error)

    def _open_workshop(self):
        self.open_workshop_for_team(self.current_team)

    def open_workshop_for_team(self, team):
        if self.workshop_dialog is not None or self.workshop_busy:
            return
        if team is not None and (len(team) != 3 or not all(team) or len(set(team)) != 3):
            team = None
        previous_focus = QApplication.focusWidget()
        dialog = WorkshopDialog(parent=self.window(), team=team)
        self.workshop_dialog = dialog
        dialog.import_requested.connect(lambda code: self._import_workshop_code(code, dialog))
        dialog.save_requested.connect(lambda code: self._import_workshop_code(code, dialog, save_only=True))
        dialog.batch_requested.connect(lambda: self._fetch_team_variants(dialog))
        dialog.local_button.clicked.connect(lambda: self._activate_local_copy(dialog))
        try:
            dialog.exec()
        finally:
            self.workshop_dialog = None
            self._workshop_job = None
            self._set_workshop_busy(False)
            dialog.deleteLater()
            if previous_focus is not None and previous_focus.isVisible():
                previous_focus.setFocus()

    def _activate_local_copy(self, dialog):
        local = dialog.local_copy(dialog.selected_code())
        if local and local[2] and local[0] != "Local changes":
            _, team, variant_id, manifest = local
            if self._activate_variant(team, variant_id, team_variant_label(manifest), confirm=True):
                dialog.accept()

    def _import_workshop_code(self, code, dialog, *, save_only=False):
        if self.workshop_busy or not code:
            return
        dialog.set_download_pending(True)

        def done(info, error):
            if dialog is not self.workshop_dialog:
                return
            dialog.set_download_pending(False)
            if error is not None:
                show_info_bar(dialog, translate_ui(str(error)), title=self.tr("Workshop Error"), error=True)
                return
            if save_only:
                self._store_downloads(dialog, [(code, info)], [])
            elif self._confirm_and_import(info):
                dialog.accept()

        self._run_workshop_job(lambda: download_workshop_archive(code), done)

    def _fetch_team_variants(self, dialog):
        if self.workshop_busy or not dialog.team or not dialog.batch_codes():
            return
        team, candidates = dialog.team, dialog.batch_codes()
        dialog.set_download_pending(True)

        def work():
            from concurrent.futures import ThreadPoolExecutor

            def fetch(code):
                try:
                    info = download_workshop_archive(code)
                    if normalize_team(info["team"]) != team:
                        raise ValueError(translate_ui("The archive is for a different team."))
                    return code, info
                except Exception as error:
                    logger.warning(f"Cannot download workshop version {code.get('filename')}: {error}")
                    return code, None

            with ThreadPoolExecutor(max_workers=min(4, len(candidates)), thread_name_prefix="WorkshopFetch") as pool:
                return list(pool.map(fetch, candidates))

        def done(result, error):
            if dialog is not self.workshop_dialog:
                return
            dialog.set_download_pending(False)
            if error is not None:
                show_info_bar(dialog, str(error), title=self.tr("Workshop Error"), error=True)
                return
            downloaded = [(code, info) for code, info in result if info is not None]
            failed = [self._package_label(code) for code, info in result if info is None]
            self._store_downloads(dialog, downloaded, failed)

        self._run_workshop_job(work, done)

    @staticmethod
    def _package_label(code):
        return f"{code.get('source', 'coco')} · {code.get('filename') or code.get('title') or code.get('name')}"

    def _store_downloads(self, dialog, downloaded, failed):
        added, saved = 0, []
        for code, info in downloaded:
            try:
                added += int(store_team_variant(info))
                saved.append(code)
            except (OSError, ValueError) as error:
                logger.warning(f"Cannot save workshop version {code.get('filename')}: {error}")
                failed.append(self._package_label(code))
        if saved:
            dialog.refresh_local()
            self._append_saved_teams()
            if self.current_team is None and self.team_list.count():
                self.team_list.setCurrentRow(0)
            self._refresh_variants()
        message = translate_ui("Added {added} versions. {existing} already saved.").format(
            added=added, existing=len(saved)-added)
        if failed:
            message += " " + translate_ui("{count} downloads failed: {names}").format(
                count=len(failed), names=", ".join(failed[:3]))
        show_info_bar(dialog, message, title=translate_ui("Team versions"), error=bool(failed) and not saved)

    def _preview_and_import_archive(self, archive_path, expected_team=None):
        try:
            info = inspect_team_archive(archive_path)
            if expected_team is not None and normalize_team(info["team"]) != normalize_team(expected_team):
                raise ValueError(self.tr("The archive is for a different team."))
        except Exception as e:
            box = confirmation_dialog(translate_ui("Invalid Team Archive"), str(e), self.window())
            box.ok_button.setText(translate_ui("Close"))
            box.cancel_button.hide()
            run_dialog(box)
            return False
        return self._confirm_and_import(info)

    def _confirm_and_import(self, info):
        translated_team = ", ".join(
            self.tr(get_english_char_name(name)) for name in team_display_order(info["team"])
        )
        team = normalize_team(info["team"])
        try:
            with team_version_lock:
                expected = team_revision(team)
                current = {name: read_team_char_code(team, name) for name in team}
        except (OSError, ValueError) as error:
            show_info_bar(self.window(), str(error), title=self.tr("Error"), error=True)
            return False
        editor_before = self._editor_revision
        dialog = ImportTeamDialog(info["manifest"], translated_team, self.window())
        add_code_differences(dialog, current, info["codes"])
        try:
            accepted = dialog.exec()
        finally:
            dialog.deleteLater()
        if not accepted or not self._settle_unsaved_changes(defer_discard=True):
            return False
        try:
            if team == self.current_team and self._editor_revision != editor_before:
                expected = self._editor_revision
            stashed = import_active_team_variant(info, expected_revision=expected)
            self.clean_code = self.editor.toPlainText()  # Discard only after a successful replacement.
            self._refresh_team_list(info["team"])
            pending = self._reload_live_team_code(info["team"])
            message = self.tr("Team imported.")
            if pending:
                message += " " + self._reload_notice()
            if stashed:
                message += " " + translate_ui("The previous version was saved.")
            show_info_bar(self.window(), message, title=self.tr("Success"))
            return True
        except Exception as e:
            show_info_bar(self.window(), str(e), title=self.tr("Error"), error=True)
            return False

    def _reload_live_team_code(self, team):
        return request_char_reload(self.executor, team)

    def _reload_notice(self):
        return self.tr("Changes apply before the next action in regular combat and from the next fight in endgame.")

    def _highlight_changed_lines(self):
        if self.current_char_cls is None:
            self.editor.setExtraSelections([])
            return
        builtin_lines = read_builtin_char_code(self.current_char_cls).splitlines()
        current_lines = self.editor.toPlainText().splitlines()
        changed_lines = set()
        for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, builtin_lines, current_lines).get_opcodes():
            if tag != "equal":
                changed_lines.update(range(j1, max(j2, j1 + 1)))
        selections = []
        highlight = QColor(255, 215, 90, 48) if theme.is_dark() else QColor(255, 230, 130, 90)
        for line in sorted(changed_lines):
            block = self.editor.document().findBlockByNumber(line)
            if block.isValid():
                selection = QTextEdit.ExtraSelection()
                selection.cursor = QTextCursor(block)
                selection.format.setBackground(highlight)
                selection.format.setProperty(QTextFormat.FullWidthSelection, True)
                selections.append(selection)
        self.editor.setExtraSelections(selections)

    def _copy_ask_ai_template(self):
        if self.current_char_cls is None:
            return
        class_name = self.current_char_cls.__name__
        template = f'''```python\n{self.editor.toPlainText()}\n```\n\n{self.tr("I want to implement:")}\n\n{self.tr("Please modify the full {class_name} character automation code above.").format(class_name=class_name)}\n\n{self.tr("Return only the complete modified Python code for the whole file, not a patch and not an explanation.")}\n{self.tr("Keep the class name as {class_name}. Preserve imports that are still needed.").format(class_name=class_name)}\n\n{self.tr("Use this BaseChar reference while reasoning about helper methods, task APIs, state, switching, cooldowns, and combat flow:")}\n{BASE_CHAR_URL}\n'''
        QApplication.clipboard().setText(template)
        show_info_bar(self.window(), self.tr("Ask AI template copied. Paste it into an AI chatbot."), title=self.tr("Copied"))

    def _open_upload_team(self):
        QDesktopServices.openUrl(QUrl(upload_instructions_url()))

    def _update_char_image(self):
        self.char_image_label.clear()
        if not self.show_char_feature_image or self.current_char_cls is None:
            return
        pixmap = character_portrait(self.current_char_cls.__name__)
        if not pixmap.isNull():
            ratio = self.devicePixelRatioF()
            size = round(self.char_image_label.width() * ratio)
            pixmap = pixmap.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            pixmap.setDevicePixelRatio(ratio)
            self.char_image_label.setPixmap(pixmap)

    def showEvent(self, event):
        super().showEvent(event)
        if not self.show_char_feature_image:
            self.show_char_feature_image = True
        self._update_char_image()
