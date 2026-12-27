"""Shared spelling and grouping rules for the media fields in output names."""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy,
    QStackedWidget, QVBoxLayout, QWidget,
)

from src.core.media_naming import AUDIO_PARTS, TOKEN_GROUPS, VIDEO_PARTS, MediaNaming, MediaNamingError
from .custom_table_widget import StyledComboBox


class MediaNamingEditor(QWidget):
    changed = pyqtSignal()

    def __init__(self, translate, parent):
        super().__init__(parent)
        self.t = translate
        self.value = MediaNaming()
        self.error = ""
        self.invalid_key = ""
        self.loading = False
        self.aliases = {}
        self.parts = {}
        self.edits = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.sections = StyledComboBox(self)
        self.sections.addItems([
            self.t("Parameters and counts"), self.t("Video codecs"), self.t("Chroma and bit depth"),
            self.t("Dynamic range and immersive audio"), self.t("Audio codecs"), self.t("Subtitle codecs"),
            self.t("Video resolutions"), self.t("Frame rates"), self.t("Channels and sample rates"),
        ])
        row.addWidget(self.sections, 1)
        restore = QPushButton(self.t("Restore defaults"))
        restore.setAutoDefault(False)
        restore.clicked.connect(lambda: self.set_value(MediaNaming()))
        row.addWidget(restore)
        layout.addLayout(row)
        self.preview = QLabel()
        self.preview.setTextFormat(Qt.TextFormat.PlainText)
        self.preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.preview.setObjectName("filenamePreview")
        self.preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.preview.setMinimumHeight(self.preview.fontMetrics().lineSpacing() * 2 + 10)
        self.preview.setWordWrap(True)
        layout.addWidget(self.preview)
        stack = QStackedWidget()
        layout.addWidget(stack)
        self.sections.currentIndexChanged.connect(stack.setCurrentIndex)
        stack.addWidget(self._rules())
        for group in TOKEN_GROUPS:
            page = QWidget()
            grid = QGridLayout(page)
            grid.setContentsMargins(0, 4, 0, 0)
            hint = QLabel(self.t("Edit the spelling used in filenames and track names. Clear a field to restore its default."))
            hint.setWordWrap(True)
            grid.addWidget(hint, 0, 0, 1, 2)
            for i, token in enumerate(group, 1):
                label = QLabel(token)
                edit = QLineEdit()
                edit.setAccessibleName(token)
                edit.setPlaceholderText(token)
                edit.textChanged.connect(self._update)
                self.aliases[token] = edit
                grid.addWidget(label, i, 0)
                grid.addWidget(edit, i, 1)
            grid.setColumnStretch(1, 1)
            grid.setRowStretch(len(group) + 1, 1)
            stack.addWidget(page)

    def _rules(self):
        page = QWidget()
        grid = QGridLayout(page)
        grid.setContentsMargins(0, 4, 0, 0)
        hint = QLabel(self.t("Only the main video is included. Audio and subtitles with matching parameters are "
                             "grouped in selection order. Leave a count suffix empty to list each track."))
        hint.setWordWrap(True)
        grid.addWidget(hint, 0, 0, 1, 3)
        names = {
            "codec": self.t("Output codec"), "chroma": self.t("Chroma format"), "depth": self.t("Bit depth"),
            "hdr": self.t("Dynamic range"), "resolution": self.t("Source resolution"), "fps": self.t("Source frame rate"),
            "objects": self.t("Immersive audio"), "channels": self.t("Channels"), "rate": self.t("Sample rate"),
        }
        for start, key, parts, heading in (
                (1, "video", VIDEO_PARTS, self.t("Main video parameters")),
                (4, "audio", AUDIO_PARTS, self.t("Audio parameters"))):
            label = QLabel(heading)
            label.setObjectName("filenameHeading")
            grid.addWidget(label, start, 0, 1, 3)
            self.parts[key] = {}
            for i, part in enumerate(parts):
                box = QCheckBox(names[part])
                box.setEnabled(part != "codec")
                box.toggled.connect(self._update)
                self.parts[key][part] = box
                grid.addWidget(box, start + 1 + i // 3, i % 3)
        for i, (key, caption) in enumerate((
                ("separator", self.t("Parameter separator")),
                ("audio_join", self.t("Audio type separator")),
                ("audio_count", self.t("Audio count suffix")),
                ("subtitle_join", self.t("Subtitle type separator")),
                ("subtitle_count", self.t("Subtitle count suffix"))), 7):
            grid.addWidget(QLabel(caption), i, 0)
            edit = QLineEdit()
            edit.setAccessibleName(caption)
            edit.textChanged.connect(self._update)
            self.edits[key] = edit
            grid.addWidget(edit, i, 1, 1, 2)
        tip = QLabel(self.t("Use {count} for the number of matching tracks. For example, x{count} produces x2."))
        tip.setWordWrap(True)
        grid.addWidget(tip, 12, 0, 1, 3)
        grid.setRowStretch(13, 1)
        return page

    def set_value(self, value):
        self.loading = True
        for key, edit in self.edits.items():
            edit.setText(getattr(value, key))
        for key, boxes in self.parts.items():
            parts = getattr(value, key).split()
            for part, box in boxes.items():
                box.setChecked(part in parts)
        for token, edit in self.aliases.items():
            edit.setText(value.aliases.get(token, ""))
        self.loading = False
        self._update()

    def focus_invalid(self):
        key = self.invalid_key
        if key in self.aliases:
            self.sections.setCurrentIndex(next(i for i, group in enumerate(TOKEN_GROUPS, 1) if key in group))
            edit = self.aliases[key]
        else:
            self.sections.setCurrentIndex(0)
            edit = self.edits[key]
        edit.setFocus()
        edit.selectAll()

    def _update(self):
        if self.loading:
            return
        value = MediaNaming(
            aliases={token: e.text().strip() for token, e in self.aliases.items() if e.text().strip()},
            **{key: edit.text() for key, edit in self.edits.items()},
            **{key: " ".join(part for part, box in boxes.items() if box.isChecked())
               for key, boxes in self.parts.items()},
        )
        try:
            value.validate()
        except MediaNamingError as error:
            self.invalid_key = error.key
            self.error = str(error)
        else:
            self.error = ""
            self.value = value
            self.changed.emit()
        self.preview.setText(self.error or self.value.example()["media"])
        self.preview.setToolTip(self.preview.text())
        if self.preview.property("invalid") != bool(self.error):
            self.preview.setProperty("invalid", bool(self.error))
            self.preview.style().unpolish(self.preview)
            self.preview.style().polish(self.preview)
