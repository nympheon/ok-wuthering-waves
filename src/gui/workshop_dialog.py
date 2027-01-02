"""Two-source package browser. Activation belongs to the team editor."""
import re
import threading
from datetime import datetime
from html import escape
from PySide6.QtCore import Qt, QSize, QTimer, Signal, Slot
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import (
    QCheckBox, QAbstractItemView, QHBoxLayout, QHeaderView, QLineEdit, QTableWidget, QTableWidgetItem,
    QTextEdit, QVBoxLayout,
)
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.inputs import ComboBox
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.kit.theme import theme
from ok import Logger
from src.char.CustomCharLoader import (
    TEAM_CODE_MODE_IMPORT, TEAM_IMPORT_SUFFIX, code_digest, get_custom_team_folder, get_english_char_name,
    normalize_team, read_team_manifest,
)
from src.char.TeamDetails import (
    SCENE_GENERAL, SCENE_TEXT, SCENES, STYLE_TEXT, STYLES, code_style, read_details, rover_form_element,
)
from src.coco.team_variants import is_pending_variant, list_team_variants, get_variant_folder
from src.char.Workshop import (
    cached_workshop_source,
    matches_workshop_team, group_workshop_codes, workshop_code_members, workshop_sources,
    workshop_team_members,
)
from src.gui.team_code_details import (
    TranslatedDialog, details_card_text, details_member_name, format_workshop_local_time, team_display_order,
)

logger = Logger.get_logger(__name__)

WORKSHOP_HEAD_SIZE = 26
WORKSHOP_UNTAGGED = "untagged"


class WorkshopBrowser(TranslatedDialog):
    """A per-opening snapshot of the two catalogues and the team used to query them."""

    import_requested = Signal(object)
    save_requested = Signal(object)
    batch_requested = Signal()
    source_finished = Signal(str, int, object, str, bool)
    SOURCES = ("coco", "wwlibrary")

    def __init__(self, codes=None, team_name=None, parent=None, team=None, *, fetch_source):
        super().__init__(parent, width=1100)
        self.fetch_source = fetch_source
        self.team = normalize_team(team) if team else None
        self.team_members = workshop_team_members(team) if team else []
        self._requests = {}
        self._pending = set()
        self._generation = {}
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
        self.style_filter_combo = ComboBox(parent=self.panel)
        self.style_filter_combo.addItem(self.tr("All rotation types"), "")
        for style in STYLES:
            self.style_filter_combo.addItem(self.tr(STYLE_TEXT[style]), style)
        self.style_filter_combo.addItem(self.tr("Untagged"), WORKSHOP_UNTAGGED)
        for combo in (self.source_filter_combo, self.char_filter_combo, self.scene_filter_combo,
                      self.style_filter_combo):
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
        generation = self._generation[source] = self._generation.get(source, 0) + 1
        self._pending.add(source)
        self.source_status[source].setToolTip("")
        self._update_sources()
        signal = self.source_finished
        fetch_source = self.fetch_source

        def runner():
            if generation == 1:
                try:
                    cached = cached_workshop_source(request)
                    if cached is not None:
                        signal.emit(source, generation, cached, "", False)
                except RuntimeError:
                    return
            try:
                result, error = fetch_source(request), ""
            except Exception as exc:
                result, error = None, str(exc)
            try:
                signal.emit(source, generation, result, error, True)
            except RuntimeError:  # The window was destroyed while a source was still loading.
                pass

        threading.Thread(target=runner, name="workshop-" + source, daemon=True).start()

    @Slot(str, int, object, str, bool)
    def _received(self, source, generation, result, error, final):
        if self._closed or self._generation.get(source) != generation or source not in self._pending:
            return
        if final:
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
            if state == "cached" and result.cached_at:
                stamp = datetime.fromtimestamp(result.cached_at).strftime("%Y-%m-%d %H:%M")
                text += " · " + self.tr("Cached {time}").format(time=stamp)
            if loading:
                text = (text + " · " + self.tr("Refreshing…") if result else self.tr("Loading…"))
            elif state == "error":
                text = self.tr("Unavailable")
            self.source_status[source].setText(f"{source}  ·  {text}")
            self.retry_buttons[source].setText(self.tr("Refresh" if state == "online" else "Retry"))
            self.retry_buttons[source].setVisible(not loading and source in self._requests)
        if self.team:
            count = len(self.batch_codes())
            self.download_team_button.setText(self.tr("Save all for this team ({count})").format(count=count))
            self.download_team_button.setVisible(bool(count) and bool(self.filtered_codes))
            self.download_team_button.setEnabled(bool(count) and not self._downloading)

    def batch_codes(self):
        source = self.source_filter_combo.currentData()
        return tuple(c for c in self.same_team_codes if not source or source == c.get("source", "coco"))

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
        self.empty_label.setVisible(not self._cells and bool(self.empty_label.text()))
        self.details.setVisible(bool(self._cells) and (not self._narrow or show_detail))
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
        style_filter = self.style_filter_combo.currentData()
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
            style = code_style(code)
            if style_filter == WORKSHOP_UNTAGGED:
                if style is not None:
                    continue
            elif style_filter and style != style_filter:
                continue
            if query:
                fields = [code.get(key) for key in ("name", "title", "author", "description", "team", "filename")]
                fields.extend([self._team_display_text(code), *members])
                if query not in " ".join(str(text or "") for text in fields).casefold():
                    continue
            self.filtered_codes.append(code)
        self._update_sources()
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
            source = self.source_filter_combo.currentData()
            visible = [source] if source else self._requests
            loading = any(key in self._pending for key in visible)
            unavailable = any((entry := self._results.get(key)) is None or entry.status == "error"
                              for key in visible)
            if loading:
                text = self.tr("Loading…")
            elif unavailable:
                text = ""  # The source header already provides the error and a retry action.
            elif self.all_codes:
                text = self.tr("No shared code matches the search criteria.")
            else:
                text = self.tr("No packages available.")
            self.empty_label.setText(text)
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
                        item = QTableWidgetItem("")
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
                    tip_lines = [title]
                    style = code_style(code)
                    if style:
                        tip_lines.append(self.tr("Rotation type: {value}").format(value=self.tr(STYLE_TEXT[style])))
                    if code.get("filename"):
                        tip_lines.append(str(code.get("filename")))
                    item.setToolTip("\n".join(tip_lines))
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
            self.detail_text.clear()
            self.policy.clear()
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
        style = code_style(code)
        if style:
            scene.append(self.tr("Rotation type: {value}").format(value=self.tr(STYLE_TEXT[style])))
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
        self.local_label.setText(self.tr("Local copy") + " · " + self.tr(local[0]) if local else "")
        self.local_label.setVisible(bool(local))
        self.save_only_button.setVisible(bool(code))
        self.activate_button.setVisible(bool(code))
        self.local_button.setVisible(bool(local and local[2] and local[0] != "Local changes"
                                          and local[3].get("code_mode") == TEAM_CODE_MODE_IMPORT))
        self.local_button.setEnabled(available)
        self.save_only_button.setEnabled(available)
        self.activate_button.setEnabled(available)

    def refresh_local(self):
        self._local_versions.clear()
        self._local.clear()
        self._update_table()
