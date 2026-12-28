"""Edit the ASS style for SRT-to-PGS conversion and preview it with libass."""

from contextvars import copy_context
from queue import Queue

from PyQt6.QtCore import QRect, QSize, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QImage, QLinearGradient, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QColorDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from src.core.ass_style import SrtStyle
from src.core.i18n import translate_text
from src.domain.subtitles.ass2sup import _render_bitmap, ass_renderer, sample_frame
from src.domain.subtitles.disc_subtitles import srt_dialogue
from .custom_table_widget import StyledComboBox
from .spin_box import StyledDoubleSpinBox, StyledSpinBox
from .widget_animations import AnimatedDialog


class _PreviewWorker(QThread):
    frame = pyqtSignal(int, object, str)

    def __init__(self, font_directory, libass_path):
        super().__init__(QApplication.instance())
        self.font_directory = font_directory
        self.libass_path = libass_path
        self.requests = Queue()
        self.context = copy_context()

    def run(self):
        self.context.run(self._render)

    def _render(self):
        # Keep the extra fonts loaded while the user adjusts the style.
        try:
            with ass_renderer(1920, 1080, self.font_directory, self.libass_path) as renderer:
                while (request := self.requests.get()) is not None:
                    if not self.requests.empty():
                        continue
                    revision, style, text = request
                    script = style.header() + "\n" + srt_dialogue(0, 90000, text) + "\n"
                    with sample_frame(renderer, script) as frame:
                        image = _render_bitmap(frame, 1920, 1080)
                    self.frame.emit(revision, image, "")
        except (OSError, RuntimeError, ValueError) as error:
            self.frame.emit(-1, None, translate_text("Subtitle preview failed. {error}").format(error=error))


