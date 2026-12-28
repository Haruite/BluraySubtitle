"""Shared disc and episode selection, subtitle editing and joint authoring."""

from functools import partial
import os
from pathlib import Path

from PyQt6.QtCore import Qt, QSignalBlocker
from PyQt6.QtGui import QFont, QFontDatabase, QRawFont
from PyQt6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QLabel, QPushButton, QTableWidgetItem, QVBoxLayout, QWidget,
)

from src.bdmv import bdj
from src.bdmv.textst import font_from_tables
from src.core import BDMV_LABELS, MPLS_INFO_LABELS, REMUX_LABELS
from src.core.tool_paths import require_tool_path
from src.domain.subtitles import SUBTITLE_EXTENSIONS
from src.runtime.disc_author import RejectedDisc, SubtitleEdit, SubtitlePart, authoring_scope, plan_authoring, plan_batch
from src.runtime.diy import prepare_preflight, video_groups
from src.runtime.remux import remux_output_directory
from .custom_box import PathEdit
from .custom_table_widget import StyledComboBox
from .disc_scan_worker import DiscPlaylists
from .diy_audio_editor import AudioEditor
from .diy_tracks import TrackEditor, _label
from .file_dialog import choose_path


class DiyAuthor(TrackEditor):
    def __init__(self, page, parents):
        super().__init__(page)
        self.episodes = QWidget(self.gui)
        self.episode_layout = QVBoxLayout(self.episodes)
        self.original = [(layout, layout.indexOf(section), section) for layout, section in zip(
            parents, (self.gui.table1_section, self.gui.table2_section))]
        self.attached = False
        self.episode_heights = (None, None)
        self.syncing = False
        self.ready = False
        self.group_warning = ""
        self.groups = ()
        self.numbers = {}
        self.ranges = {}
        self.episode_rows = []
        self.movie = False
        self.episode_seconds = None
        self.disc_modes = {}
        self.episode_layout.addStretch()

        self.audio = AudioEditor(self)
        self.footer = QWidget()
        layout = QVBoxLayout(self.footer)
        layout.setContentsMargins(8, 0, 8, 0)
        self.summary = _label()
        layout.addWidget(self.summary)
        options = QHBoxLayout()
        options.addWidget(QLabel(self.t("Output format")))
        self.output_mode = StyledComboBox()
        self.output_mode.addItem(self.t("BDMV folder"), "folder")
        self.output_mode.addItem(self.t("ISO image"), "iso")
        self.output_mode.setToolTip(self.t("Each disc gets a new folder containing the selected output and diy-report.txt."))
        options.addWidget(self.output_mode)
        options.addStretch()
        self.compare_button = QPushButton(self.t("View output comparison"))
        self.compare_button.setEnabled(False)
        self.compare_button.clicked.connect(self.page.show_comparison)
        options.addWidget(self.compare_button)
        layout.addLayout(options)
        self._output_parent = ""
        self.output = PathEdit(hint="Enter a new folder or drop its parent here", on_drop=self.refresh_output)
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
        self.retranslate()
        self.gui.diy_tabs.currentChanged.connect(self._tab_changed)

    def retranslate(self):
        self.audio.retranslate()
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
                self.audio._fill_tracks(self.audio._selected())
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
        tables = (gui.table1, table)
        mode = gui.episode_length_row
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
            # The two pages share the widgets but keep their own user-adjusted table heights.
            self.remux_heights = tuple(t.height_handle.preferred_height for t in tables)
            for t, height in zip(tables, self.episode_heights):
                t.height_handle.preferred_height = height
                t.height_handle.fit_height()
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
            self.episode_heights = tuple(t.height_handle.preferred_height for t in tables)
            for (layout, index, section), t, height in zip(self.original, tables, self.remux_heights):
                layout.insertWidget(index, section)
                t.height_handle.preferred_height = height
                t.height_handle.fit_height()
                section.show()

    def _reset_chapter_edits(self):
        self.gui._chapter_combo_debounce.stop()
        self.gui._pending_chapter_edit = None

    def clear(self):
        self.ready = False
        self.group_warning = ""
        self.numbers = {}
        self.groups = ()
        self.ranges.clear()
        self.episode_rows = []
        self.clear_tracks()
        self.audio.clear_tracks()
        self.summary.clear()
        self._reset_chapter_edits()
        if self.attached:
            self.gui._last_config_inputs = {}
            self.gui._last_configuration_34 = {}
            self.gui._chapter_checkbox_states.clear()
            self.gui._time_adjustments.clear()
            self.gui.table1.setRowCount(0)
            self.gui.table2.setRowCount(0)
        self.status.clear()
        self._output_parent = ""
        self.output.setText("")
        self.update_button()

    def refresh_output(self, parent=None):
        if parent is not None:
            self._output_parent = parent
        elif self.output.isModified():
            return
        if not self.attached or not self.page.volumes:
            return
        parent = self._output_parent or self.gui._app_config.diy.output
        destination = ""
        self.output.setToolTip("")
        if parent:
            source = self.page.folder
            if len(self.page.volumes) == 1:
                disc = next(iter(self.page.volumes.values())).disc
                source = str(disc.image or disc.root.parent)
            try:
                destination = remux_output_directory(parent, source, self.gui._app_config.filenames,
                                                     task="DIY", batch=self.gui.table1.batch_names())
            except ValueError as error:
                self.output.setToolTip(str(error))
        self.output.setText(destination)

    def apply_defaults(self, old, new):
        self.refresh_output()
        if old.compatible != new.compatible:
            self.compatible.setChecked(new.compatible)
        if old.text_srt != new.text_srt and self.current:
            self.text.setChecked(new.text_srt)
        self.changed()

    def select_parent(self):
        path = choose_path(self.footer, self.t("Select parent folder"), str(Path(self.output.text()).parent))
        if path:
            self.refresh_output(path)

    def forget_volume(self, root):
        self.groups = tuple(group for group in self.groups if group[0] != root)
        self.numbers = {}
        self.ranges = {key: v for key, v in self.ranges.items() if key[0] != root}
        for editor in (self, self.audio):
            editor.by_group = {group: rows for group, rows in editor.by_group.items() if group[0] != root}
            editor.limits = {group: limits for group, limits in editor.limits.items() if group[0] != root}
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
            for row in range(table.rowCount()):
                root = table.item(row, 0).text()
                if refresh and root != refresh:
                    continue
                volume = self.page.volumes[root]
                source = DiscPlaylists(root, f"{volume.disc.size / 2**30:.2f} GiB",
                                       {ch.file_path: ch for ch in volume.chapters.values()},
                                       frozenset(volume.chapters[n].file_path for n in volume.selected),
                                       volume.navigation, volume.disc.playlists, volume.audio_roles, volume.popup_free, volume.profile,
                                       metadata=volume.metadata, edge_cards=volume.edge_cards,
                                       mgvc="MGVC" in volume.disc.features)
                for _ in self.gui._build_disc_row(row, source, 5):
                    pass
        table.sync_selection()
        self.gui._resize_table_columns_for_language(table)
        if table.filenames.translation.active:
            self.gui._apply_filename_preferences()
        else:
            self.refresh_output()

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

    def _regroup_intervals(self, groups):
        # Copy manual time adjustments only between equivalent chapter layouts.
        adjustments = self.gui._time_adjustments
        by_path = {}
        for (path, *bounds), value in adjustments.items():
            by_path.setdefault(path, {})[tuple(bounds)] = value

        def path_for(root, name):
            path = self.page.volumes[root].chapters[name].file_path
            return os.path.normcase(os.path.abspath(path))

        conflicts = set()
        for root, names in self.groups:
            if len(names) < 2 or (root, names) in groups or names[0] in self.page.volumes[root].disc.linked_subtitles:
                continue
            chapters = self.page.volumes[root].chapters
            source = path_for(root, names[0])
            times = by_path.get(source, {})
            for name in names[1:]:
                if chapters[names[0]].mark_info != chapters[name].mark_info:
                    continue
                if (root, names[0]) in self.ranges:
                    self.ranges[root, name] = list(self.ranges[root, names[0]])
                path = path_for(root, name)
                for key in by_path.get(path, {}):
                    adjustments.pop((path, *key), None)
                for key, value in times.items():
                    adjustments[path, *key] = value
                by_path[path] = times
        for root, names in groups:
            if len(names) < 2 or (root, names) in self.groups or names[0] in self.page.volumes[root].disc.linked_subtitles:
                continue
            histories = [(self.ranges[root, n], by_path.get(path_for(root, n), {}))
                         for n in names if (root, n) in self.ranges]
            if histories and any(state != histories[0] for state in histories[1:]):
                conflicts.add((root, names))
        return conflicts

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
            info = table.playlists(row)
            for i in range(info.rowCount()):
                button = info.cellWidget(i, MPLS_INFO_LABELS.index("main"))
                button.setChecked(Path(info.item(i, 0).text()).stem in volume.selected)
            table.disc_type(row).refresh()
            if item.checkState() == Qt.CheckState.Checked:
                numbers[root] = row + 1
                groups.extend((root, names) for names in video_groups(volume.disc, volume.selected, volume.independent))
        if self.groups == tuple(groups) and self.numbers == numbers and (groups or not self.track_rows):
            return
        self.numbers = numbers
        conflicts = self._regroup_intervals(groups)
        for editor in (self, self.audio):
            conflicts.update(editor.regroup(self.groups, groups))
        self.group_warning = ""
        if conflicts:
            separate = []
            for root, names in groups:
                if (root, names) not in conflicts:
                    separate.append((root, names))
                    continue
                volume = self.page.volumes[root]
                volume.independent.update(names[1:])
                if volume.disc is self.page.disc:
                    with QSignalBlocker(self.page.playlists):
                        for i, playlist in enumerate(self.page.rows):
                            if playlist.name in names[1:]:
                                self.page.playlists.item(i, 1).setCheckState(Qt.CheckState.Checked)
                separate.extend((root, (name,)) for name in names)
                for editor in (self, self.audio):
                    editor.by_group.pop((root, names), None)
            groups = separate
            self.group_warning = self.t("Conflicting edits kept separate. Match the assignments before merging.") + " · " + ", ".join(
                "/".join(names) for _, names in sorted(conflicts))
        self.groups = tuple(groups)
        self.syncing = True
        try:
            self.update_mode()
            self._episodes()
            self._fill_tracks(self._selected())
            self.audio._fill_tracks(self.audio._selected())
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
        modes = {root: self.gui._is_movie_mode(index) for root, index in self.numbers.items()}
        if (modes, movie, seconds) == (self.disc_modes, self.movie, self.episode_seconds):
            return
        for key in list(self.ranges):
            if seconds != self.episode_seconds or modes.get(key[0]) != self.disc_modes.get(key[0]):
                del self.ranges[key]
        self.disc_modes = modes
        self.episode_seconds = seconds
        if movie != self.movie:
            self.movie = movie
            for editor in (self, self.audio):
                with QSignalBlocker(editor.mode):
                    editor.mode.setCurrentIndex(int(bool(editor.current and editor.current.episodes and (not editor.is_audio or not movie))))
                    editor.mode.setEnabled(not editor.is_audio or not movie)
        if self.groups and not self.syncing:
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
        if not self.attached or not self.groups:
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
            table.setColumnHidden(i, key in ("select", "m2ts_file_detail", "output_name"))
        if any((root, names[0]) not in self.ranges for root, names in self.groups):
            self._read_ranges(edited=False)
        self.episode_rows = []
        configuration = {}
        for root, names in self.groups:
            name = (root, names[0])
            chapter = self.page.volumes[root].chapters[names[0]]
            mpls = chapter.file_path[:-5]
            ranges = self.ranges[name]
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
                gui._set_output_chapter_widgets(row, REMUX_LABELS, chapter, first, after)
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

    def rebuild(self):
        self.rebuild_matches()
        self.audio.rebuild_matches()

    def _mapping(self, episodes):
        if not episodes and not self.movie:
            for root, names in self.groups:
                if self.gui._is_movie_mode(self.numbers[root]):
                    row = self.episode_rows.index(((root, names[0]), 0))
                    detail = self.gui.table2.item(row, REMUX_LABELS.index("m2ts_file_detail"))
                    yield (root, names), *detail.data(Qt.ItemDataRole.UserRole)
                else:
                    yield (root, names), 0, self.page.volumes[root].disc.playlists[names[0]].duration * 2
        else:
            groups = {(root, names[0]): (root, names) for root, names in self.groups}
            col = REMUX_LABELS.index('m2ts_file_detail')
            for n, (name, _) in enumerate(self.episode_rows):
                yield groups[name], *self.gui.table2.item(n, col).data(Qt.ItemDataRole.UserRole)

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

    def _srt_only(self):
        row = self._selected()
        if row.source:
            return row.source.formats == ("TextST",)
        return all(not self.limits[group].free_pgs for group, *_ in self.rows)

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
        orders = self.orders(root)
        audio_edits, audio_orders = self.audio.edits(root), self.audio.orders(root)
        if not (edits or orders or audio_edits or audio_orders):
            # A disc with no edits can still be inspected from the preflight tab.
            return prepare_preflight(volume.disc, volume.selected, compatible=self.compatible.isChecked())
        return authoring_scope(volume.disc, edits, compatible=self.compatible.isChecked(), pg_orders=orders,
                              audio_edits=audio_edits, audio_orders=audio_orders)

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

    def show_plan(self, active):
        self.ready = False
        self._buttons()
        notes = []
        if not self.groups:
            notes.append(self.t("Check at least one available playlist."))
        edits, targets, text_used, orders = {}, {}, {}, {}
        audio_edits, audio_targets, audio_orders = {}, {}, {}
        summaries = [self.group_warning] if self.group_warning else []
        for root, number in self.numbers.items():
            volume = self.page.volumes[root]
            prefix = self.t("Disc {number}").format(number=number) + " · "
            changes = self.edits(root)
            audio = self.audio.edits(root)
            audio_edits.update((edit.operation, edit) for edit in audio)
            edits.update((edit.operation, edit) for edit in changes)
            try:
                scope = active if volume.disc is self.page.disc else self.scope(root)
            except ValueError as exc:
                summaries.append(prefix + self.t(str(exc)))
                continue
            if not scope:
                summaries.append(prefix + self.page.status.text())
                continue
            if scope.blocked:
                summaries.extend(prefix + self.t(f.message) + " " + f.detail for f in scope.findings if f.blocking)
            if set(volume.disc.linked_subtitles).intersection(scope.playlists):
                notes.append(prefix + self.t("Linked BD-J playlists share subtitles. Each version ends at its own OUT time."))
            if scope.menu_fields is not None:
                notes.append(prefix + self.t("Rebuild the BD-J subtitle table and sign the output application"))
            targets.update((edit.operation, target) for edit, target in zip(changes, scope.targets))
            orders[root] = scope.pg_orders
            audio_targets.update((edit.operation, target) for edit, target in zip(audio, scope.audio_targets))
            audio_orders[root] = scope.audio_orders
            if not (changes or scope.pg_orders or audio or scope.audio_orders):
                if len(self.numbers) > 1:
                    summaries.append(prefix + self.t("No changes. This disc will be omitted."))
                continue
            summaries.append(prefix + self.t("Subtitle edits {pg} · Audio edits {audio}").format(
                pg=len(changes), audio=len(audio)) + (" · " + self.t("Subtitle order") if scope.pg_orders else "")
                + (" · " + self.t("Audio order") if scope.audio_orders else ""))
            errors = [self._file_error(e) for e in changes] + [self.audio.file_error(root, e) for e in audio]
            error = next(filter(None, errors), "")
            if error:
                summaries[-1] += " · " + error
            warnings = sum(f.message == "Menu selection may change" for f in scope.findings)
            if warnings:
                summaries[-1] += " · " + self.t("Review {count} menu selections in Preflight.").format(count=warnings)
            if not scope.blocked and not error:
                self.ready = True
        self.audio.show_plan(audio_edits, audio_targets, audio_orders)
        self.summary.setText("\n".join(summaries))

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
                notes.append(self.t("Deletion renumbers later PG slots. Other playlists keep any shared data."))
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
        ready = (self.gui.diy_tabs.currentWidget() in (self, self.audio) and not self.page.worker and self.ready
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
        if self.page.worker or not self.ready or self.gui.diy_tabs.currentWidget() not in (self, self.audio):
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
            output_mode = self.output_mode.currentData()
            for root in self.numbers:
                volume = self.page.volumes[root]
                try:
                    edits = self.edits(root)
                    orders = self.orders(root)
                    audio_edits, audio_orders = self.audio.edits(root), self.audio.orders(root)
                    if not (edits or orders or audio_edits or audio_orders):
                        continue
                    if not font and any(edit.text for edit in edits):
                        font = self._font(settings.text_font)
                    requests.append(plan_authoring(
                        volume.disc, edits, destination, checked=volume.checked,
                        font=font, font_directory=settings.font_directory, animation_step=settings.animation_step,
                        srt_style=settings.srt_style,
                        compatible=compatible, pg_orders=orders, audio_edits=audio_edits, audio_orders=audio_orders,
                        output_mode=output_mode))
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
