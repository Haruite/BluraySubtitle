"""Disc-scoped episode ranges and subtitle assignments for Blu-ray DIY."""

from copy import deepcopy
from dataclasses import dataclass, field
from functools import partial
import os
from pathlib import Path
import re

from PyQt6.QtCore import Qt, QSignalBlocker
from PyQt6.QtGui import QFont, QFontDatabase, QRawFont
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
    QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

from src.bdmv import bdj
from src.bdmv.textst import font_from_tables
from src.core import BDMV_LABELS, MPLS_INFO_LABELS, REMUX_LABELS
from src.core.tool_paths import require_tool_path
from src.domain.subtitles import SUBTITLE_EXTENSIONS, list_subtitle_files
from src.exports.utils import get_time_str
from src.runtime.disc_author import (
    RejectedDisc, SourceSubtitle, SubtitleEdit, SubtitlePart, plan_authoring, plan_batch, subtitle_limits,
    subtitle_scope, subtitle_sources,
)
from src.runtime.diy import prepare_preflight, video_groups
from .custom_table_widget import SelectionTableWidget, StyledComboBox
from .disc_scan_worker import DiscPlaylists
from .disc_table_widget import RowDragTable
from .file_dialog import choose_path
from .spin_box import StyledSpinBox


SUBTITLE_FILTER = "ASS / SSA / SRT / SUP (*.ass *.ssa *.srt *.sup *.ASS *.SSA *.SRT *.SUP)"


def _label():
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


@dataclass(eq=False)
class SubtitleFiles:
    text: bool
    episodes: bool = False
    matches: dict = field(default_factory=dict)
    languages: dict = field(default_factory=dict)


@dataclass(eq=False)
class TrackRow:
    group: tuple
    source: SourceSubtitle | None
    action: str
    files: SubtitleFiles
    source_position: int = 0

    @property
    def uses_files(self):
        return self.action in ("Replace", "Add subtitle")


class SubtitleTrackTable(RowDragTable):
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
        if row.action in ("", "Delete") or self.author.limits[row.group].append:
            return False
        if self.author._overlap(row.group):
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


