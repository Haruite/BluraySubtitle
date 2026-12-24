"""Frame-based chapter marker edits on the playlist or a single destination MKV."""
from bisect import bisect_left, bisect_right
from functools import partial
from math import isfinite

from PyQt6.QtCore import QRect, QThreadPool, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QToolButton, QVBoxLayout,
)

from src.bdmv.chapter import PTS_HZ
from src.core.i18n import translate_text
from src.exports.utils import parse_time_to_seconds
from src.runtime.time_preview import STRIP_RADIUS, chapter_frames
from .custom_table_widget import StyledComboBox
from .media_read_task import MediaReadTask
from .time_adjustment import FrameStrip, PlaylistAxis, _clock
from .widget_animations import MediaDetailsDialog


class ChapterFrameStrip(FrameStrip):
    centered = pyqtSignal(object)

    def __init__(self, source, duration, parent):
        super().__init__(source, False, parent)
        self.duration = duration
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(translate_text('Click a frame to select it. Drag or scroll to step through frames.'))

    def _load(self):
        tick = self.buffer[STRIP_RADIUS][0] if self.buffer else self.edge
        delta = self.offset - self.buffer_offset if self.buffer else self.offset
        task = MediaReadTask(partial(chapter_frames, self.chapter, self.duration, tick, delta, self.offset),
                             self._loaded)
        self.cancel = task.cancel
        QThreadPool.globalInstance().start(task)

    def _loaded(self, cancel, result, error):
        if cancel is not self.cancel or cancel.is_set():
            return
        super()._loaded(cancel, result, error)
        self.centered.emit(self.frames[2][0] if self.frames else None)

    def browse(self, offset):
        super().browse(offset)
        self.centered.emit(self.frames[2][0] if self.frames else None)

    def mouseReleaseEvent(self, event):
        clicked = self.drag and abs(event.position().x() - self.drag[0]) < 5
        super().mouseReleaseEvent(event)
        if clicked and self.frames:
            for index, rect in self.frame_rects:
                if rect.contains(event.position().toPoint()):
                    self.browse(self.offset + index - 2)
                    break

    def mouseDoubleClickEvent(self, event):
        event.accept()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.browse(self.offset + (-1 if event.key() == Qt.Key.Key_Left else 1))
        else:
            super().keyPressEvent(event)


