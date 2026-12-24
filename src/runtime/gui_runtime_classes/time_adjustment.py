"""Interactive stream-copy intervals on a Blu-ray playlist timeline."""
from base64 import b64decode
from bisect import bisect_left, bisect_right
from functools import partial
import math
import os
from threading import Event

from PyQt6.QtCore import QRect, Qt, QThreadPool, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QToolButton, QVBoxLayout, QWidget,
)

from src.bdmv.access_points import search_access_points
from src.bdmv.chapter import Chapter, PTS_HZ
from src.core.i18n import translate_text
from src.exports.utils import format_ogm_chapter_timestamp, parse_time_to_seconds
from src.runtime.time_preview import HEIGHT, STRIP_RADIUS, WIDTH, preview_strip
from .media_read_task import MediaReadTask
from .widget_animations import MediaDetailsDialog


def _clock(tick: int) -> str:
    return format_ogm_chapter_timestamp(tick / PTS_HZ)


class PlaylistAxis(QWidget):
    def __init__(self, bounds, parent):
        super().__init__(parent)
        self.bounds = self.view = bounds
        self.label_hits = []
        self.setMinimumHeight(66 + 4 * self.fontMetrics().height())
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(translate_text('Playlist timeline'))

    def _x(self, tick):
        return 18 + round((self.width() - 36) * (tick - self.view[0]) / (self.view[1] - self.view[0]))

    def _tick(self, x):
        ratio = (x - 18) / max(1, self.width() - 36)
        return round(self.view[0] + ratio * (self.view[1] - self.view[0]))

    def wheelEvent(self, event):
        # Zoom around the pointer to separate dense keyframes on long episodes.
        lo, hi = self.bounds
        pivot = min(hi, max(lo, self._tick(event.position().x())))
        old = self.view[1] - self.view[0]
        span = min(hi - lo, max(PTS_HZ, round(old * (0.5 if event.angleDelta().y() > 0 else 2))))
        start = max(lo, min(hi - span, pivot - round((pivot - self.view[0]) * span / old)))
        self.view = (start, start + span)
        self.update()
        event.accept()

    def mouseDoubleClickEvent(self, event):
        self.view = self.bounds
        self.update()

    def draw_labels(self, painter, selected=None):
        self.label_hits.clear()
        colors = self.palette()
        accent = colors.highlight().color()
        mid = self.height() // 2
        width = self.width()
        metrics = self.fontMetrics()
        height = metrics.height() + 2
        for upper, entries in ((True, self.marks), (False, self.clips)):
            labels = []
            direction = -1 if upper else 1
            ink = colors.text().color() if upper else accent
            painter.setPen(QPen(ink, 1))
            for tick, key in entries:
                if self.view[0] <= tick <= self.view[1]:
                    x = self._x(tick)
                    painter.drawLine(x, mid, x, mid + direction * 17)
                    text = self.titles[key] if upper else f'{key}.m2ts'
                    labels.append((x, text, metrics.horizontalAdvance(text) + 4, key, tick))

            # Stagger dense chapter names and reserve space at the right edge for the final labels.
            lanes = 2 if upper and sum(item[2] + 5 for item in labels) > width else 1
            placed = []
            for lane in range(lanes):
                row = labels[lane::lanes]
                if not row:
                    continue
                remaining = sum(item[2] + 5 for item in row)
                if upper and remaining > width:
                    limit = max(metrics.horizontalAdvance('…') + 4, width // len(row) - 5)
                    row = [(x, metrics.elidedText(text, Qt.TextElideMode.ElideRight, limit - 4),
                            min(length, limit), key, tick) for x, text, length, key, tick in row]
                    remaining = sum(item[2] + 5 for item in row)
                fits = remaining <= width
                previous = 2
                y = mid - 26 - height - lane * (height + 3) if upper else mid + 26
                for x, text, length, key, tick in row:
                    left = min(width - length - 2, max(2, x - length // 2))
                    if fits:
                        left = min(width - remaining, max(previous, left))
                    elif left < previous:
                        continue
                    remaining -= length + 5
                    previous = left + length + 5
                    anchor = max(left + 4, min(x, left + length - 4))
                    painter.drawLine(x, mid + direction * 17, anchor, y + height if upper else y)
                    rect = QRect(left, y, length, height)
                    self.label_hits.append((rect, upper, key, tick))
                    placed.append((rect, text, upper and key == selected))
            for rect, text, active in placed:
                if active or lanes > 1:
                    painter.fillRect(rect, colors.highlight() if active else colors.window())
                painter.setPen(colors.highlightedText().color() if active else ink)
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)


class CutTimeline(PlaylistAxis):
    changed = pyqtSignal(int)

    def __init__(self, chapter: Chapter, bounds: tuple[int, int], selected: tuple[int, int], parent, names):
        super().__init__(bounds, parent)
        self.values = list(selected)
        lo, hi = bounds
        self.marks = [(t, i) for i, t in enumerate(chapter.timeline.marks, 1) if lo <= t <= hi]
        self.titles = {i: names.resolve(i, i) if names else str(i) for _, i in self.marks}
        self.clips = [(max(lo, item.start), item.stem) for item in chapter.timeline.items
                      if item.start < hi and item.end > lo]
        self.primary = sorted({lo, hi, *(t for t, _ in self.marks), *(t for t, _ in self.clips)})
        self.nodes = self.primary
        self.active = 0
        self.drag_offset = None

    def set_nodes(self, extra):
        # A chapter can differ by one 90 kHz tick from the matching PES. Keep one handle stop.
        covered = {point + delta for point in self.primary for delta in (-1, 0, 1)}
        self.nodes = sorted(set(self.primary).union(
            t for t in extra if self.bounds[0] < t < self.bounds[1] and t not in covered
        ))
        for edge in (0, 1):
            self.snap(edge, self.values[edge])
        self.update()

    def snap(self, edge, target):
        left = bisect_right(self.nodes, self.values[0]) if edge else 0
        right = len(self.nodes) if edge else bisect_left(self.nodes, self.values[1])
        pos = bisect_left(self.nodes, target, left, right)
        choices = self.nodes[max(left, pos - 1):min(right, pos + 1)]
        if not choices:
            return
        value = min(choices, key=lambda point: abs(point - target))
        if value != self.values[edge]:
            self.values[edge] = value
            if not self.view[0] <= value <= self.view[1]:
                self.view = self.bounds
            self.changed.emit(edge)
        self.update()

    def step(self, edge, direction):
        self.active = edge
        index = bisect_left(self.nodes, self.values[edge]) + direction
        if 0 <= index < len(self.nodes):
            self.snap(edge, self.nodes[index])

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        colors = self.palette()
        accent = colors.highlight().color()
        mid = self.height() // 2
        width = self.width()
        bar = QRect(18, mid - 13, width - 36, 26)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colors.midlight())
        painter.drawRoundedRect(bar, 5, 5)
        start, end = map(self._x, self.values)
        tint = QColor(accent)
        tint.setAlpha(83)
        painter.fillRect(bar.intersected(QRect(start, mid - 13, end - start, 26)), tint)
        painter.setPen(QPen(colors.mid().color(), 1))
        for x in {self._x(t) for t in self.nodes if self.view[0] <= t <= self.view[1]}:
            painter.drawLine(x, mid - 5, x, mid + 5)
        self.draw_labels(painter)
        if end - start < 16:
            start, end = start - 8, end + 8
        for x in (start, end):
            if 18 <= x <= width - 18:
                painter.setPen(QPen(colors.base().color(), 1))
                painter.setBrush(accent)
                handle = QRect(x - 7, mid - 17, 14, 34)
                painter.drawRoundedRect(handle, 4, 4)
                painter.setPen(QPen(colors.highlightedText().color(), 2))
                painter.drawLine(x, mid - 5, x, mid + 5)
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            x = event.position().x()
            start, end = map(self._x, self.values)
            self.active = int(x >= (start + end) / 2)
            distance = x - (end if self.active else start)
            self.drag_offset = distance if abs(distance) <= (16 if end - start < 16 else 7) else 0

    def mouseMoveEvent(self, event):
        x = event.position().x()
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        if self.drag_offset is not None:
            self.snap(self.active, self._tick(x - self.drag_offset))
        else:
            target = self._tick(x)
            index = bisect_left(self.nodes, target)
            near = min(self.nodes[max(0, index - 1):index + 1], key=lambda t: abs(t - target))
            point = event.position().toPoint()
            near = next((tick for rect, _, _, tick in self.label_hits if rect.contains(point)), near)
            labels = [self.titles[i] for t, i in self.marks if t == near]
            labels.extend(f'{stem}.m2ts' for t, stem in self.clips if t == near)
            self.setToolTip(' · '.join([_clock(near), *labels]))

    def mouseReleaseEvent(self, event):
        self.drag_offset = None

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.step(self.active, -1 if event.key() == Qt.Key.Key_Left else 1)
        else:
            super().keyPressEvent(event)


class FrameStrip(QWidget):
    """Drag or use the wheel to inspect neighboring pictures without moving the cut."""

    def __init__(self, chapter, end, parent):
        super().__init__(parent)
        self.chapter = chapter
        self.end = end
        self.edge = 0
        self.offset = 0
        self.frames = []
        self.frame_rects = []
        self.buffer = []
        self.buffer_offset = 0
        self.message = ''
        self.drag = None
        self.cancel = Event()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._load)
        self.setMinimumHeight(112)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip(translate_text('Drag to browse frames. Double-click to return to the cut.'))

    def stop(self):
        self.timer.stop()
        self.cancel.set()

    def show_edge(self, tick):
        self.edge = tick
        self.buffer = []
        self.browse(0)

    def browse(self, offset):
        center = STRIP_RADIUS + offset - self.buffer_offset
        if offset and self.buffer:
            if self.buffer[0] is None:
                center = max(center, next(i for i, frame in enumerate(self.buffer) if frame))
            if self.buffer[-1] is None:
                center = min(center, max(i for i, frame in enumerate(self.buffer) if frame))
            offset = self.buffer_offset + center - STRIP_RADIUS
            if self.offset == offset:
                return
        self.stop()
        self.offset = offset
        if self.buffer and 2 <= center < len(self.buffer) - 2:
            self.frames = self.buffer[center - 2:center + 3]
            self.message = ''
        else:
            self.message = translate_text('Loading...')
            self.frames = []
            self.timer.start(95)
        self.update()

    def _load(self):
        task = MediaReadTask(partial(preview_strip, self.chapter, self.edge, self.end, self.offset), self._loaded)
        self.cancel = task.cancel
        QThreadPool.globalInstance().start(task)

    def _loaded(self, cancel, result, error):
        if cancel is not self.cancel or cancel.is_set():
            return
        self.message = error
        self.buffer = []
        self.offset, frames = result if result else (self.offset, ())
        self.buffer_offset = self.offset
        for frame in frames:
            if frame is None:
                self.buffer.append(None)
            else:
                tick, pixels = frame
                self.buffer.append((tick, QImage(pixels, WIDTH, HEIGHT, QImage.Format.Format_RGB888).copy()))
        self.frames = self.buffer[STRIP_RADIUS - 2:STRIP_RADIUS + 3]
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        palette = self.palette()
        painter.setPen(palette.text().color())
        self.frame_rects = []
        if self.message:
            painter.drawText(self.rect().adjusted(8, 2, -8, -2),
                             Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.message)
            return
        caption = self.fontMetrics().height() + 6
        unit = min((self.width() - 36) / 5.55, (self.height() - caption - 10) * 16 / 9 / 1.55)
        left = round((self.width() - (5.55 * unit + 4 * 6)) / 2)
        for i, frame in enumerate(self.frames):
            width = int(unit * (1.55 if i == 2 else 1))
            height = round(width * 9 / 16)
            top = (self.height() - height - caption) // 2
            rect = QRect(left, top, width, height)
            if frame:
                self.frame_rects.append((i, rect))
                tick, picture = frame
                painter.drawImage(rect, picture)
                painter.setPen(palette.text().color())
                painter.drawText(QRect(left, top + height + 4, width, caption),
                                 Qt.AlignmentFlag.AlignCenter, _clock(tick))
                if i == 2:
                    painter.setPen(QPen(palette.highlight().color(), 2))
                    painter.drawRoundedRect(rect.adjusted(-2, -2, 2, 2), 3, 3)
            left += width + 6

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.drag = event.position().x(), self.offset

    def mouseMoveEvent(self, event):
        if self.drag:
            start, original = self.drag
            offset = original + round((start - event.position().x()) / 34)
            if self.offset != offset:
                self.browse(offset)

    def mouseReleaseEvent(self, event):
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.drag = None

    def wheelEvent(self, event):
        self.browse(self.offset + (-1 if event.angleDelta().y() > 0 else 1))
        event.accept()

    def mouseDoubleClickEvent(self, event):
        self.browse(0)


