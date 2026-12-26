import difflib
import json
import re
import threading
from datetime import datetime
from html import escape
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QSize, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import (
    QColor, QDesktopServices, QFont, QFontMetricsF, QIcon, QKeySequence, QPainter, QShortcut, QTextCursor, QTextFormat,
    QTextLayout,
)
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QAbstractItemView, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu, QPlainTextEdit, QSizePolicy, QSplitter,
    QStackedWidget, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableWidget, QTableWidgetItem, QTextEdit,
    QVBoxLayout, QWidget, QWidgetAction,
)
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import show_toast
from ok.ui.qt.kit.icons import icon
from ok.ui.qt.kit.inputs import ComboBox
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.tabs import TabStrip
from ok.ui.qt.kit.theme import theme

from ok import Logger, og
from ok.ui.qt.tasks.EditTaskTab import CodeEditor
from ok.ui.qt.tasks.PythonHighlighter import PythonHighlighter
from ok.ui.qt.widget.CustomTab import CustomTab
from src.char.BaseChar import CharType
from src.gui.team_details_i18n import TEAM_DETAILS_TRANSLATIONS
from src.char.CharFactory import char_dict, request_char_reload
from src.char.CustomCharLoader import (
    TEAM_CODE_MODE_BUILTIN, TEAM_CODE_MODE_IMPORT, TEAM_CODE_STATE_NONE,
    TEAM_IMPORT_SUFFIX, changed_import_members, code_digest, create_custom_team, team_runs_custom_code,
    delete_custom_team, drifted_team_members, get_custom_team_folder,
    export_custom_team, get_english_char_name, get_team_key,
    inspect_team_archive, keep_drifted_code_as_import, list_custom_teams,
    normalize_custom_teams,
    normalize_team, read_builtin_char_code, read_team_char_code, read_team_manifest,
    save_team_code_as_import, switch_all_teams_code_mode, switch_team_code_mode, team_code_state,
)
from src.char.TeamDetails import (
    MAX_CHAIN, MAX_REFINE, MAX_WEAPON_NAME, ROVER_FORM_TEXT, ROVER_FORMS, SCENE_GENERAL, SCENE_TEXT, SCENES,
    WEAPON_ANY, WEAPON_OTHER, WEAPON_SIGNATURE, DetailsError, bump_version, card_html, clean_details,
    compose_description, guess_rover_form, has_signature, load_export_drafts, parse_legacy_description,
    read_details, rover_form_element, save_export_draft,
)
from src.coco.team_variants import (
    activate_team_variant, delete_team_variant, import_active_team_variant, is_pending_variant, list_team_variants,
    get_variant_folder, list_variant_teams, store_team_variant,
)
from src.char.Workshop import (
    download_workshop_archive, fetch_all_workshop_teams, fetch_workshop_codes, matches_workshop_team,
    fetch_workshop_source, group_workshop_codes, workshop_code_members, workshop_sources, workshop_team_members,
    workshop_team_url,
)
from src.char.WorkshopSource import load_settings, save_settings, upload_instructions_url, workshop_title
from src.coco.characters.portraits import character_portrait
from src.coco.gui.compact import compact_page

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
TEAM_PORTRAITS_ROLE = Qt.UserRole + 2
TEAM_PORTRAIT_SIZE = 23
TEAM_PORTRAIT_GAP = 3


def _state_colors(state):
    custom = state in (TEAM_CODE_MODE_IMPORT, "custom", "edited")
    return TEAM_CODE_STATE_COLORS[TEAM_CODE_MODE_IMPORT if custom else TEAM_CODE_MODE_BUILTIN]


def team_state_color(state):
    """Return the color of `state` in the current theme."""
    light, dark = _state_colors(state)
    return QColor(dark if theme.is_dark() else light)


def _text_middle_y(option, text_rect):
    """Y of the middle of a full height glyph, laid out the way QCommonStyle lays out a
    single line of item text: the line box is centered with integer math."""
    layout = QTextLayout(option.text, option.font)
    layout.beginLayout()
    line = layout.createLine()
    layout.endLayout()
    top = text_rect.y() + int((text_rect.height() - int(line.height())) / 2)
    glyph = QFontMetricsF(option.font).tightBoundingRect("中")
    return top + line.ascent() + glyph.center().y()


class TeamListDelegate(QStyledItemDelegate):
    """Paint the portraits and align the code state dot with the team name.

    An icon would be centered on the row, while the text lands up to two pixels lower
    depending on the font and the scale factor, so the dot is painted here instead.
    """

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if index.data(TEAM_CODE_STATE_ROLE) is not None:
            portraits = index.data(TEAM_PORTRAITS_ROLE) or []
            width = len(portraits) * (TEAM_PORTRAIT_SIZE + TEAM_PORTRAIT_GAP) + STATE_DOT_SIZE
            option.features |= QStyleOptionViewItem.HasDecoration
            option.decorationSize = QSize(width, TEAM_PORTRAIT_SIZE if portraits else STATE_DOT_SIZE)

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        super().paint(painter, option, index)
        state = index.data(TEAM_CODE_STATE_ROLE)
        if state is None:
            return
        self.initStyleOption(opt, index)
        style = opt.widget.style() if opt.widget else QApplication.style()
        icon_rect = style.subElementRect(QStyle.SE_ItemViewItemDecoration, opt, opt.widget)
        text_rect = style.subElementRect(QStyle.SE_ItemViewItemText, opt, opt.widget)
        portraits = index.data(TEAM_PORTRAITS_ROLE) or []
        painter.save()
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        for slot, portrait in enumerate(portraits):
            if portrait.isNull():
                continue
            scale = TEAM_PORTRAIT_SIZE / max(portrait.width(), portrait.height())
            width, height = portrait.width() * scale, portrait.height() * scale
            x = icon_rect.x() + slot * (TEAM_PORTRAIT_SIZE + TEAM_PORTRAIT_GAP)
            rect = QRectF(x + (TEAM_PORTRAIT_SIZE - width) / 2,
                          icon_rect.center().y() - height / 2, width, height)
            painter.drawPixmap(rect, portrait, QRectF(portrait.rect()))
        # snap the core onto device pixels so it stays crisp at any scale factor
        ratio = painter.device().devicePixelRatioF()
        radius = STATE_DOT_CORE_SIZE / 2
        dot_center = icon_rect.x() + icon_rect.width() - STATE_DOT_SIZE / 2
        x = round((dot_center - radius) * ratio) / ratio + radius
        y = round((_text_middle_y(opt, text_rect) - radius) * ratio) / ratio + radius
        color = team_state_color(state)
        halo = QColor(color)
        halo.setAlpha(STATE_DOT_HALO_ALPHA)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(QPointF(x, y), STATE_DOT_SIZE / 2, STATE_DOT_SIZE / 2)
        painter.setBrush(color)
        painter.drawEllipse(QPointF(x, y), radius, radius)
        painter.restore()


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


