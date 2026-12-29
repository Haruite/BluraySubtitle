"""Transactional chapter and attachment editors for Matroska Encode sources."""
from dataclasses import replace
from functools import partial
from pathlib import Path
from xml.etree import ElementTree as ET

from PyQt6.QtCore import QSignalBlocker, QThreadPool, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

from src.bdmv.chapter import PTS_HZ
from src.core.i18n import translate_text as tr
from src.runtime import mp4
from src.runtime.matroska_chapters import (
    NS, chapter_rows, chapter_tree, chapter_xml, check_chapter_file, clock_ns, display_language,
    edit_display, read_chapters, set_field, time_ns, validate_chapters,
)
from src.runtime.matroska_input import Attachment, ContainerEdits, export_attachment, signature
from src.runtime.video_timeline import main_video_track
from .chapter_time import ChapterTimeDialog
from .custom_table_widget import SelectionTableWidget, StyledComboBox
from .file_dialog import choose_path
from .media_read_task import MediaReadTask
from .widget_animations import MediaDetailsDialog


class _FileTable(SelectionTableWidget):
    dropped = pyqtSignal(list)

    def __init__(self, parent):
        super().__init__(parent)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.setAcceptDrops(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setAlternatingRowColors(True)
        self.setShowGrid(False)
        self.verticalHeader().hide()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and event.possibleActions() & Qt.DropAction.CopyAction:
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        self.dragEnterEvent(event)
        if event.isAccepted():
            self.dropped.emit([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])


class _Editor(MediaDetailsDialog):
    def __init__(self, gui, file, edits, title):
        super().__init__(gui)
        self.gui = gui
        self.file = file
        self.edits = edits
        self.mp4_output = gui.video_container_combo.currentData() == 'mp4' and Path(file.path).suffix.lower() != '.mka'
        self.pending = None
        self.ready = True
        self.setWindowTitle(f'{title} · {Path(file.path).name}')
        area = self.screen().availableGeometry()
        self.resize(min(1060, area.width() - 32), min(560, area.height() - 70))
        gui._apply_window_opacity(self)
        layout = QVBoxLayout(self)
        self.body = QWidget(self)
        content = QVBoxLayout(self.body)
        content.setContentsMargins(0, 0, 0, 0)
        self.tools = QHBoxLayout()
        content.addLayout(self.tools)
        self.table = _FileTable(self.body)
        gui._set_compact_table(self.table, row_height=30, header_height=30)
        content.addWidget(self.table, 1)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        content.addWidget(self.hint)
        layout.addWidget(self.body, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.status)
        buttons = QHBoxLayout()
        self.reset = self.button(tr('Restore original'), self.restore, buttons)
        buttons.addStretch(1)
        self.ok = self.button(tr('OK'), self.commit, buttons)
        self.button(tr('Cancel'), self.reject, buttons)
        layout.addLayout(buttons)
        self.message()

    def button(self, label, action, row=None):
        button = QPushButton(label)
        button.setAutoDefault(False)
        button.clicked.connect(action)
        (self.tools if row is None else row).addWidget(button)
        return button

    def headers(self, labels, sizes):
        self.table.setColumnCount(len(labels))
        self.table.setHorizontalHeaderLabels(labels)
        for column, width in enumerate(sizes):
            if width:
                self.table.setColumnWidth(column, width)
            else:
                self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)

    def message(self, text=''):
        self.status.setText(text or tr('Changes apply only to new outputs. Existing nonempty outputs are skipped.'))

    def run_task(self, message, operation, finished):
        self.message(message)
        self.body.setEnabled(False)
        self.ok.setEnabled(False)
        self.reset.setEnabled(False)
        task = MediaReadTask(operation, self._completed)
        self.pending = task.cancel, finished
        QThreadPool.globalInstance().start(task)

    def _completed(self, cancel, result, error):
        if not self.pending or cancel is not self.pending[0] or cancel.is_set():
            return
        _, finished = self.pending
        self.pending = None
        self.reset.setEnabled(True)
        self.message(error)
        if not error:
            try:
                finished(result)
            except (OSError, ValueError) as exc:
                self.message(str(exc))
        self.body.setEnabled(self.ready)
        self.ok.setEnabled(self.ready)

    def done(self, result):
        if self.pending:
            self.pending[0].set()
            self.pending = None
        super().done(result)

    def select(self, row, column=0):
        if self.table.rowCount():
            self.table.setCurrentCell(min(max(0, row), self.table.rowCount() - 1), column)

    def restore(self):
        raise NotImplementedError

    def commit(self):
        raise NotImplementedError


