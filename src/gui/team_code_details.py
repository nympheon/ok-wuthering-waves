"""Team metadata, member cards and import/export dialogs."""
import difflib
import re
from datetime import datetime
from pathlib import Path
from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
    QSizePolicy, QTextEdit, QVBoxLayout,
)
from ok import og
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import show_toast
from ok.ui.qt.kit.inputs import ComboBox
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.theme import theme
from src.char.BaseChar import CharType
from src.char.CharFactory import char_dict
from src.char.CustomCharLoader import get_english_char_name, normalize_team
from src.char.TeamDetails import (
    MAX_CHAIN, MAX_REFINE, MAX_WEAPON_NAME, ROVER_FORM_TEXT, ROVER_FORMS, SCENE_GENERAL, SCENE_TEXT, SCENES,
    STYLE_TEXT, STYLES, WEAPON_ANY, WEAPON_OTHER, WEAPON_SIGNATURE, DetailsError, card_html, clean_details,
    compose_description, has_signature, read_details, rover_form_element,
)
from src.char.WorkshopSource import load_settings, save_settings, workshop_title


def translate_ui(message):
    return og.app.tr(message) if og.app else message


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


def code_differences(current, incoming):
    """Lazily compare the exact sources that would be replaced, including each member's name."""
    return "\n".join(
        line for name in sorted(incoming)
        for line in difflib.unified_diff(current.get(name, "").splitlines(), incoming[name].splitlines(),
                                         fromfile=f"a/{name}.py", tofile=f"b/{name}.py", lineterm="")
    )


def add_code_differences(dialog, current, incoming):
    if not current or current == incoming:
        return

    def show_diff():
        review = Dialog(dialog, translate_ui("Code differences"), width=860, ok_text=translate_ui("Close"))
        review.set_cancel_visible(False)
        view = QPlainTextEdit(review.panel)
        view.setReadOnly(True)
        view.setLineWrapMode(QPlainTextEdit.NoWrap)
        view.setFixedHeight(min(430, max(120, dialog.height() - 180)))
        view.setPlainText(code_differences(current, incoming) or translate_ui("No code differences."))
        review.body.addWidget(view)
        run_dialog(review)

    button = Button(translate_ui("Code differences"), variant="subtle")
    button.clicked.connect(show_diff)
    dialog._buttons.insertWidget(0, button)


def resolve_editor_conflict(parent, name, current, draft):
    dialog = Dialog(parent, translate_ui("Team files changed on disk."), width=820,
                    ok_text=translate_ui("Cancel"))
    dialog.set_cancel_visible(False)
    diff = QPlainTextEdit(dialog.panel)
    diff.setReadOnly(True)
    diff.setLineWrapMode(QPlainTextEdit.NoWrap)
    diff.setFixedHeight(min(390, max(110, parent.height() - 200)))
    diff.setPlainText(code_differences({name: current}, {name: draft}) or translate_ui("No code differences."))
    dialog.body.addWidget(diff)
    dialog.add_button("reload", translate_ui("Reload from disk"))
    dialog.add_button("draft", translate_ui("Save draft as…"))
    run_dialog(dialog)
    return dialog.choice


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
    """导出队伍: 名称/作者/版本 + 三张角色卡(卡片顺序就是号位) + 场景 + 定位 + 说明。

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
        self.body.addWidget(Label(tr("Rotation type"), "secondary", self.panel))
        styles_row = QHBoxLayout()
        styles_row.setSpacing(6)
        self.style_buttons = {}
        for style in STYLES:
            button = Button(tr(STYLE_TEXT[style]), size="small")
            button.setCheckable(True)
            button.setChecked(style == details.get("style"))
            button.toggled.connect(lambda checked, value=style: self._on_style(value, checked))
            self.style_buttons[style] = button
            styles_row.addWidget(button)
        styles_row.addStretch(1)
        self.body.addLayout(styles_row)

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

    # ---- 号位 / 场景 / 定位 ----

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

    def _on_style(self, style, checked):
        """定位只能选一个。"""
        if not checked:
            return
        for key, button in self.style_buttons.items():
            if key != style and button.isChecked():
                button.blockSignals(True)
                button.setChecked(False)
                button.blockSignals(False)

    # ---- 校验 / 结果 ----

    def _collect(self):
        return {
            "scenes": [scene for scene in SCENES if self.scene_buttons[scene].isChecked()],
            "style": next((style for style in STYLES if self.style_buttons[style].isChecked()), None),
            "any_slot": self.any_slot_check.isChecked(),
            "members": [card.values() for card in self.cards],
            "notes": self.notes_edit.toPlainText(),
        }

    def _checked_details(self):
        """填全了返回整理好的 details, 没填全提示一句返回 None。"""
        try:
            return clean_details(self._collect(), self.team, need_style=True)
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
        details = self._details or clean_details(self._collect(), self.team, need_style=True)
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