def translate_ui(message):
    from ok import og
    locale_str = ""
    if og.app:
        # Check current language/locale
        if hasattr(og.app, "locale") and og.app.locale:
            locale_str = og.app.locale.name() if hasattr(og.app.locale, "name") else str(og.app.locale)
        elif hasattr(og.app, "config") and og.app.config:
            locale_str = str(og.app.config.get("locale", "") or og.app.config.get("language", ""))

        translated = og.app.tr(message)
        if translated and translated != message:
            return translated

    # Fallback dictionaries for all officially supported locales in ok-ww:
    # zh_CN (Simplified Chinese), zh_TW (Traditional Chinese), ja_JP (Japanese), ko_KR (Korean), es_ES (Spanish)
    _locale_fallbacks = {
        "zh_CN": {
            "Search by team, character, author or description...": "搜索队伍、角色、作者或描述...",
            "All Characters": "全部角色",
            "Character:": "角色:",
            "{count} configurations": "{count} 个配置",
            "No shared code matches the search criteria.": "未找到符合搜索条件的配置。",
            "Team Workshop": "队伍创意工坊",
            "{team_name} - Team Workshop": "{team_name} - 队伍工坊",
            "Configuration Details": "配置详情",
            "Team": "队伍",
            "Description": "描述",
            "Author": "作者",
            "Version": "版本",
            "Modified": "修改时间",
            "Action": "操作",
            "Import": "导入",
            "Close": "关闭",
            "Switch to Built In Code": "切换为内置代码",
            "Switch to Imported Code": "切换为导入代码",
            "Switch Character Code": "切换角色代码",
            "Switch the whole team to built in code?": "将整个队伍切换为内置代码？",
            "Switch the whole team to imported code?": "将整个队伍切换为导入代码？",
            "Switch": "切换",
            "Switched to {target}.": "已切换为{target}。",
            "Switched to {target} and reloaded for the matching team.": "已切换为{target}，并已为匹配的队伍重新加载。",
            "built in code": "内置代码",
            "imported code": "导入代码",
            "Save and Switch": "保存并切换",
            "Discard and Switch": "不保存并切换",
            "Save the current character code changes before switching?": "切换前是否保存当前角色代码的更改？",
            "Switch All to Built In Code": "切换全部队伍角色为内置代码",
            "Switch All to Imported Code": "切换全部队伍角色为导入代码",
            "Switch All Team Code": "切换所有队伍代码",
            "Switch all teams to built in code?": "将所有队伍切换为内置代码？",
            "Switch all teams to imported code?": "将所有队伍切换为导入代码？",
            "No team has imported code to switch.": "没有已导入代码的队伍可切换。",
            "Switched {count} teams to {target}.": "已将 {count} 个队伍切换为{target}。",
            "Skipped {count} teams that never imported code.": "已跳过 {count} 个未导入代码的队伍。",
            "Failed {count} teams.": "{count} 个队伍切换失败。",
            "Switch every team between imported and built in code": "在所有队伍的导入代码与内置代码之间一键切换",
            "Imported code is in effect": "生效代码：导入代码",
            "Custom code is in effect without an imported copy": "正在使用自定义代码，尚无导入副本",
            "Edited code is in effect in built-in mode": "正在使用内置模式下手动修改的代码",
            "Built in code is in effect": "生效代码：内置代码",
            "Never imported code, skipped by Switch All": "未导入过代码，切换全部时会跳过",
            "Reset this character to built in code for this team?": "将此角色在此队伍中重置为内置代码？",
            "The whole team's current code is now its imported code.": "整个队伍的当前代码已成为导入代码。",
            "Replace Imported Code": "替换导入代码",
            "This team runs built in code. Saving makes the whole team's current code its imported code and replaces the imported code of: {names}": "该队伍当前使用内置代码。保存后，整个队伍的当前代码将成为导入代码，并替换以下角色的导入代码：{names}",
            "The current code of {names} is neither the built in nor the imported code of this team and is lost when switching.": "{names} 的当前代码既不是该队伍的内置代码，也不是导入代码，切换后将丢失。",
            "Keep as Imported Code and Switch": "保存为导入代码并切换",
            "Skipped {count} teams whose current code is not kept as imported code, switch them one by one.": "已跳过 {count} 个当前代码未保存为导入代码的队伍，请逐个切换。",
            "Partially Completed": "部分完成",
            "Team versions": "队伍存档",
            "Active: {version}": "生效中 · {version}",
            "Download Team": "下载同队",
            "Only selected team ({count})": "只看当前队伍（{count}）",
            "Delete Saved Versions": "删除存档",
            "Delete Selected": "删除勾选项",
            "Select the saved versions to delete permanently.": "请选择要永久删除的存档。",
            "Current code": "当前代码",
            "Loading Workshop…": "正在连接工坊…",
            "Downloading…": "正在下载…",
            "The workshop has no code for this team.": "工坊暂无这支队伍的代码。",
            "Added {added} versions. {existing} already saved.": "已新增 {added} 份存档，已有 {existing} 份。",
            "{count} downloads failed: {names}": "{count} 份下载失败：{names}",
            "{count} versions deleted.": "已删除 {count} 份存档。",
            "Activated {version}. The previous version was saved.": "已切换至「{version}」，原版本已存档。",
            "The previous version was saved.": "原版本已存档。",
            "Saved versions will be available when you add this team again.": "重新添加此队伍后，可以使用已保存的存档。",
        },
        "zh_TW": {
            "Search by team, character, author or description...": "搜尋隊伍、角色、作者或說明...",
            "All Characters": "全部角色",
            "Character:": "角色:",
            "{count} configurations": "{count} 個設定",
            "No shared code matches the search criteria.": "未找到符合搜尋條件的設定。",
            "Team Workshop": "隊伍工作坊",
            "{team_name} - Team Workshop": "{team_name} - 隊伍工作坊",
            "Configuration Details": "設定詳情",
            "Team": "隊伍",
            "Description": "說明",
            "Author": "作者",
            "Version": "版本",
            "Modified": "修改時間",
            "Action": "操作",
            "Import": "匯入",
            "Close": "關閉",
            "Switch to Built In Code": "切換為內建程式碼",
            "Switch to Imported Code": "切換為匯入程式碼",
            "Switch Character Code": "切換角色程式碼",
            "Switch the whole team to built in code?": "將整個隊伍切換為內建程式碼？",
            "Switch the whole team to imported code?": "將整個隊伍切換為匯入程式碼？",
            "Switch": "切換",
            "Switched to {target}.": "已切換為{target}。",
            "Switched to {target} and reloaded for the matching team.": "已切換為{target}，並已為相符的隊伍重新載入。",
            "built in code": "內建程式碼",
            "imported code": "匯入程式碼",
            "Save and Switch": "儲存並切換",
            "Discard and Switch": "不儲存並切換",
            "Save the current character code changes before switching?": "切換前是否儲存目前角色程式碼的變更？",
            "Switch All to Built In Code": "切換全部隊伍角色為內建程式碼",
            "Switch All to Imported Code": "切換全部隊伍角色為匯入程式碼",
            "Switch All Team Code": "切換所有隊伍程式碼",
            "Switch all teams to built in code?": "將所有隊伍切換為內建程式碼？",
            "Switch all teams to imported code?": "將所有隊伍切換為匯入程式碼？",
            "No team has imported code to switch.": "沒有已匯入程式碼的隊伍可切換。",
            "Switched {count} teams to {target}.": "已將 {count} 個隊伍切換為{target}。",
            "Skipped {count} teams that never imported code.": "已跳過 {count} 個未匯入程式碼的隊伍。",
            "Failed {count} teams.": "{count} 個隊伍切換失敗。",
            "Switch every team between imported and built in code": "在所有隊伍的匯入程式碼與內建程式碼之間一鍵切換",
            "Imported code is in effect": "生效程式碼：匯入程式碼",
            "Custom code is in effect without an imported copy": "正在使用自訂程式碼，尚無匯入副本",
            "Edited code is in effect in built-in mode": "正在使用內建模式下手動修改的程式碼",
            "Built in code is in effect": "生效程式碼：內建程式碼",
            "Never imported code, skipped by Switch All": "未匯入過程式碼，切換全部時會跳過",
            "Reset this character to built in code for this team?": "將此角色在此隊伍中重設為內建程式碼？",
            "The whole team's current code is now its imported code.": "整個隊伍的目前程式碼已成為匯入程式碼。",
            "Replace Imported Code": "取代匯入程式碼",
            "This team runs built in code. Saving makes the whole team's current code its imported code and replaces the imported code of: {names}": "該隊伍目前使用內建程式碼。儲存後，整個隊伍的目前程式碼將成為匯入程式碼，並取代以下角色的匯入程式碼：{names}",
            "The current code of {names} is neither the built in nor the imported code of this team and is lost when switching.": "{names} 的目前程式碼既不是該隊伍的內建程式碼，也不是匯入程式碼，切換後將遺失。",
            "Keep as Imported Code and Switch": "儲存為匯入程式碼並切換",
            "Skipped {count} teams whose current code is not kept as imported code, switch them one by one.": "已跳過 {count} 個目前程式碼未儲存為匯入程式碼的隊伍，請逐一切換。",
            "Partially Completed": "部分完成",
            "Team versions": "隊伍存檔",
            "Active: {version}": "生效中 · {version}",
            "Download Team": "下載同隊",
            "Only selected team ({count})": "只看目前隊伍（{count}）",
            "Delete Saved Versions": "刪除存檔",
            "Delete Selected": "刪除勾選項目",
            "Select the saved versions to delete permanently.": "請選擇要永久刪除的存檔。",
            "Current code": "目前程式碼",
            "Loading Workshop…": "正在連線至工作坊…",
            "Downloading…": "正在下載…",
            "The workshop has no code for this team.": "工作坊暫無這支隊伍的程式碼。",
            "Added {added} versions. {existing} already saved.": "已新增 {added} 份存檔，已有 {existing} 份。",
            "{count} downloads failed: {names}": "{count} 份下載失敗：{names}",
            "{count} versions deleted.": "已刪除 {count} 份存檔。",
            "Activated {version}. The previous version was saved.": "已切換至「{version}」，原版本已存檔。",
            "The previous version was saved.": "原版本已存檔。",
            "Saved versions will be available when you add this team again.": "重新新增這支隊伍後，可以使用已儲存的存檔。",
        },
        "ja_JP": {
            "Search by team, character, author or description...": "チーム、キャラクター、作者、説明を検索...",
            "All Characters": "すべてのキャラクター",
            "Character:": "キャラクター:",
            "{count} configurations": "{count} 件の構成",
            "No shared code matches the search criteria.": "検索条件に一致する共有コードが見つかりません。",
            "Team Workshop": "チームワークショップ",
            "{team_name} - Team Workshop": "{team_name} - チームワークショップ",
            "Configuration Details": "構成の詳細",
            "Team": "チーム",
            "Description": "説明",
            "Author": "作者",
            "Version": "バージョン",
            "Modified": "更新日時",
            "Action": "操作",
            "Import": "インポート",
            "Close": "閉じる",
            "Switch to Built In Code": "組み込みコードに切り替え",
            "Switch to Imported Code": "インポートしたコードに切り替え",
            "Switch Character Code": "キャラクターコードの切り替え",
            "Switch the whole team to built in code?": "チーム全体を組み込みコードに切り替えますか？",
            "Switch the whole team to imported code?": "チーム全体をインポートしたコードに切り替えますか？",
            "Switch": "切り替え",
            "Switched to {target}.": "{target}に切り替えました。",
            "Switched to {target} and reloaded for the matching team.": "{target}に切り替え、該当チーム向けに再読み込みしました。",
            "built in code": "組み込みコード",
            "imported code": "インポートしたコード",
            "Save and Switch": "保存して切り替え",
            "Discard and Switch": "保存せずに切り替え",
            "Save the current character code changes before switching?": "切り替える前に現在のキャラクターコードの変更を保存しますか？",
            "Switch All to Built In Code": "すべてを組み込みコードに切り替え",
            "Switch All to Imported Code": "すべてをインポートしたコードに切り替え",
            "Switch All Team Code": "すべてのチームのコードを切り替え",
            "Switch all teams to built in code?": "すべてのチームを組み込みコードに切り替えますか？",
            "Switch all teams to imported code?": "すべてのチームをインポートしたコードに切り替えますか？",
            "No team has imported code to switch.": "インポートしたコードを持つチームがありません。",
            "Switched {count} teams to {target}.": "{count} 個のチームを{target}に切り替えました。",
            "Skipped {count} teams that never imported code.": "コードをインポートしていない {count} 個のチームをスキップしました。",
            "Failed {count} teams.": "{count} 個のチームの切り替えに失敗しました。",
            "Switch every team between imported and built in code": "すべてのチームのインポートコードと組み込みコードを一括で切り替えます",
            "Imported code is in effect": "有効なコード：インポートしたコード",
            "Custom code is in effect without an imported copy": "カスタムコードが有効です（インポート済みのコピーなし）",
            "Edited code is in effect in built-in mode": "組み込みモードで編集したコードが有効です",
            "Built in code is in effect": "有効なコード：組み込みコード",
            "Never imported code, skipped by Switch All": "コードをインポートしていないため、一括切り替えではスキップされます",
            "Reset this character to built in code for this team?": "このキャラクターをこのチームの内蔵コードにリセットしますか？",
            "The whole team's current code is now its imported code.": "チーム全体の現在のコードがインポートしたコードになりました。",
            "Replace Imported Code": "インポートしたコードを置き換え",
            "This team runs built in code. Saving makes the whole team's current code its imported code and replaces the imported code of: {names}": "このチームは組み込みコードで動作しています。保存すると、チーム全体の現在のコードがインポートしたコードになり、次のキャラクターのインポートしたコードが置き換えられます：{names}",
            "The current code of {names} is neither the built in nor the imported code of this team and is lost when switching.": "{names} の現在のコードは、このチームの組み込みコードでもインポートしたコードでもないため、切り替えると失われます。",
            "Keep as Imported Code and Switch": "インポートしたコードとして保存して切り替え",
            "Skipped {count} teams whose current code is not kept as imported code, switch them one by one.": "現在のコードがインポートしたコードとして保存されていない {count} 個のチームをスキップしました。個別に切り替えてください。",
            "Partially Completed": "一部完了",
        },
        "ko_KR": {
            "Search by team, character, author or description...": "파티, 캐릭터, 제작자 또는 설명 검색...",
            "All Characters": "모든 캐릭터",
            "Character:": "캐릭터:",
            "{count} configurations": "{count}개 구성",
            "No shared code matches the search criteria.": "검색 조건과 일치하는 공유 코드가 없습니다.",
            "Team Workshop": "파티 창작마당",
            "{team_name} - Team Workshop": "{team_name} - 파티 창작마당",
            "Configuration Details": "구성 상세 정보",
            "Team": "파티",
            "Description": "설명",
            "Author": "제작자",
            "Version": "버전",
            "Modified": "수정일",
            "Action": "동작",
            "Import": "가져오기",
            "Close": "닫기",
            "Switch to Built In Code": "내장 코드로 전환",
            "Switch to Imported Code": "가져온 코드로 전환",
            "Switch Character Code": "캐릭터 코드 전환",
            "Switch the whole team to built in code?": "파티 전체를 내장 코드로 전환하시겠습니까?",
            "Switch the whole team to imported code?": "파티 전체를 가져온 코드로 전환하시겠습니까?",
            "Switch": "전환",
            "Switched to {target}.": "{target}(으)로 전환했습니다.",
            "Switched to {target} and reloaded for the matching team.": "{target}(으)로 전환하고 해당 파티에 다시 불러왔습니다.",
            "built in code": "내장 코드",
            "imported code": "가져온 코드",
            "Save and Switch": "저장 후 전환",
            "Discard and Switch": "저장하지 않고 전환",
            "Save the current character code changes before switching?": "전환하기 전에 현재 캐릭터 코드 변경 사항을 저장하시겠습니까?",
            "Switch All to Built In Code": "모두 내장 코드로 전환",
            "Switch All to Imported Code": "모두 가져온 코드로 전환",
            "Switch All Team Code": "모든 팀 코드 전환",
            "Switch all teams to built in code?": "모든 팀을 내장 코드로 전환하시겠습니까?",
            "Switch all teams to imported code?": "모든 팀을 가져온 코드로 전환하시겠습니까?",
            "No team has imported code to switch.": "가져온 코드가 있는 팀이 없습니다.",
            "Switched {count} teams to {target}.": "{count}개 팀을 {target}(으)로 전환했습니다.",
            "Skipped {count} teams that never imported code.": "코드를 가져오지 않은 {count}개 팀을 건너뛰었습니다.",
            "Failed {count} teams.": "{count}개 팀 전환에 실패했습니다.",
            "Switch every team between imported and built in code": "모든 팀의 가져온 코드와 내장 코드를 한 번에 전환합니다",
            "Imported code is in effect": "적용 중인 코드: 가져온 코드",
            "Custom code is in effect without an imported copy": "가져온 사본 없이 사용자 지정 코드가 적용 중입니다",
            "Edited code is in effect in built-in mode": "내장 모드에서 수정한 코드가 적용 중입니다",
            "Built in code is in effect": "적용 중인 코드: 내장 코드",
            "Never imported code, skipped by Switch All": "코드를 가져온 적이 없어 전체 전환에서 건너뜁니다",
            "Reset this character to built in code for this team?": "이 캐릭터를 이 파티의 내장 코드로 초기화할까요?",
            "The whole team's current code is now its imported code.": "팀 전체의 현재 코드가 가져온 코드가 되었습니다.",
            "Replace Imported Code": "가져온 코드 교체",
            "This team runs built in code. Saving makes the whole team's current code its imported code and replaces the imported code of: {names}": "이 팀은 내장 코드를 사용 중입니다. 저장하면 팀 전체의 현재 코드가 가져온 코드가 되며, 다음 캐릭터의 가져온 코드를 교체합니다: {names}",
            "The current code of {names} is neither the built in nor the imported code of this team and is lost when switching.": "{names}의 현재 코드는 이 팀의 내장 코드도 가져온 코드도 아니므로 전환하면 사라집니다.",
            "Keep as Imported Code and Switch": "가져온 코드로 저장 후 전환",
            "Skipped {count} teams whose current code is not kept as imported code, switch them one by one.": "현재 코드가 가져온 코드로 저장되지 않은 {count}개 팀을 건너뛰었습니다. 하나씩 전환하세요.",
            "Partially Completed": "일부 완료",
        },
        "es_ES": {
            "Search by team, character, author or description...": "Buscar por equipo, personaje, autor o descripción...",
            "All Characters": "Todos los personajes",
            "Character:": "Personaje:",
            "{count} configurations": "{count} configuraciones",
            "No shared code matches the search criteria.": "No se encontraron códigos compartidos que coincidan.",
            "Team Workshop": "Taller de equipos",
            "{team_name} - Team Workshop": "{team_name} - Taller de equipos",
            "Configuration Details": "Detalles de configuración",
            "Team": "Equipo",
            "Description": "Descripción",
            "Author": "Autor",
            "Version": "Versión",
            "Modified": "Modificado",
            "Action": "Acción",
            "Import": "Importar",
            "Close": "Cerrar",
            "Switch to Built In Code": "Cambiar a código integrado",
            "Switch to Imported Code": "Cambiar a código importado",
            "Switch Character Code": "Cambiar código del personaje",
            "Switch the whole team to built in code?": "¿Cambiar todo el equipo al código integrado?",
            "Switch the whole team to imported code?": "¿Cambiar todo el equipo al código importado?",
            "Switch": "Cambiar",
            "Switched to {target}.": "Cambiado a {target}.",
            "Switched to {target} and reloaded for the matching team.": "Cambiado a {target} y recargado para el equipo correspondiente.",
            "built in code": "código integrado",
            "imported code": "código importado",
            "Save and Switch": "Guardar y cambiar",
            "Discard and Switch": "Descartar y cambiar",
            "Save the current character code changes before switching?": "¿Guardar los cambios del código del personaje actual antes de cambiar?",
            "Switch All to Built In Code": "Cambiar todo a código integrado",
            "Switch All to Imported Code": "Cambiar todo a código importado",
            "Switch All Team Code": "Cambiar el código de todos los equipos",
            "Switch all teams to built in code?": "¿Cambiar todos los equipos a código integrado?",
            "Switch all teams to imported code?": "¿Cambiar todos los equipos a código importado?",
            "No team has imported code to switch.": "No hay equipos con código importado para cambiar.",
            "Switched {count} teams to {target}.": "Se cambiaron {count} equipos a {target}.",
            "Skipped {count} teams that never imported code.": "Se omitieron {count} equipos que nunca importaron código.",
            "Failed {count} teams.": "{count} equipos no se pudieron cambiar.",
            "Switch every team between imported and built in code": "Cambia todos los equipos entre código importado y código integrado",
            "Imported code is in effect": "Código en vigor: importado",
            "Custom code is in effect without an imported copy": "Código personalizado activo sin copia importada",
            "Edited code is in effect in built-in mode": "Código editado activo en modo integrado",
            "Built in code is in effect": "Código en vigor: integrado",
            "Never imported code, skipped by Switch All": "Nunca importó código; el cambio global lo omitirá",
            "Reset this character to built in code for this team?": "¿Restablecer este personaje al código integrado en este equipo?",
            "The whole team's current code is now its imported code.": "El código actual de todo el equipo es ahora su código importado.",
            "Replace Imported Code": "Reemplazar código importado",
            "This team runs built in code. Saving makes the whole team's current code its imported code and replaces the imported code of: {names}": "Este equipo usa el código integrado. Al guardar, el código actual de todo el equipo pasa a ser su código importado y reemplaza el código importado de: {names}",
            "The current code of {names} is neither the built in nor the imported code of this team and is lost when switching.": "El código actual de {names} no es ni el código integrado ni el importado de este equipo y se perderá al cambiar.",
            "Keep as Imported Code and Switch": "Guardar como código importado y cambiar",
            "Skipped {count} teams whose current code is not kept as imported code, switch them one by one.": "Se omitieron {count} equipos cuyo código actual no está guardado como código importado; cámbialos uno por uno.",
            "Partially Completed": "Completado parcialmente",
        },
    }

    # Match locale prefix/exact match
    # 导出窗口的队伍配置那些字(场景/号位/样本/共效)单独放在 team_details_i18n, 先按完整的语言代码找
    details_table = TEAM_DETAILS_TRANSLATIONS.get(locale_str) or next(
        (table for key, table in TEAM_DETAILS_TRANSLATIONS.items() if locale_str and key.startswith(locale_str[:2])),
        None)
    if details_table and message in details_table:
        return details_table[message]
    for loc_key, d in _locale_fallbacks.items():
        if locale_str == loc_key or (locale_str and loc_key.startswith(locale_str[:2])):
            if message in d:
                return d[message]

    # Default to English (source text)
    return message