class ChapterEditor(_Editor):
    NUMBER, START, END, TITLE, LANGUAGE, VARIANT = range(6)

    def __init__(self, gui, file, edits):
        super().__init__(gui, file, edits, tr('Edit chapters'))
        self.table.setObjectName('chapterTable')
        self.headers([tr('Chapter no.'), tr('Start time'), tr('End time'), tr('Title'),
                      tr('Language'), tr('Title variant')], [85, 176, 176, 0, 95, 124])
        self.duration = round(file.duration * NS)
        self.editions = StyledComboBox()
        self.editions.currentIndexChanged.connect(self.show_edition)
        self.tools.addWidget(self.editions)
        self.button(tr('Add chapter'), self.add)
        self.delete_button = self.button(tr('Delete'), self.delete)
        self.video = main_video_track(file.streams)
        self.adjust_button = self.button(tr('Adjust chapter timing'), self.adjust)
        self.adjust_button.setVisible(self.video is not None)
        self.tools.addStretch(1)
        self.button(tr('Import'), self.browse)
        self.button(tr('Export'), self.export)
        self.table.dropped.connect(self.load_files)
        self.table.itemChanged.connect(self.changed)
        self.original = None
        self.rows = []
        if file.chapter_document:
            self.loaded(file.chapter_document)
        elif file.has_chapters:
            self.ready = False
            self.restore()
        else:
            self.loaded('')

    def loaded(self, xml):
        self.original = chapter_xml(chapter_tree(xml))
        self.load(self.original if self.edits.chapters is None else self.edits.chapters)
        self.ready = True

    def load(self, xml):
        self.root = chapter_tree(xml)
        points = self.mp4_output and mp4.simple_chapter_tree(self.root, self.duration)
        self.table.setColumnHidden(self.END, points)
        self.table.setColumnHidden(self.LANGUAGE, points)
        if points:
            for atom in self.root.findall('EditionEntry/ChapterAtom'):
                if (end := atom.find('ChapterTimeEnd')) is not None:
                    atom.remove(end)
            self.hint.setText(tr('MP4 uses start times and titles. Each chapter ends at the next start or the end of the video. Drop XML or OGM text here to import.'))
        elif self.mp4_output:
            self.hint.setText(tr('These chapter fields require MKV. The output will use MKV if you keep them.'))
        else:
            self.hint.setText(tr('Drop chapter XML or OGM text here to import. Leave the end blank for a point chapter.'))
        # Showing implicit MP4 ends as points must not by itself mark a row as edited.
        self.original_view = chapter_xml(self.root) if xml == self.original else None
        with QSignalBlocker(self.editions):
            self.editions.clear()
            for i, edition in enumerate(self.root.findall('EditionEntry'), 1):
                name = edition.findtext('EditionDisplay/EditionString') or tr('Edition {number}').format(number=i)
                if edition.findtext('EditionFlagOrdered') == '1':
                    name += ' · ' + tr('Ordered')
                self.editions.addItem(name)
            self.editions.setVisible(self.editions.count() > 1)
        self.show_edition(0)
        self.message()

    def restore(self):
        if self.original is None:
            self.run_task(tr('Reading chapters…'), partial(read_chapters, self.file.path), self.loaded)
        else:
            self.load(self.original)

    def show_edition(self, index, selected=0):
        self.edition = self.root.findall('EditionEntry')[index]
        self.rows = list(chapter_rows(self.edition))
        table = self.table
        with QSignalBlocker(table):
            table.setRowCount(0)
            table.setRowCount(len(self.rows))
            variants = False
            for row, (number, _, atom) in enumerate(self.rows):
                table.setItem(row, self.NUMBER, QTableWidgetItem(number))
                for col, tag in ((self.START, 'ChapterTimeStart'), (self.END, 'ChapterTimeEnd')):
                    value = atom.findtext(tag, '')
                    if value:
                        try:
                            value = clock_ns(time_ns(value))
                        except ValueError:
                            pass  # Keep incomplete edits visible until validation.
                    table.setItem(row, col, QTableWidgetItem(value), editable=True)
                displays = atom.findall('ChapterDisplay')
                if len(displays) > 1:
                    variants = True
                    combo = StyledComboBox()
                    for i, display in enumerate(displays, 1):
                        combo.addItem(f'{i} · {display_language(display)}')
                    table.setCellWidget(row, self.VARIANT, combo)
                    combo.currentIndexChanged.connect(partial(self.show_title, row))
                self.show_title(row, 0)
            table.setColumnHidden(self.VARIANT, not variants)
        self.delete_button.setEnabled(bool(self.rows))
        self.adjust_button.setEnabled(bool(self.rows))
        self.select(selected, self.TITLE)

    def show_title(self, row, index):
        displays = self.rows[row][2].findall('ChapterDisplay')
        title = displays[index].findtext('ChapterString', '') if displays else ''
        lang = display_language(displays[index]) if displays else ''
        with QSignalBlocker(self.table):
            self.table.setItem(row, self.TITLE, QTableWidgetItem(title), editable=True)
            self.table.setItem(row, self.LANGUAGE, QTableWidgetItem(lang), editable=True)

    def changed(self, item):
        row, column = item.row(), item.column()
        atom = self.rows[row][2]
        if column in (self.START, self.END):
            tag = 'ChapterTimeStart' if column == self.START else 'ChapterTimeEnd'
            text = item.text().strip()
            if not text and column == self.END:
                if (field := atom.find(tag)) is not None:
                    atom.remove(field)
            else:
                try:
                    text = clock_ns(time_ns(text))
                except ValueError:
                    pass
                set_field(atom, tag, text)
        elif column in (self.TITLE, self.LANGUAGE):
            combo = self.table.cellWidget(row, self.VARIANT)
            index = combo.currentIndex() if combo else 0
            title = self.table.item(row, self.TITLE).text()
            lang = self.table.item(row, self.LANGUAGE).text()
            edit_display(atom, index, title, lang)
            if combo:
                combo.setItemText(index, f'{index + 1} · {lang}')
        self.message()

    def add(self):
        row = self.table.currentRow()
        parent, start, end = self.edition, 0, self.duration
        pos = len(parent)
        if row >= 0:
            _, parent, current = self.rows[row]
            pos = list(parent).index(current) + 1
            following = next((e for e in list(parent)[pos:] if e.tag == 'ChapterAtom'), None)
            try:
                if following is not None:
                    end = time_ns(following.findtext('ChapterTimeStart', ''))
                elif parent.findtext('ChapterTimeEnd'):
                    end = time_ns(parent.findtext('ChapterTimeEnd'))
                previous = time_ns(current.findtext('ChapterTimeStart', ''))
                start = (previous + end) // 2
            except ValueError as exc:
                self.message(str(exc))
                return
        atom = ET.Element('ChapterAtom')
        set_field(atom, 'ChapterTimeStart', clock_ns(start))
        if self.edition.findtext('EditionFlagOrdered') == '1':
            set_field(atom, 'ChapterTimeEnd', clock_ns(end))
        edit_display(atom, 0, '', 'und')
        parent.insert(pos, atom)
        # The selected atom's children also occupy rows before its new sibling.
        index = next(i for i, (_, _, a) in enumerate(chapter_rows(self.edition)) if a is atom)
        self.show_edition(self.editions.currentIndex(), index)
        self.table.setCurrentCell(index, self.START)
        self.table.editItem(self.table.currentItem())

    def delete(self):
        row = self.table.currentRow()
        if row >= 0:
            _, parent, atom = self.rows[row]
            parent.remove(atom)
            if self.editions.count() > 1 and self.edition.find('ChapterAtom') is None:
                index = self.editions.currentIndex()
                self.root.remove(self.edition)
                self.load(chapter_xml(self.root))
                self.editions.setCurrentIndex(min(index, self.editions.count() - 1))
            else:
                self.show_edition(self.editions.currentIndex(), row)

    def adjust(self):
        row = self.table.currentRow()
        if not self.video or row < 0:
            return
        _, parent, current = self.rows[row]
        if current.find('ChapterSegmentUID') is not None or parent.find('ChapterSegmentUID') is not None:
            self.message(tr('This chapter points to another segment.'))
            return
        try:
            validate_chapters(self.root, self.duration)
        except ValueError as exc:
            self.message(str(exc))
            return
        siblings = [a for a in parent.findall('ChapterAtom') if a.find('ChapterSegmentUID') is None]
        titles = {atom: self.table.item(i, self.TITLE).text() for i, (_, _, atom) in enumerate(self.rows)}
        entries = [(round(time_ns(a.findtext('ChapterTimeStart')) * PTS_HZ / NS), titles[a]) for a in siblings]
        # Ordered editions can replay the same frame or use a different sequence.
        index = siblings.index(current)
        if any(b[0] <= a[0] for a, b in zip(entries, entries[1:])):
            siblings, entries, index = [current], [entries[index]], 0
        stream_index = self.video['_detail_streams'][0]['index']
        dialog = ChapterTimeDialog(self, self.file.path, round(self.file.duration * PTS_HZ), entries, {},
                                   video_stream=stream_index)
        try:
            self.gui._apply_window_opacity(dialog)
            dialog.chapters.setCurrentIndex(index)
            if dialog.exec() and dialog.edits:
                for i, tick in dialog.edits.items():
                    set_field(siblings[i], 'ChapterTimeStart', clock_ns(round(tick * NS / PTS_HZ)))
                self.show_edition(self.editions.currentIndex(), row)
        finally:
            dialog.deleteLater()

    def browse(self):
        path = choose_path(self, tr('Import chapters'), str(Path(self.file.path).parent), directory=False,
                           name_filter=tr('Chapter files (*.xml *.txt *.XML *.TXT)'))
        if path:
            self.load_files([path])

    def load_files(self, paths):
        if len(paths) != 1 or Path(paths[0]).suffix.lower() not in ('.xml', '.txt'):
            self.message(tr('Select one XML or OGM chapter file.'))
            return
        path = Path(paths[0])
        duration = self.duration

        def load(cancel):
            raw = path.read_bytes()
            encoding = 'utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
            return check_chapter_file(raw.decode(encoding), duration, cancel)

        self.run_task(tr('Reading chapters…'), load, self.load)

    def export(self):
        try:
            validate_chapters(self.root, self.duration)
            xml = chapter_xml(self.root)
            if not xml:
                raise ValueError(tr('No chapters to export.'))
            path, _ = QFileDialog.getSaveFileName(self, tr('Export chapters'),
                                                  str(Path(self.file.path).with_suffix('.chapters.xml')),
                                                  tr('Matroska chapters (*.xml)'))
            if path:
                target = Path(path)
                if target.suffix.lower() != '.xml':
                    target = Path(path + '.xml')
                with target.open('x', encoding='utf-8', newline='\r\n') as out:
                    out.write(xml)
                self.message(tr('Exported to {path}').format(path=target))
        except (ValueError, OSError) as exc:
            self.message(str(exc))

    def commit(self):
        if self.pending or self.original is None:
            return
        xml = chapter_xml(self.root)
        if xml in (self.original, self.original_view):
            self.save(None)
        elif not xml:
            self.save('')
        else:
            self.run_task(tr('Checking chapters…'), partial(check_chapter_file, xml, self.duration), self.save)

    def save(self, xml):
        self.edits = replace(self.edits, chapters=xml)
        self.accept()


