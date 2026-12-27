"""Edit a volume without writing back to the source disc."""
from base64 import b64encode
from html import escape
from pathlib import Path

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from src.bdmv.metadata import Title, read_cover, volume_title
from .custom_table_widget import StyledComboBox
from .widget_animations import MediaDetailsDialog


class DiscMetadataCell(QWidget):
    """A clickable title or thumbnail that follows the disc when its table row moves."""

    def __init__(self, source, *, cover=False):
        super().__init__()
        self.source = source
        self.is_cover = cover
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.button = QToolButton(self)
        self.button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.button.clicked.connect(self._edit)
        layout.addWidget(self.button)
        if not cover:
            self.label = QLabel(self.button)
            self.label.setTextFormat(Qt.TextFormat.PlainText)
            self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.label.setWordWrap(True)
            self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
            title_layout = QVBoxLayout(self.button)
            title_layout.setContentsMargins(8, 4, 8, 4)
            title_layout.addWidget(self.label)
        self._image = None

    def refresh(self):
        t = self.source.gui.t
        if self.is_cover:
            image = self.source.cover
            self.button.setAccessibleName(t("Cover"))
            self.button.setText("" if image else t("No cover"))
            if image is not self._image:
                self._image = image
                pixmap = QPixmap()
                if image:
                    pixmap.loadFromData(image.preview)
                self.button.setIcon(QIcon(pixmap) if image else QIcon())
                if image:
                    encoded = b64encode(image.preview).decode("ascii")
                    self.button.setToolTip(f'<img src="data:image/png;base64,{encoded}"><br>'
                                           f'{escape(Path(image.path).name)} · {image.size[0]} × {image.size[1]}')
            if not image:
                self.button.setToolTip(t("Choose image"))
        else:
            title = self.source.title_override or self.source.preferred
            displayed = self.source.display_title(title.text)
            self.button.setAccessibleName(displayed)
            self.label.setText(displayed)
            lines = [title.text, title.source or t("Custom title")]
            if work := self.source.display_title(self.source.work):
                lines.append(f'{t("Work title")} · {work}')
            lines.extend(f"{item.source} · {item.text}" for item in self.source.metadata.titles
                         if item != title and item.language)
            self.button.setToolTip("<br>".join(escape(line) for line in lines))
        self._fit()

    def _fit(self):
        width = max(1, self.width() - 24)
        if self.is_cover and self._image:
            size = QSize(*self._image.size).scaled(width, min(110, max(1, self.height() - 20)),
                                                   Qt.AspectRatioMode.KeepAspectRatio)
            self.button.setIconSize(size)
            height = size.height() + 12
        else:
            height = self.button.fontMetrics().height() + 14
            if not self.is_cover:
                height = max(height, self.label.heightForWidth(width) + 12)
        self.button.setFixedHeight(min(height, max(1, self.height() - 8)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _edit(self):
        gui = self.source.gui
        dialog = DiscMetadataDialog(self.source, cover=self.is_cover)
        gui._apply_window_opacity(dialog)
        if dialog.exec():
            if self.is_cover:
                self.refresh()
            else:
                gui._apply_filename_preferences()
        dialog.deleteLater()


class DiscMetadataDialog(MediaDetailsDialog):
    def __init__(self, source, *, cover):
        super().__init__(source.gui)
        t = source.gui.t
        self.source = source
        self.setWindowTitle(t("Cover image") if cover else t("Disc title"))
        self.resize(min(620, self.screen().availableGeometry().width() - 40), 420 if cover else 152)
        layout = QVBoxLayout(self)
        self.options = StyledComboBox(self)
        self.options.addItem(t("Auto"), None)
        self.apply_button = QPushButton(t("Apply"), self)
        if cover:
            self._build_cover(layout, t)
            current = source.cover_override
        else:
            for title in source.metadata.titles:
                text = source.translations.get(("disc", title.text), title.text)
                if text != title.text:
                    text = f"{text} · {title.text}"
                self.options.addItem(f"{title.source} · {text}" if title.language else text, title)
            current = source.title_override
            if current and not current.source:
                self.options.addItem(t("Custom title"), current)
            layout.addWidget(self.options)
            self.edit = QLineEdit(source.title, self)
            self.edit.setClearButtonEnabled(True)
            self.edit.textChanged.connect(lambda text: self.apply_button.setEnabled(bool(text.strip())))
            layout.addWidget(self.edit)
        for i in range(self.options.count()):
            if self.options.itemData(i) == current:
                self.options.setCurrentIndex(i)
                break
        if cover:
            self.options.currentIndexChanged.connect(self._preview)
            self._preview()
            self.apply_button.clicked.connect(self._apply_cover)
        else:
            self.options.activated.connect(self._title_changed)
            self.apply_button.clicked.connect(self._apply_title)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(self.apply_button)
        cancel = QPushButton(t("Cancel"), self)
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        layout.addLayout(actions)

    def _build_cover(self, layout, t):
        source = self.source
        self.options.addItem(t("No cover"), "")
        for cover in source.metadata.covers:
            self._add(cover)
        if source.cover_override and source.cover_override not in source.metadata.covers:
            self._add(source.cover_override)
        line = QHBoxLayout()
        line.addWidget(self.options, 1)
        choose = QPushButton(t("Choose image"), self)
        choose.clicked.connect(self._choose)
        line.addWidget(choose)
        layout.addLayout(line)
        self.preview = QLabel(self)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumHeight(100)
        layout.addWidget(self.preview, 1)
        self.caption = QLabel(self)
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        self.caption.setWordWrap(True)
        layout.addWidget(self.caption)

    def _add(self, cover):
        w, h = cover.size
        self.options.addItem(f"{Path(cover.path).name} · {w} × {h} · {cover.format}", cover)
        self.options.setItemData(self.options.count() - 1, cover.path, Qt.ItemDataRole.ToolTipRole)

    def _choose(self):
        path, _ = QFileDialog.getOpenFileName(self, self.source.gui.t("Choose image"), "",
                                                  "PNG / JPEG (*.png *.jpg *.jpeg *.PNG *.JPG *.JPEG)")
        if path:
            cover = read_cover(path)
            if not cover:
                self.source.gui._show_error_dialog(self.source.gui.t("Cover image unavailable · {path}").format(path=path))
                return
            self._add(cover)
            self.options.setCurrentIndex(self.options.count() - 1)

    def _title_changed(self):
        self.edit.setText((self.options.currentData() or self.source.preferred).text)

    def _preview(self):
        cover = self.options.currentData()
        if cover is None:
            cover = self.source.preferred_cover
        self.preview.clear()
        self.caption.clear()
        self.caption.setToolTip('')
        if cover:
            pixmap = QPixmap()
            pixmap.loadFromData(cover.preview)
            self.preview.setPixmap(pixmap)
            self.caption.setText(f"{Path(cover.path).name} · {cover.size[0]} × {cover.size[1]} · {cover.format}")
            self.caption.setToolTip(cover.path)
        else:
            self.preview.setText(self.source.gui.t("No cover"))

    def _apply_cover(self):
        self.source.cover_override = self.options.currentData()
        self.accept()

    def _apply_title(self):
        title = self.options.currentData()
        text = volume_title(self.edit.text())
        if text != (title or self.source.preferred).text:
            title = Title(text, "", thumbnails=(title or self.source.preferred).thumbnails)
        self.source.title_override = title
        self.accept()
