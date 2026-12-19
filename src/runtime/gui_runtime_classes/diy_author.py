"""Disc-scoped episode ranges and subtitle assignments for Blu-ray DIY."""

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

from src.bdmv.textst import font_from_tables
from src.core import BDMV_LABELS, MPLS_INFO_LABELS, REMUX_LABELS
from src.core.tool_paths import require_tool_path
from src.domain.subtitles import list_subtitle_files
from src.exports.utils import get_time_str
from src.runtime.disc_author import (
    RejectedDisc, SubtitleEdit, SubtitlePart, continuous_clock, plan_authoring, plan_batch, replacement_slots, subtitle_scope,
)
from src.runtime.diy import video_groups, video_timeline
from .custom_table_widget import SelectionTableWidget, StyledComboBox
from .disc_scan_worker import DiscPlaylists
from .file_dialog import choose_path
from .spin_box import StyledSpinBox


SUBTITLE_FILTER = "ASS / SSA / SRT / SUP (*.ass *.ssa *.srt *.sup *.ASS *.SSA *.SRT *.SUP)"


def _label():
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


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
        self.matches = {}
        self.languages = {}
        self.rows = []
        self.episode_rows = []
        self.movie = False
        self.series_matching = 0
        self.episode_seconds = None
        self.episode_layout.addStretch()

        layout = QVBoxLayout(self)
        options = QHBoxLayout()
        layout.addLayout(options)
        self.mode = StyledComboBox()
        self.mode.addItem(self.t("By playlist"), False)
        self.mode.addItem(self.t("By episode"), True)
        self.mode.currentIndexChanged.connect(self.rebuild)
        options.addWidget(self.mode)
        self.action = StyledComboBox()
        self.action.currentIndexChanged.connect(self.changed)
        options.addWidget(self.action)
        self.text = QCheckBox(self.t("Prefer TextST for SRT subtitles"))
        self.text.setChecked(self.gui._app_config.diy.text_srt)
        self.text.toggled.connect(self.changed)
        options.addWidget(self.text)
        self.compatible = QCheckBox(self.t("Blu-ray player compatibility"))
        self.compatible.setChecked(self.gui._app_config.diy.compatible)
        self.compatible.setToolTip(self.t("Disable only for software playback. The transport rate may exceed Blu-ray player limits."))
        self.compatible.toggled.connect(self.changed)
        options.addWidget(self.compatible)
        options.addStretch()
        match = QPushButton(self.t("Match subtitle folder"))
        match.clicked.connect(self.match_folder)
        options.addWidget(match)
        self.summary = _label()
        layout.addWidget(self.summary)
        self.table = SelectionTableWidget()
        self.table.setColumnCount(9)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setMinimumHeight(235)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table)
        self.note = _label()
        layout.addWidget(self.note)
        self.output = QLineEdit()
        self.output.setPlaceholderText(self.t("New folder for the complete disc"))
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
        self.table.setHorizontalHeaderLabels([self.t(s) for s in (
            "bdmv index", "MPLS", "Episode", "Playlist interval", "Subtitle file", "sub language",
            "Offset (ms)", "No dialogue", "Preview")])
        if self.attached and self.groups:
            for group, _, _, language, _, _ in self.rows:
                with QSignalBlocker(language):
                    language.setCurrentText(self._language_for(group))
            self._sync_episode_fields()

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
        with QSignalBlocker(self.action):
            self.action.clear()
        self.episode_rows = []
        self.matches.clear()
        self.languages.clear()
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
        self.summary.clear()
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
        if old.text_srt != new.text_srt:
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
        self.matches = {key: v for key, v in self.matches.items() if key[0][0] != root}
        self.languages = {key: v for key, v in self.languages.items() if key[0] != root}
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
            if checked:
                selected.add(name)
            else:
                selected.discard(name)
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
        if self.groups == tuple(groups) and self.numbers == numbers and (groups or not self.rows):
            return
        self.numbers = numbers
        self.groups = tuple(groups)
        with QSignalBlocker(self.action):
            self.action.clear()
            self.action.addItem(self.t("Add subtitle"), 0)
            if len(groups) == 1:
                root, names = groups[0]
                for slot, pid in replacement_slots(self.page.volumes[root].disc, names).items():
                    self.action.addItem(self.t("Replace PG{slot} · {pid}").format(slot=slot, pid=f"0x{pid:04X}"), slot)
        self.syncing = True
        try:
            self._episodes()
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
                if movie:
                    self.series_matching = self.mode.currentIndex()
                self.mode.setCurrentIndex(0 if movie else self.series_matching)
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
        self.rebuild()

    def refresh_intervals(self):
        self.gui._refresh_table2_m2ts_duration_from_widgets(REMUX_LABELS)
        self.gui._resize_table_columns_for_language(self.gui.table2)
        self.rebuild()

    def _mapping(self):
        if not self.mode.currentData() and not self.movie:
            for root, names in self.groups:
                yield (root, names), 0, self.page.volumes[root].disc.playlists[names[0]].duration * 2
        else:
            groups = {(root, names[0]): (root, names) for root, names in self.groups}
            col = REMUX_LABELS.index('m2ts_file_detail')
            for n, (name, _) in enumerate(self.episode_rows):
                yield groups[name], *self.gui.table2.item(n, col).data(Qt.ItemDataRole.UserRole)

    def _identity(self, group):
        root, names = group
        return root, video_timeline(self.page.volumes[root].disc.playlists[names[0]])

    def _language_for(self, group):
        default = "chi" if self.gui._language_code == "zh" else "eng"
        return self.languages.get(self._identity(group), default)

    def _match_key(self, row, key):
        # Time and boundary edits keep their assigned subtitle. Splitting and
        # joining change the number of episodes and need a fresh match.
        by_episode, timeline, *_ = key
        if by_episode:
            name, i = self.episode_rows[row]
            return timeline, len(self.ranges[name]), i
        return timeline, 0, 0

    def rebuild(self):
        self.table.setRowCount(0)
        self.rows = []
        if not self.attached or not self.page.volumes:
            return
        for n, (group, start, end) in enumerate(self._mapping()):
            self.table.insertRow(n)
            root, names = group
            key = (bool(self.mode.currentData()), self._identity(group), start, end)
            filename, delay, blank = self.matches.get(self._match_key(n, key), ("", 0, False))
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
            choose.clicked.connect(partial(self.pick, path))
            layout.addWidget(choose)
            self.table.setCellWidget(n, 4, box)
            language = self.gui.create_language_combo(self._language_for(group))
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
            self.rows.append((group, key, path, language, shift, skip))
            language.currentTextChanged.connect(partial(self._language, group))
            path.textChanged.connect(self.changed)
            shift.valueChanged.connect(self.changed)
            skip.toggled.connect(self.changed)
        self.changed()

    def _language(self, group, value):
        self.languages[self._identity(group)] = value
        for names, _, _, language, _, _ in self.rows:
            if names == group:
                with QSignalBlocker(language):
                    language.setCurrentText(value)
        self.changed()

    def pick(self, edit):
        filename = choose_path(self, self.t("Select subtitle file"), edit.text(), directory=False,
                               name_filter=SUBTITLE_FILTER)
        if filename:
            edit.setText(filename)

    def match_folder(self):
        folder = choose_path(self, self.t("Select the subtitle folder"), "")
        if not folder:
            return
        try:
            self.match_files(list_subtitle_files(folder))
        except (ValueError, OSError) as error:
            self.page._error(str(error))

    def match_files(self, paths):
        def order(path):
            return [int(part) if part.isdecimal() else part.casefold() for part in re.split(r"([0-9]+)", Path(path).name)]

        eligible = [path for _, _, path, _, _, skip in self.rows if not skip.isChecked()]
        if len(paths) != len(eligible):
            raise ValueError(self.t("Found {files} subtitle files for {rows} rows. Match them individually or choose a matching folder.")
                             .format(files=len(paths), rows=len(eligible)))
        for path, value in zip(eligible, sorted(paths, key=order)):
            with QSignalBlocker(path):
                path.setText(str(value))
        self.changed()

    def preview(self, n):
        group, (_, _, start, end), path, _, shift, skip = self.rows[n]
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
        volume = self.page.volumes[root]
        parts = {names: [] for source, names in self.groups if source == root}
        if root not in self.numbers:
            # Preflight can still inspect a volume omitted from the output.
            return tuple(SubtitleEdit(names, ()) for names in video_groups(volume.disc, volume.selected))
        for (source, names), (_, _, start, end), path, _, shift, skip in self.rows:
            if source == root:
                parts[names].append(SubtitlePart(start, end, None if skip.isChecked() else path.text().strip(),
                                                 shift.value()))
        result = []
        for names, rows in parts.items():
            types = {Path(part.path).suffix.lower() for part in rows if part.path}
            slot = self.action.currentData() or 0
            text = (self.text.isChecked() and not slot and types == {'.srt'}
                    and continuous_clock(volume.disc.playlists[names[0]]))
            language = self._language_for((root, names)).strip().lower()
            result.append(SubtitleEdit(names, tuple(rows), language, text, slot))
        return tuple(result)

    def scope(self, root=None):
        if root is None:
            root = str(self.page.disc.root.parent)
        volume = self.page.volumes[root]
        return subtitle_scope(volume.disc, self.edits(root), volume.pid, self.compatible.isChecked())

    def changed(self):
        if not self.attached or not self.page.volumes:
            return
        for index, (_, key, path, _, shift, skip) in enumerate(self.rows):
            empty = skip.isChecked()
            self.table.cellWidget(index, 4).setEnabled(not empty)
            shift.setEnabled(not empty)
            path.setToolTip(path.text())
            self.matches[self._match_key(index, key)] = path.text(), shift.value(), empty
        self._sync_episode_fields()
        self.text.setEnabled(not self.action.currentData())
        self.page._invalidate()

    def _sync_episode_fields(self):
        groups = {(root, names[0]): (root, names) for root, names in self.groups}
        table = self.gui.table2
        with QSignalBlocker(table):
            for row, (name, i) in enumerate(self.episode_rows):
                group = groups[name]
                count = 0 if self.movie else len(self.ranges[name])
                path, _, silent = self.matches.get((self._identity(group), count, i), ("", 0, False))
                item = table.item(row, REMUX_LABELS.index('sub_path'))
                item.setText(self.t("No dialogue") if silent else Path(path).name)
                item.setToolTip(path)
                combo = table.cellWidget(row, REMUX_LABELS.index('language'))
                with QSignalBlocker(combo):
                    combo.setCurrentText(self._language_for(group))

    def show_plan(self, active):
        parts, notes = [], []
        self.ready = False
        if not self.groups:
            notes.append(self.t("Check at least one available playlist."))
        for root, number in self.numbers.items():
            volume = self.page.volumes[root]
            prefix = self.t("Disc {number}").format(number=number) + " · "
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
            elif scope.related:
                notes.append(prefix + self.t("Other playlists reference the selected clips") + " · " +
                             ", ".join(scope.related))
            assigned = True
            for edit in self.edits(root):
                p = volume.disc.playlists[edit.names[0]]
                slots = [edit.replace_slot or volume.disc.playlists[name].next_pg_slots[0] for name in edit.names
                         if volume.disc.playlists[name].next_pg_slots]
                pid = scope.clip_pids.get(p.items[0].clip) if p.items else None
                target = "TextST · 0x1800" if edit.text else f"PGS · 0x{pid:04X}" if pid else "PGS"
                ids = ", ".join(f"{name} → PG{n}" for name, n in zip(edit.names, slots))
                parts.append(f"{prefix}{ids} · {target}")
                if not any(part.path for part in edit.parts) or any(part.path == "" for part in edit.parts):
                    assigned = False
                if edit.text:
                    notes.append(self.t("TextST uses an independent clip. Select a font in DIY settings. Player support varies."))
                elif edit.replace_slot:
                    notes.append(self.t("The output disc will replace the selected PGS track. Menu labels stay unchanged."))
                elif self.text.isChecked() and any(Path(part.path).suffix.lower() == '.srt' for part in edit.parts if part.path):
                    notes.append(self.t("SRT uses PGS on playlists with clock jumps or mixed subtitle formats."))
            if assigned and not scope.blocked:
                self.ready = True
            elif not assigned and len(self.numbers) > 1:
                notes.append(prefix + self.t("Subtitle file is not selected"))
        if not self.compatible.isChecked():
            notes.append(self.t("Software playback · transport ceiling 256 Mbit/s"))
        if self.groups:
            notes.append(self.t("Unchanged files and menus are copied. The original disc stays read-only."))
        self.summary.setText("\n".join(parts))
        self.note.setText("\n".join(dict.fromkeys(notes)))
        self.update_button()

    def update_button(self):
        if self.gui.get_selected_function_id() != 5 or getattr(self.gui, '_current_cancel_event', None):
            return
        ready = (self.gui.diy_tabs.currentWidget() is self and not self.page.worker and self.ready
                 and self.output.text().strip() and self.rows)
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
                    if not font and any(edit.text for edit in edits):
                        font = self._font(settings.text_font)
                    requests.append(plan_authoring(
                        volume.disc, edits, destination, pid_text=volume.pid, checked=volume.checked,
                        font=font, font_directory=settings.font_directory, animation_step=settings.animation_step,
                        compatible=compatible))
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
