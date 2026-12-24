"""Inspect source marks and export named chapters without processing media."""

from base64 import b64decode
from functools import partial
from pathlib import Path

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QFormLayout, QHeaderView, QHBoxLayout, QLabel, QPushButton, QTableWidgetItem, QToolButton, QVBoxLayout,
)

from src.bdmv.chapter import PTS_HZ
from src.exports.utils import format_ogm_chapter_timestamp
from src.runtime.chapter_files import chapter_entries, named_marks, plan_chapter_files, write_chapter_files
from src.runtime.remux import remux_output_directory
from .chapter_time import ChapterTimeDialog
from .custom_box import PathEdit
from .custom_table_widget import SelectionTableWidget, StyledComboBox
from .file_dialog import choose_path
from .scan_progress_dialog import ScanProgressDialog
from .widget_animations import AnimatedMessageBox, MediaDetailsDialog


class ChapterDialog(MediaDetailsDialog):
    def __init__(self, gui, note, selectable, *, variant_sp=False):
        super().__init__(gui)
        chapter = note.chapter
        self.setWindowTitle(f"{gui.t('Chapters')} · {chapter.file_path}")
        layout = QVBoxLayout(self)
        if variant_sp:
            variant = note.variant
            nc = Path(chapter.file_path).stem == variant.alternate
            self.default_selection = variant.default_selection(chapter)
            saved = self.default_selection if note.variant_selection is None else note.variant_selection
            hint = QLabel(gui.t(
                'Only episode {number} ({clip}.m2ts) differs from {partner}.mpls. '
                'Selected chapters go to SP. Separate ranges create separate files.'
            ).format(number=variant.number, clip=variant.clips[int(nc)],
                     partner=variant.regular if nc else variant.alternate))
            hint.setWordWrap(True)
            layout.addWidget(hint)
        else:
            saved = gui._chapter_checkbox_states.get(chapter.file_path, ())
        table = self.table_widget = SelectionTableWidget(self)
        table.setObjectName('chapterTable')
        self.gui = gui
        self.chapter = chapter
        self.times = dict(note.chapter_times)
        source = gui._loaded_playlist(chapter.file_path)
        self.preview = source is not None and source.can_preview
        adjustable = source is not None and gui.get_selected_function_id() != 5
        labels = ['select', 'Title', 'Title image', 'Start time', 'End time', 'm2ts_file']
        if adjustable:
            labels.append('chapter_time')
        table.setColumnCount(len(labels))
        gui._set_table_headers(table, labels)
        gui._set_compact_table(table, row_height=32)
        table.setWordWrap(False)
        layout.addWidget(table)
        self.marks = rows = list(chapter.visible_marks())
        table.setRowCount(len(rows))
        names = note.chapter_names(gui.table1)
        self.timing_names = names.for_timing()
        self.initial = {}
        metrics = table.fontMetrics()
        screen_width = gui.screen().availableGeometry().width()
        image_width = max(116, min(380, screen_width // 4, screen_width - 702))
        title_width = metrics.horizontalAdvance('M') * 20
        for row, (number, start, clip) in enumerate(rows):
            select = QTableWidgetItem()
            if selectable:
                checked = row >= len(saved) or saved[row]
                select.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            else:
                select.setFlags(Qt.ItemFlag.ItemIsSelectable)
            table.setItem(row, 0, select)

            text = names.resolve(number, row + 1)
            self.initial[number] = text
            title = QTableWidgetItem(text)
            title.setData(Qt.ItemDataRole.UserRole, number)
            table.setItem(row, 1, title, editable=True)
            title_width = max(title_width, metrics.horizontalAdvance(text) + 24)
            caption = note.captions.get(number)
            if caption and caption.preview:
                title.menu_preview = caption.preview
                image = QPixmap()
                if image.loadFromData(b64decode(caption.preview)):
                    label = QLabel()
                    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    label.setPixmap(image.scaled(
                        min(image.width(), image_width - 12), min(image.height(), 76),
                        Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                    tooltip = f'OCR {caption.confidence_percent:.2f}%<br>' if caption.confidence_percent else ''
                    label.setToolTip(tooltip + f'<img src="data:image/png;base64,{caption.preview}">')
                    table.setCellWidget(row, 2, label)
                    table.setRowHeight(row, max(table.rowHeight(row), label.pixmap().height() + 10))
            if adjustable:
                adjust = QToolButton(table)
                adjust.clicked.connect(partial(self._adjust, row))
                table.setCellWidget(row, 6, adjust)

        self._refresh_times()
        if adjustable:
            table.horizontalHeader().moveSection(6, 4)
            table.setColumnWidth(6, max(table.horizontalHeader().sectionSizeHint(6) + 14,
                                        metrics.horizontalAdvance(gui.t('Adjust time')) + 36))
        table.setColumnWidth(0, max(64, table.horizontalHeader().sectionSizeHint(0) + 14))
        table.setColumnWidth(2, image_width)
        for column, sample in ((3, '00:00:00.000'), (4, '00:00:00.000'), (5, '00000.m2ts')):
            table.setColumnWidth(column, max(metrics.horizontalAdvance(sample) + 24,
                                             table.horizontalHeader().sectionSizeHint(column) + 12))
        table.setColumnWidth(1, min(title_width, 540))
        actions = QHBoxLayout()
        if selectable:
            select_all = QPushButton(gui.t('Select all'))
            select_all.clicked.connect(lambda: self.set_selection([True] * table.rowCount()))
            actions.addWidget(select_all)
        if variant_sp:
            clear = QPushButton(gui.t('Deselect all'))
            clear.clicked.connect(lambda: self.set_selection([False] * table.rowCount()))
            actions.addWidget(clear)
            reset = QPushButton(gui.t('Restore default selection'))
            reset.clicked.connect(lambda: self.set_selection(self.default_selection))
            actions.addWidget(reset)
        actions.addStretch()
        ok = QPushButton(gui.t('OK'))
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        actions.addWidget(ok)
        cancel = QPushButton(gui.t('Cancel'))
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        layout.addLayout(actions)
        available = gui.screen().availableGeometry()
        width = table.horizontalHeader().length() + table.verticalHeader().width() + 56
        height = table.verticalHeader().length() + table.horizontalHeader().height() + 80
        if variant_sp:
            height += hint.heightForWidth(max(200, width - 30)) + layout.spacing()
        self.resize(min(width, available.width() - 48), min(max(200, height), int(available.height() * .85)))
        table.horizontalHeader().setMinimumSectionSize(54)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)

    def _refresh_times(self):
        table = self.table_widget
        starts = [self.times.get(number, start) for number, start, _ in self.marks]
        starts.append(self.chapter.timeline.duration)
        for row, (number, _, original_clip) in enumerate(self.marks):
            start = starts[row]
            clip = original_clip
            if number in self.times:
                clip = next(item.stem + '.m2ts' for item in self.chapter.timeline.items if item.start <= start < item.end)
            for column, value in enumerate((format_ogm_chapter_timestamp(start / PTS_HZ),
                                            format_ogm_chapter_timestamp(starts[row + 1] / PTS_HZ), clip), 3):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                table.setItem(row, column, item)
            if table.columnCount() > 6:
                table.cellWidget(row, 6).setText(self.gui.t('Adjusted' if number in self.times else 'Adjust time'))

    def _adjust(self, row):
        entries = []
        for i, (number, start, _) in enumerate(self.marks):
            text = self.table_widget.item(i, 1).text().strip()
            if not text:
                text = self.timing_names.recognized.get(number) or str(i + 1)
            elif text == self.initial[number]:
                text = self.timing_names.resolve(number, i + 1)
            entries.append((start, text))
        changes = {i: self.times[n] for i, (n, _, _) in enumerate(self.marks) if n in self.times}
        dialog = ChapterTimeDialog(self, self.chapter, self.chapter.timeline.duration, entries, changes, row,
                                   preview=self.preview)
        try:
            self.gui._apply_window_opacity(dialog)
            if dialog.exec():
                self.times = {self.marks[i][0]: tick for i, tick in dialog.edits.items()}
                self._refresh_times()
        finally:
            dialog.deleteLater()

    def set_selection(self, states):
        for row, selected in enumerate(states):
            self.table_widget.item(row, 0).setCheckState(Qt.CheckState.Checked if selected else Qt.CheckState.Unchecked)

    def save(self, note):
        note.chapter_times = self.times
        states = []
        for row in range(self.table_widget.rowCount()):
            item = self.table_widget.item(row, 1)
            number = item.data(Qt.ItemDataRole.UserRole)
            text = ' '.join(item.text().splitlines()).strip()
            if text != self.initial[number]:
                if text:
                    note.edits[number] = text
                else:
                    note.edits.pop(number, None)
            states.append(self.table_widget.item(row, 0).checkState() == Qt.CheckState.Checked)
        return states


def chapter_outputs(gui, by_output):
    """Capture only the chapter data needed by the writer, before leaving the GUI thread."""
    table = gui.table1
    sources = {}
    for row in range(table.rowCount()):
        if table.item(row, 0).checkState() == Qt.CheckState.Checked:
            sources[row + 1] = table.playlists(row).playlist_notes

    def entries(note, window):
        timeline = note.chapter.timeline
        start, end = window or (0, timeline.duration)
        return chapter_entries(timeline, start, end, note.chapter_names(table), omit_empty=True)

    if not by_output:
        for volume, notes in sources.items():
            for name, note in notes.items():
                path = Path(name)
                if len(sources) > 1:
                    path = Path(f'BD_Vol_{volume:03}') / path
                marks = [(note.chapter_times.get(number, start), number) for number, start, _ in note.chapter.visible_marks()]
                yield path, named_marks(marks, note.chapter_names(table), omit_empty=True)
        return

    # Use the same in/out points as Remux and Encode, including manual cuts.
    mains = set()
    if gui.table2.rowCount():
        configuration = gui._configuration_for_service_run()
        names = gui._get_episode_output_names_from_table2()
        for key, name in zip(sorted(configuration, key=int), names, strict=True):
            row = configuration[key]
            playlist = Path(row['selected_mpls']).name
            if not playlist.endswith('.mpls'):
                playlist += '.mpls'
            note = sources[int(row['bdmv_index'])][playlist]
            if not name:
                raise ValueError(gui.t('Output filename is empty'))
            mains.add(Path(name))
            yield name, entries(note, (row['cut_start_pts'], row['cut_end_pts']))
    for row in range(gui.table3.rowCount()):
        sp = gui._table3_get_sp_entry_for_row(row)
        path = Path(sp['output_name'])
        if (not sp['selected'] or not sp['mpls_file'] or path in mains
                or path.suffix.lower() not in ('.mkv', '.mka', '.mks')):
            continue
        note = sources[sp['bdmv_index']][sp['mpls_file']]
        window = sp['chapter_window']
        if not window and (count := note.chapter.loop_clip_count()):
            window = (0, note.chapter.timeline.items[count - 1].end)
        yield path, entries(note, window)


class _ChapterWriter(QThread):
    progress = pyqtSignal(int)

    def __init__(self, planned, fmt):
        super().__init__()
        self.planned = planned
        self.fmt = fmt
        self.error = ''
        self.completed = 0

    def run(self):
        try:
            for _ in write_chapter_files(self.planned, self.fmt):
                self.completed += 1
                self.progress.emit(int(100 * self.completed / len(self.planned)))
                if self.isInterruptionRequested():
                    break
        except Exception as error:
            self.error = str(error)


def export_chapters(gui):
    if gui._bdmv_load_pending or getattr(gui, '_current_cancel_event', None) is not None:
        return
    if not gui.table1.rowCount():
        gui._show_error_dialog(gui.t('No chapters to export.'))
        return
    dialog = MediaDetailsDialog(gui)
    dialog.setWindowTitle(gui.t('Export all chapter files'))
    layout = QVBoxLayout(dialog)
    form = QFormLayout()
    scope = StyledComboBox(dialog)
    if gui.get_selected_function_id() in (3, 4):
        scope.addItem(gui.t('Current main and SP outputs'), True)
    scope.addItem(gui.t('All playlists on checked discs'), False)
    form.addRow(gui.t('Export scope'), scope)
    fmt = StyledComboBox(dialog)
    fmt.addItem('TXT (OGM)', 'txt')
    fmt.addItem('XML (Matroska)', 'xml')
    form.addRow(gui.t('File format'), fmt)
    destination = QHBoxLayout()
    folder = PathEdit(dialog)
    folder.setText(gui._output_parent_folder())
    folder.setMinimumWidth(320)
    destination.addWidget(folder)
    browse = QPushButton(gui.t('Browse'), dialog)

    def select_folder():
        selected = choose_path(dialog, gui.t('Select Output Folder'), folder.text())
        if selected:
            folder.setText(selected)

    browse.clicked.connect(select_folder)
    destination.addWidget(browse)
    form.addRow(gui.t('Output Folder'), destination)
    layout.addLayout(form)
    source = gui.bdmv_folder_path.text().strip()
    if gui.get_selected_function_id() == 5 or not source:
        source = gui.table1.item(0, 0).text()

    def chapter_folder():
        return Path(remux_output_directory(folder.text().strip(), source)) / 'Chapters'

    preview = QLabel(dialog)
    preview.setWordWrap(True)
    preview.setTextFormat(Qt.TextFormat.PlainText)
    preview.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    layout.addWidget(preview)
    hint = QLabel(dialog)
    hint.setWordWrap(True)

    def update_hint():
        preview.setText(str(chapter_folder()) if folder.text().strip() else '')
        hint.setText(gui.t('Use output filenames and adjusted times. Empty chapters are skipped.')
                     if scope.currentData() else
                     gui.t('Use playlist numbers and original times. Multiple discs get separate folders. Empty chapters are skipped.'))

    folder.textChanged.connect(update_hint)
    scope.currentIndexChanged.connect(update_hint)
    update_hint()
    layout.addWidget(hint)
    actions = QHBoxLayout()
    actions.addStretch()
    export = QPushButton(gui.t('Export'), dialog)
    export.clicked.connect(dialog.accept)
    export.setDefault(True)
    actions.addWidget(export)
    cancel = QPushButton(gui.t('Cancel'), dialog)
    cancel.clicked.connect(dialog.reject)
    actions.addWidget(cancel)
    layout.addLayout(actions)
    gui._apply_window_opacity(dialog)
    try:
        if not dialog.exec():
            return
        target = chapter_folder()
        outputs = tuple(chapter_outputs(gui, scope.currentData()))
        planned = plan_chapter_files(folder.text().strip(), fmt.currentData(), outputs, destination=target)
        if not planned:
            AnimatedMessageBox.information(gui, gui.t('Chapters'), gui.t('No chapters to export.'))
            return
        writer = _ChapterWriter(planned, fmt.currentData())
    except (KeyError, ValueError, OSError) as error:
        gui._show_error_dialog(str(error))
        return
    finally:
        dialog.deleteLater()

    progress = ScanProgressDialog(gui, gui.t('Exporting chapters...'), gui.t('Cancel'), show_delay_ms=None)
    gui._apply_window_opacity(progress)
    progress.bar.setRange(0, 100)
    progress.cancel_requested.connect(writer.requestInterruption)
    writer.progress.connect(progress.bar.setValue)
    writer.finished.connect(progress.finish)
    writer.start()
    progress.exec()
    writer.wait()
    if writer.error:
        gui._show_error_dialog(writer.error)
    else:
        message = gui.t('Exported {count} chapter files to {folder}.').format(count=writer.completed, folder=target)
        if writer.completed < len(planned):
            message = gui.t('Canceled.') + ' ' + message
        AnimatedMessageBox.information(gui, gui.t('Chapters'), message)