def confirmation_dialog(title, content, parent):
    return Dialog(parent, title, content)


def run_dialog(dialog):
    """开着弹窗等它关, 返回点没点确定, 关了就销毁: kit 的 Dialog 关掉只是藏起来, 还挂在主窗口上、主窗口的事件过滤器
    也一直装着, 不销毁的话每开一次就多留一整套控件。关了还要读里面填的, 自己 try/finally 读完再 deleteLater。"""
    try:
        return dialog.exec()
    finally:
        dialog.deleteLater()


def show_info_bar(parent, message, title=None, error=False):
    show_toast(parent, message, title=title, tone="danger" if error else "success")


class TranslatedDialog(Dialog):
    def __init__(self, parent, *, width=440):
        super().__init__(parent, "", width=width)

    def tr(self, message):
        return translate_ui(message)

    def set_dialog_title(self, title):
        self.setWindowTitle(title)
        self.title_label.setText(title)

    def add_field(self, label, value):
        label_widget = QLabel(label, self.panel)
        value_widget = QLabel(str(value), self.panel)
        value_widget.setTextFormat(Qt.PlainText)
        value_widget.setWordWrap(True)
        self.body.addWidget(label_widget)
        self.body.addWidget(value_widget)
        return value_widget


class WorkshopSettingsDialog(Dialog):
    def __init__(self, parent):
        super().__init__(parent, translate_ui('Workshop Settings'), ok_text=translate_ui('Save'),
                         cancel_text=translate_ui('Cancel'))
        self.settings = load_settings()
        self.body.addWidget(QLabel(translate_ui('coco workshop address'), self.panel))
        self.source_edit = QLineEdit(self.settings['base_url'], self.panel)
        self.source_edit.setMinimumWidth(360)
        self.body.addWidget(self.source_edit)

    def validate(self):
        try:
            save_settings({**self.settings, 'base_url': self.source_edit.text()})
        except (OSError, ValueError) as error:
            show_info_bar(self, str(error), title=translate_ui('Workshop Settings'), error=True)
            return False
        return True


