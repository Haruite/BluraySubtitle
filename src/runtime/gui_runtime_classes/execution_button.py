"""The execution button wraps progress labels within the available width."""

from math import ceil

from PyQt6.QtCore import QPointF, QRect, Qt
from PyQt6.QtGui import QPalette, QTextLayout, QTextOption
from PyQt6.QtWidgets import QApplication, QPushButton, QSizePolicy, QStyle, QStyleOptionButton, QStylePainter, QWidget

from src.core.i18n import translate_text
from ..gui_runtime_split.theme_and_i18n import execution_button_stylesheet
from .media_worker import task_label


class ExecutionButton(QPushButton):
    def __init__(self, text: str, parent: QWidget | None = None):
        super().__init__(text, parent)
        policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.task: tuple[int, int, str] | None = None
        self.setMinimumHeight(42)
        self.setProperty("executionButton", True)

    def show_progress(self, value: int, text: str, theme: str, cancel_hint: str = "") -> None:
        ratio = max(0.0, min(1.0, value / 1000.0))
        label = " ".join(part for part in (text.strip(), cancel_hint if text else "", f"{ratio:.1%}") if part)
        if self.task:
            current, total, path = self.task
            overall = (current - 1 + ratio) / total
            status = translate_text('Overall {progress:.3%}').format(progress=overall)
            label = f'{task_label(current, total, path)} · {status}\n{label}'
        self.setText(label)
        self.setStyleSheet(execution_button_stylesheet(QApplication.palette(), theme, ratio))

    def _label_layout(self, width: int) -> tuple[QTextLayout, float]:
        text = self.text()
        # Preserve both percentages and the task number on narrow windows.
        if self.task and '\n' in text:
            header, detail = text.split('\n', 1)
            metrics = self.fontMetrics()
            if metrics.horizontalAdvance(header) > width:
                path = self.task[2]
                fixed = metrics.horizontalAdvance(header.replace(path, '', 1))
                short = metrics.elidedText(path, Qt.TextElideMode.ElideMiddle, max(0, width - fixed - 2))
                text = header.replace(path, short, 1) + '\n' + detail
        layout = QTextLayout(text.replace('\n', '\u2028'), self.font())
        text_option = QTextOption()
        text_option.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        text_option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(text_option)
        height = 0.0
        layout.beginLayout()
        while (line := layout.createLine()).isValid():
            line.setLineWidth(max(1, width))
            line.setPosition(QPointF(0, height))
            height += line.height()
        layout.endLayout()
        return layout, height

    def heightForWidth(self, width: int) -> int:
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.rect = QRect(0, 0, width, self.minimumHeight())
        contents = self.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, self)
        _, height = self._label_layout(contents.width())
        return max(self.minimumHeight(), ceil(height) + option.rect.height() - contents.height())

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        contents = self.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, self)
        option.text = ''
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)
        painter.setPen(option.palette.color(QPalette.ColorRole.ButtonText))
        layout, height = self._label_layout(contents.width())
        layout.draw(painter, QPointF(contents.left(), contents.top() + (contents.height() - height) / 2))
