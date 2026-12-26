"""Shared track list, stable drag identities and per-episode file matching for disc DIY."""

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
import re

from PyQt6.QtCore import Qt, QSignalBlocker
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

from src.bdmv import bdj
from src.domain.subtitles import list_subtitle_files
from src.exports.utils import get_time_str
from src.runtime.disc_author import SourceTrack, audio_limits, subtitle_limits, track_sources
from src.runtime.diy_audio import AUDIO_EXTENSIONS
from .custom_box import PathEdit
from .custom_table_widget import SelectionTableWidget, StyledComboBox
from .disc_table_widget import RowDragTable
from .file_dialog import SUBTITLE_FILTER, choose_path
from .spin_box import StyledSpinBox


AUDIO_FILTER = "AC-3 / DTS / Matroska (*.ac3 *.dts *.mkv *.mka *.AC3 *.DTS *.MKV *.MKA)"


def _label():
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


@dataclass(eq=False)
class TrackFiles:
    text: bool
    episodes: bool = False
    matches: dict = field(default_factory=dict)
    languages: dict = field(default_factory=dict)
    references: dict = field(default_factory=dict)


@dataclass(eq=False)
class TrackRow:
    group: tuple
    source: SourceTrack | None
    action: str
    files: TrackFiles
    source_position: int = 0

    @property
    def uses_files(self):
        return self.action in ("Replace", "Add subtitle", "Add audio track")


class TrackTable(RowDragTable):
    def __init__(self, author):
        super().__init__(author)
        self.author = author

    def _can_drop(self, source, target):
        if not super()._can_drop(source, target):
            return False
        rows = self.author.track_rows
        if not 0 <= source < len(rows) or not 0 <= target <= len(rows):
            return False
        row = rows[source]
        limits = self.author.limits[row.group]
        if row.action in ("", "Delete") or (limits.blocker if self.author.is_audio else limits.append):
            return False
        destination = target - 1 if source < target else target
        return rows[destination].group == row.group

    def _move_row(self, source, target):
        if not self._can_drop(source, target):
            return False
        row = self.author.track_rows[source]
        tracks = self.author.by_group[row.group]
        offset = tracks.index(row)
        destination = offset + target - source - int(source < target)
        tracks.insert(destination, tracks.pop(offset))
        # Rebind embedded action controls and keep the selected files with this track.
        self.author._fill_tracks(row)
        return True


