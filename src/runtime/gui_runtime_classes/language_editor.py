"""Compare and edit aligned interface strings without changing their source rows."""

from pathlib import Path

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from src.core.i18n import catalogs, mpv_catalogs
from src.core.tool_paths import default_mpv_config_directory, tool_path
from src.runtime.mpv_menu import player_text, uosc_locale
from .add_language import AddLanguageDialog
from .custom_table_widget import StyledComboBox, UiLanguageCombo
from .widget_animations import AnimatedDialog, AnimatedMessageBox


class LanguageEditor(AnimatedDialog):
    def __init__(self, language, translate, parent):
        super().__init__(parent)
        self.t = translate
        self.catalog = catalogs()
        self.drafts = {"ui": {code: texts.copy() for code, texts in self.catalog.texts.items()}}
        self.additions = {"ui": {}, "mpv": {}}
        self.edits = self.drafts["ui"]
        self.setWindowTitle(self.t("Compare and edit languages"))
        self.resize(1000, 700)
        layout = QVBoxLayout(self)
        toolbar = QHBoxLayout()
        layout.addLayout(toolbar)
        self.group = StyledComboBox(self)
        self.group.setAccessibleName(self.t("Text group"))
        self.group.addItem(self.t("Application interface"), "ui")
        if mpv_catalogs().messages["en"]:
            self.group.addItem(self.t("mpv"), "mpv")
        toolbar.addWidget(self.group)
        self.left_language = UiLanguageCombo(self)
        self.right_language = UiLanguageCombo(self)
        self.left_language.setCurrentIndex(self.left_language.findData("en"))
        target = self.right_language.findData(language)
        if target <= 0 and self.right_language.count() > 1:
            target = 1
        self.right_language.setCurrentIndex(max(0, target))
        for caption, combo in ((self.t("Left language"), self.left_language),
                               (self.t("Right language"), self.right_language)):
            label = QLabel(caption, self)
            label.setBuddy(combo)
            toolbar.addWidget(label)
            toolbar.addWidget(combo)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText(self.t("Search by text or line number"))
        self.search.setClearButtonEnabled(True)
        self.filter = StyledComboBox(self)
        self.filter.addItem(self.t("All strings"), "all")
        self.filter.addItem(self.t("Modified strings"), "modified")
        self.filter.addItem(self.t("Untranslated strings"), "untranslated")
        self.count = QLabel(self)
        toolbar.addWidget(self.search, 1)
        toolbar.addWidget(self.filter)
        toolbar.addWidget(self.count)

        self.table = QTableWidget(len(self.edits["en"]), 2, self)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(self.fontMetrics().height() + 10)
        layout.addWidget(self.table, 1)
        self.editors = []
        self.labels = []
        self.restore = []
        fields = QGridLayout()
        layout.addLayout(fields)
        for column in range(2):
            header = QHBoxLayout()
            label = QLabel(self)
            self.labels.append(label)
            header.addWidget(label)
            header.addStretch()
            restore = QPushButton(self.t("Restore original"), self)
            restore.clicked.connect(lambda checked=False, col=column: self._restore(col))
            self.restore.append(restore)
            header.addWidget(restore)
            fields.addLayout(header, 0, column)
            editor = QPlainTextEdit(self)
            editor.setTabChangesFocus(True)
            editor.setMinimumHeight(self.fontMetrics().height() * 4)
            editor.setMaximumHeight(self.fontMetrics().height() * 7)
            editor.textChanged.connect(lambda col=column: self._edited(col))
            self.editors.append(editor)
            label.setBuddy(editor)
            fields.addWidget(editor, 1, column)
            fields.setColumnStretch(column, 1)

        bottom = QHBoxLayout()
        layout.addLayout(bottom)
        self.location = QLabel(self)
        self.location.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.location.setWordWrap(True)
        bottom.addWidget(self.location, 1)
        add = QPushButton(self.t("Add language"), self)
        add.setEnabled(self.catalog.language_directory is not None)
        add.clicked.connect(self._add_language)
        bottom.addWidget(add)
        save = QPushButton(self.t("Save"), self)
        save.clicked.connect(self.accept)
        cancel = QPushButton(self.t("Cancel"), self)
        cancel.clicked.connect(self.reject)
        bottom.addWidget(save)
        bottom.addWidget(cancel)
        self.table.currentCellChanged.connect(self._select)
        self.table.cellDoubleClicked.connect(lambda row, col: self.editors[col].setFocus())
        self.group.currentIndexChanged.connect(self._change_group)
        self.left_language.currentIndexChanged.connect(self._populate)
        self.right_language.currentIndexChanged.connect(self._populate)
        self.filter.currentIndexChanged.connect(self._filter_rows)
        self.search.textChanged.connect(self._filter_rows)
        self._populate()

    def _add_language(self):
        if self.group.findData("mpv") >= 0 and "mpv" not in self.drafts:
            self.drafts["mpv"] = {code: texts.copy() for code, texts in mpv_catalogs().texts.items()}
        dialog = AddLanguageDialog(self.drafts, self.left_language.currentData(), self.t, self)
        dialog.setWindowOpacity(self.windowOpacity())
        if dialog.exec() == AnimatedDialog.DialogCode.Accepted:
            for group, texts in dialog.result_groups.items():
                if dialog.name in self.drafts[group]:
                    # An incomplete source translation must not erase existing target rows.
                    current = self.drafts[group][dialog.name]
                    for row, text in enumerate(texts):
                        if text.strip():
                            current[row] = text
                else:
                    self.additions[group][dialog.name] = texts
                    self.drafts[group][dialog.name] = texts.copy()
            with QSignalBlocker(self.left_language), QSignalBlocker(self.right_language):
                for combo in (self.left_language, self.right_language):
                    if combo.findData(dialog.name) < 0:
                        combo.addItem(dialog.name, dialog.name)
                self.left_language.setCurrentIndex(self.left_language.findData(dialog.source.currentData()))
                self.right_language.setCurrentIndex(self.right_language.findData(dialog.name))
            self.filter.setCurrentIndex(0)
            self.search.clear()
            self._populate()
        dialog.deleteLater()

    def _change_group(self):
        group = self.group.currentData()
        self.catalog = mpv_catalogs() if group == "mpv" else catalogs()
        if group not in self.drafts:
            self.drafts[group] = {code: texts.copy() for code, texts in self.catalog.texts.items()}
        self.edits = self.drafts[group]
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self.edits["en"]))
            for combo in (self.left_language, self.right_language):
                selected = combo.currentData()
                with QSignalBlocker(combo):
                    combo.clear()
                    for code in self.edits:
                        combo.addItem(self.catalog.languages.get(code, code), code)
                    combo.setCurrentIndex(max(0, combo.findData(selected)))
        self._populate()

    def _populate(self):
        location = self.t("Save changes to {path}").format(path=self.catalog.user_directory)
        if self.additions[self.group.currentData()]:
            location = self.t("Save new languages to {path}").format(path=self.catalog.language_directory) + "\n" + location
        self.location.setText(location)
        self.blank = (self.t("Leave blank to use the player’s default translation.") if self.catalog.player
                      else self.t("Leave blank to use English."))
        self.codes = (self.left_language.currentData(), self.right_language.currentData())
        self.native = {}
        if self.catalog.player:
            config = Path(tool_path("MPV_CONFIG_PATH") or default_mpv_config_directory())
            for code in set(self.codes):
                _, self.native[code], _ = uosc_locale(code, config)
        names = [self.catalog.languages.get(code, code) for code in self.codes]
        self.table.setHorizontalHeaderLabels(names)
        for column, code in enumerate(self.codes):
            self.labels[column].setText(names[column])
            for row in self.catalog.line_numbers.values():
                self._show_text(row, column)
        self._filter_rows()

    def _original(self, code, row):
        if code in self.additions[self.group.currentData()]:
            return self.additions[self.group.currentData()][code][row]
        return self.catalog.baselines.get(code, self.catalog.texts[code])[row]

    def _display_text(self, code, row):
        text = self.edits[code][row]
        if self.catalog.player:
            return player_text(code, row, self.native[code], text)
        return text

    def _show_text(self, row, column):
        code = self.codes[column]
        text = self.edits[code][row]
        item = self.table.item(row, column)
        if item is None:
            item = QTableWidgetItem()
            self.table.setItem(row, column, item)
        item.setText(self._display_text(code, row).replace("\n", " ↵ "))
        font = item.font()
        font.setBold(text != self._original(code, row))
        item.setFont(font)

    def _filter_rows(self):
        query = self.search.text().strip().casefold()
        mode = self.filter.currentData()
        visible = []
        for row, source in enumerate(self.catalog.originals["en"]):
            if not source:
                self.table.setRowHidden(row, True)
                continue
            texts = [self._display_text(code, row) for code in self.codes]
            if query.isdecimal():
                matches = query == str(row + 1)
            else:
                matches = (not query or any(query in text.casefold() for text in texts)
                           or any(query in self._original(code, row).casefold() for code in self.codes))
            if mode == "modified":
                matches = matches and any(self.edits[code][row] != self._original(code, row) for code in self.codes)
            elif mode == "untranslated":
                matches = matches and any(
                    code != "en" and (not text.strip() or text in (source, self.edits["en"][row]))
                    for code, text in zip(self.codes, texts)
                )
            self.table.setRowHidden(row, not matches)
            if matches:
                visible.append(row)
        self.count.setText(f"{len(visible)} / {len(self.catalog.line_numbers)}")
        if self.table.currentRow() not in visible:
            self.table.setCurrentCell(visible[0] if visible else -1, 0)
        self._select()

    def _select(self):
        row = self.table.currentRow()
        for column, code in enumerate(self.codes):
            editor = self.editors[column]
            text = self._display_text(code, row) if row >= 0 else ""
            with QSignalBlocker(editor):
                editor.setEnabled(row >= 0)
                source = self.catalog.originals["en"][row] if row >= 0 else ""
                hint = self.native.get(code, {}).get(source, self.blank)
                editor.setPlaceholderText("" if code == "en" else hint)
                editor.setPlainText(text)
            self.restore[column].setEnabled(row >= 0 and self.edits[code][row] != self._original(code, row))

    def _edited(self, column):
        row = self.table.currentRow()
        if row < 0:
            return
        code = self.codes[column]
        text = self.editors[column].toPlainText()
        self.edits[code][row] = text
        for index, selected in enumerate(self.codes):
            if selected != code:
                continue
            # Both selectors can point at the same draft.
            if index != column:
                with QSignalBlocker(self.editors[index]):
                    self.editors[index].setPlainText(text)
            self.restore[index].setEnabled(text != self._original(code, row))
            self._show_text(row, index)

    def _restore(self, column):
        self.editors[column].setPlainText(self._original(self.codes[column], self.table.currentRow()))

    def accept(self):
        try:
            catalogs().save(self.drafts["ui"], player_edits=self.drafts.get("mpv"), additions=self.additions)
        except (OSError, ValueError) as error:
            AnimatedMessageBox.warning(self, self.windowTitle(), self.t("Could not save translations. {error}").format(
                error=error))
            return
        super().accept()