class DiyAuthor(QWidget):
    def __init__(self, page, parents):
        super().__init__(page.gui)
        self.page, self.gui, self.t = page, page.gui, page.t
        self.episodes = QWidget(self.gui)
        self.episode_layout = QVBoxLayout(self.episodes)
        self.original = [(layout, layout.indexOf(section), section) for layout, section in zip(
            parents, (self.gui.table1_section, self.gui.table2_section))]
        self.attached = False
        self.syncing = False
        self.ready = False
        self.groups = ()
        self.numbers = {}
        self.ranges = {}
        self.by_group = {}
        self.limits = {}
        self.overlaps = set()
        self.track_rows = []
        self.current = None
        self.rows = []
        self.episode_rows = []
        self.movie = False
        self.episode_seconds = None
        self.episode_layout.addStretch()

        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.add = QPushButton(self.t("Add subtitle"))
        self.add.clicked.connect(self._add_track)
        bar.addWidget(self.add)
        self.add_all = QPushButton(self.t("Add to all timelines"))
        self.add_all.clicked.connect(partial(self._add_track, True))
        bar.addWidget(self.add_all)
        self.duplicate = QPushButton(self.t("Copy as new track"))
        self.duplicate.clicked.connect(partial(self._add_track, False, True))
        bar.addWidget(self.duplicate)
        bar.addStretch()
        self.compatible = QCheckBox(self.t("Blu-ray player compatibility"))
        self.compatible.setChecked(self.gui._app_config.diy.compatible)
        self.compatible.setToolTip(self.t("Disable only for software playback. The transport rate may exceed Blu-ray player limits."))
        self.compatible.toggled.connect(self.changed)
        bar.addWidget(self.compatible)
        self.tracks = self._table(SubtitleTrackTable(self), 8)
        self.tracks.currentCellChanged.connect(self._selected_track)
        section, self.hint = self.gui._create_table_section(
            self.tracks, "Subtitle tracks",
            "Drag a row or its number to reorder subtitles on the same timeline. Select a new or replaced track to match files.", 255)
        layout.addWidget(section)

        self.table = self._table(SelectionTableWidget(), 4)
        self.editor, self.assignment = self.gui._create_table_section(self.table, "Subtitle files", "", 215)
        layout.addWidget(self.editor)
        options = QHBoxLayout()
        self.editor.layout().insertLayout(1, options)
        self.mode = StyledComboBox()
        self.mode.addItem(self.t("By playlist"), False)
        self.mode.addItem(self.t("By episode"), True)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        options.addWidget(self.mode)
        self.text = QCheckBox(self.t("Prefer TextST for SRT subtitles"))
        self.text.toggled.connect(self._text_changed)
        options.addWidget(self.text)
        options.addStretch()
        self.match = QPushButton(self.t("Match subtitle folder"))
        self.match.clicked.connect(self.match_folder)
        options.addWidget(self.match)
        self.editor.hide()
        self.note = _label()
        layout.addWidget(self.note)
        self.note = _label()
        layout.addWidget(self.note)
        self.output = QLineEdit()
        self.output.textChanged.connect(self.update_button)
        destination = QHBoxLayout()
        destination.addWidget(QLabel(self.t("New disc folder")))
        destination.addWidget(self.output, 1)
        choose = QPushButton(self.t("Select parent folder"))
        choose.clicked.connect(self.select_parent)
        destination.addWidget(choose)
        layout.addLayout(destination)
        self.status = _label()
        layout.addWidget(self.status)
        layout.addStretch()
        self.retranslate()
        self.gui.diy_tabs.currentChanged.connect(self._tab_changed)

    @staticmethod
    def _table(table, stretch):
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
        self.limits[group] = subtitle_limits(disc, names)
        return [TrackRow(group, source, "Keep", SubtitleFiles(False), i)
                for i, source in enumerate(subtitle_sources(disc, names), 1)]

    def _add_track(self, all_groups=False, copy=False):
        row = self._selected()
        if row is None:
            return
        groups = self.groups if all_groups else (row.group,)
        if (all_groups and self.overlaps) or any(self._add_restriction(group) for group in groups):
            return
        files = (deepcopy(row.files) if copy else
                 SubtitleFiles(self.gui._app_config.diy.text_srt, bool(self.current and self.current.episodes)))
        for group in groups:
            tracks = self.by_group[group]
            position = max((track.source_position for track in tracks), default=0) + 1
            tracks.append(TrackRow(group, None, "Add subtitle", files, position))
        self._fill_tracks(self.by_group[row.group][-1])

    def _remove_track(self, row):
        tracks = self.by_group[row.group]
        tracks.remove(row)
        self._fill_tracks(tracks[-1] if tracks else None)

    def _selected(self):
        index = self.tracks.currentRow()
        return self.track_rows[index] if 0 <= index < len(self.track_rows) else None

    def _overlap(self, group):
        for pair in self.overlaps:
            if group in pair:
                other = pair[1] if pair[0] == group else pair[0]
                if any(row.action != "Keep" for row in self.by_group[other]) or self._group_order(other):
                    return True
        return False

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

    def pg_orders(self, root):
        return {name: order for group in self.groups if group[0] == root
                for name, order in self._group_order(group).items()}

    def _add_restriction(self, group):
        if self._overlap(group):
            return self.t("Partially overlapping playlists are unsupported")
        limits = self.limits[group]
        tracks = self.by_group[group]
        change = sum(r.source is None for r in tracks) - sum(r.action == "Delete" for r in tracks)
        if limits.append:
            return self.t(limits.append) + (" · " + limits.detail if limits.detail else "")
        if limits.room <= change:
            return self.t("No free primary PG slot")
        has_text = any(r.source and "TextST" in r.source.formats and r.action != "Delete" for r in tracks)
        capacity = limits.free_pgs + int(not limits.text and not has_text)
        if sum(r.source is None for r in tracks) >= capacity:
            return self.t(limits.pgs or "No common free PGS PID")
        return ""

    def _restriction(self, row):
        limits = self.limits[row.group]
        source = row.source
        if not source:
            return ""
        if limits.blocker:
            return self.t(limits.blocker) + (" · " + limits.detail if limits.detail else "")
        if source.restriction:
            message = self.t(source.restriction)
            if source.shared:
                message += " · " + ", ".join(source.shared)
            return message
        return self.t(limits.pgs) if limits.pgs and "PGS" in source.formats else ""

    @staticmethod
    def _numbers(slots):
        numbers = slots[:1] if len(set(slots)) == 1 else slots
        return " / ".join(f"PG{n}" if n else "—" for n in numbers)

    def _fill_tracks(self, selected=None):
        table = self.tracks
        index = max(0, table.currentRow())
        with QSignalBlocker(table):
            table.setRowCount(0)
            self.track_rows = []
            for group in self.groups:
                root, names = group
                if group not in self.by_group:
                    self.by_group[group] = self._group_tracks(group)
                tracks = self.by_group[group]
                for row in tracks or [TrackRow(group, None, "", SubtitleFiles(False))]:
                    n = len(self.track_rows)
                    self.track_rows.append(row)
                    table.insertRow(n)
                    source = row.source
                    old = self._numbers(source.slots) if source else "—"
                    for col, value in enumerate((self.numbers[root], ", ".join(names), old, "", "", "", "", "", "")):
                        table.setItem(n, col, QTableWidgetItem(str(value)))
                    table.item(n, 0).setToolTip(root)
                    table.item(n, 1).setToolTip(", ".join(names))
                    if source:
                        table.item(n, 2).setToolTip("\n".join(
                            f"{name} · PG{slot}" if slot else f"{name} · —" for name, slot in zip(names, source.slots)))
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
        with QSignalBlocker(self.mode), QSignalBlocker(self.text):
            self.mode.setCurrentIndex(int(bool(not self.movie and self.current and self.current.episodes)))
            self.text.setChecked(bool(self.current and self.current.text))
        self.rebuild()

    def _mode_changed(self):
        if self.current:
            self.current.episodes = bool(self.mode.currentData())
            self.rebuild()

    def retranslate(self):
        self.output.setPlaceholderText(self.t("New folder for the complete disc"))
        self.tracks.setHorizontalHeaderLabels([self.t(s) for s in (
            "bdmv index", "MPLS", "Source PG", "PID", "Format", "sub language", "Action", "Output PG", "Status")])
        self.table.setHorizontalHeaderLabels([self.t(s) for s in (
            "bdmv index", "MPLS", "Episode", "Playlist interval", "Subtitle file", "sub language",
            "Offset (ms)", "No dialogue", "Preview")])
        if self.attached and self.groups:
            # The preflight table may still be switching discs. Do not read its
            # selection until DiyPage.refresh has rebuilt it for the new volume.
            self.syncing = True
            try:
                self._fill_tracks(self._selected())
            finally:
                self.syncing = False
        else:
            self._buttons()

    def _tab_changed(self):
        if self.attached and self.gui._chapter_combo_debounce.isActive():
            self.apply_chapter_edit()
        self.update_button()

    def attach(self, active):
        if self.attached == active:
            return
        gui = self.gui
        self.attached = active
        table = gui.table2
        mode = gui.episode_mode_row
        trim = gui.auto_trim_checkbox
        gui._chapter_combo_debounce.stop()
        if active:
            self.mode_position = gui.layout.indexOf(mode)
            self.trim_position = gui.select_all_tracks_row.layout().indexOf(trim)
            self.episode_layout.insertWidget(0, mode)
            mode.layout().insertWidget(mode.layout().count() - 1, trim)
            trim.show()
            self.remux_state = (gui._time_adjustments, gui._chapter_checkbox_states, gui._last_config_inputs,
                                getattr(gui, "_last_configuration_34", {}))
            gui._time_adjustments, gui._chapter_checkbox_states = {}, {}
            self.heights = [t.height() for t in (gui.table1, table)]
            self.drag = table.dragDropMode()
            self.edit_triggers = table.editTriggers()
            table.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            for n, (_, _, section) in enumerate(self.original, 1):
                self.episode_layout.insertWidget(n, section)
                section.show()
            self.clear()
            self.update_mode()
        else:
            self.clear()
            gui.layout.insertWidget(self.mode_position, mode)
            gui.select_all_tracks_row.layout().insertWidget(self.trim_position, trim)
            (gui._time_adjustments, gui._chapter_checkbox_states,
             gui._last_config_inputs, gui._last_configuration_34) = self.remux_state
            table.setDragDropMode(self.drag)
            table.setEditTriggers(self.edit_triggers)
            table.showColumn(REMUX_LABELS.index("output_name"))
            for (layout, index, section), t, height in zip(self.original, (gui.table1, table), self.heights):
                layout.insertWidget(index, section)
                t.setFixedHeight(height)
                section.show()

    def _reset_chapter_edits(self):
        self.gui._chapter_combo_debounce.stop()
        self.gui._chapter_change_reason = ""
        self.gui._chapter_combo_force_mode = None
        self.gui._chapter_pending_remove_row = -1

    def clear(self):
        self.ready = False
        self.numbers = {}
        self.groups = ()
        self.ranges.clear()
        self.by_group.clear()
        self.limits.clear()
        self.overlaps.clear()
        self.track_rows.clear()
        self.current = None
        self.episode_rows = []
        with QSignalBlocker(self.tracks):
            self.tracks.setRowCount(0)
        self.editor.hide()
        self._buttons()
        self.rows = []
        self.table.setRowCount(0)
        self._reset_chapter_edits()
        if self.attached:
            self.gui._last_config_inputs = {}
            self.gui._last_configuration_34 = {}
            self.gui._chapter_checkbox_states.clear()
            self.gui._time_adjustments.clear()
            self.gui.table1.setRowCount(0)
            self.gui.table2.setRowCount(0)
        self.note.clear()
        self.status.clear()
        self.output.clear()
        self.update_button()

    def default_output(self, parent):
        if not self.page.volumes or not parent:
            return ""
        if len(self.page.volumes) == 1:
            disc = next(iter(self.page.volumes.values())).disc
            name = disc.image.stem if disc.image else disc.root.parent.name
        else:
            name = Path(self.page.folder).name
        return str(Path(parent) / (name + "_DIY"))

    def apply_defaults(self, old, new):
        if self.output.text() == self.default_output(old.output):
            self.output.setText(self.default_output(new.output))
        if old.compatible != new.compatible:
            self.compatible.setChecked(new.compatible)
        if old.text_srt != new.text_srt and self.current:
            self.text.setChecked(new.text_srt)
        self.changed()

    def select_parent(self):
        path = choose_path(self, self.t("Select parent folder"), str(Path(self.output.text()).parent))
        if path:
            self.output.setText(self.default_output(path))

    def forget_volume(self, root):
        self.groups = ()
        self.numbers = {}
        self.ranges = {key: v for key, v in self.ranges.items() if key[0] != root}
        self.by_group = {group: rows for group, rows in self.by_group.items() if group[0] != root}
        self.limits = {group: limits for group, limits in self.limits.items() if group[0] != root}
        for path in list(self.gui._chapter_checkbox_states):
            if Path(path).is_relative_to(root):
                del self.gui._chapter_checkbox_states[path]
        for key in list(self.gui._time_adjustments):
            if Path(key[0]).is_relative_to(root):
                del self.gui._time_adjustments[key]

    def load(self, refresh=None):
        table = self.gui.table1
        with QSignalBlocker(table):
            if refresh is None:
                table.setColumnCount(len(BDMV_LABELS))
                self.gui._set_table_headers(table, BDMV_LABELS)
                table.setRowCount(len(self.page.volumes))
                for row, root in enumerate(self.page.volumes):
                    item = QTableWidgetItem(root)
                    item.setToolTip(root)
                    item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setCheckState(Qt.CheckState.Checked)
                    table.setItem(row, 0, item)
                    table.setRowHeight(row, 220)
            for row in range(table.rowCount()):
                root = table.item(row, 0).text()
                if refresh and root != refresh:
                    continue
                volume = self.page.volumes[root]
                source = DiscPlaylists(root, f"{volume.disc.size / 2**30:.2f} GiB",
                                       {ch.file_path: ch for ch in volume.chapters.values()},
                                       frozenset(volume.chapters[n].file_path for n in volume.selected))
                for _ in self.gui._build_disc_row(row, source, 5):
                    pass
        table.sync_selection()
        self.gui._resize_table_columns_for_language(table)
        if refresh is None:
            self.output.setText(self.default_output(self.gui._app_config.diy.output))

    def toggle(self, path, checked):
        root, name = str(Path(path).parents[2]), Path(path).stem
        volume = self.page.volumes[root]
        if volume.disc is self.page.disc:
            row = next(i for i, p in enumerate(self.page.rows) if p.name == name)
            self.page.playlists.item(row, 0).setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        else:
            selected = set(volume.selected)
            linked = volume.disc.linked_subtitles
            targets = linked if name in linked else (name,)
            if checked:
                selected.update(targets)
            else:
                selected.difference_update(targets)
            volume.selected = tuple(n for n in volume.chapters if n in selected)
            self.page._invalidate()

    def sync(self):
        if not self.attached:
            return
        table = self.gui.table1
        numbers = {}
        groups = []
        self.page.set_volume_order([table.item(row, 0).text() for row in range(table.rowCount())])
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            root = item.text()
            volume = self.page.volumes[root]
            info = table.cellWidget(row, 2)
            for i in range(info.rowCount()):
                button = info.cellWidget(i, MPLS_INFO_LABELS.index("main"))
                button.setChecked(Path(info.item(i, 0).text()).stem in volume.selected)
            if item.checkState() == Qt.CheckState.Checked:
                numbers[root] = row + 1
                groups.extend((root, names) for names in video_groups(volume.disc, volume.selected))
        if self.groups == tuple(groups) and self.numbers == numbers and (groups or not self.track_rows):
            return
        self.numbers = numbers
        self.groups = tuple(groups)
        self.overlaps.clear()
        users = {}
        for group in self.groups:
            root, names = group
            disc = self.page.volumes[root].disc
            for name in names:
                for clip in disc.playlists[name].clips:
                    others = users.setdefault((root, clip), set())
                    self.overlaps.update((other, group) for other in others if other != group)
                    others.add(group)
        self.syncing = True
        try:
            self._episodes()
            self._fill_tracks(self._selected())
        finally:
            self.syncing = False

    def selected_playlists(self):
        """Give the Remux chapter planner one representative per shared video timeline."""
        return [(root, self.page.volumes[root].chapters[names[0]].file_path[:-5])
                for root, names in self.groups]

    def chapter(self, path):
        path = Path(path)
        return self.page.volumes[str(path.parents[2])].chapters[path.stem]

    def update_mode(self):
        if not self.attached:
            return
        movie = self.gui._is_movie_mode()
        seconds = self.gui._get_approx_episode_duration_seconds()
        if movie == self.movie and seconds == self.episode_seconds:
            return
        if seconds != self.episode_seconds:
            self.ranges.clear()
            self.episode_seconds = seconds
        if movie != self.movie:
            self.movie = movie
            with QSignalBlocker(self.mode):
                self.mode.setCurrentIndex(int(bool(not movie and self.current and self.current.episodes)))
                self.mode.setEnabled(not movie)
        if self.groups:
            self._episodes()

    def _read_ranges(self, *, edited):
        # Remux expands checked chapter runs, including the tail of the last episode.
        if not edited:
            self.gui._last_config_inputs = {}
            self.gui._last_configuration_34 = {}
        configuration = self.gui._generate_configuration_from_ui_inputs()
        by_path = {}
        for row in configuration.values():
            by_path.setdefault(row["selected_mpls"], []).append((row["start_at_chapter"], row["end_at_chapter"]))
        for root, names in self.groups:
            key = root, names[0]
            if edited or key not in self.ranges:
                chapter = self.page.volumes[root].chapters[names[0]]
                self.ranges[key] = by_path.get(chapter.file_path[:-5], []) if chapter.timeline.marks else [(1, 2)]

    def apply_chapter_edit(self):
        if not self.attached or self.movie or not self.groups:
            return
        self.gui._chapter_combo_debounce.stop()
        self._read_ranges(edited=True)
        self._episodes()

    def _episodes(self):
        gui = self.gui
        table = gui.table2
        self._reset_chapter_edits()
        table.setRowCount(0)
        table.setColumnCount(len(REMUX_LABELS))
        gui._set_table_headers(table, REMUX_LABELS)
        gui._set_table2_default_column_order()
        for i, key in enumerate(REMUX_LABELS):
            table.setColumnHidden(i, key in ("m2ts_file_detail", "output_name"))
        if not self.movie and any((root, names[0]) not in self.ranges for root, names in self.groups):
            self._read_ranges(edited=False)
        self.episode_rows = []
        configuration = {}
        for root, names in self.groups:
            name = (root, names[0])
            chapter = self.page.volumes[root].chapters[names[0]]
            mpls = chapter.file_path[:-5]
            ranges = [(1, len(chapter.timeline.marks) + 1)] if self.movie else self.ranges[name]
            for i, (first, after) in enumerate(ranges):
                row = table.rowCount()
                table.insertRow(row)
                self.episode_rows.append((name, i))
                configuration[row] = dict(folder=root, selected_mpls=mpls, bdmv_index=self.numbers[root],
                                          chapter_index=first, start_at_chapter=first, end_at_chapter=after)
                source = QTableWidgetItem(str(self.numbers[root]))
                source.setData(Qt.ItemDataRole.UserRole, mpls)
                source.setToolTip(root + "\n" + ", ".join(f"{n}.mpls" for n in names))
                table.setItem(row, REMUX_LABELS.index('bdmv_index'), source)
                table.setItem(row, REMUX_LABELS.index('sub_path'), QTableWidgetItem())
                language = gui.create_language_combo(self._language_for((root, names)))
                language.currentTextChanged.connect(partial(self._language, (root, names)))
                table.setCellWidget(row, REMUX_LABELS.index('language'), language)
                if self.movie:
                    gui._apply_movie_mode_table2_chapter_widgets(row, REMUX_LABELS, mpls)
                else:
                    gui._set_series_chapter_widgets(row, REMUX_LABELS, chapter, first, after)
                gui._set_output_time(row, REMUX_LABELS, chapter, first, after)
                gui._set_episode_play_button(row, REMUX_LABELS)
        gui._last_configuration_34 = configuration
        if not self.movie:
            gui._sync_end_chapter_min_constraints(REMUX_LABELS)
            gui._apply_start_chapter_constraints(REMUX_LABELS)
            gui._last_config_inputs = gui._collect_config_inputs()
        gui._resize_table_columns_for_language(table)
        gui._scroll_table_to_primary_column(table)
        if not self.syncing:
            self.rebuild()

    def refresh_intervals(self):
        self.gui._refresh_table2_m2ts_duration_from_widgets(REMUX_LABELS)
        self.gui._resize_table_columns_for_language(self.gui.table2)
        self.rebuild()

    def _mapping(self, episodes):
        if not episodes and not self.movie:
            for root, names in self.groups:
                yield (root, names), 0, self.page.volumes[root].disc.playlists[names[0]].duration * 2
        else:
            groups = {(root, names[0]): (root, names) for root, names in self.groups}
            col = REMUX_LABELS.index('m2ts_file_detail')
            for n, (name, _) in enumerate(self.episode_rows):
                yield groups[name], *self.gui.table2.item(n, col).data(Qt.ItemDataRole.UserRole)

    def _language_for(self, group, files=None):
        default = "chi" if self.gui._language_code == "zh" else "eng"
        files = files or self.current
        return files.languages.get(group, default) if files else default

    def _intervals(self, files):
        episodes = files.episodes and not self.movie
        for row, (group, start, end) in enumerate(self._mapping(episodes)):
            # Chapter edits keep assignments, while a split or join needs new matches.
            if episodes:
                name, index = self.episode_rows[row]
                key = group, len(self.ranges[name]), index
            else:
                key = group, 0, 0
            yield group, key, start, end

    def rebuild(self):
        self.table.setRowCount(0)
        self.rows = []
        if not self.attached or not self.page.volumes:
            return
        self.editor.setVisible(self.current is not None)
        if self.current is None:
            self.changed()
            return
        active = {row.group for row in self.track_rows if row.files is self.current and row.uses_files}
        for group, key, start, end in self._intervals(self.current):
            if group not in active:
                continue
            n = self.table.rowCount()
            self.table.insertRow(n)
            root, names = group
            filename, delay, blank = self.current.matches.get(key, ("", 0, False))
            for col, value in enumerate((str(self.numbers[root]), ", ".join(names), str(n + 1) if self.mode.currentData() else "—",
                                         f"{get_time_str(start / 90000)} – {get_time_str(end / 90000)}")):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(n, col, item)
            box = QWidget()
            layout = QHBoxLayout(box)
            layout.setContentsMargins(2, 1, 2, 1)
            path = QLineEdit(filename)
            path.setToolTip(filename)
            path.setPlaceholderText(self.t("Select subtitle file"))
            path.setClearButtonEnabled(True)
            layout.addWidget(path)
            choose = QToolButton()
            choose.setText("…")
            choose.setToolTip(self.t("Select subtitle file"))
            choose.clicked.connect(partial(self.pick, path, group))
            layout.addWidget(choose)
            self.table.setCellWidget(n, 4, box)
            language = self.gui.create_language_combo(self._language_for(group))
            if not self._selected().source and names[0] in self.page.volumes[root].disc.linked_subtitles:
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
            skip = QCheckBox()
            skip.setChecked(blank)
            skip.setEnabled(bool(self.mode.currentData()))
            self.table.setCellWidget(n, 7, skip)
            preview = QToolButton()
            preview.setText(self.t("preview"))
            preview.clicked.connect(partial(self.preview, n))
            self.table.setCellWidget(n, 8, preview)
            self.rows.append((group, (key, start, end), path, language, shift, skip))
            language.currentTextChanged.connect(partial(self._language, group))
            path.textChanged.connect(self.changed)
            shift.valueChanged.connect(self.changed)
            skip.toggled.connect(self.changed)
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

    def _srt_only(self):
        row = self._selected()
        if row.source:
            return row.source.formats == ("TextST",)
        return all(not self.limits[group].free_pgs for group, *_ in self.rows)

    def pick(self, edit, group):
        srt_only = self._srt_only() or (not self._selected().source and not self.limits[group].free_pgs)
        filename = choose_path(self, self.t("Select subtitle file"), edit.text(), directory=False,
                               name_filter="SRT (*.srt *.SRT)" if srt_only else SUBTITLE_FILTER)
        if filename:
            edit.setText(filename)

    def match_folder(self):
        folder = choose_path(self, self.t("Select the subtitle folder"), "")
        if not folder:
            return
        try:
            paths = list_subtitle_files(folder)
            if self._srt_only():
                paths = [path for path in paths if Path(path).suffix.lower() == ".srt"]
            self.match_files(paths)
        except (ValueError, OSError) as error:
            self.page._error(str(error))

    def match_files(self, paths):
        def order(path):
            return [int(part) if part.isdecimal() else part.casefold() for part in re.split(r"([0-9]+)", Path(path).name)]

        eligible = [path for _, _, path, _, _, skip in self.rows if path.isEnabled() and not skip.isChecked()]
        if len(paths) != len(eligible):
            raise ValueError(self.t("Found {files} subtitle files for {rows} rows. Match them individually or choose a matching folder.")
                             .format(files=len(paths), rows=len(eligible)))
        for path, value in zip(eligible, sorted(paths, key=order)):
            with QSignalBlocker(path):
                path.setText(str(value))
        self.changed()

    def preview(self, n):
        group, (_, start, end), path, _, shift, skip = self.rows[n]
        self._preview((group[0], group[1][0]), start, end, None if skip.isChecked() else path.text().strip(), shift.value())

    def _preview(self, name, start, end, src=None, offset=0):
        try:
            args = ["--no-resume-playback", f"--start={start / 90000:.6f}", f"--end={end / 90000:.6f}"]
            if src is not None:
                if not src or not Path(src).is_file():
                    raise ValueError(self.t("Subtitle file is not selected"))
                args.extend(['--sub-auto=no', f'--sub-file={os.path.abspath(src)}',
                             f'--sub-delay={start / 90000 + offset / 1000:.6f}'])
            self.gui._start_mpv_playback(require_tool_path('MPV_PATH'), args,
                                         self.page.volumes[name[0]].chapters[name[1]].file_path, bluray_playlist=True)
        except (ValueError, OSError) as exc:
            self.page._error(str(exc))

    def edits(self, root=None):
        if root is None:
            root = str(self.page.disc.root.parent)
        result = []
        intervals = {}
        text_used = {row.group for row in self.track_rows if row.source and "TextST" in row.source.formats
                     and row.action != "Delete"}
        # TextST capacity belongs to the track that claimed it before a drag.
        # Keep the visible row number for logs, rendering and validation.
        for number, row in sorted(enumerate(self.track_rows, 1), key=lambda pair: pair[1].source_position):
            group, source, files = row.group, row.source, row.files
            if group[0] != root or row.action in ("", "Keep"):
                continue
            names = group[1]
            if row.action == "Delete":
                result.append(SubtitleEdit(names, (), delete_slot=source.slots[0], operation=number))
                continue
            if files not in intervals:
                parts = {}
                for target, key, start, end in self._intervals(files):
                    path, shift, silent = files.matches.get(key, ("", 0, False))
                    parts.setdefault(target, []).append(SubtitlePart(start, end, None if silent else path.strip(), shift))
                intervals[files] = parts
            rows = intervals[files].get(group, [])
            if source:
                text = source.formats == ("TextST",)
            else:
                limits = self.limits[group]
                types = {Path(part.path).suffix.lower() for part in rows if part.path}
                text = (not limits.text and group not in text_used
                        and (not limits.free_pgs or (files.text and types == {'.srt'})))
                if text:
                    text_used.add(group)
            language = self._language_for(group, files).strip().lower()
            result.append(SubtitleEdit(names, tuple(rows), language, text, source.slots[0] if source else 0,
                                       operation=number, append_position=0 if source else row.source_position))
        return tuple(sorted(result, key=lambda edit: edit.operation))

    def scope(self, root=None):
        if root is None:
            root = str(self.page.disc.root.parent)
        volume = self.page.volumes[root]
        edits = self.edits(root)
        orders = self.pg_orders(root)
        if not edits and not orders:
            # A disc with no edits can still be inspected from the preflight tab.
            return prepare_preflight(volume.disc, volume.selected, volume.pid, compatible=self.compatible.isChecked())
        return subtitle_scope(volume.disc, edits, volume.pid, self.compatible.isChecked(), pg_orders=orders)

    def _text_changed(self, checked):
        if self.current:
            self.current.text = checked
            self.changed()

    def changed(self):
        if not self.attached or not self.page.volumes:
            return
        for index, (_, (key, _, _), path, _, shift, skip) in enumerate(self.rows):
            empty = skip.isChecked()
            self.table.cellWidget(index, 4).setEnabled(not empty)
            shift.setEnabled(not empty)
            path.setToolTip(path.text())
            self.current.matches[key] = path.text(), shift.value(), empty
        self._sync_episode_fields()
        self.page._invalidate()

    def _sync_episode_fields(self):
        groups = {(root, names[0]): (root, names) for root, names in self.groups}
        active = {row.group for row in self.track_rows if row.files is self.current and row.uses_files}
        table = self.gui.table2
        with QSignalBlocker(table):
            for row, (name, i) in enumerate(self.episode_rows):
                group = groups[name]
                count = 0 if self.movie else len(self.ranges[name])
                path, silent = "", False
                if group in active:
                    path, _, silent = self.current.matches.get((group, count, i), ("", 0, False))
                item = table.item(row, REMUX_LABELS.index('sub_path'))
                item.setText(self.t("No dialogue") if silent else Path(path).name)
                item.setToolTip(path)
                combo = table.cellWidget(row, REMUX_LABELS.index('language'))
                combo.setEnabled(group in active)
                with QSignalBlocker(combo):
                    combo.setCurrentText(self._language_for(group))

    def _buttons(self):
        selected = self._selected()
        reason = self._add_restriction(selected.group) if selected else self.t("Check at least one available playlist.")
        self.add.setEnabled(not reason)
        self.add.setToolTip(reason)
        self.duplicate.setEnabled(bool(selected and selected.uses_files and not reason))
        self.duplicate.setToolTip(reason or self.t("Copy the selected file assignments to a new track."))
        self.add_all.setVisible(len(self.groups) > 1)
        blocked = next((msg for group in self.groups if (msg := self._add_restriction(group))), "")
        if self.overlaps:
            blocked = self.t("Partially overlapping playlists are unsupported")
        self.add_all.setEnabled(bool(self.groups and not blocked))
        self.add_all.setToolTip(blocked)
        if selected and self.current:
            self.mode.setEnabled(not self.movie)
            self.text.setVisible(selected.source is None)
            current = [str(i) for i, row in enumerate(self.track_rows, 1) if row.files is self.current and row.uses_files]
            self.assignment.setText(self.t("Matching files for subtitle rows {rows}").format(rows=", ".join(current)))

    def _track_status(self, index, row, edit, target, deleted, orders, reason):
        source = row.source
        pid = ", ".join(f"0x{p:04X}" for p in source.pids) if source else "—"
        kind = " / ".join(source.formats) if source else "—"
        language = " / ".join(source.languages) if source else ""
        output = "—"
        if source and row.action != "Delete":
            slots = []
            for name, slot, removed in zip(row.group[1], source.slots, deleted):
                slot -= sum(d < slot for d in removed)
                slots.append(orders[name].index(slot) + 1 if slot and name in orders else slot)
            output = self._numbers(tuple(slots))
        if not row.action:
            reason = self._add_restriction(row.group) or self.t("No subtitles on this timeline.")
        elif row.uses_files and edit:
            if target:
                output = self._numbers(target.output) if target.pid else "—"
                pid = f"0x{target.pid:04X}" if target.pid else "—"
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
        for col, value in ((3, pid), (4, kind), (5, language or "—"), (7, output), (8, reason)):
            item = self.tracks.item(index, col)
            item.setText(value)
            item.setToolTip(value)

    def show_plan(self, active):
        self.ready = False
        self._buttons()
        notes = []
        if not self.groups:
            notes.append(self.t("Check at least one available playlist."))
        edits, targets, text_used, orders = {}, {}, {}, {}
        for root, number in self.numbers.items():
            volume = self.page.volumes[root]
            prefix = self.t("Disc {number}").format(number=number) + " · "
            changes = self.edits(root)
            edits.update((edit.operation, edit) for edit in changes)
            try:
                scope = active if volume.disc is self.page.disc else self.scope(root)
            except ValueError as exc:
                notes.append(prefix + self.t(str(exc)))
                continue
            if not scope:
                notes.append(prefix + self.page.status.text())
                continue
            if scope.blocked:
                notes.extend(prefix + self.t(f.message) + " " + f.detail for f in scope.findings if f.blocking)
            if set(volume.disc.linked_subtitles).intersection(scope.playlists):
                notes.append(prefix + self.t("Linked BD-J playlists share subtitles. Each version ends at its own OUT time."))
            if scope.menu_fields is not None:
                notes.append(prefix + self.t("Rebuild the BD-J subtitle table and sign the output application"))
            targets.update((edit.operation, target) for edit, target in zip(changes, scope.targets))
            orders[root] = scope.pg_orders
            if not changes and not scope.pg_orders:
                if len(self.numbers) > 1:
                    notes.append(prefix + self.t("No changes. This disc will be omitted."))
                continue
            if not scope.blocked and not any(self._file_error(e) for e in changes):
                self.ready = True

        deleted = {group: [set() for _ in group[1]] for group in self.groups}
        for n, row in enumerate(self.track_rows, 1):
            if row.action == "Delete":
                for slots, slot in zip(deleted[row.group], row.source.slots):
                    slots.add(slot)
            elif (row.source and "TextST" in row.source.formats) or (n in edits and edits[n].text):
                text_used[row.group] = row
        for n, row in enumerate(self.track_rows, 1):
            edit = edits.get(n)
            reason = self._restriction(row)
            if row.source and not reason:
                action = self.tracks.cellWidget(n - 1, 6)
                blocked = row.action == "Keep" and self._overlap(row.group)
                action.setEnabled(not blocked)
                if blocked:
                    reason = self.t("Partially overlapping playlists are unsupported")
            if not reason and edit:
                reason = self._file_error(edit)
                if not row.source and edit.names[0] in self.page.volumes[row.group[0]].disc.linked_subtitles:
                    if edit.language not in bdj.LANGUAGES:
                        reason = self.t("The BD-J subtitle table has no entry for {language}.").format(language=edit.language)
            self._track_status(n - 1, row, edit, targets.get(n), deleted[row.group],
                               orders.get(row.group[0], {}), reason)

        selected = self._selected()
        if selected:
            group = selected.group
            add_issue = self._add_restriction(group)
            if add_issue:
                if not any(add_issue in note for note in notes):
                    notes.append(add_issue)
            if selected.uses_files:
                if selected.source:
                    if "TextST" in selected.source.formats:
                        notes.append(self.t("Choose SRT files to replace TextST."))
                else:
                    limits = self.limits[group]
                    text_issue = limits.text
                    if text_used.get(group, selected) is not selected:
                        text_issue = "Only one TextST track per playlist is supported. Use PGS for other tracks."
                    eligible = any(self.limits[r.group].free_pgs and not self.limits[r.group].text
                                   and text_used.get(r.group, r) is r
                                   for r in self.track_rows if r.files is self.current)
                    with QSignalBlocker(self.text):
                        self.text.setEnabled(eligible)
                        self.text.setChecked(selected.files.text if eligible else not text_issue and not limits.free_pgs)
                    if text_issue:
                        notes.append(self.t(text_issue))
                    elif not limits.free_pgs:
                        notes.append(self.t("Only SRT as TextST can be added to this timeline."))
            if selected.action == "Delete":
                notes.append(self.t("Deletion removes the subtitle data from the output and renumbers later PG slots."))
        if not self.compatible.isChecked():
            notes.append(self.t("Software playback · transport ceiling 256 Mbit/s"))
        if any(edit.text for edit in edits.values()):
            notes.append(self.t("TextST uses an independent clip. Select a font in DIY settings. Player support varies."))
        self.note.setText("\n".join(dict.fromkeys(notes)))
        self.update_button()

    def _file_error(self, edit):
        if edit.delete_slot:
            return ""
        if not any(part.path for part in edit.parts) or any(part.path == "" for part in edit.parts):
            return self.t("Subtitle file is not selected")
        for part in edit.parts:
            if part.path:
                suffix = Path(part.path).suffix.lower()
                if edit.text and suffix != ".srt":
                    return self.t("TextST requires SRT files.")
                if suffix not in SUBTITLE_EXTENSIONS:
                    return self.t("Missing or incompatible subtitle file: {path}").format(path=part.path)
        if not edit.language.isascii() or len(edit.language) != 3 or not edit.language.isalpha():
            return self.t("Use a three-letter subtitle language code.")
        return ""

    def update_button(self):
        if self.gui.get_selected_function_id() != 5 or getattr(self.gui, '_current_cancel_event', None):
            return
        ready = (self.gui.diy_tabs.currentWidget() is self and not self.page.worker and self.ready
                 and self.output.text().strip())
        self.gui.exe_button.setEnabled(bool(ready))

    def _font(self, family):
        # Older settings stored a specific font path. Honor it until the user selects another face.
        if family and Path(family).is_absolute():
            return Path(family).read_bytes()
        if family and family not in QFontDatabase.families():
            raise ValueError(self.t("Choose a scalable TextST font in Blu-ray DIY settings."))
        face = QRawFont.fromFont(QFont(family) if family else self.gui.font())
        if not face.isValid():
            raise ValueError(self.t("Choose a scalable TextST font in Blu-ray DIY settings."))
        return font_from_tables(face.fontTable)

    def start(self):
        if self.page.worker or not self.ready or self.gui.diy_tabs.currentWidget() is not self:
            return
        if self.gui._bdmv_load_pending or self.gui._close_pending:
            return
        if self.page.folder != self.gui._normalize_path_input(self.gui.bdmv_folder_path.text()):
            self.gui.on_bdmv_folder_path_change()
            return
        try:
            settings = self.gui._app_config.diy
            requests = []
            font = b""
            destination = self.output.text().strip()
            compatible = self.compatible.isChecked()
            for root in self.numbers:
                volume = self.page.volumes[root]
                try:
                    edits = self.edits(root)
                    orders = self.pg_orders(root)
                    if not edits and not orders:
                        continue
                    if not font and any(edit.text for edit in edits):
                        font = self._font(settings.text_font)
                    requests.append(plan_authoring(
                        volume.disc, edits, destination, pid_text=volume.pid, checked=volume.checked,
                        font=font, font_directory=settings.font_directory, animation_step=settings.animation_step,
                        compatible=compatible, pg_orders=orders))
                except (OSError, ValueError, RuntimeError) as error:
                    if len(self.numbers) == 1 or isinstance(error, FileExistsError):
                        raise
                    requests.append(RejectedDisc(volume.disc, str(error) or type(error).__name__))
            request = plan_batch(requests)
        except (OSError, ValueError, RuntimeError) as error:
            self.page._error(str(error))
            return
        self.status.clear()
        self.page._run(request)
