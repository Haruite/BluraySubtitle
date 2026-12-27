"""Choose translation rules for Blu-ray metadata, leaving output templates untouched."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox, QFormLayout, QGridLayout, QLabel, QPlainTextEdit, QSizePolicy, QVBoxLayout, QWidget,
)

from src.core.disc_translation import DiscTranslation
from .custom_table_widget import StyledComboBox
from .translation_dialog import language_names


class DiscTranslationEditor(QWidget):
    def __init__(self, translate, parent):
        super().__init__(parent)
        self.t = translate
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        hint = QLabel(self.t("Apply to disc text in previews and output names. Manual edits and the original disc are preserved."))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.enabled = QCheckBox(self.t("Translate disc text"))
        self.romaji = QCheckBox(self.t("Prefer romaji for Japanese"))
        layout.addWidget(self.enabled)
        layout.addWidget(self.romaji)
        form = QFormLayout()
        layout.addLayout(form)
        self.source = StyledComboBox(self)
        self.target = StyledComboBox(self)
        self.source.addItem(self.t("Auto-detect"), "auto")
        for code, name in language_names().items():
            for combo in (self.source, self.target):
                combo.addItem(name, code)
        form.addRow(self.t("Source language"), self.source)
        form.addRow(self.t("Target language"), self.target)
        hint = QLabel(self.t("Romaji also works on its own. For kanji-only names, select Japanese if automatic detection is incorrect."))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        heading = QLabel(self.t("Text to convert"))
        heading.setObjectName("filenameHeading")
        layout.addWidget(heading)
        grid = QGridLayout()
        layout.addLayout(grid)
        self.fields = {}
        for i, (key, caption) in enumerate((
            ("disc", self.t("Work and volume titles")),
            ("titles", self.t("Episode, menu and extra titles")),
            ("tracks", self.t("Track names")),
            ("chapters", self.t("Chapter titles")),
            ("images", self.t("Gallery and menu image titles")),
        )):
            box = QCheckBox(caption)
            self.fields[key] = box
            grid.addWidget(box, i // 2, i % 2)
        heading = QLabel(self.t("Romaji corrections"))
        heading.setObjectName("filenameHeading")
        layout.addWidget(heading)
        self.readings = QPlainTextEdit()
        self.readings.setAccessibleName(heading.text())
        self.readings.setPlaceholderText(self.t("One name=reading per line. Longer names take priority."))
        self.readings.setFixedHeight(self.readings.fontMetrics().lineSpacing() * 4 + 14)
        self.readings.setTabChangesFocus(True)
        self.readings.textChanged.connect(self._validate)
        layout.addWidget(self.readings)
        self.error = ""
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.status)
        hint = QLabel(self.t("Cutlet uses the UniDic Lite dictionary. The dictionary and LibreTranslate models download only when needed and are reused offline."))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch(1)
        self.enabled.toggled.connect(self._update)
        self.romaji.toggled.connect(self._update)

    def _update(self):
        active = self.enabled.isChecked() or self.romaji.isChecked()
        self.target.setEnabled(self.enabled.isChecked())
        self.source.setEnabled(active)
        for box in self.fields.values():
            box.setEnabled(active)

    def _validate(self):
        try:
            self.value().validate()
        except ValueError as error:
            self.error = str(error)
        else:
            self.error = ""
        self.status.setText(self.error)
        self.status.setVisible(bool(self.error))

    def set_value(self, value):
        self.enabled.setChecked(value.enabled)
        self.romaji.setChecked(value.romaji)
        for key, box in self.fields.items():
            box.setChecked(getattr(value, key))
        self.source.setCurrentIndex(self.source.findData(value.source))
        self.target.setCurrentIndex(self.target.findData(value.target))
        self.readings.setPlainText(value.readings)
        self._update()
        self._validate()

    def value(self):
        return DiscTranslation(
            enabled=self.enabled.isChecked(), romaji=self.romaji.isChecked(),
            source=self.source.currentData(), target=self.target.currentData(),
            readings=self.readings.toPlainText(), **{k: box.isChecked() for k, box in self.fields.items()})