class _Canvas(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(384, 216)
        self.image = None

    def sizeHint(self):
        return QSize(576, 324)

    def paintEvent(self, event):
        painter = QPainter(self)
        size = QSize(1920, 1080).scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        area = QRect(0, 0, size.width(), size.height())
        area.moveCenter(self.rect().center())
        gradient = QLinearGradient(0, 0, area.width(), area.height())
        gradient.setColorAt(0, QColor("#8596aa"))
        gradient.setColorAt(0.55, QColor("#45586b"))
        gradient.setColorAt(1, QColor("#182335"))
        painter.fillRect(area, gradient)
        if self.image:
            crop, pixels = self.image
            bitmap = QImage(pixels, crop.w, crop.h, crop.w * 4, QImage.Format.Format_RGBA8888)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.translate(area.topLeft())
            painter.scale(area.width() / 1920, area.height() / 1080)
            painter.drawImage(crop.x, crop.y, bitmap)
        painter.end()


class SrtStyleDialog(AnimatedDialog):
    def __init__(self, parent, style, font_directory, libass_path):
        super().__init__(parent)
        self.t = parent.t
        self.setWindowTitle(self.t("SRT to ASS style"))
        self.setSizeGripEnabled(True)
        screen = self.screen().availableGeometry()
        self.resize(min(1060, screen.width() - 48), min(620, screen.height() - 64))
        layout = QVBoxLayout(self)
        columns = QHBoxLayout()
        columns.setSpacing(20)
        layout.addLayout(columns, 1)
        form = QFormLayout()
        columns.addLayout(form)
        self.family = StyledComboBox(self, compact_popup=True)
        self.family.setEditable(True)
        self.family.setInsertPolicy(StyledComboBox.InsertPolicy.NoInsert)
        self.family.setSizeAdjustPolicy(StyledComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.family.setMinimumContentsLength(16)
        self.family.addItems(parent.font_families)
        self.family.view().setUniformItemSizes(True)
        self.family.setToolTip(self.t("Select a system font or type a font name from the extra ASS font folder."))
        form.addRow(self.t("Font family"), self.family)
        self.size_spin = StyledSpinBox(self, minimum=1, maximum=288)
        form.addRow(self.t("Font size"), self.size_spin)
        emphasis = QHBoxLayout()
        self.bold = QCheckBox(self.t("Bold"))
        self.italic = QCheckBox(self.t("Italic"))
        self.underline = QCheckBox(self.t("Underline"))
        for box in (self.bold, self.italic, self.underline):
            emphasis.addWidget(box)
        form.addRow(emphasis)
        self.colors = {}
        for key, title in (("primary", self.t("Text color")), ("outline_color", self.t("Outline / box color")),
                           ("shadow_color", self.t("Shadow color"))):
            button = QPushButton(self)
            button.clicked.connect(lambda _, name=key: self._choose_color(name))
            self.colors[key] = button
            form.addRow(title, button)
        self.opaque = QCheckBox(self.t("Opaque box"))
        form.addRow(self.opaque)
        self.outline = StyledDoubleSpinBox(self, decimals=2, minimum=0, maximum=50, singleStep=0.5)
        self.shadow = StyledDoubleSpinBox(self, decimals=2, minimum=0, maximum=50, singleStep=0.5)
        form.addRow(self.t("Outline width"), self.outline)
        form.addRow(self.t("Shadow depth"), self.shadow)
        self.alignment = StyledComboBox(self)
        self.alignment.addItems([
            self.t("Bottom left"), self.t("Bottom center"), self.t("Bottom right"),
            self.t("Middle left"), self.t("Center"), self.t("Middle right"),
            self.t("Top left"), self.t("Top center"), self.t("Top right"),
        ])
        form.addRow(self.t("Text alignment"), self.alignment)
        self.left = StyledSpinBox(self, maximum=383)
        self.right = StyledSpinBox(self, maximum=383)
        self.vertical = StyledSpinBox(self, maximum=287)
        form.addRow(self.t("Left margin"), self.left)
        form.addRow(self.t("Right margin"), self.right)
        form.addRow(self.t("Vertical margin"), self.vertical)

        preview = QVBoxLayout()
        columns.addLayout(preview, 1)
        preview.addWidget(QLabel(self.t("Preview") + " · 1920 × 1080"))
        self.canvas = _Canvas()
        preview.addWidget(self.canvas, 1)
        self.sample = QPlainTextEdit(self.t("Subtitle preview · A sample line of dialogue"))
        self.sample.setFixedHeight(self.fontMetrics().height() * 3 + 14)
        preview.addWidget(self.sample)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        preview.addWidget(self.status)
        note = QLabel(self.t(
            "Edit the sample above to try your own text. Font size and margins use the ASS script resolution of 384 × 288."
        ))
        note.setWordWrap(True)
        preview.addWidget(note)

        buttons = QDialogButtonBox(self)
        reset = buttons.addButton(self.t("Restore defaults"), QDialogButtonBox.ButtonRole.ResetRole)
        reset.clicked.connect(lambda: self._load(SrtStyle()))
        self.save = buttons.addButton(self.t("Save"), QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(self.t("Cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.revision = 0
        self.error = ""
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._preview)
        self.worker = _PreviewWorker(font_directory, libass_path)
        self.worker.frame.connect(self._draw)
        self.finished.connect(self._stop)
        self._load(style)
        self.family.currentTextChanged.connect(self._schedule)
        self.alignment.currentIndexChanged.connect(self._schedule)
        self.sample.textChanged.connect(self._schedule)
        for spin in (self.size_spin, self.outline, self.shadow, self.left, self.right, self.vertical):
            spin.valueChanged.connect(self._schedule)
        for box in (self.bold, self.italic, self.underline, self.opaque):
            box.toggled.connect(self._schedule)
        self.worker.start()

    def _stop(self):
        self.timer.stop()
        self.worker.requests.put(None)
        self.worker.wait()
        self.worker.deleteLater()

    def _set_color(self, key, color):
        button = self.colors[key]
        button.setProperty("assColor", color)
        swatch = QPixmap(24, 16)
        swatch.fill(color)
        button.setIcon(QIcon(swatch))
        button.setText(f"{color.name().upper()} · {color.alphaF():.0%}")

    def _choose_color(self, key):
        color = QColorDialog.getColor(self.colors[key].property("assColor"), self,
                                      options=QColorDialog.ColorDialogOption.ShowAlphaChannel)
        if color.isValid():
            self._set_color(key, color)
            self._schedule()

    def _load(self, style):
        self.family.setCurrentText(style.font)
        self.size_spin.setValue(style.size)
        self.bold.setChecked(style.bold)
        self.italic.setChecked(style.italic)
        self.underline.setChecked(style.underline)
        self.opaque.setChecked(style.opaque)
        for key in self.colors:
            value = getattr(style, key)
            self._set_color(key, QColor(value & 255, value >> 8 & 255, value >> 16 & 255, 255 - (value >> 24)))
        self.outline.setValue(style.outline)
        self.shadow.setValue(style.shadow)
        self.alignment.setCurrentIndex(style.alignment - 1)
        self.left.setValue(style.margin_left)
        self.right.setValue(style.margin_right)
        self.vertical.setValue(style.margin_vertical)
        self._schedule()

    def style_value(self):
        colors = {}
        for key, button in self.colors.items():
            color = button.property("assColor")
            colors[key] = (255 - color.alpha()) << 24 | color.blue() << 16 | color.green() << 8 | color.red()
        return SrtStyle(
            font=self.family.currentText().strip(), size=self.size_spin.value(), bold=self.bold.isChecked(),
            italic=self.italic.isChecked(), underline=self.underline.isChecked(), opaque=self.opaque.isChecked(),
            outline=self.outline.value(), shadow=self.shadow.value(), alignment=self.alignment.currentIndex() + 1,
            margin_left=self.left.value(), margin_right=self.right.value(), margin_vertical=self.vertical.value(),
            **colors,
        )

    def _schedule(self):
        self.revision += 1
        try:
            self.style_value()
        except ValueError as error:
            self.timer.stop()
            self.save.setEnabled(False)
            self._draw(self.revision, None, str(error))
            return
        self.save.setEnabled(True)
        if self.error:
            self.status.setText(self.error)
        else:
            self.timer.start(120)

    def _preview(self):
        self.worker.requests.put((self.revision, self.style_value(), self.sample.toPlainText()))

    def _draw(self, revision, image, message):
        if revision == -1:
            self.error = message
        elif revision != self.revision:
            return
        self.canvas.image = image
        self.canvas.update()
        self.status.setText(message or ("" if image else self.t("No subtitle is visible in the preview.")))