class TrackEditor(QWidget):
    def __init__(self, page, owner=None):
        super().__init__(page.gui)
        self.page, self.gui, self.t = page, page.gui, page.t
        self.owner = owner if owner is not None else self
        self.is_audio = owner is not None
        self.prefix = "A" if self.is_audio else "PG"
        self.by_group = {}
        self.limits = {}
        self.track_rows = []
        self.current = None
        self.rows = []

        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.add = QPushButton(self.t("Add audio track" if self.is_audio else "Add subtitle"))
        self.add.clicked.connect(self._add_track)
        bar.addWidget(self.add)
        self.add_all = QPushButton(self.t("Add to all timelines"))
        self.add_all.clicked.connect(partial(self._add_track, True))
        bar.addWidget(self.add_all)
        self.duplicate = QPushButton(self.t("Copy as new track"))
        self.duplicate.clicked.connect(partial(self._add_track, False, True))
        bar.addWidget(self.duplicate)
        bar.addStretch()
        self.bar = bar
        self.compatible = QCheckBox(self.t("Blu-ray player compatibility"))
        self.compatible.setChecked(self.gui._app_config.diy.compatible)
        self.compatible.setToolTip(self.t(
            "Disable only for software playback. The transport rate may exceed Blu-ray player limits."))
        if self.is_audio:
            self.compatible.toggled.connect(owner.compatible.setChecked)
            owner.compatible.toggled.connect(self.compatible.setChecked)
        else:
            self.compatible.toggled.connect(self.changed)
        bar.addWidget(self.compatible)
        self.tracks = self._table(TrackTable(self), "diyTrackTable", 8)
        self.tracks.currentCellChanged.connect(self._selected_track)
        if self.is_audio:
            title = "Primary audio tracks"
            hint = "Drag to reorder audio on the same timeline. Only 48 kHz AC-3 and DTS core can be added or replaced."
        else:
            title = "Subtitle tracks"
            hint = ("Drag a row or its number to reorder subtitles on the same timeline. "
                    "Select a new or replaced track to match files.")
        section, self.hint = self.gui._create_table_section(self.tracks, title, hint, 520)
        layout.addWidget(section)

        self.table = self._table(SelectionTableWidget(), "diyFileTable", 4)
        self.editor, self.assignment = self.gui._create_table_section(
            self.table, "Audio files" if self.is_audio else "Subtitle files", "", 420)
        layout.addWidget(self.editor)
        options = QHBoxLayout()
        self.editor.layout().insertLayout(1, options)
        self.mode = StyledComboBox()
        self.mode.addItem(self.t("By playlist"), False)
        self.mode.addItem(self.t("By episode"), True)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        options.addWidget(self.mode)
        self.options = options
        if not self.is_audio:
            self.text = QCheckBox(self.t("Prefer TextST for SRT subtitles"))
            self.text.toggled.connect(self._text_changed)
            options.addWidget(self.text)
        options.addStretch()
        self.match = QPushButton(self.t("Match audio folder" if self.is_audio else "Match subtitle folder"))
        self.match.clicked.connect(self.match_folder)
        options.addWidget(self.match)
        self.editor.hide()
        self.note = _label()
        layout.addWidget(self.note)
        layout.addStretch()

    def clear_tracks(self):
        self.by_group.clear()
        self.limits.clear()
        self.track_rows.clear()
        self.current = None
        with QSignalBlocker(self.tracks):
            self.tracks.setRowCount(0)
        self.editor.hide()
        self._buttons()
        self.rows = []
        self.table.setRowCount(0)
        self.note.clear()

    @staticmethod
    def _table(table, name, stretch):
        table.setObjectName(name)
        table.setColumnCount(9)
        table.setWordWrap(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.verticalHeader().setDefaultSectionSize(36)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
        return table

    def _group_tracks(self, group):
        root, names = group
        disc = self.page.volumes[root].disc
        self.limits[group] = audio_limits(disc, names) if self.is_audio else subtitle_limits(disc, names)
        episodes = self.is_audio and len(disc.playlists[names[0]].items) > 1
        return [TrackRow(group, source, "Keep", TrackFiles(False, episodes), i)
                for i, source in enumerate(track_sources(disc, names, audio=self.is_audio), 1)]

    def _add_track(self, all_groups=False, copy=False):
        row = self._selected()
        if row is None:
            return
        groups = self.owner.groups if all_groups else (row.group,)
        if any(self._add_restriction(group) for group in groups):
            return
        episodes = not self.is_audio or bool(self.current and self.current.episodes)
        if self.is_audio and not self.current:
            episodes = any(len(self.page.volumes[root].disc.playlists[names[0]].items) > 1 for root, names in groups)
        files = deepcopy(row.files) if copy else TrackFiles(not self.is_audio and self.gui._app_config.diy.text_srt, episodes)
        for group in groups:
            tracks = self.by_group[group]
            position = max((track.source_position for track in tracks), default=0) + 1
            tracks.append(TrackRow(group, None, "Add audio track" if self.is_audio else "Add subtitle", files, position))
        self._fill_tracks(self.by_group[row.group][-1])

    def _remove_track(self, row):
        tracks = self.by_group[row.group]
        tracks.remove(row)
        self._fill_tracks(tracks[-1] if tracks else None)

    def _selected(self):
        index = self.tracks.currentRow()
        return self.track_rows[index] if 0 <= index < len(self.track_rows) else None

    def _project(self, parent, group):
        """Copy an assignment to another grouping using a common playlist's local slots."""
        if parent == group:
            return self.by_group[parent]
        anchor = next(n for n in group[1] if n in parent[1])
        old_index, new_index = parent[1].index(anchor), group[1].index(anchor)
        originals = self._group_tracks(group)
        by_slot = {r.source.slots[new_index]: r for r in originals if r.source.slots[new_index]}
        additions = sorted(r.source_position for r in self.by_group[parent] if not r.source)
        order = self._group_order(parent)
        rows = []
        for shared in self.by_group[parent]:
            if shared.source:
                row = by_slot.get(shared.source.slots[old_index])
                if not row or (row.source.restriction and shared.action != "Keep"):
                    if shared.action != "Keep":
                        return None
                    continue
            else:
                position = len(originals) + additions.index(shared.source_position) + 1
                row = TrackRow(group, None, shared.action, TrackFiles(False), position)
            old = shared.files
            row.action = shared.action
            row.files = TrackFiles(old.text, old.episodes)
            if parent in old.languages:
                row.files.languages[group] = old.languages[parent]
            for src, dst in ((old.matches, row.files.matches), (old.references, row.files.references)):
                for (key, count, index), value in src.items():
                    if key == parent:
                        dst[group, count, index] = value
            rows.append(row)
        missing = [r for r in originals if r not in rows]
        if order and missing:
            return None
        rows.extend(missing)
        if not order:
            rows.sort(key=lambda row: row.source_position)
        return rows

    def regroup(self, previous, groups):
        # Keep the latest assignment for every MPLS, including a temporarily
        # unchecked one. Never restore a stale snapshot keyed by the full selection.
        for parent in previous:
            if parent not in self.by_group or parent in groups:
                continue
            for name in parent[1]:
                single = parent[0], (name,)
                self.by_group[single] = self._project(parent, single)
            if len(parent[1]) > 1:
                self.by_group.pop(parent)
                self.limits.pop(parent, None)
        conflicts = set()
        for group in groups:
            if group in previous or len(group[1]) == 1:
                continue
            root, names = group
            parents = [(root, (n,)) for n in names if (root, (n,)) in self.by_group]
            if not parents:
                continue
            variants = [self._project(parent, group) for parent in parents]

            def settings(rows):
                return [(r.source_position, r.action, vars(r.files)) for r in rows]

            if any(rows is None for rows in variants) or any(
                    settings(rows) != settings(variants[0]) for rows in variants[1:]):
                conflicts.add(group)
            else:
                self.by_group[group] = variants[0]
        return conflicts

    def _group_order(self, group):
        # Edits first remove source slots and append new streams. The drag
        # describes a permutation of that result, independent of the PID.
        rows = [row for row in self.by_group[group] if row.action != "Delete"]
        positions = [row.source_position for row in rows]
        if positions == sorted(positions):
            # Equivalent lists may have different STN orders before any drag.
            return {}
        orders = {}
        for i, name in enumerate(group[1]):
            # A playlist may omit a track exposed in another equivalent STN.
            slots = [row.source.slots[i] if row.source else 256 + row.source_position for row in rows]
            slots = [slot for slot in slots if slot]
            ranks = {slot: n for n, slot in enumerate(sorted(slots), 1)}
            orders[name] = tuple(ranks[slot] for slot in slots)
        return orders

    def orders(self, root):
        return {name: order for group in self.owner.groups if group[0] == root
                for name, order in self._group_order(group).items()}

    def _add_restriction(self, group):
        limits = self.limits[group]
        tracks = self.by_group[group]
        change = sum(r.source is None for r in tracks) - sum(r.action == "Delete" for r in tracks)
        if self.is_audio:
            if limits.blocker:
                return self.t(limits.blocker) + (" · " + limits.detail if limits.detail else "")
            if max(limits.counts) + change >= 32 or sum(r.source is None for r in tracks) >= limits.free:
                return self.t("No free primary audio slot or PID.")
            return ""
        if limits.append:
            return self.t(limits.append) + (" · " + limits.detail if limits.detail else "")
        if limits.room <= change:
            return self.t("No free primary PG slot")
        has_text = any(r.source and "TextST" in r.source.formats and r.action != "Delete" for r in tracks)
        capacity = limits.free_pgs + int(not limits.text and not has_text)
        if sum(r.source is None for r in tracks) >= capacity:
            return self.t(limits.pgs or "No free PGS PID.")
        return ""

    def _restriction(self, row):
        limits = self.limits[row.group]
        source = row.source
        if not source:
            return ""
        if limits.blocker:
            detail = ", ".join(source.shared) if self.is_audio and source.shared else limits.detail
            return self.t(limits.blocker) + (" · " + detail if detail else "")
        if source.restriction:
            message = self.t(source.restriction)
            if source.shared:
                message += " · " + ", ".join(source.shared)
            return message
        return self.t(limits.pgs) if not self.is_audio and limits.pgs and "PGS" in source.formats else ""

    def _numbers(self, slots):
        numbers = slots[:1] if len(set(slots)) == 1 else slots
        return " / ".join(f"{self.prefix}{n}" if n else "—" for n in numbers)

    def _fill_tracks(self, selected=None):
        table = self.tracks
        index = max(0, table.currentRow())
        with QSignalBlocker(table):
            table.setRowCount(0)
            self.track_rows = []
            for group in self.owner.groups:
                root, names = group
                if group not in self.by_group:
                    self.by_group[group] = self._group_tracks(group)
                tracks = self.by_group[group]
                for row in tracks or [TrackRow(group, None, "", TrackFiles(False))]:
                    n = len(self.track_rows)
                    self.track_rows.append(row)
                    table.insertRow(n)
                    source = row.source
                    old = self._numbers(source.slots) if source else "—"
                    for col, value in enumerate((self.owner.numbers[root], ", ".join(names), old, "", "", "", "", "", "")):
                        table.setItem(n, col, QTableWidgetItem(str(value)))
                    table.item(n, 0).setToolTip(root)
                    table.item(n, 1).setToolTip(", ".join(names))
                    if source:
                        table.item(n, 2).setToolTip("\n".join(
                            f"{name} · {self.prefix}{slot}" if slot else f"{name} · —"
                            for name, slot in zip(names, source.slots)))
                        reason = self._restriction(row)
                        if reason:
                            table.item(n, 6).setText(self.t("Keep"))
                            table.item(n, 6).setToolTip(reason)
                        else:
                            action = StyledComboBox()
                            for choice in ("Keep", "Replace", "Delete"):
                                action.addItem(self.t(choice), choice)
                            if "TextST" in source.formats and self.limits[group].text:
                                item = action.model().item(action.findData("Replace"))
                                item.setEnabled(False)
                                action.setToolTip(self.t(self.limits[group].text))
                            action.setCurrentIndex(action.findData(row.action))
                            action.currentIndexChanged.connect(partial(self._action, n, action))
                            table.setCellWidget(n, 6, action)
                    elif row.action:
                        remove = QPushButton(self.t("Remove"))
                        remove.clicked.connect(partial(self._remove_track, row))
                        table.setCellWidget(n, 6, remove)
                        table.item(n, 2).setText(self.t("New track"))
            if self.track_rows:
                n = self.track_rows.index(selected) if selected in self.track_rows else min(index, len(self.track_rows) - 1)
                table.setCurrentCell(n, 2)
                table.scrollToItem(table.item(n, 2))
        self.gui._set_compact_table(table, 34)
        self._selected_track()

    def _action(self, index, combo):
        row = self.track_rows[index]
        row.action = combo.currentData()
        with QSignalBlocker(self.tracks):
            self.tracks.setCurrentCell(index, 6)
        self._selected_track()

    def _selected_track(self, *_):
        row = self._selected()
        self.current = row.files if row and row.uses_files else None
        with QSignalBlocker(self.mode):
            episodes = self.current and self.current.episodes and (not self.is_audio or not self.owner.movie)
            self.mode.setCurrentIndex(int(bool(episodes)))
        if not self.is_audio:
            with QSignalBlocker(self.text):
                self.text.setChecked(bool(self.current and self.current.text))
        self.rebuild_matches()

    def _mode_changed(self):
        if self.current:
            self.current.episodes = bool(self.mode.currentData())
            self.rebuild_matches()

    def _language_for(self, group, files=None):
        default = "chi" if self.gui._language_code == "zh" else "eng"
        files = files or self.current
        return files.languages.get(group, default) if files else default

    def rebuild_matches(self):
        self.table.setRowCount(0)
        self.rows = []
        if not self.owner.attached or not self.page.volumes:
            return
        self.editor.setVisible(self.current is not None)
        if self.current is None:
            self.changed()
            return
        active = {row.group for row in self.track_rows if row.files is self.current and row.uses_files}
        for group, key, start, end in self.owner._intervals(self.current):
            if group not in active:
                continue
            n = self.table.rowCount()
            self.table.insertRow(n)
            root, names = group
            filename, delay, selection = self.current.matches.get(key, ("", 0, None))
            episode = str(n + 1) if self.mode.currentData() else "—"
            for col, value in enumerate((str(self.owner.numbers[root]), ", ".join(names), episode,
                                         f"{get_time_str(start / 90000)} – {get_time_str(end / 90000)}")):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(n, col, item)
            box = QWidget()
            layout = QHBoxLayout(box)
            layout.setContentsMargins(2, 1, 2, 1)
            path = PathEdit(directory=False, hint="Drop an audio file here" if self.is_audio else "Drop a subtitle file here")
            path.setText(filename)
            path.setToolTip(filename)
            path.setClearButtonEnabled(True)
            layout.addWidget(path)
            choose = QToolButton()
            choose.setText("…")
            choose.setToolTip(self.t("Select audio file" if self.is_audio else "Select subtitle file"))
            choose.clicked.connect(partial(self.pick, path, group))
            layout.addWidget(choose)
            self.table.setCellWidget(n, 4, box)
            language = self.gui.create_language_combo(self._language_for(group))
            if not self.is_audio and not self._selected().source and names[0] in self.page.volumes[root].disc.linked_subtitles:
                for i in range(language.count()):
                    code = language.itemText(i)
                    if code not in bdj.LANGUAGES:
                        option = language.model().item(i)
                        option.setEnabled(False)
                        option.setToolTip(self.t("The BD-J subtitle table has no entry for {language}.").format(language=code))
            self.table.setCellWidget(n, 5, language)
            shift = StyledSpinBox()
            shift.setRange(-86400000, 86400000)
            shift.setValue(delay)
            shift.setSingleStep(10)
            self.table.setCellWidget(n, 6, shift)
            if self.is_audio:
                option = StyledComboBox()
                option.setMinimumWidth(option.fontMetrics().horizontalAdvance("#0 · AC-3 · 2ch · 48 kHz · 192 kb/s") + 38)
                option.currentIndexChanged.connect(self.changed)
            else:
                option = QCheckBox()
                option.setChecked(bool(selection))
                option.setEnabled(bool(self.mode.currentData()))
                option.toggled.connect(self.changed)
            self.table.setCellWidget(n, 7, option)
            preview = QToolButton()
            preview.setText(self.t("Listen" if self.is_audio else "preview"))
            preview.clicked.connect(partial(self.preview, n))
            self.table.setCellWidget(n, 8, preview)
            self.rows.append((group, (key, start, end), path, language, shift, option))
            language.currentTextChanged.connect(partial(self._language, group))
            path.textChanged.connect(self.changed)
            shift.valueChanged.connect(self.changed)
        self.gui._set_compact_table(self.table, 34)
        self.changed()

    def _language(self, group, value):
        if not self.current:
            return
        self.current.languages[group] = value
        for names, _, _, language, _, _ in self.rows:
            if names == group:
                with QSignalBlocker(language):
                    language.setCurrentText(value)
        self.changed()

    def pick(self, edit, group):
        if self.is_audio:
            name_filter = AUDIO_FILTER
        else:
            srt_only = self._srt_only() or (not self._selected().source and not self.limits[group].free_pgs)
            name_filter = "SRT (*.srt *.SRT)" if srt_only else SUBTITLE_FILTER
        title = self.t("Select audio file" if self.is_audio else "Select subtitle file")
        filename = choose_path(self, title, edit.text(), directory=False, name_filter=name_filter)
        if filename:
            edit.setText(filename)

    @staticmethod
    def _file_order(path):
        return [int(part) if part.isdecimal() else part.casefold() for part in re.split(r"([0-9]+)", Path(path).name)]

    def match_folder(self):
        folder = choose_path(self, self.t("Select audio folder" if self.is_audio else "Select the subtitle folder"), "")
        if not folder:
            return
        try:
            if self.is_audio:
                def audio_files(directory):
                    return [p for p in directory.iterdir() if p.suffix.lower() in AUDIO_EXTENSIONS and p.is_file()]

                paths = audio_files(Path(folder))
                volumes = Counter(group[0] for group, *_ in self.rows)
                if not paths and len(volumes) > 1:
                    # Validate the entire batch before changing any row.
                    folders = sorted((p for p in Path(folder).iterdir() if p.is_dir()), key=self._file_order)
                    batches = [files for p in folders if (files := audio_files(p))]
                    if list(map(len, batches)) != list(volumes.values()):
                        raise ValueError(self.t("Each volume needs one subfolder with the matching number of audio files."))
                    paths = [p for files in batches for p in files]
            else:
                paths = list_subtitle_files(folder)
                if self._srt_only():
                    paths = [path for path in paths if Path(path).suffix.lower() == ".srt"]
            self.match_files(paths)
        except (ValueError, OSError) as error:
            self.page._error(str(error))

    def match_files(self, paths):
        eligible = [path for _, _, path, _, _, option in self.rows
                    if path.isEnabled() and (self.is_audio or not option.isChecked())]
        if len(paths) != len(eligible):
            if self.is_audio:
                message = "Found {files} audio files for {rows} rows. Match them individually or choose a matching folder."
            else:
                message = "Found {files} subtitle files for {rows} rows. Match them individually or choose a matching folder."
            raise ValueError(self.t(message).format(files=len(paths), rows=len(eligible)))
        key = (lambda p: (self._file_order(Path(p).parent), self._file_order(p))) if self.is_audio else self._file_order
        for path, value in zip(eligible, sorted(paths, key=key)):
            with QSignalBlocker(path):
                path.setText(str(value))
        self.changed()

    def _buttons(self):
        selected = self._selected()
        reason = self._add_restriction(selected.group) if selected else self.t("Check at least one available playlist.")
        self.add.setEnabled(not reason)
        self.add.setToolTip(reason)
        self.duplicate.setEnabled(bool(selected and selected.uses_files and not reason))
        self.duplicate.setToolTip(reason or self.t("Copy the selected file assignments to a new track."))
        self.add_all.setVisible(len(self.owner.groups) > 1)
        blocked = next((msg for group in self.owner.groups if (msg := self._add_restriction(group))), "")
        self.add_all.setEnabled(bool(self.owner.groups and not blocked))
        self.add_all.setToolTip(blocked)
        if selected and self.current:
            self.mode.setEnabled(not self.is_audio or not self.owner.movie)
            if not self.is_audio:
                self.text.setVisible(selected.source is None)
            current = [str(i) for i, row in enumerate(self.track_rows, 1) if row.files is self.current and row.uses_files]
            label = "Matching files for audio rows {rows}" if self.is_audio else "Matching files for subtitle rows {rows}"
            self.assignment.setText(self.t(label).format(rows=", ".join(current)))

    def _track_status(self, index, row, edit, target, deleted, orders, reason):
        source = row.source
        pid = ", ".join(f"0x{p:04X}" for p in source.pids) if source else "—"
        kind = " / ".join(s.replace("Multichannel", self.t("Multichannel")) for s in source.formats) if source else "—"
        language = " / ".join(source.languages) if source else ""
        output = "—"
        if source and row.action != "Delete":
            slots = []
            for name, slot, removed in zip(row.group[1], source.slots, deleted):
                slot -= sum(d < slot for d in removed)
                slots.append(orders[name].index(slot) + 1 if slot and name in orders else slot)
            output = self._numbers(tuple(slots))
        if not row.action:
            reason = self._add_restriction(row.group) or self.t(
                "No primary audio on this timeline." if self.is_audio else "No subtitles on this timeline.")
        elif row.uses_files and edit:
            if target:
                output = self._numbers(target.output) if target.pid else "—"
                assigned = ", ".join(f"0x{p:04X}" for p in target.output_pids)
                pid = f"{pid} → {assigned}" if source and assigned != pid else assigned
            if self.is_audio:
                external = next((p.track for p in edit.parts if p.track), None)
                if external:
                    new = external.description
                    kind = f"{kind} → {new}" if source and kind != new else new
            else:
                kind = "TextST" if edit.text else "PGS"
            if language and language != edit.language:
                language += " → " + edit.language
            else:
                language = edit.language
            if not reason:
                paths = [part.path for part in edit.parts if part.path]
                reason = Path(paths[0]).name if len(paths) == 1 else self.t("{count} files").format(count=len(paths))
        elif row.action == "Delete":
            reason = self.t("Delete on output")
            if target and target.protected:
                root, names = row.group
                disc = self.page.volumes[root].disc
                clips = set().union(*(disc.playlists[n].clips for n in names))
                if target.text_source or clips == target.protected.keys():
                    reason = self.t("Remove playlist reference only")
        details = []
        if target:
            if target.protected:
                users = sorted(set().union(*target.protected.values()))
                details.append(self.t("Original track retained for other playlists") + " · " + ", ".join(users))
            if target.reused:
                users = sorted(set().union(*target.reused.values()))
                details.append(self.t("Output track shared with other playlists") + " · " + ", ".join(users))
        elif source and source.shared:
            details.append(self.t("Also used by MPLS {names}").format(names=", ".join(source.shared)))
        reason = " · ".join(filter(None, (reason, *details)))
        for col, value in ((3, pid), (4, kind), (5, language or "—"), (7, output), (8, reason)):
            item = self.tracks.item(index, col)
            item.setText(value)
            item.setToolTip(value)
            if col == 3 and target and target.clip_pids:
                item.setToolTip("\n".join(f"{clip}.m2ts · 0x{p:04X}" for clip, p in target.clip_pids.items()))
