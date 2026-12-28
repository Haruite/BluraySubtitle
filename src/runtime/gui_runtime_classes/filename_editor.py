"""Edit the two filename formats for one output type at a time."""

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import (
    QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QPushButton,
    QSizePolicy, QStackedWidget, QStyle, QToolButton, QVBoxLayout, QWidget,
)

from src.core.filenames import FilenamePreferences, filename_example, filename_fields
from src.core.naming_text import LABEL_GROUPS, default_label, label_example
from .custom_table_widget import StyledComboBox
from .media_naming_editor import MediaNamingEditor
from .disc_translation_editor import DiscTranslationEditor


class FilenameEditor(QWidget):
    def __init__(self, translate, parent):
        super().__init__(parent)
        self.t = translate
        self.edits = {}
        self.errors = {}
        self.label_edits = {}
        self.label_errors = {}
        self.label_overrides = {}
        self.preview_updates = {}
        self.kinds = {
            "series": self.t("Series main"),
            "movie": self.t("Movie main"),
            "series_sp": self.t("Series SP"),
            "movie_sp": self.t("Movie SP"),
            "mixed_series": self.t("Series main (mixed)"),
            "mixed_movie": self.t("Movie main (mixed)"),
            "mixed_series_sp": self.t("Series SP (mixed)"),
            "mixed_movie_sp": self.t("Movie SP (mixed)"),
            "chapter_title": self.t("Chapter title naming"),
            "gallery_image": self.t("Gallery images"),
            "menu_image": self.t("Menu images"),
            "output_folder": self.t("Output Folder"),
            "diy_folder": self.t("DIY output folder"),
            "video_track": self.t("Video track name"),
            "audio_track": self.t("Audio track name"),
            "subtitle_track": self.t("Subtitle track name"),
        }
        self.media = MediaNamingEditor(self.t, self)
        self.descriptions = {
            "media": self.t("Video, audio and subtitles"),
            "video": self.t("Main video parameters"),
            "audio": self.t("Selected audio formats"),
            "subtitle": self.t("Selected subtitle formats"),
            "output_codec": self.t("Output codec"),
            "params": self.t("Track parameters"),
            "chroma": self.t("Chroma format"),
            "depth": self.t("Bit depth"),
            "hdr": self.t("Dynamic range"),
            "resolution": self.t("Source resolution"),
            "fps": self.t("Source frame rate"),
            "objects": self.t("Immersive audio"),
            "channels": self.t("Channels"),
            "rate": self.t("Sample rate"),
            "work": self.t("Work title"),
            "ep": self.t("Episode number, inferred if missing"),
            "folder": self.t("Folder or ISO filename"),
            "task": self.t("Task name, e.g. Remux"),
            "vol": self.t("Disc number"),
            "disc": self.t("Volume title"),
            "mpls": self.t("Playlist ID"),
            "sp": self.t("Suggested SP filename"),
            "number": self.t("SP number on this disc"),
            "main": self.t("Movie filename or disc title"),
            "state": self.t("Menu state or background"),
            "page": self.t("Menu page or background number"),
            "pid": self.t("IGS PID in hexadecimal"),
            "slot": self.t("Playlist track slot, e.g. A2"),
            "language": self.t("Output language code"),
            "codec": self.t("Source codec"),
            "role": self.t("Audio description or commentary"),
            "source": self.t("Playlist, clip or SP ID"),
        }
        layout = QVBoxLayout(self)
        rule = QLabel(self.t(
            "Omit paths and file extensions. Click to insert a placeholder. Use {index:02d} for two digits."
        ))
        rule.setWordWrap(True)
        top = QHBoxLayout()
        top.addWidget(rule, 1)
        restore = QPushButton(self.t("Restore filename defaults"))
        restore.setAutoDefault(False)
        restore.clicked.connect(lambda: self.set_templates(FilenamePreferences()))
        top.addWidget(restore)
        layout.addLayout(top)

        body = QHBoxLayout()
        layout.addLayout(body)
        layout.addStretch(1)
        self.selector = QListWidget(self)
        self.selector.setObjectName("filenameList")
        self.selector.setAccessibleName(self.t("Filenames"))
        self.selector.addItems(self.kinds.values())
        self.selector.addItem(self.t("Automatic naming text"))
        self.selector.addItem(self.t("Codecs and parameters"))
        self.selector.addItem(self.t("Disc text translation"))
        self.selector.setSizeAdjustPolicy(QListWidget.SizeAdjustPolicy.AdjustToContents)
        self.selector.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.selector.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body.addWidget(self.selector)
        self.pages = QStackedWidget(self)
        body.addWidget(self.pages, 1)
        for kind in self.kinds:
            page = QWidget()
            grid = QGridLayout(page)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(10)
            for column, key in enumerate((kind, kind + "_untitled")):
                grid.setColumnStretch(column, 1)
                grid.addWidget(self._case(key), 1, column)
            if kind.endswith("_track"):
                note = self.t("Blu-ray track names use the fallback when a required field is missing. "
                              "Leave a format empty for no name. Manual edits, including clearing a name, take priority.")
            elif kind.endswith("_folder"):
                note = self.t("Only the last folder name changes. Use {work} for a single work or {disc} for one disc. "
                              "Missing fields and mixed works use the fallback. Manually entered paths are preserved.")
            elif kind == "menu_image":
                note = self.t("Backgrounds have no IGS PID. Missing disc fields trigger the fallback. "
                              "With no disc fields, the title determines the format.")
            elif kind == "chapter_title":
                note = self.t("Use the fallback when the title is unavailable. Manual chapter titles take priority.")
            elif kind == "gallery_image":
                note = self.t("Use the fallback when the title is unavailable. Keep {index} to distinguish images.")
            else:
                note = self.t("Missing disc fields used in the format trigger the fallback. "
                              "With no disc fields, the title determines the format.")
                note += " " + self.t("Titles below the OCR confidence threshold count as missing.")
            if kind.endswith("series"):
                note += "\n" + self.t("With an episode title but no volume title, the default format uses "
                                      "the folder or ISO name.")
            if kind.endswith("movie"):
                note += "\n" + self.t("Multiple features on one disc are numbered automatically "
                                       "unless the format includes {index}.")
            if kind.startswith("mixed_"):
                note = self.t("Mixed input includes multiple series or movies. Episodes are numbered separately for each series.") + "\n" + note
            hint = QLabel(note)
            hint.setWordWrap(True)
            grid.addWidget(hint, 0, 0, 1, 2)
            self.pages.addWidget(page)
        self.pages.addWidget(self._labels_page())
        self.pages.addWidget(self.media)
        self.translation = DiscTranslationEditor(self.t, self)
        self.pages.addWidget(self.translation)
        self.media.changed.connect(self._refresh_media_previews)
        self.selector.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.selector.setCurrentRow(0)

    def _case(self, key):
        kind = key.removesuffix("_untitled")
        optional, fixed = filename_fields(key)
        heading = self.t("Disc information available") if optional else self.t("Fallback format")
        box = QGroupBox(heading)
        layout = QVBoxLayout(box)
        edit = self.edits[key] = QLineEdit(box)
        edit.setAccessibleName(f"{self.kinds[kind]} · {heading}")
        edit.setMinimumHeight(edit.fontMetrics().height() + 12)
        layout.addWidget(edit)
        preview_label = QLabel(self.t("Name preview"))
        preview_label.setObjectName("filenameHeading")
        layout.addWidget(preview_label)
        preview = QLabel(box)
        preview.setObjectName("filenamePreview")
        preview.setAccessibleName(preview_label.text())
        preview.setTextFormat(Qt.TextFormat.PlainText)
        preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        preview.setMinimumHeight(preview.fontMetrics().lineSpacing() * 2 + 10)
        preview.setWordWrap(True)
        layout.addWidget(preview)

        def update_preview(text):
            try:
                example = filename_example(key, text, FilenamePreferences(labels=self.label_overrides, media=self.media.value))
                self.errors.pop(key, None)
            except ValueError:
                if kind.endswith("_track"):
                    warning = self.t("Invalid track name format: {template}")
                elif kind == "chapter_title":
                    warning = self.t("Invalid chapter title format: {template}")
                elif kind.endswith("_folder"):
                    warning = self.t("Invalid folder name format: {template}")
                else:
                    warning = self.t("Invalid filename format: {template}")
                example = warning.format(template=text)
                self.errors[key] = example
            invalid = key in self.errors
            if preview.property("invalid") != invalid:
                preview.setProperty("invalid", invalid)
                preview.style().unpolish(preview)
                preview.style().polish(preview)
            if not example and kind.endswith("_track"):
                example = self.t("No track name")
            preview.setText(example)
            preview.setToolTip(example)

        self.preview_updates[key] = update_preview
        edit.textChanged.connect(update_preview)

        def insert(token):
            edit.setFocus()
            edit.insert(token)

        for label, fields in ((self.t("From the disc"), optional), (self.t("Always available"), fixed)):
            if not fields:
                continue
            header = QLabel(label)
            header.setObjectName("filenameHeading")
            layout.addWidget(header)
            items = QGridLayout()
            items.setColumnStretch(1, 1)
            items.setVerticalSpacing(4)
            layout.addLayout(items)
            for row, field in enumerate(fields):
                token = "{" + field + "}"
                button = QPushButton(token)
                button.setObjectName("filenameToken")
                button.setAutoDefault(False)
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.clicked.connect(lambda checked=False, value=token: insert(value))
                description = QLabel(self._description(kind, field))
                description.setWordWrap(True)
                button.setAccessibleName(f"{token} · {description.text()}")
                items.addWidget(button, row, 0)
                items.addWidget(description, row, 1)
        layout.addStretch(1)
        return box

    def _description(self, kind, field):
        if kind.endswith("_track"):
            if field == "title":
                return self.t("Recognized track name")
            if field == "pid":
                return self.t("Source PID in hexadecimal")
            if field == "index":
                return self.t("Slot number or clip track number")
        if field == "title":
            if kind == "chapter_title":
                return self.t("Recognized chapter title")
            if kind.endswith("_image"):
                return self.t("Recognized image title")
            return self.t("Menu or on-screen title")
        if field == "index":
            if kind == "chapter_title":
                return self.t("Chapter number in this file")
            if kind.endswith("_image"):
                return self.t("Image number in this folder")
            return self.t("Main output number on this disc")
        return self.descriptions[field]

    def _labels_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        hint = QLabel(self.t("Change text added by the program. Disc captions are preserved. "
                             "Clear a label to omit it. The cover name, SP folder and menu states cannot be empty."))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.groups = StyledComboBox(page)
        self.groups.addItems([
            self.t("Tracks and extras"), self.t("Programs and bonus features"), self.t("Disc notices and credits"),
            self.t("Angles and versions"), self.t("Chapter segments"), self.t("Menu image states"),
        ])
        layout.addWidget(self.groups)
        stack = QStackedWidget(page)
        layout.addWidget(stack)
        self.groups.currentIndexChanged.connect(stack.setCurrentIndex)
        self.label_status = QLabel()
        self.label_status.setTextFormat(Qt.TextFormat.PlainText)
        self.label_status.setObjectName("filenamePreview")
        self.label_status.setWordWrap(True)
        self.label_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.label_status)
        titles = {
            "Cover attachment": self.t("Cover attachment"),
            "SP folder": self.t("SP folder"), "SP prefix": self.t("SP prefix"),
            "SubPath track": self.t("SubPath track"), "NC": self.t("Credits off"),
            "Segment start": self.t("Segment start"), "Segment end": self.t("Segment end"),
            "Chapter boundary": self.t("Chapter boundary"), "Segment suffix": self.t("Segment suffix"),
            "normal_start": self.t("Normal · Start"), "normal_stop": self.t("Normal · End"),
            "selected_start": self.t("Selected · Start"), "selected_stop": self.t("Selected · End"),
            "activated_start": self.t("Activated · Start"), "activated_stop": self.t("Activated · End"),
            "background": self.t("Menu background"),
        }
        for i, keys in enumerate(LABEL_GROUPS):
            group = QWidget()
            grid = QGridLayout(group)
            grid.setContentsMargins(0, 6, 0, 0)
            grid.setColumnStretch(1, 1)
            for row, key in enumerate(keys):
                text = titles.get(key) or self.t(key)
                if "{" in text:
                    text = text.format(number=2, first=2, last=4)
                label = QLabel(text)
                label.setWordWrap(True)
                grid.addWidget(label, row, 0)
                edit = QLineEdit()
                edit.setAccessibleName(text)
                edit.setToolTip(default_label(key, self.t))
                edit.setPlaceholderText(self.t("Omitted"))
                edit.textChanged.connect(lambda value, k=key: self._label_changed(k, value))
                grid.addWidget(edit, row, 1)
                self.label_edits[key] = (i, edit)
                reset = QToolButton()
                reset.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload))
                reset.setToolTip(self.t("Restore defaults") + " · " + default_label(key, self.t))
                reset.setAccessibleName(f"{text} · {reset.toolTip()}")
                reset.clicked.connect(lambda checked=False, k=key: self._reset_label(k))
                grid.addWidget(reset, row, 2)
            grid.setRowStretch(len(keys), 1)
            stack.addWidget(group)
        self.groups.currentIndexChanged.connect(lambda _: self.label_status.clear())
        return page

    def _reset_label(self, key):
        edit = self.label_edits[key][1]
        value = default_label(key, self.t)
        with QSignalBlocker(edit):
            edit.setText(value)
        self._label_changed(key, value, reset=True)

    def _label_changed(self, key, value, *, reset=False):
        try:
            example = label_example(key, value)
            self.label_errors.pop(key, None)
            if reset:
                self.label_overrides.pop(key, None)
            else:
                self.label_overrides[key] = value
            if key in ("SP prefix", "SP folder", "normal_start", "Audio commentary"):
                for field, update in self.preview_updates.items():
                    if field.removesuffix("_untitled").endswith(("_sp", "menu_image", "audio_track")):
                        update(self.edits[field].text())
            if key in ("SP prefix", "SP folder", "Menu", "Top menu", "Pop-up menu", "Script gallery"):
                formats = FilenamePreferences(labels=self.label_overrides)
                text = formats.label(key) if key not in ("SP prefix", "SP folder") else formats.label("Menu")
                example = f'{formats.label("SP folder")}/{formats.label("SP prefix")}01 {text}'.strip()
            elif key == "Cover attachment":
                example += ".jpg"
            example = example or self.t("Omitted")
        except ValueError:
            example = self.t("Invalid naming text: {template}").format(template=value)
            self.label_errors[key] = example
        self.label_status.setProperty("invalid", key in self.label_errors)
        self.label_status.style().unpolish(self.label_status)
        self.label_status.style().polish(self.label_status)
        self.label_status.setText(example)

    def _refresh_media_previews(self):
        for key, update in self.preview_updates.items():
            update(self.edits[key].text())

    def set_templates(self, preferences):
        self.label_overrides = dict(preferences.labels)
        self.label_errors.clear()
        for key, (_, edit) in self.label_edits.items():
            with QSignalBlocker(edit):
                edit.setText(preferences.labels.get(key, default_label(key, self.t)))
        self.label_status.clear()
        for key, edit in self.edits.items():
            with QSignalBlocker(edit):
                edit.setText(getattr(preferences, key))
        self.media.set_value(preferences.media)
        self.translation.set_value(preferences.translation)

    def focus_invalid_format(self):
        if self.translation.error:
            self.selector.setCurrentRow(len(self.kinds) + 2)
            self.translation.readings.setFocus()
            return self.translation.error
        if self.media.error:
            self.selector.setCurrentRow(len(self.kinds) + 1)
            self.media.focus_invalid()
            return self.media.error
        if self.label_errors:
            key = next(iter(self.label_errors))
            group, edit = self.label_edits[key]
            self.selector.setCurrentRow(len(self.kinds))
            self.groups.setCurrentIndex(group)
            self.label_status.setText(self.label_errors[key])
            edit.setFocus()
            edit.selectAll()
            return self.label_errors[key]
        key = next(key for key in self.edits if key in self.errors)
        self.selector.setCurrentRow(tuple(self.kinds).index(key.removesuffix("_untitled")))
        self.edits[key].setFocus()
        self.edits[key].selectAll()
        return self.errors[key]

    def preferences(self):
        return FilenamePreferences(labels=dict(self.label_overrides), media=self.media.value,
                                   translation=self.translation.value(),
                                   **{key: edit.text() for key, edit in self.edits.items()})
