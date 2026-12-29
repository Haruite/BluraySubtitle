"""Drop surface and editable file assignments below the disc episode table."""
from __future__ import annotations

import os
import re
import tempfile
from collections import Counter, defaultdict
from contextlib import ExitStack
from contextvars import copy_context
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path

from PyQt6.QtCore import QEvent, QObject, QSignalBlocker, QThread, Qt, pyqtSignal
from PyQt6.QtGui import QStandardItem, QStandardItemModel
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QTableWidgetItem, QToolButton

from src.bdmv.chapter import PTS_HZ
from src.core import EPISODE_LABELS, MKV_LABELS, SUBTITLE_LABELS
from src.core.episode_files import version_suffixes
from src.domain.subtitles.ass_fonts import font_summaries, missing_fonts
from src.domain.subtitles.subtitle import ASS_EXTENSIONS
from src.exports.utils import get_time_str
from src.runtime import TaskCancelled
from src.runtime.chapter_files import chapter_target
from src.runtime.matching_files import (
    ARCHIVES, SUBTITLES, WHOLE_PLAYLIST_TOLERANCE, MatchFile, automatic_matches, scan_files, subtitle_info,
)
from .chapter_time import ChapterTimeDialog
from .custom_table_widget import SelectionTableWidget, StyledComboBox
from .disc_file_rows import read_episodes


class MatchScan(QThread):
    progress = pyqtSignal(int, int)

    def __init__(self, parent, paths, chapters, files, edited):
        super().__init__(parent)
        self.context = copy_context()
        self.paths = paths
        self.chapters = chapters
        self.files = files
        self.edited = edited
        self.updates = {}
        self.font_directory = parent._app_config.diy.font_directory
        self.missing = set()
        self.font_error = ""
        self.workspace = None
        self.canceled = False
        self.rows = []
        self.errors = []

    def check(self):
        if self.isInterruptionRequested():
            raise TaskCancelled()

    def run(self):
        try:
            self.context.run(self._scan)
        except TaskCancelled:
            self.canceled = True
        except Exception as error:
            self.errors.append(str(error))

    def _scan(self):
        if self.paths:
            self.workspace = tempfile.TemporaryDirectory(prefix='bluray-match-')
            self.rows, self.errors = scan_files(
                self.paths, self.chapters, {f.source for f in self.files}, self.workspace.name,
                self.check, self.progress.emit)
        if self.chapters:
            return
        families = set()
        for file in (*self.files, *self.rows):
            self.check()
            if file.path in self.edited:
                try:
                    seconds, fonts, error = subtitle_info(file.path, self.check)
                    file = replace(file, seconds=seconds, fonts=fonts, font_error=error)
                except (OSError, ValueError, IndexError, KeyError, AttributeError) as error:
                    file = replace(file, fonts={}, font_error=str(error))
                    self.errors.append(f'{file.label} · {error}')
                self.updates[file.path] = file
            families.update(file.fonts)
        if families:
            self.progress.emit(0, 0)
            try:
                self.missing = missing_fonts(families, self.font_directory, self.check)
            except (OSError, RuntimeError, AttributeError, ValueError) as error:
                self.font_error = str(error)


@dataclass
class FileState:
    file: MatchFile
    # None follows the automatic choice. An empty tuple explicitly unassigns the file.
    manual: tuple | None = None
    checked: bool | None = None
    suffix: str | None = None
    filtered: bool = False
    # Two MKVs assigned to the same episode may have different cuts.
    chapter_edits: dict[tuple, dict[int, int]] = field(default_factory=dict)


def normalized_suffix(value):
    text = value.strip().lstrip('.')
    return '.' + text if text else ''


def unchecked_suffixes(text):
    parts = re.split(r'[\s,;\u3001\uff0c\uff1b]+', text.casefold())
    return tuple(suffix for part in parts if (suffix := normalized_suffix(part)))