_ROLE_RANK = {CharType.MAIN_DPS: 0, CharType.SUB_DPS: 1, CharType.HEALER: 3}
_ROLE_RANK_OVERRIDES = {
    "Rover": 2,
    **dict.fromkeys(("ShoreKeeper", "Verina", "Mornye", "Suisui", "Baizhi",
                     "Youhu", "Lily", "Jianxin", "Taoqi"), 4),
}
_CHARACTER_ROLES = {
    name.casefold(): _ROLE_RANK_OVERRIDES.get(info["cls"].__name__, _ROLE_RANK.get(info.get("char_type"), 5))
    for info in char_dict.values()
    for name in (info["cls"].__name__, get_english_char_name(info["cls"]))
}


def team_display_order(names):
    return sorted(names, key=lambda name: (
        _CHARACTER_ROLES.get(name.casefold(), 5), get_english_char_name(name).casefold(),
    ))


def team_variant_label(manifest):
    name = str(manifest.get("name") or "").strip()
    title = name if any("\u2e80" <= char <= "\uffff" for char in name) else workshop_title(
        manifest.get("description"), name)
    version = str(manifest.get("version") or "").strip()
    author = str(manifest.get("author") or "").strip()
    source = str(manifest.get("workshop_source") or "")
    filename = str(manifest.get("workshop_filename") or "")
    return " · ".join(part for part in (source, title or translate_ui("Current code"), version, author, filename) if part)


def format_workshop_local_time(code, date_only=False):
    modified_at = code.get("modifiedAt")
    try:
        if modified_at:
            value = datetime.fromisoformat(str(modified_at).replace("Z", "+00:00")).astimezone()
        else:
            value = datetime.fromtimestamp(float(code.get("timestamp") or 0)).astimezone()
        return value.strftime("%Y-%m-%d") if date_only else value.strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return ""


class TeamSelectionDialog(TranslatedDialog):
    def __init__(self, characters, defaults, parent=None):
        super().__init__(parent)
        self.panel.setFixedWidth(440)
        self.set_dialog_title(self.tr("Create Team"))
        self.body.addWidget(QLabel(self.tr("Select 3 different characters"), self.panel))
        self.combos = []
        for index in range(3):
            combo = ComboBox(parent=self.panel)
            for char_cls in characters:
                combo.addItem(self.tr(get_english_char_name(char_cls)), userData=char_cls.__name__)
            default_name = defaults[index].__name__ if index < len(defaults) else None
            default_index = combo.findData(default_name)
            combo.setCurrentIndex(default_index if default_index >= 0 else index)
            combo.currentIndexChanged.connect(self._update_create_enabled)
            self.combos.append(combo)
            self.body.addWidget(combo)
        self.ok_button.setText(self.tr("Create Team"))
        self.cancel_button.setText(self.tr("Cancel"))
        self._update_create_enabled()

    def _update_create_enabled(self):
        names = [combo.currentData() for combo in self.combos]
        self.ok_button.setEnabled(len(set(names)) == 3)

    def selected_names(self):
        return [combo.currentData() for combo in self.combos]


# ---------------- 导出窗口: 队伍配置(场景/号位/样本/共效) ----------------

CARD_HEAD_SIZE = 52
CARD_COMBO_STYLE = "QComboBox { padding: 0 4px 0 8px; min-height: 30px; }"


def team_head_pixmap(class_name, size, form=None, widget=None):
    """assets/char_heads 的头像(和自动打本页同一套); 漂泊者带形态角标, form 是 "havoc" 这种写法。"""
    from src.coco.gui.portraits import head_pixmap, screen_ratio
    return head_pixmap(class_name, size, screen_ratio(widget), rover_form_element(form) if form else None)


def team_head_uri(class_name):
    """富文本(悬停卡片)里用的头像地址; 没有图返回 None。"""
    path = (Path("assets") / "char_heads" / f"{class_name}.png").resolve()
    return QUrl.fromLocalFile(str(path)).toString() if path.is_file() else None


def details_member_name(member):
    """界面语言里的名字, 漂泊者写形态(暗主 / Havoc Rover)。"""
    if member.get("char") == "Rover" and member.get("form") in ROVER_FORMS:
        return translate_ui(ROVER_FORM_TEXT[member["form"]])
    return translate_ui(get_english_char_name(member.get("char")))


def details_card_text(details, notes_limit=None):
    return card_html(details, translate_ui, details_member_name, team_head_uri, notes_limit=notes_limit)


def details_description(details):
    return compose_description(details, translate_ui, details_member_name)


def details_card_label(details, parent):
    label = QLabel(parent)
    label.setTextFormat(Qt.RichText)
    label.setWordWrap(True)
    label.setText(details_card_text(details))
    return label


def details_error_text(error, team_names=None):
    message = translate_ui(error.args[0] if error.args else "")
    if error.member:
        name = (team_names or {}).get(error.member) or translate_ui(get_english_char_name(error.member))
        message = translate_ui("{name}: {message}").format(name=name, message=message)
    return message


class MemberCard(Card):
    """一个角色: 号位、头像、名字(漂泊者多一排形态)、命座、武器+精炼、武器名(选「其他」才有)、共效。"""

    slot_picked = Signal(object, int)

    def __init__(self, class_name, slot, prefill, parent=None):
        super().__init__(parent, look="inset")
        # 三张卡一样宽: 宽度只按布局里的份数分, 不看里面控件想要多宽
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.class_name = class_name
        self.form = prefill.get("form") if prefill.get("form") in ROVER_FORMS else None
        tr = translate_ui
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(6)

        self.slot_combo = ComboBox(parent=self)
        self.slot_combo.setStyleSheet(CARD_COMBO_STYLE)
        for index in range(3):
            self.slot_combo.addItem(tr("Slot {slot}").format(slot=index + 1), userData=index)
        self.slot_combo.setCurrentIndex(slot)
        self.slot_combo.currentIndexChanged.connect(lambda index: self.slot_picked.emit(self, index))
        self.slot_label = Label(tr("Any order"), "caption", self)
        self.slot_label.hide()
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.slot_combo)
        top.addWidget(self.slot_label)
        top.addStretch(1)
        layout.addLayout(top)

        self.head = QLabel(self)
        self.head.setFixedSize(CARD_HEAD_SIZE, CARD_HEAD_SIZE)
        layout.addWidget(self.head, 0, Qt.AlignHCenter)
        self.name_label = Label(tr(get_english_char_name(class_name)), "strong", self)
        self.name_label.setAlignment(Qt.AlignHCenter)
        layout.addWidget(self.name_label)

        self.form_buttons = {}
        if class_name == "Rover":
            forms = QHBoxLayout()
            forms.setSpacing(4)
            forms.addStretch(1)
            group = QButtonGroup(self)
            group.setExclusive(True)
            for form in ROVER_FORMS:
                button = Button(rover_form_button_text(form), size="small")
                button.setCheckable(True)
                button.setFixedWidth(34)
                button.setToolTip(tr(ROVER_FORM_TEXT[form]))
                button.setChecked(form == self.form)
                button.clicked.connect(lambda _checked=False, value=form: self._set_form(value))
                group.addButton(button)
                forms.addWidget(button)
                self.form_buttons[form] = button
            forms.addStretch(1)
            layout.addLayout(forms)
        self._update_head()

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)

        self.chain_combo = self._combo()
        self.chain_combo.addItem(tr("Pick"), userData=None)
        for chain in range(MAX_CHAIN + 1):
            self.chain_combo.addItem(tr("C{chain}").format(chain=chain), userData=chain)
        self._select(self.chain_combo, prefill.get("chain"))

        self.weapon_combo = self._combo()
        self.weapon_combo.addItem(tr("Pick"), userData=None)
        if has_signature(class_name):
            self.weapon_combo.addItem(tr("Signature"), userData=WEAPON_SIGNATURE)
        self.weapon_combo.addItem(tr("Other"), userData=WEAPON_OTHER)
        self.weapon_combo.addItem(tr("Any"), userData=WEAPON_ANY)
        self._select(self.weapon_combo, prefill.get("weapon"))
        self.refine_combo = self._combo()
        for refine in range(1, MAX_REFINE + 1):
            self.refine_combo.addItem(tr("R{refine}").format(refine=refine), userData=refine)
        self.refine_combo.setFixedWidth(72)
        self.refine_combo.setToolTip(tr("Rank"))
        self._select(self.refine_combo, prefill.get("refine") or 1)
        weapon_row = QHBoxLayout()
        weapon_row.setSpacing(6)
        weapon_row.addWidget(self.weapon_combo, 1)
        weapon_row.addWidget(self.refine_combo)

        self.weapon_name_edit = QLineEdit(self)
        self.weapon_name_edit.setPlaceholderText(tr("Weapon name"))
        self.weapon_name_edit.setText(str(prefill.get("weapon_name") or ""))
        self.weapon_name_edit.setMaxLength(MAX_WEAPON_NAME)

        self.er_combo = self._combo()
        self.er_combo.setEditable(True)
        self.er_combo.setInsertPolicy(QComboBox.NoInsert)
        self.er_combo.addItem(tr("No requirement"))
        self.er_combo.lineEdit().setPlaceholderText("125")
        er = prefill.get("er")
        if "er" in prefill and er is None:
            self.er_combo.setCurrentIndex(0)
        else:
            self.er_combo.setCurrentIndex(-1)
            self.er_combo.setEditText("" if er is None else str(er))

        for row, (label, field) in enumerate((
                (tr("Chain"), self.chain_combo), (tr("Weapon"), weapon_row),
                (None, self.weapon_name_edit), (tr("Energy Regen"), self.er_combo))):
            if label:
                grid.addWidget(Label(label, "caption", self), row, 0)
            if isinstance(field, QHBoxLayout):
                grid.addLayout(field, row, 1)
            else:
                grid.addWidget(field, row, 1)
        layout.addLayout(grid)
        layout.addStretch(1)
        self.weapon_combo.currentIndexChanged.connect(self._sync_weapon)
        self._sync_weapon()

    def _combo(self):
        combo = ComboBox(parent=self)
        combo.setStyleSheet(CARD_COMBO_STYLE)
        return combo

    @staticmethod
    def _select(combo, value):
        index = combo.findData(value) if value is not None else 0
        combo.setCurrentIndex(max(0, index))

    def _set_form(self, form):
        self.form = form
        self._update_head()

    def _update_head(self):
        self.head.setPixmap(team_head_pixmap(self.class_name, CARD_HEAD_SIZE, self.form, self))

    def _sync_weapon(self, *_args):
        weapon = self.weapon_combo.currentData()
        self.refine_combo.setVisible(weapon in (WEAPON_SIGNATURE, WEAPON_OTHER))
        self.weapon_name_edit.setVisible(weapon == WEAPON_OTHER)

    def set_slot(self, slot):
        self.slot_combo.blockSignals(True)
        self.slot_combo.setCurrentIndex(slot)
        self.slot_combo.blockSignals(False)

    def set_any_slot(self, any_slot):
        self.slot_combo.setVisible(not any_slot)
        self.slot_label.setVisible(any_slot)

    def values(self):
        """这张卡填的; 共效空着或填的不是数字就抛 DetailsError(「不要求」要选出来, 不能空着)。"""
        text = self.er_combo.currentText().strip()
        if text == translate_ui("No requirement"):
            er = None
        elif text.isdigit():
            er = int(text)
        else:
            raise DetailsError("Energy Regen must be a number", "er", self.class_name)
        weapon = self.weapon_combo.currentData()
        values = {
            "char": self.class_name,
            "chain": self.chain_combo.currentData(),
            "weapon": weapon,
            "refine": self.refine_combo.currentData() if weapon in (WEAPON_SIGNATURE, WEAPON_OTHER) else None,
            "weapon_name": self.weapon_name_edit.text().strip(),
            "er": er,
        }
        if self.class_name == "Rover":
            values["form"] = self.form
        return values

    def display_name(self):
        if self.class_name == "Rover" and self.form:
            return translate_ui(ROVER_FORM_TEXT[self.form])
        return self.name_label.text()