class AttachmentEditor(_Editor):
    FIELDS = ('filename', 'mime_type', 'uid', 'description')

    def __init__(self, gui, file, edits):
        super().__init__(gui, file, edits, tr('Edit attachments'))
        self.table.setObjectName('attachmentTable')
        self.headers([tr('filename'), tr('MIME type'), tr('UID'), tr('Description'), tr('Size (bytes)'),
                      tr('Source')], [0, 184, 200, 175, 114, 125])
        self.button(tr('Add Attachment'), self.add)
        self.replace_button = self.button(tr('Replace'), self.replace_file)
        self.delete_button = self.button(tr('Delete'), self.delete)
        self.tools.addStretch(1)
        self.extract_button = self.button(tr('extract'), self.extract)
        if self.mp4_output:
            self.hint.setText(tr('MP4 keeps one cover.jpg, cover.jpeg or cover.png without a description. Other attachments or a custom UID require MKV.'))
        else:
            self.hint.setText(tr('Drop files here to add attachments. Double-click a cell to edit it. '
                                 'A blank UID on a new attachment is assigned during muxing.'))
        self.table.itemChanged.connect(self.changed)
        self.table.dropped.connect(self.add_files)
        self.rows = list(file.attachments if edits.attachments is None else edits.attachments)
        self.refresh(0)

    def refresh(self, selected):
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(self.rows))
            for i, entry in enumerate(self.rows):
                for col, key in enumerate(self.FIELDS):
                    item = QTableWidgetItem(getattr(entry, key))
                    self.table.setItem(i, col, item, editable=True)
                self.table.setItem(i, 4, QTableWidgetItem(str(entry.file_size)))
                if entry.replacement:
                    item = QTableWidgetItem(tr('Replaced') if entry.id else tr('Added'))
                    item.setToolTip(entry.replacement)
                else:
                    item = QTableWidgetItem(f'ID {entry.id}')
                self.table.setItem(i, 5, item)
        self.select(selected)
        for button in (self.replace_button, self.delete_button, self.extract_button):
            button.setEnabled(bool(self.rows))
        self.message()

    def restore(self):
        self.rows = list(self.file.attachments)
        self.refresh(0)

    def changed(self, item):
        row = item.row()
        field = self.FIELDS[item.column()]
        value = item.text()
        if field != 'description':
            value = value.strip()
        if field == 'uid' and value.isascii() and value.isdecimal():
            value = value.lstrip('0') or '0'
        if value != item.text():
            with QSignalBlocker(self.table):
                item.setText(value)
        self.rows[row] = replace(self.rows[row], **{field: value})
        self.message()

    def add(self):
        paths, _ = QFileDialog.getOpenFileNames(self, tr('Select attachment file'),
                                                str(Path(self.file.path).parent))
        if paths:
            self.add_files(paths)

    def add_files(self, paths, row=None):
        if not paths:
            return
        original = self.rows[row] if row is not None else None

        def read(cancel):
            return [Attachment.from_file(path, cancel, original) for path in paths]

        def apply(entries):
            if row is None:
                first = len(self.rows)
                self.rows.extend(entries)
            else:
                first = row
                self.rows[row], = entries
            self.refresh(first)

        self.run_task(tr('Reading attachments…'), read, apply)

    def replace_file(self):
        row = self.table.currentRow()
        if row >= 0:
            path = choose_path(self, tr('Select attachment file'), self.rows[row].replacement or
                               str(Path(self.file.path).parent), directory=False)
            if path:
                self.add_files([path], row)

    def delete(self):
        row = self.table.currentRow()
        if row >= 0:
            self.rows.pop(row)
            self.refresh(row)

    def extract(self):
        row = self.table.currentRow()
        if row < 0:
            return
        entry = self.rows[row]
        name = Path(entry.filename.replace('\\', '/')).name or 'attachment.bin'
        path, _ = QFileDialog.getSaveFileName(self, tr('Extract attachment'),
                                              str(Path(self.file.path).with_name(name)))
        if path:
            self.run_task(tr('Extracting attachment…'),
                          partial(export_attachment, self.file.path, entry, Path(path)),
                          lambda _: self.message(tr('Exported to {path}').format(path=path)))

    def commit(self):
        if self.pending:
            return
        try:
            rows = tuple(self.rows)
            if rows == self.file.attachments:
                self.edits = replace(self.edits, attachments=None, original_count=0)
            else:
                updated = replace(self.edits, attachments=rows, original_count=len(self.file.attachments))
                updated.validate()
                self.edits = updated
        except (ValueError, OSError) as exc:
            self.message(str(exc))
            return
        self.accept()


def container_edit_button(gui, file, field, editor):
    button = QToolButton(gui.table2)

    def update_label():
        edited = getattr(gui._matroska_edits.get(file.path, ContainerEdits()), field) is not None
        button.setText(tr('Edited') if edited else tr('edit'))

    def open_editor():
        try:
            if file.signature != signature(file.path):
                raise ValueError(tr('Source changed. Reload the folder: {path}').format(path=file.path))
            dialog = editor(gui, file, gui._matroska_edits.get(file.path, ContainerEdits()))
            try:
                if dialog.exec():
                    gui._matroska_edits[file.path] = dialog.edits
                    gui._refresh_media_names()
                    update_label()
            finally:
                dialog.deleteLater()
        except (OSError, ValueError) as error:
            gui._show_error_dialog(str(error))

    button.clicked.connect(open_editor)
    update_label()
    return button