class FileMatching(QObject):
    def __init__(self, gui, mode):
        super().__init__(gui)
        self.gui = gui
        self.mode = mode
        self.chapters = mode == 2
        self.keys = MKV_LABELS if self.chapters else SUBTITLE_LABELS
        self.files = []
        self.episodes = []
        self.number_edits = {}
        self.archives = ExitStack()
        self.scan = None
        self.pending = []
        self.edited_paths = set()
        self.refresh_fonts = False
        self.missing = set()
        self.font_error = ""
        self.font_groups = defaultdict(list)
        self.model = QStandardItemModel(self)
        self.choices = []
        self.table = table = SelectionTableWidget(gui)
        table.setObjectName('matchFiles')
        table.setColumnCount(len(self.keys))
        table.itemChanged.connect(self._edit)
        table.cellMenuCreated.connect(self._menu)
        self.section, self.hint = gui._create_table_section(
            table, 'MKV matching' if self.chapters else 'Subtitle alignment',
            'Drop MKV files or folders anywhere here. Review the selected main videos and episode numbers.'
            if self.chapters else 'Drop subtitle files, folders or ZIP, 7z and RAR archives anywhere here. '
                                  'Different suffixes produce separate files.',
            gui._app_config.ui.tables.sp_height)
        self.section.setAcceptDrops(True)
        self.section.installEventFilter(self)
        bar = QHBoxLayout()
        self.reset = QPushButton(gui.t('Match automatically'))
        self.reset.clicked.connect(self._reset)
        self.clear_button = QPushButton(gui.t('Clear list'))
        self.clear_button.clicked.connect(self.clear)
        self.cancel = QPushButton(gui.t('Cancel'))
        self.cancel.clicked.connect(self._cancel)
        self.cancel.hide()
        self.status = QLabel()
        for control in (self.reset, self.clear_button, self.cancel, self.status):
            bar.addWidget(control)
        bar.addStretch(1)
        if not self.chapters:
            self.font_report = QPushButton()
            self.font_report.clicked.connect(self._show_fonts)
            self.font_report.hide()
            bar.addWidget(self.font_report)
            self.recheck = QPushButton(gui.t("Recheck fonts"))
            self.recheck.clicked.connect(self.check_fonts)
            self.recheck.hide()
            bar.addWidget(self.recheck)
            self.table.hideColumn(self.keys.index('missing_fonts'))
        self.section.layout().insertLayout(1, bar)
        self.section.hide()
        gui.table2.itemChanged.connect(self._number_changed)
        gui._set_table_headers(table, self.keys)
        table.setHorizontalScrollMode(table.ScrollMode.ScrollPerPixel)

    def eventFilter(self, watched, event):
        if event.type() not in (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop):
            return False
        if self.gui._close_pending or getattr(self.gui, '_current_cancel_event', None):
            return False
        paths = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        allowed = ('.mkv',) if self.chapters else SUBTITLES + ARCHIVES
        if not any(p.suffix.lower() in allowed or p.is_dir() for p in paths):
            return False
        event.acceptProposedAction()
        if event.type() == QEvent.Type.Drop:
            self.pending.extend(paths)
            self._start()
        return True

    def check_fonts(self):
        if self.scan or any(state.file.path.lower().endswith(ASS_EXTENSIONS) for state in self.files):
            self.refresh_fonts = True
            self._start()

    def _start(self):
        if self.scan or self.gui._close_pending or not (self.pending or self.edited_paths or self.refresh_fonts):
            return
        self.scan = MatchScan(self.gui, self.pending, self.chapters, [state.file for state in self.files],
                              self.edited_paths)
        self.pending = []
        self.edited_paths = set()
        self.refresh_fonts = False
        self.scan.progress.connect(self._progress)
        self.scan.finished.connect(self._finished)
        self.clear_button.setEnabled(False)
        self.cancel.show()
        if not self.chapters:
            self.recheck.setEnabled(False)
        self.status.setText(self.gui.t('Reading MKV' if self.chapters else 'Reading Subtitles'))
        self.scan.start()

    def _progress(self, current, total):
        if total:
            text = self.gui.t('Reading files {current}/{total}').format(current=current, total=total)
        elif not current:
            text = self.gui.t("Checking ASS fonts")
        else:
            text = self.gui.t('Reading subtitle {current} in archive').format(current=current)
        self.status.setText(text)

    def _cancel(self):
        self.pending.clear()
        self.refresh_fonts = False
        if self.scan:
            self.scan.canceled = True
            self.scan.requestInterruption()

    def _finished(self):
        worker, self.scan = self.scan, None
        worker.deleteLater()
        self.cancel.hide()
        self.clear_button.setEnabled(True)
        discard = self.gui._close_pending or worker.canceled
        if worker.workspace is not None:
            if discard or not any(row.member for row in worker.rows):
                worker.workspace.cleanup()
            else:
                self.archives.enter_context(worker.workspace)
        if not self.chapters:
            self.recheck.setEnabled(True)
        if not discard:
            for state in self.files:
                if state.file.path in worker.updates:
                    state.file = worker.updates[state.file.path]
            self.files.extend(FileState(file) for file in worker.rows)
            self.missing = worker.missing
            self.font_error = worker.font_error
        if self.gui._close_pending:
            return
        self.rematch()
        if worker.errors and not discard:
            self.gui._show_error_dialog('\n'.join(worker.errors))
        self._start()

    def clear(self):
        if self.scan or getattr(self.gui, '_current_cancel_event', None):
            return
        self.files.clear()
        self.missing.clear()
        self.font_error = ""
        self.table.setRowCount(0)
        self.release()
        self.rematch()

    def release(self):
        self.archives.close()

    def _reset(self):
        for row in self.files:
            row.manual = row.checked = None
        self.rematch()

    def _number_changed(self, item):
        if self.gui.get_selected_function_id() != self.mode or item.column() != EPISODE_LABELS.index('episode'):
            return
        source = self.gui.table2.item(item.row(), EPISODE_LABELS.index('bdmv_index'))
        if source is None or not hasattr(source, 'ordinal'):
            return
        key = source.data(Qt.ItemDataRole.UserRole), source.ordinal
        self.number_edits[key] = item.text().strip()
        self.rematch()

    def _menu(self, menu, index):
        if not index.isValid() or getattr(self.gui, '_current_cancel_event', None):
            return
        row = self.files[index.row()]
        if self.chapters:
            menu.addAction(self.gui.t('play'), lambda: self.gui._play_video_file(row.file.path))
        elif not row.file.path.lower().endswith('.sup'):
            menu.addAction(self.gui.t('Edit Subtitle'), lambda: self.gui.edit_subtitle(row.file.path))
        menu.addAction(self.gui.t('Remove from list'), partial(self._remove, row))

    def _remove(self, state):
        self.files.remove(state)
        self.table.setRowCount(0)
        self.rematch()

    def edited(self, path):
        if any(row.file.path == path for row in self.files):
            self.edited_paths.add(path)
            self._start()

    def _show_fonts(self):
        lines = list(font_summaries(self.font_groups))
        if self.font_error:
            lines.append(self.font_error)
        for row, state in enumerate(self.files, 1):
            if state.file.font_error:
                lines.append(self.gui.t("Row {row} · {error}").format(row=row, error=state.file.font_error))
        self.gui._show_task_summary(self.gui.t("ASS font check"), "\n".join(lines))

    def _edit(self, item):
        row = self.files[item.row()]
        if item.column() == 0:
            row.checked = item.checkState() == Qt.CheckState.Checked
        elif self.keys[item.column()] == 'suffix':
            row.suffix = normalized_suffix(item.text())
        else:
            return
        self.rematch()

    def _assign(self, row, index):
        state = self.files[row]
        state.manual = self.episodes[index - 1].key if index > 0 else ()
        # Assigning an episode alone must not opt a filtered version back in.
        if not state.filtered:
            state.checked = index > 0
        self.rematch()

    def has_selection(self):
        return any(self.table.item(i, 0).checkState() == Qt.CheckState.Checked
                   for i in range(self.table.rowCount()))

    def _choices(self):
        episodes = read_episodes(self.gui)
        if self.chapters and len(episodes) > 1 and len({ep.playlist for ep in episodes}) == 1 and all(
                a.after == b.first for a, b in zip(episodes, episodes[1:])):
            # A remux can contain the entire continuous playback chain in a single file.
            first, last = episodes[0], episodes[-1]
            whole = replace(first, ordinal=-1, number=None, after=last.after,
                            window=(first.window[0], last.window[1]))
            if any(abs(whole.difference(row.file.seconds)) <= WHOLE_PLAYLIST_TOLERANCE for row in self.files):
                episodes.append(whole)
        return episodes

    def target(self, row, episode, output_path, names, *, original=False):
        state = self.files[row]
        key = episode.playlist, episode.window
        path = os.path.normcase(os.path.normpath(episode.playlist + '.mpls'))
        titles = names.get(path)
        if original and titles is not None:
            titles = titles.for_timing()
        return chapter_target(state.file.path, output_path, state.file.seconds, episode.timeline,
                              episode.first, episode.after, titles, window=episode.window,
                              times=None if original else state.chapter_edits.get(key))

    def _adjust_chapters(self, row):
        index = self.table.cellWidget(row, self.keys.index('episode')).currentIndex()
        if index <= 0 or getattr(self.gui, '_current_cancel_event', None):
            return
        state = self.files[row]
        episode = self.episodes[index - 1]
        key = episode.playlist, episode.window
        try:
            target = self.target(row, episode, '', self.gui.table1.chapter_titles(), original=True)
        except ValueError as error:
            self.gui._show_error_dialog(str(error))
            return
        dialog = ChapterTimeDialog(self.gui, target.source, round(target.duration * PTS_HZ),
                                   target.entries, state.chapter_edits.get(key, {}))
        try:
            self.gui._apply_window_opacity(dialog)
            if dialog.exec():
                if dialog.edits:
                    state.chapter_edits[key] = dialog.edits
                else:
                    state.chapter_edits.pop(key, None)
                self.rematch()
        finally:
            dialog.deleteLater()

    def rematch(self):
        gui = self.gui
        if gui.get_selected_function_id() != self.mode or gui.table2.property('columnKeys') != EPISODE_LABELS:
            return
        table = self.table
        episodes = self._choices()
        counts = Counter(ep.number for ep in episodes)
        by_key = {ep.key: i for i, ep in enumerate(episodes, 1)}
        choices = [gui.t('Unmatched')]
        for i, ep in enumerate(episodes, 1):
            if ep.ordinal == -1:
                text = gui.t('Full playlist')
            else:
                if ep.unnumbered_insert:
                    text = gui.t('Unnumbered special')
                elif ep.number is None:
                    text = gui.t('Invalid episode number')
                else:
                    text = 'EP' + (str(ep.number).zfill(2) if isinstance(ep.number, int) else ep.number)
                if ep.movie and not self.chapters:
                    duration = (ep.window[1] - ep.window[0]) / PTS_HZ
                    text += f' · {Path(ep.playlist).name}.mpls · {get_time_str(duration)}'
                if counts[ep.number] > 1:
                    text += f' · {ep.disc} / {i}'
            choices.append(text)
        files = [state.file for state in self.files]
        matches = automatic_matches(files, episodes, self.chapters)
        # Case variants in an archive belong to the same output. Keep an explicit edit literal.
        spellings = {}
        fallback = normalized_suffix(gui._get_subtitle_suffix()) if not self.chapters else ''
        suffixes = []
        variants = {} if self.chapters else version_suffixes(file.label for file in files)
        for i, state in enumerate(self.files):
            suffix = state.file.suffix or variants.get(i, fallback)
            auto = spellings.setdefault(suffix.casefold(), suffix)
            suffixes.append(auto if state.suffix is None else state.suffix)
        excluded = () if self.chapters else unchecked_suffixes(gui._app_config.ui.unchecked_subtitle_suffixes)
        groups = defaultdict(list)
        for i, state in enumerate(self.files):
            if state.manual is not None:
                idx = by_key.get(state.manual, 0)
                matches[i] = episodes[idx - 1] if idx else None
            # A leading dot keeps .chs distinct from .chs&jpn and also matches .group.chs.
            suffix = '' if self.chapters else suffixes[i].casefold()
            state.filtered = suffix.endswith(excluded)
            if matches[i] is not None and not state.filtered:
                groups[matches[i].key, suffix].append(i)
        defaults = set()
        for indices in groups.values():
            if any(self.files[i].checked is not None for i in indices):
                continue
            # Pick the closest cut when two releases use the same episode label.
            defaults.add(min(indices, key=lambda i: abs(matches[i].difference(files[i].seconds)))
                         if self.chapters else indices[0])
        titles = gui.table1.chapter_titles() if self.chapters and any(matches) else {}
        selected = 0
        self.font_groups.clear()
        has_ass = font_errors = False
        self.episodes = episodes
        if self.choices != choices:
            self.choices = choices
            self.model.deleteLater()
            self.model = QStandardItemModel(self)
            for text in choices:
                self.model.appendRow(QStandardItem(text))
        with QSignalBlocker(table):
            table.setRowCount(len(files))
            for i, (state, file, ep) in enumerate(zip(self.files, files, matches)):
                item = table.item(i, 0)
                if item is None:
                    item = QTableWidgetItem()
                    item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                    table.setItem(i, 0, item)
                    name = QTableWidgetItem(file.relative)
                    name.setToolTip(file.label)
                    table.setItem(i, 1, name)
                    combo = StyledComboBox()
                    combo.setProperty("episodeChoice", True)
                    combo.currentIndexChanged.connect(partial(self._assign, i))
                    table.setCellWidget(i, 3, combo)
                combo = table.cellWidget(i, 3)
                with QSignalBlocker(combo):
                    if combo.model() is not self.model:
                        combo.setModel(self.model)
                    combo.setCurrentIndex(by_key[ep.key] if ep else 0)
                checked = ep is not None and (state.checked is True or i in defaults)
                selected += checked
                item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                table.setItem(i, 2, QTableWidgetItem(get_time_str(file.seconds)))
                hint = '' if ep else gui.t('Bonus feature' if file.bonus else 'Unmatched')
                if ep and not checked:
                    if state.filtered:
                        hint = gui.t('Unchecked by suffix filter')
                    elif state.checked is None:
                        hint = gui.t('Another version selected')
                if self.chapters:
                    diff = ep.difference(file.seconds) if ep else None
                    value = gui.t('{difference:+.3f} s').format(difference=diff) if ep else ''
                    table.setItem(i, 4, QTableWidgetItem(value))
                    column = self.keys.index('chapter_time')
                    button = table.cellWidget(i, column)
                    if ep is None:
                        table.removeCellWidget(i, column)
                    else:
                        if button is None:
                            button = QToolButton(table)
                            button.clicked.connect(partial(self._adjust_chapters, i))
                            table.setCellWidget(i, column, button)
                        edited = (ep.playlist, ep.window) in state.chapter_edits
                        button.setText(gui.t('Adjusted' if edited else 'Adjust time'))
                        try:
                            target = self.target(i, ep, '', titles)
                            if target.omitted and checked:
                                hint = gui.t('Omit {count} trailing chapters').format(count=target.omitted)
                        except ValueError as error:
                            hint = str(error)
                else:
                    suffix_item = table.item(i, 4)
                    if suffix_item is None:
                        table.setItem(i, 4, QTableWidgetItem(suffixes[i]), editable=True)
                    elif suffix_item.text() != suffixes[i]:
                        suffix_item.setText(suffixes[i])
                    has_ass |= file.path.lower().endswith(ASS_EXTENSIONS)
                    names = sorted(self.missing.intersection(file.fonts), key=str.casefold)
                    problem = file.font_error or (self.font_error if file.fonts else "")
                    cell = QTableWidgetItem(gui.t("Font check failed") if problem else ", ".join(names))
                    if problem:
                        font_errors = True
                        cell.setToolTip(gui.t("Open the font report for details."))
                    elif names:
                        for name in names:
                            self.font_groups[name].append(file.fonts[name])
                        cell.setToolTip("\n".join(file.fonts[name].describe(name) for name in names))
                    table.setItem(i, self.keys.index("missing_fonts"), cell)
                table.setItem(i, len(self.keys) - 1, QTableWidgetItem(hint))
        status = gui.t('{selected} of {total} selected').format(selected=selected, total=len(files))
        if not self.chapters:
            show_details = bool(self.font_groups) or font_errors
            table.setColumnHidden(self.keys.index("missing_fonts"), not show_details)
            self.recheck.setVisible(has_ass)
            self.font_report.setVisible(show_details)
            if self.font_groups:
                self.font_report.setText(gui.t("Missing fonts ({count})").format(count=len(self.font_groups)))
            elif show_details:
                self.font_report.setText(gui.t("Font check failed"))
            elif has_ass:
                status += " · " + gui.t("No missing ASS fonts")
        if not self.scan:
            self.status.setText(status)
        gui._resize_table_columns_for_language(table)
        if not self.chapters:
            gui._update_main_row_play_button()
        gui.altered = True

    def selected(self):
        if self.scan:
            raise ValueError(self.gui.t('Reading MKV' if self.chapters else 'Reading Subtitles'))
        for row, state in enumerate(self.files):
            if self.table.item(row, 0).checkState() != Qt.CheckState.Checked:
                continue
            index = self.table.cellWidget(row, 3).currentIndex()
            if index <= 0:
                raise ValueError(self.gui.t('Unmatched file in row {row}. Check the main selection and episode number.').format(row=row + 1))
            episode = self.episodes[index - 1]
            if episode.number is None and episode.ordinal != -1 and not episode.unnumbered_insert:
                raise ValueError(self.gui.t('Invalid episode number'))
            suffix = '' if self.chapters else self.table.item(row, 4).text()
            yield row, state.file, episode, suffix