def rover_form_button_text(form):
    """形态按钮上的字: 中文界面「光主」取「光」, 别的语言用英文首字母(悬停看全名)。"""
    full = translate_ui(ROVER_FORM_TEXT[form])
    return full[0] if full.endswith("主") else ROVER_FORM_TEXT[form][0]


class ExportTeamDialog(TranslatedDialog):
    """导出队伍: 名称/作者/版本 + 三张角色卡(卡片顺序就是号位) + 场景 + 说明。

    prefill: {"name", "author", "version", "details"}; details 可以不全(上次导出的、本地 team.json 里的、
    旧说明里认出来的), 没认出来的项空着让作者选。
    """

    def __init__(self, team, prefill, parent=None):
        super().__init__(parent, width=720)
        tr = self.tr
        self.set_dialog_title(tr("Export Team"))
        self.team = list(normalize_team(team))
        prefill = prefill or {}
        details = prefill.get("details") or {}
        self._details = None

        basic = QGridLayout()
        basic.setHorizontalSpacing(10)
        basic.setVerticalSpacing(4)
        self.name_edit = QLineEdit(self.panel)
        self.name_edit.setText(str(prefill.get("name") or ""))
        self.author_edit = QLineEdit(self.panel)
        self.author_edit.setText(str(prefill.get("author") or ""))
        self.version_edit = QLineEdit(self.panel)
        self.version_edit.setText(str(prefill.get("version") or "1.0.0"))
        for column, (label, field) in enumerate((
                (tr("Name"), self.name_edit), (tr("Author"), self.author_edit), (tr("Version"), self.version_edit))):
            basic.addWidget(Label(label, "secondary", self.panel), 0, column)
            basic.addWidget(field, 1, column)
        basic.setColumnStretch(0, 2)
        basic.setColumnStretch(1, 1)
        basic.setColumnStretch(2, 1)
        self.body.addLayout(basic)

        header = QHBoxLayout()
        header.addWidget(Label(tr("Team Setup"), "secondary", self.panel))
        header.addStretch(1)
        self.any_slot_check = QCheckBox(tr("Any slot order"), self.panel)
        self.any_slot_check.setChecked(bool(details.get("any_slot")))
        header.addWidget(self.any_slot_check)
        self.body.addSpacing(6)
        self.body.addLayout(header)

        known = [member for member in details.get("members") or [] if isinstance(member, dict)]
        order = [member.get("char") for member in known if member.get("char") in self.team]
        order = list(dict.fromkeys(order)) + [name for name in self.team if name not in order]
        by_name = {member.get("char"): member for member in known}
        self.cards = []
        self.cards_layout = QHBoxLayout()
        self.cards_layout.setSpacing(10)
        for slot, name in enumerate(order):
            card = MemberCard(name, slot, by_name.get(name, {}), self.panel)
            card.slot_picked.connect(self._move_card)
            self.cards.append(card)
            self.cards_layout.addWidget(card, 1)
        self.body.addLayout(self.cards_layout)
        self.any_slot_check.toggled.connect(self._sync_any_slot)
        self._sync_any_slot(self.any_slot_check.isChecked())

        self.body.addSpacing(6)
        self.body.addWidget(Label(tr("Scene"), "secondary", self.panel))
        scenes_row = QHBoxLayout()
        scenes_row.setSpacing(6)
        self.scene_buttons = {}
        chosen = set(details.get("scenes") or [])
        for scene in SCENES:
            button = Button(tr(SCENE_TEXT[scene]), size="small")
            button.setCheckable(True)
            button.setChecked(scene in chosen)
            button.toggled.connect(lambda checked, value=scene: self._on_scene(value, checked))
            self.scene_buttons[scene] = button
            scenes_row.addWidget(button)
        scenes_row.addStretch(1)
        self.body.addLayout(scenes_row)

        self.body.addSpacing(6)
        notes_header = QHBoxLayout()
        notes_header.addWidget(Label(tr("Notes"), "secondary", self.panel))
        notes_header.addWidget(Label(tr("The first line shows in the workshop list"), "caption", self.panel))
        notes_header.addStretch(1)
        self.body.addLayout(notes_header)
        self.notes_edit = QPlainTextEdit(self.panel)
        self.notes_edit.setPlaceholderText(tr("One line about this rotation\nTested: …\nReminder: …"))
        self.notes_edit.setPlainText(str(details.get("notes") or ""))
        self.notes_edit.setFixedHeight(96)
        self.body.addWidget(self.notes_edit)

        self.preview_button = Button(tr("Preview"), variant="subtle", parent=self.panel)
        self.preview_button.clicked.connect(self._preview)
        self._buttons.insertWidget(0, self.preview_button)
        self.ok_button.setText(tr("Export"))
        self.cancel_button.setText(tr("Cancel"))

    # ---- 号位 / 场景 ----

    def _move_card(self, card, slot):
        """一张卡选了别的号位: 和那个号位上的卡对调。"""
        current = self.cards.index(card)
        if slot == current or not 0 <= slot < len(self.cards):
            return
        self.cards[current], self.cards[slot] = self.cards[slot], self.cards[current]
        for index, item in enumerate(self.cards):
            self.cards_layout.removeWidget(item)
            item.set_slot(index)
        for item in self.cards:
            self.cards_layout.addWidget(item, 1)

    def _sync_any_slot(self, any_slot):
        for card in self.cards:
            card.set_any_slot(any_slot)

    def _on_scene(self, scene, checked):
        """「通用」和具体场景不同时选。"""
        if not checked:
            return
        others = [key for key in SCENES if key != scene] if scene == SCENE_GENERAL else [SCENE_GENERAL]
        for key in others:
            button = self.scene_buttons[key]
            if button.isChecked():
                button.blockSignals(True)
                button.setChecked(False)
                button.blockSignals(False)

    # ---- 校验 / 结果 ----

    def _collect(self):
        return {
            "scenes": [scene for scene in SCENES if self.scene_buttons[scene].isChecked()],
            "any_slot": self.any_slot_check.isChecked(),
            "members": [card.values() for card in self.cards],
            "notes": self.notes_edit.toPlainText(),
        }

    def _checked_details(self):
        """填全了返回整理好的 details, 没填全提示一句返回 None。"""
        try:
            return clean_details(self._collect(), self.team)
        except DetailsError as e:
            names = {card.class_name: card.display_name() for card in self.cards}
            show_info_bar(self.window(), details_error_text(e, names),
                          title=self.tr("Missing Information"), error=True)
            return None

    def validate(self):
        values = (self.name_edit.text(), self.author_edit.text(), self.version_edit.text())
        if not all(value.strip() for value in values):
            show_info_bar(self.window(), self.tr("All fields are required."),
                          title=self.tr("Missing Information"), error=True)
            return False
        self._details = self._checked_details()
        return self._details is not None

    def _preview(self):
        details = self._checked_details()
        if details is None:
            return
        dialog = TranslatedDialog(self.window(), width=560)
        dialog.set_dialog_title(self.tr("Workshop Preview"))
        dialog.body.addWidget(details_card_label(details, dialog.panel))
        dialog.ok_button.setText(self.tr("Close"))
        dialog.set_cancel_visible(False)
        run_dialog(dialog)

    def values(self):
        details = self._details or clean_details(self._collect(), self.team)
        return {
            "name": self.name_edit.text().strip(),
            "description": details_description(details),
            "author": self.author_edit.text().strip(),
            "version": self.version_edit.text().strip(),
            "details": details,
        }


class ImportTeamDialog(TranslatedDialog):
    def __init__(self, manifest, translated_team, parent=None):
        super().__init__(parent, width=560)
        self.set_dialog_title(self.tr("Import Team"))
        self.add_field(self.tr("Name"), " · ".join(filter(None, (
            manifest.get("workshop_source"), manifest["name"], manifest.get("workshop_filename")))))
        details = read_details(manifest)
        if details is not None:
            # 新版导出窗口填了配置的: 和工坊悬停一样的卡片
            self.body.addWidget(details_card_label(details, self.panel))
        else:
            # Description: 固定高度的只读滚动区域，避免长说明撑开导入对话框。
            self.body.addWidget(QLabel(self.tr("Description"), self.panel))
            self.description_text = QTextEdit(self.panel)
            self.description_text.setPlainText(str(manifest["description"]))
            self.description_text.setReadOnly(True)
            self.description_text.setLineWrapMode(QTextEdit.WidgetWidth)
            self.description_text.setFixedHeight(220)
            self.description_text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            self.description_text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.body.addWidget(self.description_text)
        self.add_field(self.tr("Team"), translated_team)
        self.add_field(self.tr("Version"), manifest["version"])
        warning = QLabel(self.tr("Importing will override the local code for this team."), self.panel)
        warning.setWordWrap(True)
        warning.setStyleSheet(f"color: {theme.color('danger').name()};")
        self.body.addWidget(warning)
        self.ok_button.setText(self.tr("Confirm Import"))
        self.cancel_button.setText(self.tr("Cancel"))