class TimeAdjustmentDialog(MediaDetailsDialog):
    def __init__(self, parent, chapter: Chapter, bounds: tuple[int, int], default: tuple[int, int],
                 adjustment, removed=(), *, preview=True, names=None):
        super().__init__(parent)
        self.chapter = chapter
        self.default = default
        self.selection = adjustment
        self.search_cancel = Event()
        self.search_cancel.set()
        self.points = None
        self.setWindowTitle(f"{translate_text('Adjust time')} · {os.path.basename(chapter.file_path)}")
        self.resize(1100, 735 if preview else 325)
        self.setMinimumWidth(730)
        area = self.screen().availableGeometry()
        self.resize(min(self.width(), area.width() - 30), min(self.height(), area.height() - 65))
        initial = adjustment[:2] if adjustment else default
        self.timeline = CutTimeline(chapter, bounds, initial, self, names)
        self.edits = []
        self.strips = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(8)
        self.idr = QCheckBox(translate_text('Allow all IDR frames'))
        self.keys = QCheckBox(translate_text('Allow all keyframes'))
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.length = QLabel()
        options = QHBoxLayout()
        for option in (self.idr, self.keys):
            options.addWidget(option)
            if not preview:
                option.hide()
        options.addWidget(self.status, 1)
        options.addWidget(self.length)
        layout.addLayout(options)
        if preview and removed:
            cards = QHBoxLayout()
            cards.addWidget(QLabel(translate_text('Automatic trim')))
            for stem, card in removed:
                pic = QPixmap()
                pic.loadFromData(b64decode(card.preview))
                thumbnail = QLabel()
                thumbnail.setPixmap(pic.scaled(96, 54, Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation))
                thumbnail.setToolTip(f'<img src="data:image/png;base64,{card.preview}">')
                cards.addWidget(thumbnail)
                cards.addWidget(QLabel(stem + '.m2ts\n' + translate_text(card.label)))
            cards.addStretch()
            layout.addLayout(cards)
        labels = ((translate_text('Start · first included frame'), translate_text('End · last included frame'))
                  if preview else (translate_text('Start time'), translate_text('End time')))
        for i, label in enumerate(labels):
            line = QHBoxLayout()
            edit = QLineEdit()
            edit.setFixedWidth(max(138, self.fontMetrics().horizontalAdvance('00:00:00.000') + 38))
            edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
            edit.setAccessibleName(label)
            edit.editingFinished.connect(partial(self._commit_time, i))
            self.edits.append(edit)
            line.addWidget(QLabel(label))
            for direction, symbol in ((-1, '‹'), (1, '›')):
                button = QToolButton()
                button.setText(symbol)
                tooltip = translate_text('Previous snap point') if direction < 0 else translate_text('Next snap point')
                button.setToolTip(tooltip)
                button.clicked.connect(partial(self.timeline.step, i, direction))
                line.addWidget(button)
                if direction < 0:
                    line.addWidget(edit)
            line.addStretch()
            if preview:
                strip = FrameStrip(chapter, bool(i), self)
                self.strips.append(strip)
                back = QToolButton()
                back.setText(translate_text('Return to cut'))
                back.clicked.connect(partial(strip.browse, 0))
                line.addWidget(back)
            layout.addLayout(line)
            if preview:
                layout.addWidget(strip, 1)
            if i == 0:
                layout.addWidget(self.timeline)
                hint = QLabel(translate_text('Drag either handle or enter a playlist time. Scroll to zoom. Double-click for the full range.'))
                hint.setWordWrap(True)
                hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
                layout.addWidget(hint)
        note = QLabel(translate_text(
            'Video is cut without re-encoding. Chapters are treated as IDR frames. Non-IDR cuts can lose nearby frames.'
            if preview else 'Only chapter marks and M2TS boundaries are available without video.'
        ))
        note.setWordWrap(True)
        layout.addWidget(note)
        actions = QHBoxLayout()
        reset = QPushButton(translate_text('Reset range'))
        reset.clicked.connect(self._reset)
        actions.addWidget(reset)
        actions.addStretch()
        dismiss = QPushButton(translate_text('Cancel'))
        dismiss.clicked.connect(self.reject)
        actions.addWidget(dismiss)
        self.apply = QPushButton(translate_text('Apply'))
        self.apply.clicked.connect(self._apply)
        actions.addWidget(self.apply)
        layout.addLayout(actions)
        for action in (reset, dismiss, self.apply):
            action.setAutoDefault(False)
        self.timeline.changed.connect(self._update_edge)
        self._update_edge(0)
        self._update_edge(1)
        self.idr.toggled.connect(self._change_mode)
        self.keys.toggled.connect(self._change_mode)
        if preview and adjustment:
            if adjustment[2] == 'all':
                self.keys.setChecked(True)
            elif adjustment[2] == 'idr':
                self.idr.setChecked(True)

    def _commit_time(self, edge):
        edit = self.edits[edge]
        value = parse_time_to_seconds(edit.text(), None)
        if value is not None and math.isfinite(value):
            value = min(max(0, value), self.timeline.bounds[1] / PTS_HZ)
            self.timeline.snap(edge, round(value * PTS_HZ))
        edit.setText(_clock(self.timeline.values[edge]))

    def _update_edge(self, edge):
        current = self.timeline.values[edge]
        self.edits[edge].setText(_clock(current))
        if self.strips:
            self.strips[edge].show_edge(current)
        start, end = self.timeline.values
        self.length.setText(translate_text('Duration {time}').format(time=_clock(end - start)))

    def _change_mode(self):
        if not self.idr.isChecked() and not self.keys.isChecked():
            self.search_cancel.set()
            self.status.clear()
            self.timeline.set_nodes([])
            self.apply.setEnabled(True)
            return
        if self.points is None:
            if not self.search_cancel.is_set():
                return
            task = MediaReadTask(partial(search_access_points, self.chapter, self.timeline.bounds),
                             self._found_points, self._progress)
            self.apply.setEnabled(False)
            self.search_cancel = task.cancel
            self._progress(task.cancel, 0)
            QThreadPool.globalInstance().start(task)
            return
        idrs, keys = self.points
        points = keys if self.keys.isChecked() else idrs
        self.timeline.set_nodes(points)
        self.status.setText(translate_text('{count} frame points').format(count=len(points)))

    def _progress(self, cancel, percent):
        if cancel is self.search_cancel and not cancel.is_set():
            self.status.setText(translate_text('Searching frames… {percent}%').format(percent=percent))

    def _found_points(self, cancel, result, error):
        if cancel is not self.search_cancel or cancel.is_set():
            return
        if error:
            self.idr.setChecked(False)
            self.keys.setChecked(False)
            self.status.setText(error)
            return
        self.apply.setEnabled(True)
        self.points = result
        self._change_mode()

    def _reset(self):
        self.idr.setChecked(False)
        self.keys.setChecked(False)
        self.timeline.values = list(self.default)
        self.timeline.view = self.timeline.bounds
        self.timeline.update()
        self.status.clear()
        self._update_edge(0)
        self._update_edge(1)

    def _apply(self):
        for edge, edit in enumerate(self.edits):
            if edit.isModified():
                self._commit_time(edge)
        start, end = self.timeline.values
        mode = 'all' if self.keys.isChecked() else 'idr' if self.idr.isChecked() else ''
        self.selection = None if (start, end) == self.default else (start, end, mode)
        self.accept()

    def done(self, result):
        self.search_cancel.set()
        for strip in self.strips:
            strip.stop()
        super().done(result)
