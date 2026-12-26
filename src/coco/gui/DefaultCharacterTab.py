from pathlib import Path

from PySide6.QtCore import QProcess, QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QCheckBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QSizePolicy, QVBoxLayout, QWidget)

from ok import Icon, og
from ok.ui.qt.kit.buttons import Button
from ok.ui.qt.kit.cards import Card
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.feedback import show_toast
from ok.ui.qt.kit.labels import Label
from ok.ui.qt.widget.CustomTab import CustomTab

from src.char.CharFactory import char_dict, request_char_reload
from src.char.CustomCharLoader import get_english_char_name
from src.coco.characters.defaults import COCO, NATIVE, set_all_sources, set_source, source_preferences, source_versions
from src.coco.characters.portraits import character_portrait
from src.coco.gui.compact import compact_page

PROJECT = Path(__file__).resolve().parents[3]


class DefaultCharacterTab(CustomTab):
    icon = Icon.PEOPLE

    def __init__(self):
        super().__init__()
        self.versions = source_versions()
        self.native_versions = dict(self.versions[NATIVE])
        classes = {info['cls'] for info in char_dict.values()}
        self.characters = {cls.__name__: self.tr(get_english_char_name(cls)) for cls in classes}
        self.choices = source_preferences()
        self._selected = None
        self._history_started = False
        self.history = None

        compact_page(self, nested=True)
        rule = Label(self.tr('A matched team uses its own code. These defaults apply to other lineups.'), 'caption', self)
        rule.setWordWrap(True)
        self.summary_label = Label('', 'strong', self, word_wrap=True)
        intro = QVBoxLayout()
        intro.setSpacing(4)
        intro.addWidget(self.summary_label)
        intro.addWidget(rule)

        all_native = Button(self.tr('Set All to Native'), size='small')
        all_native.clicked.connect(lambda: self._confirm_select_all(NATIVE))
        all_coco = Button(self.tr('Set All to Coco'), variant='tonal', size='small')
        all_coco.clicked.connect(lambda: self._confirm_select_all(COCO))
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addLayout(intro, 1)
        header.addWidget(all_native, alignment=Qt.AlignmentFlag.AlignTop)
        header.addWidget(all_coco, alignment=Qt.AlignmentFlag.AlignTop)
        self.addLayout(header)

        self.search = QLineEdit()
        self.search.setPlaceholderText(self.tr('Search characters'))
        self.search.setClearButtonEnabled(True)
        self.has_coco = QCheckBox(self.tr('Show characters with a coco version'))
        self.list = QListWidget()
        self.list.setIconSize(QSize(36, 36))
        self.list.setUniformItemSizes(True)
        self.list.setMinimumHeight(246)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        picker = Card()
        picker.setMinimumWidth(230)
        picker_layout = QVBoxLayout(picker)
        picker_layout.setContentsMargins(14, 14, 14, 14)
        picker_layout.setSpacing(10)
        picker_layout.addWidget(self.search)
        picker_layout.addWidget(self.has_coco)
        picker_layout.addWidget(self.list)

        self.avatar = QLabel()
        self.avatar.setFixedSize(56, 56)
        self.avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.character_title = Label('', 'subtitle')
        self.current_source = Label('', 'caption')
        self.current_source.setWordWrap(True)
        selection = QHBoxLayout()
        selection.addWidget(self.avatar)
        selection_text = QVBoxLayout()
        selection_text.setSpacing(4)
        selection_text.addWidget(self.character_title)
        selection_text.addWidget(self.current_source)
        selection.addLayout(selection_text, 1)

        details = QVBoxLayout()
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(14)
        details.addLayout(selection)
        self.cards = {}
        for key, name, repository in ((NATIVE, 'EchoDesk Native', 'ok-oldking/ok-wuthering-waves'),
                                      (COCO, 'coco Enhanced', 'wk321425/coco-ww')):
            card = Card()
            layout = QVBoxLayout(card)
            layout.setContentsMargins(15, 12, 15, 12)
            layout.setSpacing(6)
            title = Label(self.tr(name), 'subtitle')
            layout.addWidget(title)
            layout.addWidget(Label(repository, 'caption'))
            date = Label('', 'caption')
            date.setWordWrap(True)
            layout.addWidget(date)
            button = Button(self.tr('Use as default'), variant='primary')
            button.clicked.connect(lambda checked=False, key=key: self._select_source(key))
            layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
            self.cards[key] = date, button
            details.addWidget(card)
        details.addStretch(1)
        detail_widget = QWidget()
        detail_widget.setLayout(details)
        detail_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        layout = QHBoxLayout()
        layout.setSpacing(14)
        layout.addWidget(picker, 2)
        layout.addWidget(detail_widget, 3)
        self.addLayout(layout, stretch=1)

        self.search.textChanged.connect(self._filter)
        self.has_coco.toggled.connect(self._filter)
        self.list.currentItemChanged.connect(self._selection_changed)
        self._update_summary()
        self._filter()

    @property
    def name(self):
        return self.tr('Default Character Code')

    def showEvent(self, event):
        super().showEvent(event)
        if not self._history_started:
            self._history_started = True
            self.history = QProcess(self)
            self.history.setWorkingDirectory(str(PROJECT))
            self.history.finished.connect(self._history_loaded)
            self.history.start('git', ['--no-pager', 'log', '--no-renames', '--format=@%cs %H',
                                       '--name-only', '--', 'src/char'])

    def closeEvent(self, event):
        if self.history is not None and self.history.state() != QProcess.ProcessState.NotRunning:
            self.history.kill()
            self.history.waitForFinished(500)
        super().closeEvent(event)

    def _source(self, class_name):
        if class_name in self.versions[COCO] and self.choices.get(class_name) == COCO:
            return COCO
        return NATIVE

    def refresh_after_restore(self, paths):
        if any(path.name == 'default_character_sources.json' for path in paths):
            self.choices = source_preferences()
            self._update_summary()
            self._filter()

    def _update_summary(self):
        coco_available = len(self.versions[COCO])
        coco_selected = sum(1 for name in self.versions[COCO] if self.choices.get(name) == COCO)
        self.summary_label.setText(self.tr('{selected} of {total} enhanced versions enabled').format(
            selected=coco_selected, total=coco_available))

    def _item_text(self, class_name):
        source = self.tr('coco Enhanced' if self._source(class_name) == COCO else 'EchoDesk Native')
        return f'{self.characters[class_name]}  ·  {source}'

    def _filter(self):
        selected = self._selected
        query = self.search.text().strip().casefold()
        self.list.clear()
        selection = None
        for class_name, label in sorted(self.characters.items(), key=lambda item: item[1].casefold()):
            if query not in f'{label} {get_english_char_name(class_name)} {class_name}'.casefold():
                continue
            if self.has_coco.isChecked() and class_name not in self.versions[COCO]:
                continue
            item = QListWidgetItem(QIcon(character_portrait(class_name)), self._item_text(class_name))
            item.setToolTip(item.text())
            item.setSizeHint(QSize(0, 47))
            item.setData(Qt.ItemDataRole.UserRole, class_name)
            self.list.addItem(item)
            if class_name == selected:
                selection = item
        self.list.setCurrentItem(selection or self.list.item(0))
        if not self.list.count():
            self._update_details()

    def _selection_changed(self, current, _previous):
        self._selected = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        self._update_details()

    def _update_details(self):
        character = self._selected
        self.character_title.setText(self.characters.get(character, self.tr('No matching characters')))
        if character:
            pixmap = character_portrait(character)
            if not pixmap.isNull():
                ratio = max(1.0, float(self.devicePixelRatioF()))
                scaled = pixmap.scaled(
                    round(self.avatar.width() * ratio), round(self.avatar.height() * ratio),
                    Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
                )
                scaled.setDevicePixelRatio(ratio)
                self.avatar.setPixmap(scaled)
            else:
                self.avatar.clear()
        else:
            self.avatar.clear()
        self.avatar.setVisible(self.avatar.pixmap() is not None and not self.avatar.pixmap().isNull())
        self.current_source.setVisible(bool(character))
        active = self.choices.get(character, NATIVE)
        self.current_source.setText(self.tr('Selected default: {source}').format(
            source=self.tr('coco Enhanced' if active == COCO else 'EchoDesk Native')) if character else '')
        for key, (date, button) in self.cards.items():
            versions = self.native_versions if key == NATIVE else self.versions[COCO]
            version = versions.get(character)
            available = key == NATIVE or version is not None
            date.parentWidget().setVisible(bool(character) and (available or active == key))
            stamp = (version or {}).get('date')
            text = self.tr('Code updated on {date}').format(date=stamp) if stamp else ''
            if not available and active == key:
                text = self.tr('coco version unavailable')
            date.setText(text)
            date.setVisible(bool(text))
            date.setToolTip((version or {}).get('commit', ''))
            button.setText(self.tr('Selected' if character and active == key else 'Use as default'))
            button.set_variant('tonal' if active == key else 'primary')
            button.setEnabled(character is not None and active != key and (key == NATIVE or version is not None))

    def _reload_live_chars(self):
        request_char_reload(self.executor or getattr(og, 'executor', None))
        show_toast(self.window(), self.tr(
            'Changes apply before the next action in regular combat and from the next fight in endgame.'
        ), tone='success')

    def _confirm_select_all(self, key):
        target = self.tr('coco Enhanced' if key == COCO else 'EchoDesk Native')
        dialog = Dialog(
            self.window(),
            self.tr('Confirm batch switch'),
            self.tr('Set all supported characters to {target}?').format(target=target),
            ok_text=self.tr('Confirm'),
        )
        try:
            if dialog.exec():
                self._select_all_sources(key)
        finally:
            dialog.deleteLater()

    def _select_source(self, key):
        if self._selected is None:
            return
        set_source(self._selected, key)
        self.choices = source_preferences()
        self._update_summary()
        if self.list.currentItem() is not None:
            self.list.currentItem().setText(self._item_text(self._selected))
            self.list.currentItem().setToolTip(self.list.currentItem().text())
        self._update_details()
        self._reload_live_chars()

    def _select_all_sources(self, key):
        set_all_sources(key)
        self.choices = source_preferences()
        self._update_summary()
        for row in range(self.list.count()):
            item = self.list.item(row)
            item.setText(self._item_text(item.data(Qt.ItemDataRole.UserRole)))
            item.setToolTip(item.text())
        self._update_details()
        self._reload_live_chars()

    def _history_loaded(self, exit_code, _status):
        if exit_code != 0 or self.history is None:
            return
        found = {}
        stamp = None
        for line in bytes(self.history.readAllStandardOutput()).decode('utf-8', errors='replace').splitlines():
            if line.startswith('@'):
                date, commit = line[1:].split(maxsplit=1)
                stamp = {'date': date, 'commit': commit}
            elif stamp and line.endswith('.py'):
                class_name = Path(line).stem
                if class_name in self.characters:
                    found.setdefault(class_name, stamp)
        self.native_versions.update(found)
        self._update_details()