class TeamInfoDialog(TranslatedDialog):
    """The team.json an import keeps, so the author's notes stay readable after importing."""

    def __init__(self, manifest, translated_team, parent=None, details=None):
        """details: 调用方找好的配置(本地 team.json 没存时借工坊里同一份的); 不给就只看 manifest 自己的。"""
        super().__init__(parent, width=560)
        self.set_dialog_title(self.tr("Team Info"))
        self.add_field(self.tr("Name"), manifest.get("name", ""))
        self.add_field(self.tr("Author"), manifest.get("author", ""))
        self.add_field(self.tr("Version"), manifest.get("version", ""))
        self.add_field(self.tr("Team"), translated_team)
        if details is None:
            details = read_details(manifest)
        if details is not None:
            self.body.addWidget(details_card_label(details, self.panel))
        else:
            self.body.addWidget(QLabel(self.tr("Description"), self.panel))
            self.description_text = QTextEdit(self.panel)
            self.description_text.setPlainText(str(manifest.get("description", "")))
            self.description_text.setReadOnly(True)
            self.description_text.setLineWrapMode(QTextEdit.WidgetWidth)
            self.description_text.setFixedHeight(260)
            self.description_text.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            self.description_text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.body.addWidget(self.description_text)
        self.ok_button.setText(self.tr("Close"))
        self.set_cancel_visible(False)


def self_named(name, class_names):
    """team.json 里作者自己起的名字; 只是三个英文名拼起来的(老版本自动填的)返回空。"""
    name = str(name or "").strip()
    members = {get_english_char_name(cls).casefold().replace(" ", "") for cls in class_names}
    members |= {str(cls).casefold() for cls in class_names}
    tokens = [token.casefold() for token in re.split(r"[\s,，_、]+", name) if token]
    if not tokens or all(token in members for token in tokens):
        return ""
    return name


WORKSHOP_HEAD_SIZE = 26
WORKSHOP_UNTAGGED = "untagged"