class ChapterTimeline(PlaylistAxis):
    """Select a chapter by its label or interval. Only dragging its start edits the time."""
    selected = pyqtSignal(int)
    moved = pyqtSignal(object)
    stepped = pyqtSignal(int)

    def __init__(self, duration, clips, titles, parent):
        super().__init__((0, duration), parent)
        self.clips = clips
        self.titles = titles
        self.marks = []
        self.starts = []
        self.active = 0
        self.drag_offset = None
        self.setFixedHeight(self.minimumHeight())
        self.setAccessibleName(translate_text('Chapter timing'))

    def display(self, active, starts):
        self.active = active
        self.starts = starts
        self.marks = [(tick, i) for i, tick in enumerate(starts, 1)]
        if not self.view[0] <= starts[active] <= self.view[1]:
            self.view = self.bounds
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        mid = self.height() // 2
        colors = self.palette()
        bar = QRect(18, mid - 10, self.width() - 36, 20)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colors.midlight())
        painter.drawRoundedRect(bar, 4, 4)
        accent = colors.highlight().color()
        for i, (left, right) in enumerate(zip(self.starts, self.starts[1:] + [self.bounds[1]])):
            if left >= self.view[1] or right <= self.view[0]:
                continue
            x = self._x(max(left, self.view[0]))
            width = self._x(min(right, self.view[1])) - x
            tint = QColor(accent)
            tint.setAlpha(130 if i == self.active else (43 if i % 2 else 17))
            painter.fillRect(QRect(x, mid - 10, width, 20), tint)
        self.draw_labels(painter, self.active + 1)
        for tick, number in self.marks:
            if not self.view[0] <= tick <= self.view[1]:
                continue
            x = self._x(tick)
            painter.setPen(QPen(colors.text().color(), 1))
            painter.drawLine(x, mid - 10, x, mid + 10)
            if number == self.active + 1:
                painter.setBrush(accent)
                painter.setPen(QPen(colors.base().color(), 1))
                painter.drawRoundedRect(QRect(x - 6, mid - 14, 12, 28), 4, 4)
                painter.setPen(colors.highlightedText().color())
                painter.drawLine(x, mid - 5, x, mid + 5)

    def _hit(self, point):
        for rect, upper, number, tick in self.label_hits:
            if rect.adjusted(-2, -3, 2, 3).contains(point):
                return (number - 1, tick) if upper else (None, tick)
        target = self._tick(point.x())
        index = bisect_left(self.starts, target)
        near = min(range(max(0, index - 1), min(len(self.starts), index + 1)),
                   key=lambda i: abs(self.starts[i] - target))
        if abs(self._x(self.starts[near]) - point.x()) <= 7:
            return near, self.starts[near]
        index = max(0, bisect_right(self.starts, target) - 1)
        return index, self.starts[index]

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        point = event.position().toPoint()
        index, tick = self._hit(point)
        if index is None:
            self.moved.emit(tick)
            return
        self.selected.emit(index)
        distance = point.x() - self._x(tick)
        if abs(distance) <= 7 and abs(point.y() - self.height() // 2) <= 17:
            self.drag_offset = distance

    def mouseMoveEvent(self, event):
        if self.drag_offset is not None:
            self.moved.emit(self._tick(event.position().x() - self.drag_offset))
            return
        point = event.position().toPoint()
        index, tick = self._hit(point)
        title = self.titles[index + 1] if index is not None else ''
        self.setToolTip(' · '.join(filter(None, (_clock(tick), title))))
        handle = index is not None and abs(point.x() - self._x(tick)) <= 7
        self.setCursor(Qt.CursorShape.SizeHorCursor if handle else Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event):
        self.drag_offset = None

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.stepped.emit(-1 if event.key() == Qt.Key.Key_Left else 1)
        else:
            super().keyPressEvent(event)


class ChapterTimeDialog(MediaDetailsDialog):
    """Stage edits until Apply. Browsing moves only the selected chapter, never the episode cut."""

    def __init__(self, parent, source, duration, entries, edits, current=0, *, preview=True):
        super().__init__(parent)
        self.setWindowTitle(translate_text('Adjust chapter timing'))
        self.duration = duration
        self.entries = entries
        self.edits = dict(edits)
        self.index = current
        self.loading_original = False
        area = self.screen().availableGeometry()
        self.resize(min(1100, area.width() - 32), min(590 if preview else 328, area.height() - 70))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        self.chapters = StyledComboBox()
        titles = {i: title or str(i) for i, (_, title) in enumerate(entries, 1)}
        for i, title in titles.items():
            self.chapters.addItem(title)
            self.chapters.setItemData(i - 1, _clock(self._value(i - 1)), Qt.ItemDataRole.ToolTipRole)
        self.chapters.setCurrentIndex(current)
        self.chapters.currentIndexChanged.connect(self._choose)
        layout.addWidget(self.chapters)
        clips = [] if isinstance(source, str) else [(item.start, item.stem) for item in source.timeline.items]
        self.nodes = sorted({t for t, _ in entries} | {t for t, _ in clips})
        hint = QLabel(translate_text(
            'Click a chapter on the timeline to select it. Drag the marker, click a frame or use the arrows to adjust its start.'
            if preview else 'Click a chapter to select it. Only chapter marks and M2TS boundaries are available.'
        ))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.strip = None
        if preview:
            self.strip = ChapterFrameStrip(source, duration, self)
            self.strip.centered.connect(self._centered)
            layout.addWidget(self.strip, 1)
        self.timeline = ChapterTimeline(duration, clips, titles, self)
        self.timeline.selected.connect(self.chapters.setCurrentIndex)
        self.timeline.moved.connect(self._seek_tick)
        self.timeline.stepped.connect(self._step)
        layout.addWidget(self.timeline)
        line = QHBoxLayout()
        self.original = QLabel()
        line.addWidget(self.original)
        line.addStretch(1)
        self.edit = QLineEdit()
        self.edit.setAccessibleName(translate_text('Start time'))
        self.edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.edit.setFixedWidth(self.fontMetrics().horizontalAdvance('00:00:00.000') + 44)
        self.edit.editingFinished.connect(self._commit)
        for direction, symbol in ((-1, '‹'), (1, '›')):
            button = QToolButton()
            button.setText(symbol)
            if preview:
                button.setToolTip(translate_text('Previous frame' if direction < 0 else 'Next frame'))
            else:
                button.setToolTip(translate_text('Previous snap point' if direction < 0 else 'Next snap point'))
            button.setAccessibleName(button.toolTip())
            button.clicked.connect(partial(self._step, direction))
            line.addWidget(button)
            if direction < 0:
                line.addWidget(self.edit)
        line.addStretch(1)
        self.change = QLabel()
        line.addWidget(self.change)
        layout.addLayout(line)
        actions = QHBoxLayout()
        reset = QPushButton(translate_text('Reset chapter'))
        reset.clicked.connect(self._reset)
        actions.addWidget(reset)
        self.status = QLabel()
        self.status.setWordWrap(True)
        actions.addWidget(self.status, 1)
        cancel = QPushButton(translate_text('Cancel'))
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.apply = QPushButton(translate_text('Apply'))
        self.apply.clicked.connect(self.accept)
        actions.addWidget(self.apply)
        for button in (reset, cancel, self.apply):
            button.setAutoDefault(False)
        layout.addLayout(actions)
        self._choose(current)

    def _value(self, index):
        return self.edits.get(index, self.entries[index][0])

    def _choose(self, index):
        self.index = index
        self.low = self._value(index - 1) + 1 if index else 0
        self.high = self._value(index + 1) - 1 if index + 1 < len(self.entries) else self.duration - 1
        self.allowed = [t for t in self.nodes if self.low <= t <= self.high]
        self.original.setText(translate_text('Original {time}').format(time=_clock(self.entries[index][0])))
        self.status.clear()
        self._display(self._value(index))
        # Opening a chapter should not quantize its original mark to the nearest frame.
        if self.strip is not None:
            self.loading_original = True
            self.strip.show_edge(self._value(index))

    def _display(self, tick):
        self.edit.setText(_clock(tick))
        self.chapters.setItemData(self.index, self.edit.text(), Qt.ItemDataRole.ToolTipRole)
        self.timeline.display(self.index, [self._value(i) for i in range(len(self.entries))])
        diff = (tick - self.entries[self.index][0]) / PTS_HZ
        self.change.setText(translate_text('{difference:+.3f} s').format(difference=diff))

    def _centered(self, tick):
        if tick is None:
            self.apply.setEnabled(False)
            return
        self.apply.setEnabled(True)
        if self.loading_original:
            self.loading_original = False
            return
        if not self.low <= tick <= self.high:
            self.status.setText(translate_text('Keep the marker between adjacent chapters.'))
            self.apply.setEnabled(False)
            return
        self.status.clear()
        if tick == self.entries[self.index][0]:
            self.edits.pop(self.index, None)
        else:
            self.edits[self.index] = tick
        self._display(tick)

    def _step(self, direction):
        if self.strip is not None:
            self.loading_original = False
            self.strip.browse(self.strip.offset + direction)
            return
        tick = self._value(self.index)
        index = bisect_right(self.allowed, tick) if direction > 0 else bisect_left(self.allowed, tick) - 1
        if 0 <= index < len(self.allowed):
            self._centered(self.allowed[index])

    def _seek_tick(self, tick):
        tick = min(self.high, max(self.low, tick))
        if self.strip is not None:
            self.loading_original = False
            self.strip.show_edge(tick)
        elif self.allowed:
            self._centered(min(self.allowed, key=lambda candidate: abs(candidate - tick)))

    def _commit(self):
        if self.edit.isModified():
            seconds = parse_time_to_seconds(self.edit.text(), None)
            if seconds is not None and isfinite(seconds):
                self._seek_tick(round(seconds * PTS_HZ))
            else:
                self._display(self._value(self.index))

    def _reset(self):
        if not self.low <= self.entries[self.index][0] <= self.high:
            self.status.setText(translate_text('Keep the marker between adjacent chapters.'))
            return
        self.edits.pop(self.index, None)
        self._choose(self.index)

    def done(self, result):
        if self.strip is not None:
            self.strip.stop()
        super().done(result)