class WorkshopDialog(TranslatedDialog):
    """A per-opening snapshot of the two catalogues and the team used to query them."""

    import_requested = Signal(object)
    save_requested = Signal(object)
    batch_requested = Signal()
    source_finished = Signal(object, object, object)
    SOURCES = ("coco", "wwlibrary")

    def __init__(self, codes=None, team_name=None, parent=None, team=None):
        super().__init__(parent, width=1100)
        self.team = normalize_team(team) if team else None
        self.team_members = workshop_team_members(team) if team else []
        self._requests = {}
        self._pending = set()
        self._results = {}
        self._closed = False
        self._downloading = False
        self._narrow = False
        self._show_details = False
        self._selection = None
        self._local = {}
        self._local_versions = set()
        self._cells = {}
        self.filtered_codes = []
        self.same_team_codes = []
        self.source_finished.connect(self._received, Qt.QueuedConnection)
        self.accepted.connect(self._closed_dialog)
        self.rejected.connect(self._closed_dialog)
        if self.team and not team_name:
            team_name = " · ".join(self.tr(get_english_char_name(n)) for n in team_display_order(self.team))
        self.set_dialog_title(self.tr("{team_name} - Team Workshop").format(team_name=team_name)
                              if team_name else self.tr("Team Workshop"))

        sources = QHBoxLayout()
        sources.setSpacing(8)
        self.source_status = {}
        self.retry_buttons = {}
        for source in self.SOURCES:
            status = Label("", "caption", word_wrap=True)
            status.setTextFormat(Qt.PlainText)
            retry = Button(self.tr("Retry"), "refresh", size="small")
            retry.clicked.connect(lambda _checked=False, key=source: self._request(key))
            retry.hide()
            sources.addWidget(status, 1)
            sources.addWidget(retry)
            self.source_status[source] = status
            self.retry_buttons[source] = retry
        self.body.addLayout(sources)

        search = QHBoxLayout()
        self.search_edit = QLineEdit(self.panel)
        self.search_edit.setPlaceholderText(self.tr("Search by team, character, author or description..."))
        self.search_edit.setClearButtonEnabled(True)
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(120)
        self._filter_timer.timeout.connect(self._apply_filter)
        self.search_edit.textChanged.connect(
            lambda: self._filter_timer.start() if self.isVisible() else self._apply_filter())
        search.addWidget(self.search_edit, 1)
        self.team_only_check = None
        if self.team_members:
            self.team_only_check = QCheckBox(self.panel)
            self.team_only_check.setChecked(True)
            self.team_only_check.toggled.connect(self._apply_filter)
            search.addWidget(self.team_only_check)
        self.body.addLayout(search)

        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.source_filter_combo = ComboBox(parent=self.panel)
        self.source_filter_combo.addItem(self.tr("All sources"), "")
        for source in self.SOURCES:
            self.source_filter_combo.addItem(source, source)
        self.char_filter_combo = ComboBox(parent=self.panel)
        self.scene_filter_combo = ComboBox(parent=self.panel)
        self.scene_filter_combo.addItem(self.tr("All Scenes"), "")
        for scene in SCENES:
            self.scene_filter_combo.addItem(self.tr(SCENE_TEXT[scene]), scene)
        self.scene_filter_combo.addItem(self.tr("Daily"), "daily")
        self.scene_filter_combo.addItem(self.tr("Untagged"), WORKSHOP_UNTAGGED)
        for combo in (self.source_filter_combo, self.char_filter_combo, self.scene_filter_combo):
            combo.setSizeAdjustPolicy(ComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.currentIndexChanged.connect(self._apply_filter)
            filters.addWidget(combo, 1)
        self.count_label = Label("", "caption", word_wrap=True)
        filters.addWidget(self.count_label)
        self.body.addLayout(filters)

        self.columns = QHBoxLayout()
        self.columns.setSpacing(14)
        self.table = QTableWidget(0, 2, self.panel)
        self.table.setHorizontalHeaderLabels(self.SOURCES)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.verticalHeader().hide()
        self.table.setIconSize(QSize(WORKSHOP_HEAD_SIZE * 3 + 4, WORKSHOP_HEAD_SIZE))
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setStyleSheet("QTableView::item {padding: 5px 8px;}")
        self.table.currentCellChanged.connect(self._select)
        self.table.cellClicked.connect(self._open_details)
        self.table.cellActivated.connect(self._open_details)
        self.columns.addWidget(self.table, 11)
        self.empty_label = Label("", "secondary", word_wrap=True)
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.columns.addWidget(self.empty_label, 11)

        self.details = Card()
        detail = QVBoxLayout(self.details)
        detail.setContentsMargins(16, 14, 16, 14)
        detail.setSpacing(8)
        self.back_button = Button(self.tr("Back to results"), "chevron-left", size="small")
        self.back_button.clicked.connect(self._back)
        detail.addWidget(self.back_button)
        self.detail_text = QTextEdit()
        self.detail_text.setReadOnly(True)
        self.detail_text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.detail_text.setStyleSheet("QTextEdit {background: transparent; border: none; padding: 0;}")
        detail.addWidget(self.detail_text, 1)
        local_row = QHBoxLayout()
        self.local_label = Label("", "strong", word_wrap=True)
        self.local_button = Button(self.tr("Activate saved version"), size="small", variant="tonal")
        local_row.addWidget(self.local_label, 1)
        local_row.addWidget(self.local_button)
        detail.addLayout(local_row)
        self.policy = Label("", "caption", word_wrap=True)
        detail.addWidget(self.policy)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.save_only_button = Button(self.tr("Save only"), "download")
        self.activate_button = Button(self.tr("Download and activate"), variant="primary")
        self.save_only_button.clicked.connect(lambda: self.save_requested.emit(self.selected_code()))
        self.activate_button.clicked.connect(lambda: self.import_requested.emit(self.selected_code()))
        actions.addWidget(self.save_only_button)
        actions.addWidget(self.activate_button)
        actions.addStretch(1)
        detail.addLayout(actions)
        self.columns.addWidget(self.details, 10)
        self.body.addLayout(self.columns, 1)
        self.ok_button.setText(self.tr("Close"))
        self.ok_button.set_variant("secondary")
        self.set_cancel_visible(False)
        self.download_status = Label(self.tr("Downloading…"), "caption")
        self.download_status.hide()
        self._buttons.insertWidget(0, self.download_status)
        if self.team:
            self.download_team_button = Button("", "download")
            self.download_team_button.clicked.connect(self.batch_requested.emit)
            self._buttons.insertWidget(0, self.download_team_button)
        if codes is None:
            self._requests = {request.source: request for request in workshop_sources(self.team)}
            self._pending.update(self._requests)
        self._populate(list(codes or ()))
        self._started = False

    def showEvent(self, event):
        super().showEvent(event)
        if self._requests and not self._started:
            self._started = True
            QTimer.singleShot(0, self, self._start)

    def _start(self):
        if self.isVisible() and not self._closed:
            for source in self._requests:
                self._request(source)

    def _request(self, source):
        request = self._requests[source]
        self._pending.add(source)
        self.source_status[source].setToolTip("")
        self._update_sources()
        signal = self.source_finished

        def runner():
            try:
                result, error = fetch_workshop_source(request), ""
            except Exception as exc:
                result, error = None, str(exc)
            try:
                signal.emit(source, result, error)
            except RuntimeError:  # The window was destroyed while a source was still loading.
                pass

        threading.Thread(target=runner, name="workshop-" + source, daemon=True).start()

    @Slot(object, object, object)
    def _received(self, source, result, error):
        if self._closed:
            return
        self._pending.discard(source)
        self._results[source] = result
        self.source_status[source].setToolTip(result.error if result is not None else error)
        self._populate([code for key in self.SOURCES if (data := self._results.get(key)) for code in data.codes])

    def _closed_dialog(self):
        self._closed = True
        self._filter_timer.stop()

    def closeEvent(self, event):
        self.reject()
        super().closeEvent(event)

    def _update_sources(self):
        for source in self.SOURCES:
            result = self._results.get(source)
            state = result.status if result else "error" if source in self._requests else "online"
            loading = source in self._pending
            count = sum(c.get("source", "coco") == source for c in self.all_codes)
            text = self.tr("{count} packages").format(count=count)
            if loading:
                text = self.tr("Loading…")
            elif state == "error":
                text = self.tr("Unavailable")
            elif state == "cached":
                stamp = datetime.fromtimestamp(result.cached_at).strftime("%Y-%m-%d %H:%M") if result.cached_at else "—"
                text += " · " + self.tr("Cached {time}").format(time=stamp)
            self.source_status[source].setText(f"{source}  ·  {text}")
            self.retry_buttons[source].setVisible(not loading and state != "online")
        if self.team:
            count = len(self.same_team_codes)
            self.download_team_button.setText(self.tr("Save all for this team ({count})").format(count=count))
            self.download_team_button.setEnabled(bool(count) and not self._downloading and not self._pending)

    def _populate(self, codes):
        self.all_codes = codes
        self._details = {id(code): read_details(code) for code in codes}
        self.same_team_codes = [c for c in codes if self.team and matches_workshop_team(c, self.team_members)]
        if self.team_only_check:
            self.team_only_check.setText(self.tr("Only selected team ({count})").format(count=len(self.same_team_codes)))
        selected = self.char_filter_combo.currentData()
        names = {member for code in codes for member in workshop_code_members(code)}
        self.char_filter_combo.blockSignals(True)
        self.char_filter_combo.clear()
        self.char_filter_combo.addItem(self.tr("All Characters"), "")
        for label, name in sorted((self.tr(get_english_char_name(n)), n) for n in names):
            self.char_filter_combo.addItem(label, name)
        self.char_filter_combo.setCurrentIndex(max(0, self.char_filter_combo.findData(selected)))
        self.char_filter_combo.blockSignals(False)
        self._update_sources()
        self._apply_filter()

    def set_download_pending(self, pending):
        self._downloading = pending
        self.download_status.setVisible(pending)
        self._update_sources()
        self._actions()

    def _fit(self):
        super()._fit()
        self.panel.setFixedHeight(min(720, max(260, self.height() - 48)))
        self.panel.move((self.width() - self.panel.width()) // 2, (self.height() - self.panel.height()) // 2)
        needed = self.save_only_button.sizeHint().width() + self.activate_button.sizeHint().width() + 58
        self._narrow = self.panel.width() < max(980, int(needed * 2.1) + 62)
        self._layout_results()

    def _layout_results(self):
        show_detail = self._narrow and self._show_details and bool(self._cells)
        self.table.setVisible(not show_detail and bool(self._cells))
        self.empty_label.setVisible(not self._cells)
        self.details.setVisible(not self._narrow or show_detail)
        self.back_button.setVisible(show_detail)

    def _back(self):
        self._show_details = False
        self._layout_results()
        self.table.setFocus()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self._narrow and not self.details.isHidden():
            self._back()
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter) and self.search_edit.hasFocus():
            self._filter_timer.stop()
            self._apply_filter()
            self.table.setFocus()
        else:
            super().keyPressEvent(event)

    def _code_details(self, code):
        return self._details.get(id(code))

    def _team_classes(self, code):
        """这份代码的三个人(类名), 有配置的按号位排, 没有的按 主C→副C→辅助。"""
        from src.coco.endgame.characters import class_from_display
        details = self._code_details(code)
        if details is not None:
            return [member["char"] for member in details["members"]]
        raw = code.get("members") or str(code.get("team") or "").split(",")
        names = [class_from_display(member) or str(member).strip() for member in raw if str(member).strip()]
        return team_display_order(names)

    def _team_icon(self, code, classes):
        from src.coco.endgame.axis_catalog import parse_rover_form
        from src.coco.gui.portraits import screen_ratio, team_strip
        details = self._code_details(code)
        if details is not None:
            form = next((rover_form_element(member.get("form")) for member in details["members"]
                         if member["char"] == "Rover"), None)
        else:
            form = parse_rover_form(code.get("name"), code.get("description"), classes)
        try:
            return QIcon(team_strip(classes, form, screen_ratio(self), WORKSHOP_HEAD_SIZE))
        except Exception as e:  # noqa: BLE001 头像画不出来就只显示名字
            logger.debug(f"workshop team icon failed {classes}: {e}")
            return QIcon()

    def _team_display_text(self, code):
        details = self._code_details(code)
        if details is not None:
            return ", ".join(details_member_name(member) for member in details["members"])
        return ", ".join(self.tr(get_english_char_name(name))
                         for name in team_display_order(workshop_code_members(code)))

    def _scenes(self, code):
        details = self._code_details(code)
        scenes = code.get("scene_ids") or (details["scenes"] if details else ())
        if code.get("source") == "wwlibrary" and SCENE_GENERAL in scenes:
            return ["daily" if s == SCENE_GENERAL else s for s in scenes]
        return scenes

    def _apply_filter(self):
        query = self.search_edit.text().strip().casefold()
        selected_char = self.char_filter_combo.currentData()
        team_only = self.team_only_check is not None and self.team_only_check.isChecked()
        scene = self.scene_filter_combo.currentData()
        source = self.source_filter_combo.currentData()
        self.filtered_codes = []
        for code in self.all_codes:
            if source and source != code.get("source", "coco"):
                continue
            members = [name.casefold() for name in workshop_code_members(code)]
            if team_only and sorted(members) != self.team_members:
                continue
            if selected_char and selected_char.casefold() not in members:
                continue
            scenes = self._scenes(code)
            if scene == WORKSHOP_UNTAGGED:
                if scenes:
                    continue
            elif scene and scene not in scenes and SCENE_GENERAL not in scenes:
                continue
            if query:
                fields = [code.get(key) for key in ("name", "title", "author", "description", "team", "filename")]
                fields.extend([self._team_display_text(code), *members])
                if query not in " ".join(str(text or "") for text in fields).casefold():
                    continue
            self.filtered_codes.append(code)
        self._update_table()

    @staticmethod
    def _package_team(code):
        from src.coco.endgame.characters import class_from_display

        names = tuple(class_from_display(name) for name in workshop_code_members(code))
        if len(names) == 3 and all(names) and len(set(names)) == 3:
            return normalize_team(names)
        return None

    @staticmethod
    def _version_key(team, source, package, data):
        # A custom feed may reuse latest.zip across teams or releases.
        return team, source, package, str(data.get("author") or "").strip(), str(data.get("version") or "").strip()

    def _identity(self, code):
        team = self._package_team(code)
        return self._version_key(team, code.get("source", "coco"), code.get("package_id") or id(code), code)

    def _update_table(self):
        groups = group_workshop_codes(self.filtered_codes)
        self.count_label.setText(self.tr("{groups} versions · {packages} packages").format(
            groups=len(groups), packages=len(self.filtered_codes)))
        if not groups:
            unavailable = self._requests and all(not r or r.status == "error" for r in self._results.values())
            text = ("Loading…" if self._pending else "Unavailable" if unavailable else
                    "No shared code matches the search criteria." if self.all_codes else "No packages available.")
            self.empty_label.setText(self.tr(text))
            self._show_details = False
        table = self.table
        offset = table.rowViewportPosition(table.currentRow()) if self.selected_code() else None
        table.blockSignals(True)
        table.setUpdatesEnabled(False)
        table.clearSpans()
        table.setRowCount(0)
        self._cells.clear()
        selected = None
        for group in groups:
            first = group[0]
            row = table.rowCount()
            packages = [[c for c in group if c.get("source", "coco") == key] for key in self.SOURCES]
            table.setRowCount(row + 1 + max(map(len, packages)))
            table.setSpan(row, 0, 1, 2)
            label = "   ·   ".join(filter(None, (self._team_display_text(first), str(first.get("author") or ""),
                                                   str(first.get("version") or ""))))
            header = QTableWidgetItem(self._team_icon(first, self._team_classes(first)), label)
            header.setToolTip(label)
            header.setFlags(Qt.ItemIsEnabled)
            header.setBackground(theme.color("surface_alt"))
            font = header.font()
            font.setWeight(QFont.Weight.DemiBold)
            header.setFont(font)
            table.setItem(row, 0, header)
            table.setRowHeight(row, 40)
            for col, variants in enumerate(packages):
                for i in range(max(map(len, packages))):
                    pos = (row + 1 + i, col)
                    if i >= len(variants):
                        item = QTableWidgetItem("—")
                        item.setFlags(Qt.NoItemFlags)
                        table.setItem(*pos, item)
                        continue
                    code = variants[i]
                    title = str(code.get("title") or code.get("name") or code.get("filename") or "—")
                    if len(variants) > 1 and sum(c.get("title") == code.get("title") for c in variants) > 1:
                        title = f"{title} · {code.get('filename') or i + 1}"
                    self._read_local_versions(code)
                    local = self.local_copy(code)
                    visible = title
                    if len(variants) > 1:
                        chains = re.findall(r"\d+\s*[链鏈]|[Cc]\d+", title)
                        if chains and not title.startswith(chains[0]):
                            visible = " / ".join(chains) + " · " + title
                    if local:
                        visible = self.tr(local[0]) + " · " + visible
                    item = QTableWidgetItem(visible)
                    item.setToolTip(title + "\n" + str(code.get("filename") or ""))
                    table.setItem(*pos, item)
                    table.setRowHeight(pos[0], 50)
                    self._cells[pos] = code
                    if self._identity(code) == self._selection:
                        selected = pos
        if self._cells:
            table.setCurrentCell(*(selected or next(iter(self._cells))))
            if selected and offset is not None:
                table.verticalScrollBar().setValue(table.verticalHeader().sectionPosition(selected[0]) - offset)
        table.setUpdatesEnabled(True)
        table.blockSignals(False)
        self._select()
        self._layout_results()

    def selected_code(self):
        return self._cells.get((self.table.currentRow(), self.table.currentColumn()))

    def _open_details(self, row, col):
        if (row, col) in self._cells and self._narrow:
            self._show_details = True
            self._layout_results()
            self.back_button.setFocus()

    def _select(self):
        code = self.selected_code()
        self._actions()
        if not code:
            self.detail_text.setPlainText(self.tr("Select a package to view details."))
            self.policy.hide()
            return
        unchanged = self._selection == self._identity(code)
        self._selection = self._identity(code)
        scroll = self.detail_text.verticalScrollBar()
        old_position = scroll.value() if unchanged else 0
        title = code.get("title") or code.get("name") or code.get("filename") or "—"
        source = code.get("source_label") or code.get("source", "coco")
        meta = [source, code.get("author"), code.get("version")]
        if code.get("timestamp") or code.get("modifiedAt"):
            meta.append(format_workshop_local_time(code))
        scene = [self.tr("Daily" if s == "daily" else SCENE_TEXT[s]) for s in self._scenes(code)
                 if s == "daily" or s in SCENE_TEXT]
        if code.get("difficulty"):
            scene.append(str(code["difficulty"]))
        lines = [f"<h3>{escape(str(title))}</h3>",
                 "<b>" + " · ".join(escape(str(v)) for v in meta if v) + "</b>",
                 escape(self._team_display_text(code)), escape(" · ".join(scene)),
                 escape(str(code.get("filename") or ""))]
        if details := self._code_details(code):
            lines.append(details_card_text(details))
        else:
            raw = str(code.get("description") or "").strip()
            if raw.partition("\n")[0].strip() == title:
                raw = raw.partition("\n")[2].lstrip()
            lines.append(escape(raw).replace("\n", "<br>"))
        self.detail_text.setHtml("<p>" + "</p><p>".join(line for line in lines if line) + "</p>")
        scroll.setValue(old_position)
        local = self.local_copy(code)
        changed = local and local[0] == "Local changes"
        self.policy.setVisible(bool(changed or (source == "wwlibrary" and (not local or is_pending_variant(local[2])))))
        self.policy.setText(self.tr("This package has local edits. Review the team code before replacing it." if changed
                                    else "This version will be available in automatic endgame only after activation."))

    def _read_local_versions(self, code):
        """Match the local copy only. The URL may serve updated bytes on a later download."""
        if not code.get("package_id"):
            return
        team = self._package_team(code)
        if not team or team in self._local_versions:
            return
        self._local_versions.add(team)
        try:
            versions = list_team_variants(team, include_pending=True)
        except OSError as error:
            logger.warning(f"Cannot list saved versions for {team}: {error}")
            return
        for key, manifest in [("", read_team_manifest(team)), *versions]:
            package = manifest.get("workshop_package_id")
            if not package:
                continue
            identity = self._version_key(team, manifest.get("workshop_source"), package, manifest)
            if identity in self._local:
                continue
            state = "Pending activation" if is_pending_variant(key) else "Saved"
            if manifest.get("code_mode") == TEAM_CODE_MODE_IMPORT:
                folder = get_variant_folder(team, key) if key else get_custom_team_folder(team)
                try:
                    changed = self._edited(folder, team, manifest)
                except (OSError, UnicodeError):
                    changed = True
                if changed:
                    state = "Local changes"
                elif not key:
                    state = "Active version"
            self._local[identity] = (state, team, key, manifest)

    @staticmethod
    def _edited(folder, team, manifest):
        for name in team:
            current = (folder / f"{name}.py").read_text(encoding="utf-8")
            imported = (folder / f"{name}{TEAM_IMPORT_SUFFIX}").read_text(encoding="utf-8")
            if current != imported:
                return True
            digest = (manifest.get("workshop_digests") or {}).get(name)
            if digest and digest != code_digest(current):
                return True
        return False

    def local_copy(self, code):
        return self._local.get(self._identity(code)) if code else None

    def _actions(self):
        code = self.selected_code()
        local = self.local_copy(code)
        available = bool(code) and not self._downloading
        self.local_label.setText(self.tr("Local copy") + " · " + self.tr(local[0] if local else "Not saved"))
        self.local_label.setVisible(bool(code))
        self.local_button.setVisible(bool(local and local[2] and local[0] != "Local changes"
                                          and local[3].get("code_mode") == TEAM_CODE_MODE_IMPORT))
        self.local_button.setEnabled(available)
        self.save_only_button.setEnabled(available)
        self.activate_button.setEnabled(available)

    def refresh_local(self):
        self._local_versions.clear()
        self._local.clear()
        self._update_table()


class VariantDeleteDialog(TranslatedDialog):
    def __init__(self, variants, parent):
        super().__init__(parent)
        self.set_dialog_title(self.tr("Delete Saved Versions"))
        self.body.addWidget(QLabel(self.tr("Select the saved versions to delete permanently."), self.panel))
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
        self.team_search.setPlaceholderText(self.tr("Search teams…"))
        self.team_search.setClearButtonEnabled(True)
        self.team_search.textChanged.connect(self._filter_team_list)
        left_layout.addWidget(self.team_search)
        self.team_list = QListWidget(left)
        self.team_list.setMinimumWidth(222)
        self.team_list.setMaximumWidth(340)
        self.team_list.setItemDelegate(TeamListDelegate(self.team_list))
        self.team_list.currentRowChanged.connect(self._team_selected)
        left_layout.addWidget(self.team_list, 1)
        legend = Label(self.tr("● Blue: imported/custom active  ·  ● Red: built-in active"), "caption", left)
        legend.setWordWrap(True)
        left_layout.addWidget(legend)
        self.workshop_button = Button(self.tr("Workshop"), icon="layers", variant="tonal")
        self.workshop_button.clicked.connect(self._open_workshop)
        self.manage_button = Button(self.tr("Manage teams"), "chevron-down")
        self.manage_menu = QMenu(self.manage_button)
        self.manage_button.clicked.connect(
            lambda: self.manage_menu.popup(self.manage_button.mapToGlobal(self.manage_button.rect().bottomLeft())))
        for button in (self.workshop_button, self.manage_button):
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            left_layout.addWidget(button)

        def management(text, action, symbol=None, variant="subtle"):
            item = QWidgetAction(self.manage_menu)
            button = Button(text, icon=symbol, variant=variant)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.clicked.connect(self.manage_menu.close)
            button.clicked.connect(action)
            item.setDefaultWidget(button)
            self.manage_menu.addAction(item)
            return button

        self.import_team_button = management(self.tr("Import Team"), self._import_team, "folder")
        self.export_team_button = management(self.tr("Export Selected"), self._export_team, "export")
        self.export_current_button = None
        if (getattr(og, "app", None) and getattr(og.app, "config", {}).get("debug", False)
                and (Path.cwd() / ".git").is_dir()):
            self.export_current_button = management(self.tr("Export Current"), self._export_current_team, "export")
        self.manage_menu.addSeparator()
        self.upload_team_button = management(self.tr("Upload Team"), self._open_upload_team, "github")
        self.workshop_settings_button = management(self.tr("Workshop Settings"), self._configure_workshop, "gear")
        self.manage_menu.addSeparator()
        self.switch_all_button = management(translate_ui("Switch All to Built In Code"), self._switch_all_code_mode)
        self.switch_all_button.setToolTip(translate_ui("Switch every team between imported and built in code"))
        self.delete_variant_button = management(translate_ui("Delete Saved Versions"), self._delete_variants, "trash")
        self.delete_team_button = management(self.tr("Delete Team"), self._delete_team, "trash", "danger")

        right = QWidget(splitter)
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(8, 0, 0, 0)
        right_layout.setSpacing(8)
        top = QHBoxLayout()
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
        top.addWidget(self.char_image_label)
        top.addWidget(self.member_combo)
        top.addWidget(self.variant_combo, 1)
        top.addWidget(self.team_info_button)
        top.addWidget(self.ask_ai_button)
        right_layout.addLayout(top)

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

    def _filter_team_list(self, text=""):
        query = str(text or "").strip().casefold()
        for row in range(self.team_list.count()):
            item = self.team_list.item(row)
            members = item.data(Qt.UserRole) or ()
            haystack = f"{item.text()} {' '.join(str(m) for m in members)}".casefold()
            item.setHidden(bool(query) and query not in haystack)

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
        self.team_list.blockSignals(True)
        self.team_list.clear()
        selected_row = -1
        for row, team in enumerate(teams):
            display_team = team_display_order(team)
            label = ", ".join(self.tr(get_english_char_name(name)) for name in display_team)
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, list(team))
            if self.show_char_feature_image:
                item.setData(TEAM_PORTRAITS_ROLE, [character_portrait(name) for name in display_team])
            self._mark_team_state(item, states[team])
            self.team_list.addItem(item)
            if team == selected_team:
                selected_row = row
        self._append_saved_teams(teams)
        if selected_team in self._saved_only:
            selected_row = next(i for i in range(self.team_list.count())
                                if tuple(self.team_list.item(i).data(Qt.UserRole)) == selected_team)
        self.team_list.blockSignals(False)
        if selected_row < 0 and self.team_list.count():
            selected_row = 0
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
        for team in sorted(self._saved_only - present):
            names = ", ".join(self.tr(get_english_char_name(name)) for name in team_display_order(team))
            item = QListWidgetItem(f"{names} · {self.tr('Saved')}")
            item.setData(Qt.UserRole, list(team))
            item.setToolTip(item.text())
            self.team_list.addItem(item)
        self._filter_team_list(self.team_search.text())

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
        row = teams.index(team) if team in teams else -1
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

    def _variant_selected(self, index):
        if index <= 0 or self.current_team is None:
            return
        team = self.current_team
        variant_id = self.variant_combo.itemData(index)
        label = self.variant_combo.itemText(index)
        self._activate_variant(team, variant_id, label, confirm=is_pending_variant(variant_id))

    def _activate_variant(self, team, variant_id, label, *, confirm):
        if confirm and not run_dialog(confirmation_dialog(
                self.tr("Activate this saved version?"), label, self.window())):
            self._refresh_variants()
            return
        if not self._settle_unsaved_changes(defer_discard=True):
            self._refresh_variants()
            return
        first = team in self._saved_only
        try:
            activate_team_variant(team, variant_id)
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
            state = team_code_state(team)
            if state == TEAM_CODE_MODE_BUILTIN and not self._confirm_replace_import(team, codes):
                return False
            save_team_code_as_import(team, codes)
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
        self.switch_all_button.setEnabled(bool(switchable))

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
            if keep_drifted:
                # 只把对不上的存成导入代码; 内置模式下别人现在跑的是内置代码, 不能拿它顶掉导入的轴
                keep_drifted_code_as_import(team)
            if team_code_state(team) != target:
                switch_team_code_mode(team, target)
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
        if not self._guard_unsaved_changes():
            return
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
        if self.workshop_busy or not dialog.team or not dialog.same_team_codes:
            return
        team, candidates = dialog.team, tuple(dialog.same_team_codes)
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
        dialog = ImportTeamDialog(info["manifest"], translated_team, self.window())
        try:
            accepted = dialog.exec()
        finally:
            dialog.deleteLater()
        if not accepted or not self._settle_unsaved_changes(defer_discard=True):
            return False
        try:
            stashed = import_active_team_variant(info)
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
            for row in range(self.team_list.count()):
                item = self.team_list.item(row)
                members = team_display_order(item.data(Qt.UserRole))
                item.setData(TEAM_PORTRAITS_ROLE, [character_portrait(name) for name in members])
        self._update_char_image()
