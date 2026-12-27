"""Target module for SP/chapter segment synchronization methods."""
import os
import traceback
from collections.abc import Generator
from dataclasses import replace
from functools import partial
from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QTableWidgetItem, QToolButton, QComboBox, QTableWidget, QHeaderView

from src.bdmv import M2TS
from src.bdmv.chapter import Chapter, PTS_HZ
from src.bdmv.auto_selection import bonus_category, select_tracks
from src.bdmv.extra_content import confirmed_trim
from src.bdmv.disc import mvc_files, playlist_metadata
from src.core import disc_files
from src.core import ENCODE_SP_LABELS, EPISODE_LABELS, ENCODE_LABELS, REMUX_LABELS, MPLS_INFO_LABELS
from src.exports.utils import (
    get_index_to_m2ts_and_offset,
    get_time_str,
    print_exc_terminal,
)
from src.runtime.services import BluraySubtitle
from src.runtime.sp_scan import has_output_tracks, sp_track_choices, standalone_tracks
from src.runtime.gui_runtime_classes.custom_table_widget import StyledComboBox
from src.runtime.gui_runtime_classes.disc_table_widget import selected_playlist_paths
from src.runtime.gui_runtime_classes.time_adjustment import TimeAdjustmentDialog
from src.runtime.gui_runtime_classes.disc_scan_worker import SP_ORPHAN_M2TS_SKIP_DURATION_BYTES
from src.runtime.gui_runtime_classes.disc_file_rows import set_file_time
from src.runtime.gui_runtime_classes.sp_table_items import (
    SP_CHAPTER_WINDOW_ROLE, SP_STANDALONE_TRACKS_ROLE, SpOutputNameItem, SpSelectionItem, output_name,
)
from src.runtime.sp import SpEntry, media_track_key, parse_m2ts_file_detail_segments
from .gui_base import BluraySubtitleGuiBase


def _checked_run_end(first, checked):
    """The first unchecked chapter starts just outside the current half-open range."""
    return next((i + 1 for i in range(first, len(checked)) if not checked[i]), len(checked) + 1)


def _alternate_angles(chapter, volume, timings):
    """Offer full alternative angles and each contiguous difference as separate outputs."""
    reason = 'Select a full alternate angle or just its different clips.'
    for number in range(1, chapter.angle_count + 1):
        changes = list(chapter.angle_windows(number))
        if not changes:
            continue
        other = chapter.for_angle(number)
        full = 0, other.timeline.duration
        windows = [full] if changes == [full] else [full, *changes]
        for part, (start, end) in enumerate(windows):
            detail = BluraySubtitle.m2ts_file_detail_for_mpls_timeline_window(
                other.file_path, start / PTS_HZ, end / PTS_HZ, chapter=other, stream_timings=timings)
            yield {
                'bdmv_index': volume, 'mpls_file': os.path.basename(other.file_path),
                'm2ts_files': other.timeline.m2ts_files(start, end), 'm2ts_file_detail': detail,
                'duration': (end - start) / PTS_HZ,
                'angle': number, 'angle_part': part, 'angle_window': (start, end),
                'category': '', 'exclusion': reason,
            }


class SpChapterSegmentLogicMixin(BluraySubtitleGuiBase):
    def _add_sp_entries_for_unchecked_segments(self, mpls_path: str, bdmv_index: int):
        states = self._chapter_checkbox_states.get(mpls_path, ())
        if all(states):
            return
        playlist = self._loaded_playlist(mpls_path)
        chapter = playlist.chapter if playlist else Chapter(mpls_path)
        timeline = chapter.timeline
        stream_dir = self._get_stream_dir_for_bdmv_index(bdmv_index)
        has_media = playlist and any(t.get('codec_type') in ('video', 'audio') for t in playlist.tracks)

        def _find_insert_row(target_bdmv: int, target_mpls: str, start_pts: int) -> int:
            if not hasattr(self, 'table3') or not self.table3:
                return 0
            bdmv_col = ENCODE_SP_LABELS.index('bdmv_index')
            mpls_col = ENCODE_SP_LABELS.index('mpls_file')
            out_col = ENCODE_SP_LABELS.index('output_name')
            total = self.table3.rowCount()
            first_target_bdmv = -1
            for r in range(total):
                b_item = self.table3.item(r, bdmv_col)
                m_item = self.table3.item(r, mpls_col)
                o_item = self.table3.item(r, out_col)
                try:
                    b_val = int(b_item.text().strip()) if b_item and b_item.text() else 0
                except Exception:
                    b_val = 0
                m_val = m_item.text().strip() if m_item and m_item.text() else ''
                window = o_item.data(SP_CHAPTER_WINDOW_ROLE) if o_item else None
                if b_val == target_bdmv and first_target_bdmv < 0:
                    first_target_bdmv = r
                if b_val > target_bdmv:
                    return r
                if b_val < target_bdmv:
                    continue
                target_mpls_norm = str(target_mpls or '').strip()
                m_val_norm = str(m_val or '').strip()
                target_sort = (1 if not target_mpls_norm else 0, target_mpls_norm.lower())
                cur_sort = (1 if not m_val_norm else 0, m_val_norm.lower())
                if cur_sort > target_sort:
                    return r
                if cur_sort < target_sort:
                    continue
                if m_val_norm != target_mpls_norm:
                    continue
                if not window or start_pts <= window[0]:
                    return r
            if first_target_bdmv >= 0:
                # Append after all rows of this bdmv when no same-mpls chapter slot is found.
                last = first_target_bdmv
                while last + 1 < total:
                    b_item2 = self.table3.item(last + 1, bdmv_col)
                    try:
                        b_val2 = int(b_item2.text().strip()) if b_item2 and b_item2.text() else 0
                    except Exception:
                        b_val2 = 0
                    if b_val2 != target_bdmv:
                        break
                    last += 1
                return last + 1
            return total

        # Checkbox rows follow visible marks. Join adjacent exclusions before looking up clips.
        chapter_bounds = [tick for _, tick, _ in chapter.visible_marks()]
        segments = []
        for row, checked in enumerate(states[:len(chapter_bounds)]):
            if checked:
                continue
            if segments and segments[-1][1] == row - 1:
                segments[-1] = (segments[-1][0], row)
            else:
                segments.append((row, row))
        chapter_bounds.append(timeline.duration)

        try:
            self._updating_sp_table = True
            for start_row, end_row in segments:
                start_chapter = start_row + 1  # 1-based
                end_chapter = end_row + 2  # end is the next chapter

                # Calculate duration (indices align with view-chapters table rows)
                start_pts, end_pts = chapter_bounds[start_row], chapter_bounds[end_row + 1]
                duration = (end_pts - start_pts) / PTS_HZ

                m2ts_files = timeline.m2ts_files(start_pts, end_pts)

                total_rows = len(chapter_bounds) - 1
                # Keep the bounds so changing naming preferences never needs another SP scan.
                segment = (start_chapter if start_row else 0, end_chapter if end_row != total_rows - 1 else 0)

                # Add to table3
                if hasattr(self, 'table3') and self.table3:
                    row = _find_insert_row(bdmv_index, os.path.basename(mpls_path), start_pts)
                    self.table3.insertRow(row)
                    sel_col = ENCODE_SP_LABELS.index('select')
                    bdmv_col = ENCODE_SP_LABELS.index('bdmv_index')
                    mpls_col = ENCODE_SP_LABELS.index('mpls_file')
                    m2ts_col = ENCODE_SP_LABELS.index('m2ts_file')
                    det_col = ENCODE_SP_LABELS.index('m2ts_file_detail')
                    type_col = ENCODE_SP_LABELS.index('m2ts_type')
                    dur_col = ENCODE_SP_LABELS.index('duration')
                    out_col = ENCODE_SP_LABELS.index('output_name')
                    tracks_col = ENCODE_SP_LABELS.index('tracks')

                    default_selected = 'segment' in self._app_config.disc_selection.sp_categories
                    reason = 'Chapters excluded from the main output.'
                    selection = SpSelectionItem(
                        default_selected, reason,
                        disc_root=self._get_disc_root_for_bdmv_index(bdmv_index),
                        allow_default_selection=self._app_config.remux.keep_sp_by_default,
                    )
                    selection.category = 'segment'
                    # A chapter checkbox change can insert rows without another SP scan.
                    if has_media and m2ts_files and (playlist.can_preview or all(
                            disc_files.isfile(os.path.join(stream_dir, name)) for name in m2ts_files)):
                        selection.playback_source = mpls_path
                    self.table3.setItem(row, sel_col, selection)

                    self.table3.setItem(row, bdmv_col, QTableWidgetItem(str(bdmv_index)))
                    self.table3.setItem(row, mpls_col, QTableWidgetItem(os.path.basename(mpls_path)))
                    self.table3.setItem(row, m2ts_col, QTableWidgetItem(','.join(m2ts_files)))
                    self.table3.setItem(row, det_col, QTableWidgetItem(''))
                    self.table3.setItem(row, type_col, QTableWidgetItem(''))
                    self.table3.setItem(row, dur_col, QTableWidgetItem(get_time_str(duration)))
                    out_item = SpOutputNameItem('')
                    out_item.angle = chapter.angle
                    out_item.menu_chapters = (start_chapter, end_chapter)
                    out_item.setData(Qt.ItemDataRole.UserRole + 3, segment)
                    out_item.setData(SP_CHAPTER_WINDOW_ROLE, (start_pts, end_pts))
                    self.table3.setItem(row, out_col, out_item)

                    # New chapter-derived SP rows should reuse main MPLS track config directly.
                    try:
                        sp_entry = {
                            'bdmv_index': int(bdmv_index),
                            'mpls_file': os.path.basename(mpls_path),
                            'm2ts_file': ','.join(m2ts_files),
                            'output_name': '',
                        }
                        sp_key = SpEntry.from_mapping(sp_entry).track_key
                        selection.media_key = sp_key
                        cfg = getattr(self, '_track_selection_config', None)
                        if not isinstance(cfg, dict):
                            self._track_selection_config = {}
                            cfg = self._track_selection_config
                        self._ensure_default_track_config_for_sp_mpls(
                            int(bdmv_index), os.path.basename(mpls_path), sp_key
                        )
                    except Exception:
                        pass

                    # Set tracks button
                    self.table3.setItem(row, tracks_col, None)
                    btn_tracks = QToolButton(self.table3)
                    btn_tracks.setText(self.t('edit tracks'))
                    btn_tracks.clicked.connect(partial(self.on_edit_tracks_from_sp_table, -1))
                    self.table3.setCellWidget(row, tracks_col, btn_tracks)
        finally:
            self._updating_sp_table = False

        if self.table3.rowCount() > 0:
            self.table3_section.setVisible(True)

    def _set_output_time(
            self, row: int, labels: list[str], chapter: Chapter, first: int, after: int,
    ) -> None:
        timeline = chapter.timeline
        disc = int(self.table2.item(row, labels.index('bdmv_index')).text())
        movie = self._is_movie_mode(disc)
        bounds = timeline.chapter_range(first, after)
        default = bounds
        removed = ()
        files = labels == EPISODE_LABELS
        if not files and 'adjust_time' in labels and self.auto_trim_checkbox.isChecked():
            source = self.table1.disc_type(disc - 1)
            default, removed = confirmed_trim(timeline, bounds, source.edge_cards,
                                              self._app_config.remux.trim_opening_logos)
        key = (os.path.normcase(os.path.abspath(chapter.file_path)), movie, *bounds)
        adjustable = 'adjust_time' in labels
        adjustment = self._time_adjustments.get(key) if adjustable else None
        start, end = adjustment[:2] if adjustment else default
        if files:
            set_file_time(self, row, start, end)
        else:
            self._set_output_details(row, labels, chapter, movie, start, end)
        if not adjustable:
            return
        button = QToolButton(self.table2)
        button.setText(self.t('Adjusted' if adjustment else 'Adjust time'))
        button.setEnabled(end > start)
        button.setToolTip(f'{get_time_str(start / PTS_HZ)} – {get_time_str(end / PTS_HZ)}')
        self.table2.setCellWidget(row, labels.index('adjust_time'), button)

        def adjust():
            playlist = self._loaded_playlist(chapter.file_path)
            preview = playlist is not None and playlist.can_preview
            source = self.table1.playlists(disc - 1)
            note = source.playlist_notes.get(os.path.basename(chapter.file_path)) if source is not None else None
            names = note.chapter_names(self.table1).for_timing() if note is not None else None
            dialog = TimeAdjustmentDialog(self, chapter, bounds, default, adjustment, removed, preview=preview,
                                          names=names)
            try:
                self._apply_window_opacity(dialog)
                if not dialog.exec() or dialog.selection == adjustment:
                    return
                if dialog.selection is None:
                    self._time_adjustments.pop(key, None)
                else:
                    self._time_adjustments[key] = dialog.selection
                self._set_output_time(row, labels, chapter, first, after)
                if self.get_selected_function_id() == 5:
                    self.diy_page.author.rebuild()
                elif files:
                    self.match_panels[self.get_selected_function_id()].rematch()
                else:
                    self._refresh_adjusted_outputs(labels, disc)
            finally:
                dialog.deleteLater()

        button.clicked.connect(adjust)

    def _set_output_details(self, row, labels, chapter, movie, start, end):
        timeline = chapter.timeline
        if movie and (start, end) == (0, timeline.duration):
            detail = self._m2ts_file_detail_from_mpls_path(chapter.file_path)
        else:
            playlist = self._loaded_playlist(chapter.file_path)
            detail = BluraySubtitle.m2ts_file_detail_for_mpls_timeline_window(
                chapter.file_path, start / PTS_HZ, end / PTS_HZ, chapter=chapter,
                stream_timings=playlist.stream_timings if playlist is not None else None,
            )
        names = dict.fromkeys(name for name, _, _ in parse_m2ts_file_detail_segments(detail))
        if not names:
            names = timeline.m2ts_files(start, end)
        detail_item = QTableWidgetItem(detail)
        detail_item.angle = getattr(chapter, "angle", 1)
        detail_item.setData(Qt.ItemDataRole.UserRole, (start, end))
        if not movie and timeline.marks:
            detail_item.menu_chapters = timeline.covered_chapters(start, end)
        self.table2.setItem(row, labels.index('m2ts_file_detail'), detail_item)
        files = QTableWidgetItem(', '.join(names))
        files.setToolTip(files.text())
        self.table2.setItem(row, labels.index('m2ts_file'), files)
        self.table2.setItem(row, labels.index('ep_duration'), QTableWidgetItem(get_time_str((end - start) / PTS_HZ)))

    def _apply_end_combo_min_constraint(self, combo: QComboBox, min_allowed: int):
        model = combo.model()
        ending_value = int(combo.itemData(combo.count() - 1) or (combo.count()))
        for i in range(combo.count()):
            v = int(combo.itemData(i) or (i + 1))
            item = model.item(i) if hasattr(model, 'item') else None
            if item is not None:
                item.setEnabled((v >= min_allowed) or (v == ending_value))
        cur_v = int(combo.currentData() or (combo.currentIndex() + 1))
        if cur_v < min_allowed and cur_v != ending_value:
            for i in range(combo.count()):
                v = int(combo.itemData(i) or (i + 1))
                if (v >= min_allowed) or (v == ending_value):
                    combo.blockSignals(True)
                    combo.setCurrentIndex(i)
                    combo.blockSignals(False)
                    break

    def _apply_start_chapter_constraints(self, labels: list[str]):
        if self._is_movie_mode():
            return
        if 'start_at_chapter' not in labels:
            return
        start_col = labels.index('start_at_chapter')
        end_col = labels.index('end_at_chapter') if 'end_at_chapter' in labels else -1
        bdmv_col = labels.index('bdmv_index')
        bdmv_to_mpls = self._bdmv_to_first_main_mpls_from_table1()

        def _table2_row_mpls_no_ext(row_i: int) -> str:
            bi = self.table2.item(row_i, bdmv_col)
            m = str(bi.data(Qt.ItemDataRole.UserRole) or '').strip() if bi else ''
            if not m and bi and str(bi.text() or '').strip():
                try:
                    bix = int(bi.text().strip())
                except Exception:
                    bix = 0
                m = str(bdmv_to_mpls.get(bix, '') or '').strip()
            return m

        for r in range(self.table2.rowCount()):
            combo = self.table2.cellWidget(r, start_col)
            if not isinstance(combo, QComboBox):
                continue
            if self._is_movie_mode(int(self.table2.item(r, bdmv_col).text())):
                continue
            mpls_no_ext = _table2_row_mpls_no_ext(r)
            min_allowed = 1
            if r > 0:
                prev_mpls = _table2_row_mpls_no_ext(r - 1)
                if prev_mpls and (prev_mpls == mpls_no_ext) and end_col >= 0:
                    end_prev = self.table2.cellWidget(r - 1, end_col)
                    pe = 0
                    if isinstance(end_prev, QComboBox):
                        try:
                            pe = int(end_prev.currentData() or 0)
                        except Exception:
                            pe = 0
                    if pe > 0:
                        min_allowed = pe
            checked_states: list[bool] = []
            if mpls_no_ext:
                mpls_path = mpls_no_ext + '.mpls'
                checked_states = list(self._chapter_checkbox_states.get(mpls_path, []))
            # Make sure every item has stable numeric value data.
            for i in range(combo.count()):
                if combo.itemData(i) is None:
                    combo.setItemData(i, i + 1)
            model = combo.model()
            for i in range(combo.count()):
                v = int(combo.itemData(i) or (i + 1))
                item = model.item(i) if hasattr(model, 'item') else None
                if item is not None:
                    enabled_by_segment = True
                    if checked_states and 1 <= v <= len(checked_states):
                        enabled_by_segment = bool(checked_states[v - 1])
                    item.setEnabled((v >= min_allowed) and enabled_by_segment)
            cur_v = int(combo.currentData() or (combo.currentIndex() + 1))
            if cur_v < min_allowed:
                for i in range(combo.count()):
                    v = int(combo.itemData(i) or (i + 1))
                    if v >= min_allowed:
                        combo.blockSignals(True)
                        combo.setCurrentIndex(i)
                        combo.blockSignals(False)
                        break

    def _refresh_table2_m2ts_duration_from_widgets(self, labels: list[str]) -> None:
        for _ in self._build_table2_m2ts_duration_from_widgets(labels):
            pass

    def _build_table2_m2ts_duration_from_widgets(self, labels: list[str]) -> Generator[None, None, None]:
        """Recompute M2TS details and episode duration from the current chapter bounds."""
        need = ('start_at_chapter', 'end_at_chapter', 'm2ts_file', 'ep_duration', 'bdmv_index')
        missing = [x for x in need if x not in labels]
        if missing:
            return
        start_col = labels.index('start_at_chapter')
        end_col = labels.index('end_at_chapter')
        bdmv_col = labels.index('bdmv_index')
        nrows = self.table2.rowCount()
        bdmv_to_mpls = self._bdmv_to_first_main_mpls_from_table1()
        chapter_cache: dict[str, Chapter] = {}

        def _chapter_for(mpls_ne: str) -> Chapter | None:
            k = str(mpls_ne or '').strip()
            if not k:
                return None
            if k not in chapter_cache:
                try:
                    mpl_path = k if k.lower().endswith('.mpls') else f'{k}.mpls'
                    path = os.path.normpath(mpl_path)
                    if self.get_selected_function_id() == 5:
                        chapter_cache[k] = self.diy_page.author.chapter(path)
                    else:
                        playlist = self._loaded_playlist(path)
                        chapter_cache[k] = playlist.chapter if playlist is not None else Chapter(path)
                except Exception:
                    return None
            return chapter_cache[k]

        def _combo_int(combo: QComboBox, fallback: int) -> int:
            d = combo.currentData()
            if d is not None:
                try:
                    return int(d)
                except (TypeError, ValueError):
                    pass
            return int(fallback)

        for r in range(nrows):
            sc = self.table2.cellWidget(r, start_col)
            ec = self.table2.cellWidget(r, end_col)
            if not isinstance(sc, QComboBox) or not isinstance(ec, QComboBox):
                continue
            b_item = self.table2.item(r, bdmv_col)
            ur_mpls = str(b_item.data(Qt.ItemDataRole.UserRole) or '').strip() if b_item else ''
            mpls_no_ext = ur_mpls
            if not mpls_no_ext and b_item and str(b_item.text() or '').strip():
                try:
                    bix = int(b_item.text().strip())
                except Exception:
                    bix = 0
                mpls_no_ext = str(bdmv_to_mpls.get(bix, '') or '').strip()
            if not mpls_no_ext:
                continue

            chapter = _chapter_for(mpls_no_ext)
            if chapter is None:
                continue
            rows = sum(map(len, chapter.mark_info.values()))
            j1_fb = int(sc.currentIndex() + 1)
            j2_fb = int(ec.currentIndex() + 1)
            j1 = _combo_int(sc, j1_fb)
            j2 = _combo_int(ec, j2_fb)
            j1 = max(1, min(j1, rows + 1))
            j2 = max(j1 + 1, min(j2, rows + 1))
            self._set_output_time(r, labels, chapter, j1, j2)
            yield

    def _set_output_chapter_widgets(self, row: int, labels: list[str], chapter: Chapter, first: int, after: int,
                                    *, range_changed=None) -> None:
        marks = chapter.timeline.marks
        rows = len(marks)
        has_beginning = bool(marks and marks[0] > PTS_HZ / 1000)
        start = StyledComboBox()
        start.setProperty('chapterRange', True)
        for value in range(1, max(1, rows) + 1):
            start.addItem(self._chapter_label_text(value, rows, has_beginning), value)
        start.setCurrentIndex(first - 1)
        start._prev_start_value = first
        end = self._build_end_chapter_combo(max(1, rows), has_beginning, first, after)
        disc = int(self.table2.item(row, labels.index('bdmv_index')).text())
        if rows and range_changed is not None:
            def file_changed(reason, _index):
                self._apply_end_combo_min_constraint(end, start.currentData() + 1)
                range_changed(reason, start.currentData(), end.currentData())

            start.currentIndexChanged.connect(partial(file_changed, 'start'))
            end.currentIndexChanged.connect(partial(file_changed, 'end'))
        elif rows and self._is_movie_mode(disc):
            def change_range():
                first = start.currentData()
                self._apply_end_combo_min_constraint(end, first + 1)
                after = end.currentData()
                info = self.table1.playlists(disc - 1)
                info.movie_ranges[chapter.file_path[:-5]] = (first, after)
                self._last_configuration_34[row].update(
                    chapter_index=first, start_at_chapter=first, end_at_chapter=after)
                loaded = self._loaded_playlist(chapter.file_path)
                self._set_output_time(row, labels, loaded.chapter if loaded else chapter, first, after)
                if self.get_selected_function_id() == 5:
                    self.diy_page.author.apply_chapter_edit()

            start.currentIndexChanged.connect(change_range)
            end.currentIndexChanged.connect(change_range)
        elif rows:
            start.currentIndexChanged.connect(partial(self.on_chapter_combo, row, 'start'))
            end.currentIndexChanged.connect(partial(self.on_chapter_combo, row, 'end'))
        else:
            start.setEnabled(False)
            end.setEnabled(False)
        self.table2.setCellWidget(row, labels.index('start_at_chapter'), start)
        self.table2.setCellWidget(row, labels.index('end_at_chapter'), end)

    def _build_end_chapter_combo(self, rows: int, has_beginning: bool, start_value: int,
                                 selected_value: int = 0) -> QComboBox:
        combo = StyledComboBox()
        combo.setProperty('chapterRange', True)
        for v in range(1, rows + 2):
            combo.addItem(self._chapter_label_text(v, rows, has_beginning, for_end=True), v)
        self._apply_end_combo_min_constraint(combo, max(1, int(start_value) + 1))
        if selected_value <= 0:
            selected_value = max(1, int(start_value) + 1)
        selected_idx = -1
        for i in range(combo.count()):
            if int(combo.itemData(i) or 0) == int(selected_value):
                selected_idx = i
                break
        if selected_idx < 0:
            for i in range(combo.count()):
                v = int(combo.itemData(i) or 0)
                if v >= max(1, int(start_value) + 1):
                    selected_idx = i
                    break
        if selected_idx >= 0:
            combo.setCurrentIndex(selected_idx)
        return combo

    def _finalize_movie_mode_table2_layout(self, labels: list[str]) -> None:
        """Refresh headers/columns and keep chapter + m2ts columns visible in movie mode."""
        if not self._is_movie_mode() or not hasattr(self, 'table2') or not self.table2:
            return
        try:
            self._set_table_headers(self.table2, labels)
            self._set_m2ts_file_detail_columns_visible(True)
        except Exception:
            pass
        try:
            m2ts_col = labels.index('m2ts_file')
            self.table2.setColumnHidden(m2ts_col, False)
            hdr_item = self.table2.horizontalHeaderItem(m2ts_col)
            if hdr_item is None or not str(hdr_item.text() or '').strip():
                self._set_table_headers(self.table2, labels)
            hdr = self.table2.horizontalHeader()
            hdr.setSectionResizeMode(m2ts_col, QHeaderView.ResizeMode.Interactive)
            self.table2.setColumnWidth(m2ts_col, max(160, int(self.table2.columnWidth(m2ts_col) or 0)))
            if 'm2ts_file_detail' in labels:
                det_col = labels.index('m2ts_file_detail')
                self.table2.setColumnHidden(det_col, False)
                hdr.setSectionResizeMode(det_col, QHeaderView.ResizeMode.Interactive)
                self.table2.setColumnWidth(det_col, max(280, int(self.table2.columnWidth(det_col) or 0)))
        except Exception:
            pass
        try:
            self._resize_table_columns_for_language(self.table2)
        except Exception:
            pass
        try:
            bar = self.table2.horizontalScrollBar()
            if bar:
                bar.setValue(0)
        except Exception:
            pass


    def _chapter_label_text(self, value: int, rows: int, has_beginning: bool, for_end: bool = False) -> str:
        if for_end and value >= rows + 1:
            return 'ending'
        # The end selector is the first chapter excluded from this episode.
        if for_end:
            return f'chapter {max(1, int(value)):02d}'
        if has_beginning and value == 1:
            return 'beginning'
        chapter_no = value - 1 if has_beginning else value
        if chapter_no < 1:
            chapter_no = 1
        return f'chapter {chapter_no:02d}'

    def _chapter_node_data(self, mpls_path_no_ext: str) -> dict[str, object]:
        path = mpls_path_no_ext + '.mpls'
        if self.get_selected_function_id() == 5:
            chapter = self.diy_page.author.chapter(path)
        else:
            playlist = self._loaded_playlist(path)
            chapter = playlist.chapter if playlist is not None else Chapter(path)
        clips, offsets = get_index_to_m2ts_and_offset(chapter)
        # Chapter one includes the lead-in. A playlist with no marks still has one playable window.
        rows = max(1, len(chapter.timeline.marks))
        offsets[1] = 0.0
        offsets[rows + 1] = chapter.timeline.duration / PTS_HZ
        return {'rows': rows, 'offsets': offsets, 'm2ts': clips}

    def _closest_endpoint(self, first: int, seconds: float, offsets: dict[int, float], m2ts: dict[int, str],
                          checked: list[bool], episode_starts: tuple[int, ...] = ()) -> int:
        end = _checked_run_end(first, checked)
        if episode_starts:
            return next((i for i in episode_starts if first < i < end), end)

        # Leave room for a final episode in this run, or include the entire tail.
        min_tail = max(0.0, seconds - 300.0)
        candidates = [i for i in range(first + 1, end) if offsets[end] - offsets[i] >= min_tail]
        candidates.append(end)
        boundaries = [i for i in candidates if i == end or m2ts.get(i) != m2ts.get(i - 1)]

        def deviation(i):
            return offsets[i] - offsets[first] - seconds

        file_end = min(boundaries, key=lambda i: abs(deviation(i)))
        if -seconds * 0.25 <= deviation(file_end) <= seconds * 0.5:
            return file_end
        chapter_end = min(candidates, key=lambda i: abs(deviation(i)))

        def penalty(i):
            delta = deviation(i)
            return delta if delta >= 0 else -2 * delta

        return min((file_end, chapter_end), key=penalty)

    @staticmethod
    def _is_auto_chapter_segment_sp_item(out_item: Optional[QTableWidgetItem]) -> bool:
        """Identify SP rows regenerated from the main playlist's chapter selection."""
        return out_item is not None and hasattr(out_item, 'menu_chapters')

    def _is_mpls_currently_main(self, mpls_path: str) -> bool:
        """True if this playlist file is the checked main MPLS for its disc row in table1."""
        try:
            norm_target = os.path.normpath(mpls_path)
        except Exception:
            return False
        if not norm_target.lower().endswith('.mpls'):
            norm_target = norm_target + '.mpls'
        for bdmv_index in range(self.table1.rowCount()):
            root_item = self.table1.item(bdmv_index, 0)
            if not root_item or not str(root_item.text() or '').strip():
                continue
            root = os.path.normpath(root_item.text().strip())
            info = self.table1.playlists(bdmv_index)
            if not isinstance(info, QTableWidget):
                continue
            for mpls_i in range(info.rowCount()):
                it0 = info.item(mpls_i, 0)
                if not it0 or not str(it0.text() or '').strip():
                    continue
                row_mpls = os.path.normpath(it0.data(Qt.ItemDataRole.UserRole) or os.path.join(root, 'BDMV', 'PLAYLIST', it0.text().strip()))
                if row_mpls != norm_target:
                    continue
                main_btn = info.cellWidget(mpls_i, MPLS_INFO_LABELS.index('main'))
                return isinstance(main_btn, QToolButton) and main_btn.isChecked()
        return False

    def _on_sp_table_scan_finished(self):
        """Finalize all applied SP results and publish table3 as task-ready.

        The queued completion follows the per-row results. An active disc load
        finishes its output names in the table update batches after thread exit.
        """
        sender = self.sender()
        if sender is None or self._sp_scan_worker is not sender:
            return
        if self._sp_scan_cancel_event.is_set() or self._close_pending:
            return
        if self._sp_scan_error:
            return
        self._sp_stream_samples = sender.samples
        self._sp_picture_results = sender.pictures
        try:
            self._refresh_sp_play_buttons()
            self._apply_table3_uncheck_rows_covered_by_table2()
            if self._bdmv_load_dialog is None:
                if self.table1.filenames.translation.active:
                    self._apply_filename_preferences()
                else:
                    self._recompute_sp_output_names()
        except Exception as error:
            self._sp_scan_error = str(error)
            return
        self._sp_scan_completed = True
        self._sp_scan_error = ''

    def _remove_table3_auto_chapter_sp_rows(self, bdmv_index: int, mpls_basename: str):
        if not hasattr(self, 'table3') or not self.table3:
            return
        if self.table3.columnCount() != len(ENCODE_SP_LABELS):
            return
        try:
            bdmv_col = ENCODE_SP_LABELS.index('bdmv_index')
            mpls_col = ENCODE_SP_LABELS.index('mpls_file')
            out_col = ENCODE_SP_LABELS.index('output_name')
        except Exception:
            return
        target = (mpls_basename or '').strip()
        for r in range(self.table3.rowCount() - 1, -1, -1):
            try:
                b = int(self.table3.item(r, bdmv_col).text().strip())
            except Exception:
                continue
            if b != bdmv_index:
                continue
            m_item = self.table3.item(r, mpls_col)
            m_val = m_item.text().strip() if m_item and m_item.text() else ''
            if m_val != target:
                continue
            out_item = self.table3.item(r, out_col)
            if not self._is_auto_chapter_segment_sp_item(out_item):
                continue
            self.table3.removeRow(r)

    def _run_chapter_combo_update(self):
        if self.get_selected_function_id() == 5:
            self.diy_page.author.apply_chapter_edit()
            return
        if self.get_selected_function_id() not in (3, 4):
            return
        try:
            configuration = self._generate_configuration_from_ui_inputs()
            self.on_configuration(configuration, update_sp_table=False)
            # Linked SP names follow the edited episodes without a new disc scan.
            self._recompute_sp_output_names()
        except Exception:
            self._show_error_dialog(traceback.format_exc())

    def _set_segment_states_for_range(self, mpls_no_ext: str, start_idx: int, end_idx: int, checked: bool):
        if not mpls_no_ext:
            return
        mpls_path = mpls_no_ext + '.mpls'
        try:
            rows = int(self._chapter_node_data(mpls_no_ext).get('rows') or 0)
        except Exception:
            rows = 0
        if rows <= 0:
            return
        states = list(self._chapter_checkbox_states.get(mpls_path, []))
        if len(states) < rows:
            states += [True] * (rows - len(states))
        s = max(1, min(int(start_idx), rows))
        e = max(1, min(int(end_idx), rows))
        if s > e:
            s, e = e, s
        for i in range(s, e + 1):
            states[i - 1] = bool(checked)
        self._chapter_checkbox_states[mpls_path] = states

    def _sync_chapter_checkbox_sp_for_mpls(self, mpls_path: str, bdmv_index: int):
        if self.get_selected_function_id() not in (3, 4):
            return
        path = mpls_path if str(mpls_path).lower().endswith('.mpls') else f'{mpls_path}.mpls'
        if not disc_files.control_exists(path):
            return
        self._remove_table3_auto_chapter_sp_rows(bdmv_index, os.path.basename(path))
        self._add_sp_entries_for_unchecked_segments(path, bdmv_index)

    def _sync_chapter_checkbox_sp_rows_all_volumes(self, configuration: dict[int, dict[str, int | str]]):
        if self.get_selected_function_id() not in (3, 4) or not configuration:
            return
        selected_mpls = self.get_selected_mpls_no_ext()
        if not selected_mpls:
            return
        for folder, mpls_no_ext in selected_mpls:
            bdmv_index = self._bdmv_index_for_table1_folder_norm(folder)
            self._sync_chapter_checkbox_sp_for_mpls(mpls_no_ext + '.mpls', bdmv_index)

    def _sync_end_chapter_min_constraints(self, labels: list[str]):
        if self._is_movie_mode():
            return
        if 'start_at_chapter' not in labels or 'end_at_chapter' not in labels:
            return
        start_col = labels.index('start_at_chapter')
        end_col = labels.index('end_at_chapter')
        bdmv_col = labels.index('bdmv_index')
        bdmv_to_mpls = self._bdmv_to_first_main_mpls_from_table1()
        for r in range(self.table2.rowCount()):
            s = self.table2.cellWidget(r, start_col)
            e = self.table2.cellWidget(r, end_col)
            if isinstance(s, QComboBox) and isinstance(e, QComboBox):
                start_v = int(s.currentData() or (s.currentIndex() + 1))
                self._apply_end_combo_min_constraint(e, start_v + 1)
                b_item = self.table2.item(r, bdmv_col)
                try:
                    bdmv_index = int(b_item.text().strip()) if b_item and b_item.text() else 0
                except Exception:
                    bdmv_index = 0
                mpls_no_ext = str(b_item.data(Qt.ItemDataRole.UserRole) or '').strip() if b_item else ''
                if self._is_movie_mode(bdmv_index):
                    continue
                if not mpls_no_ext:
                    mpls_no_ext = bdmv_to_mpls.get(bdmv_index, '')
                states = self._chapter_checkbox_states.get(mpls_no_ext + '.mpls', ())
                if False in states[start_v:]:
                    # A manual end may reach the gap, but cannot include excluded SP chapters.
                    limit = _checked_run_end(start_v, states)
                    for i in range(e.count()):
                        if e.itemData(i) > limit:
                            e.model().item(i).setEnabled(False)

    def on_chapter_combo(self, row: int, reason: str):
        if self.get_selected_function_id() not in (3, 4, 5) or not 0 <= row < self.table2.rowCount():
            return
        labels = ENCODE_LABELS if self.get_selected_function_id() == 4 else REMUX_LABELS
        if reason == 'start':
            start = self.table2.cellWidget(row, labels.index('start_at_chapter'))
            first = start.currentData()
            if first > start._prev_start_value:
                source = self.table2.item(row, labels.index('bdmv_index'))
                self._set_segment_states_for_range(source.data(Qt.ItemDataRole.UserRole),
                                                   start._prev_start_value, first - 1, False)
            start._prev_start_value = first
            self._sync_end_chapter_min_constraints(labels)
        self._pending_chapter_edit = (reason, row)
        if self.get_selected_function_id() == 5:
            self._chapter_combo_debounce.start()
        else:
            # Execute can capture the time cells as soon as the selector changes.
            self._run_chapter_combo_update()

    def _refresh_adjusted_outputs(self, labels, disc=None):
        """Time edits change output coverage, not the SP inventory or its media probes."""
        self._refresh_episode_output_names(labels)
        self._sync_main_track_selection(timing_only=True)
        if not getattr(self, "_sp_scan_in_progress", False):
            self._apply_table3_uncheck_rows_covered_by_table2(disc)
            self._recompute_sp_output_names(disc)

    def _sync_main_track_selection(self, *, timing_only=False):
        track_config = getattr(self, '_track_selection_config', None)
        if not isinstance(track_config, dict):
            track_config = {}
            self._track_selection_config = track_config
        for main_path in self._get_selected_main_mpls_paths():
            main_norm = os.path.normcase(os.path.abspath(main_path))
            info = self._whole_main_match_track_info_by_main.get(main_norm)
            if timing_only:
                loaded = self._loaded_playlist(main_path)
                if not loaded or not any(s.get('_mpls_incompatible_fields') for s in loaded.tracks):
                    continue
                if info:
                    alternates = [s for s in info['streams'] if s.get('_whole_main_alternate_track')]
                    info['streams'] = self._main_mpls_track_rows(main_path) + alternates
            visible_streams = list(info['streams']) if info else self._main_mpls_track_rows(main_path)
            visible_streams.sort(key=lambda row: int(row.get('pid') or 0))
            main_key = media_track_key('main', main_path)
            available_tracks = self._cache_available_track_ids(main_key, visible_streams)
            select_all_tracks = bool(
                getattr(self, 'select_all_tracks_checkbox', None)
                and self.select_all_tracks_checkbox.isChecked()
            )
            if not select_all_tracks and main_key in self._manual_main_tracks:
                selected = self._manual_main_tracks[main_key]
                track_config[main_key] = {
                    kind: [value for value in selected.get(kind, ()) if value in available]
                    for kind, available in available_tracks.items() if kind != 'enhancement'
                }
                continue
            if select_all_tracks:
                audio = list(available_tracks.get('audio') or [])
                subtitle = list(available_tracks.get('subtitle') or [])
            else:
                audio, subtitle = select_tracks(
                    visible_streams, self._app_config.disc_selection, self.table1.ocr_threshold,
                )
            track_config[main_key] = {
                'video': list(available_tracks.get('video') or []),
                'audio': list(audio),
                'subtitle': list(subtitle),
            }

    def refresh_sp_table(self, configuration: dict[int, dict[str, int | str]]):
        updates = self._build_sp_table(configuration)
        if self._bdmv_table_updates is not None:
            self._run_bdmv_table_updates(updates)
        else:
            for _ in updates:
                pass

    def _build_sp_table(self, configuration: dict[int, dict[str, int | str]]) -> Generator[None, None, None]:
        """Build table3, then start its single background scan.

        Main-playlist selection is read from table1, while episode association
        and output naming use the stable table2/configuration state. Existing
        visible row edits are preserved where their row identity still matches.
        No worker is started until all rows and widgets have been installed and
        sorting/selection state has been restored.

        Parsed menu and track data supply the first selection. The remaining
        media checks and dependent output names are finalized asynchronously by
        ``_start_sp_table_scan``. Task launch waits for the completed table.
        """
        function_id = self.get_selected_function_id()
        if function_id not in (3, 4):
            if hasattr(self, 'table3'):
                self.table3.setRowCount(0)
            return
        try:
            if self.table3.columnCount() != len(ENCODE_SP_LABELS):
                self.table3.setColumnCount(len(ENCODE_SP_LABELS))
                self._set_table_headers(self.table3, ENCODE_SP_LABELS)
            keep_sp_by_default = self._app_config.remux.keep_sp_by_default
            preserve_manual_selection = keep_sp_by_default or self._bdmv_load_dialog is None
            # Build selected-main map from table1 directly so SP rows can still be built
            # for discs with zero selected main MPLS (in that case, all playlist items are SP).
            selected_main_by_bdmv: dict[int, list[str]] = {}
            disc_root_by_bdmv: dict[int, str] = {}
            try:
                for r in range(self.table1.rowCount()):
                    bdmv_index = int(r + 1)
                    root_item = self.table1.item(r, 0)
                    root = root_item.text().strip() if root_item and root_item.text() else ''
                    if not root or root_item.checkState() != Qt.CheckState.Checked:
                        continue
                    disc_root_by_bdmv[bdmv_index] = root
                    info = self.table1.playlists(r)
                    if not isinstance(info, QTableWidget):
                        selected_main_by_bdmv[bdmv_index] = []
                        continue
                    selected_main_by_bdmv[bdmv_index] = selected_playlist_paths(info, root)
            except Exception:
                print_exc_terminal()

            # Keep compatibility when table1 is unavailable by falling back to configuration.
            if not disc_root_by_bdmv:
                for _, conf in (configuration or {}).items():
                    try:
                        bdmv_index = int(conf.get('bdmv_index') or 0)
                    except Exception:
                        bdmv_index = 0
                    folder = str(conf.get('folder') or '').strip()
                    if bdmv_index <= 0 or (not folder):
                        continue
                    disc_root_by_bdmv.setdefault(bdmv_index, folder)
                    selected_main_by_bdmv.setdefault(bdmv_index, [])
                    mpls_no_ext = str(conf.get('selected_mpls') or '').strip()
                    if mpls_no_ext:
                        p = os.path.normpath(mpls_no_ext + '.mpls')
                        if p not in selected_main_by_bdmv[bdmv_index]:
                            selected_main_by_bdmv[bdmv_index].append(p)

            entries: list[dict[str, object]] = []
            movie_mains = {index: paths for index, paths in selected_main_by_bdmv.items()
                           if paths and self._is_movie_mode(index)}
            whole_main_by_detail: dict[int, dict[str, list[str]]] = {}
            whole_main_track_info: dict[str, dict[str, object]] = {}
            if function_id in (3, 4):
                for bdmv_index, main_paths in selected_main_by_bdmv.items():
                    if bdmv_index in movie_mains:
                        continue
                    for main_path in main_paths:
                        try:
                            detail = self._m2ts_file_detail_from_mpls_path(main_path).strip()
                        except Exception:
                            detail = ''
                        if detail:
                            whole_main_by_detail.setdefault(bdmv_index, {}).setdefault(
                                detail, []
                            ).append(main_path)

            def _has_relation_collision(
                    signature: tuple[tuple[str, int], ...],
                    existing: list[tuple[tuple[str, int], ...]],
            ) -> bool:
                relations = set(signature)
                return bool(relations) and any(relations.intersection(other) for other in existing)

            def _register_whole_main_match_tracks(
                    main_path: str, alternate_chapter: Chapter, category: str) -> None:
                """Expose non-duplicate logical tracks from a full-timeline MPLS provider."""
                main_norm = os.path.normcase(os.path.abspath(main_path))
                info = whole_main_track_info.get(main_norm)
                if info is None:
                    info = {
                        'main_path': os.path.normpath(main_path),
                        'mpls_paths': [],
                        'streams': self._main_mpls_track_rows(main_path),
                    }
                    whole_main_track_info[main_norm] = info
                alternate_path = os.path.normpath(str(alternate_chapter.file_path))
                if alternate_path not in info['mpls_paths']:
                    info['mpls_paths'].append(alternate_path)
                signatures = [
                    signature for row in info['streams']
                    if (signature := BluraySubtitle._mpls_track_mapping_signature(row))
                ]
                excluded = (category in ('commentary', 'description')
                            and (not keep_sp_by_default or category not in self._app_config.disc_selection.sp_categories))
                for row in self._main_mpls_track_rows(alternate_chapter.file_path):
                    signature = BluraySubtitle._mpls_track_mapping_signature(row)
                    if _has_relation_collision(signature, signatures):
                        continue
                    # Keep every provider in the editor even when its category is disabled.
                    row['_whole_main_alternate_track'] = True
                    row['_sp_excluded'] = excluded
                    info['streams'].append(row)

            for bdmv_index in sorted(disc_root_by_bdmv.keys()):
                root = disc_root_by_bdmv.get(bdmv_index, '')
                if not root:
                    continue
                playlist_dir = os.path.normpath(os.path.join(root, 'BDMV', 'PLAYLIST'))
                selected_main_paths = list(dict.fromkeys(selected_main_by_bdmv.get(bdmv_index, [])))
                selected_main_paths = [x for x in selected_main_paths if disc_files.control_exists(x)]
                selected_main_basename_set = {os.path.basename(x) for x in selected_main_paths}
                info = self.table1.playlists(bdmv_index - 1)
                movie_mode = bdmv_index in movie_mains
                variant = getattr(info, 'episode_variant', None) if selected_main_paths and not movie_mode else None

                inventory = self._bdmv_inventory.get(os.path.normpath(root))
                if inventory is None:
                    try:
                        playlist_files = disc_files.playlist_names(playlist_dir)
                    except OSError:
                        print_exc_terminal()
                        playlist_files = []
                    playlists = ((name, None) for name in playlist_files)
                else:
                    playlists = ((os.path.basename(playlist.path), playlist) for playlist in inventory.playlists.values())

                # Build playlist rows and collect references in the same pass.
                all_mpls_m2ts: set[str] = set()
                for mpls_file, playlist in playlists:
                    yield
                    if not mpls_file.endswith('.mpls'):
                        continue
                    mpls_file_path = os.path.join(playlist_dir, mpls_file)
                    try:
                        if playlist is None:
                            ch, structure, _ = playlist_metadata(mpls_file_path)
                            if structure:
                                all_mpls_m2ts.update(mvc_files((structure,)))
                        else:
                            ch = playlist.chapter
                        m2ts_files = (list(playlist.stream_files) if playlist is not None else
                                      list(dict.fromkeys(f'{clip}.m2ts' for clip, _, _ in ch.in_out_time)))
                    except Exception:
                        continue
                    for bn in m2ts_files:
                        if bn:
                            all_mpls_m2ts.add(bn)
                    if ch.angle_count > 1:
                        all_mpls_m2ts.update(name + '.m2ts' for group in ch.sources for name, _ in group)
                        entries.extend(_alternate_angles(ch, bdmv_index, playlist.stream_timings if playlist else None))
                    if os.path.basename(mpls_file_path) in selected_main_basename_set:
                        continue
                    # Only trim when the other version is selected. A standalone playlist
                    # must remain available in full if the user deselects both mains.
                    if variant and mpls_file in (variant.alternate + '.mpls', variant.regular + '.mpls'):
                        nc = mpls_file == variant.alternate + '.mpls'
                        partner = variant.regular if nc else variant.alternate
                        if partner + '.mpls' in selected_main_basename_set:
                            selection = info.playlist_notes[mpls_file].variant_selection
                            for start, end in variant.selected_windows(ch, selection):
                                detail = BluraySubtitle.m2ts_file_detail_for_mpls_timeline_window(
                                    mpls_file_path, start / PTS_HZ, end / PTS_HZ, chapter=ch,
                                    stream_timings=playlist.stream_timings if playlist else None)
                                entries.append({
                                    'bdmv_index': bdmv_index, 'mpls_file': mpls_file,
                                    'm2ts_files': ch.timeline.m2ts_files(start, end), 'm2ts_file_detail': detail,
                                    'duration': (end - start) / PTS_HZ, 'category': 'variant',
                                    'variant': replace(variant, window=(start, end)),
                                    'custom_range': selection is not None,
                                    'default_reason': ('Selected chapters from the alternate playlist.'
                                                       if selection is not None else
                                                       'Only the alternate episode is included. Shared clips are excluded.'),
                                })
                            continue
                    dur = ch.get_total_time()
                    try:
                        dur_for_select = float(ch.get_total_time_no_repeat())
                    except Exception:
                        dur_for_select = float(dur)
                    if playlist is not None:
                        sp_detail_saved = playlist.detail
                    else:
                        try:
                            sp_detail_saved = self._sp_m2ts_detail_for_entry(
                                bdmv_index, os.path.basename(mpls_file_path), m2ts_files,
                            )
                        except Exception:
                            sp_detail_saved = ''
                    matching_whole_main_paths = whole_main_by_detail.get(
                        bdmv_index, {}
                    ).get(sp_detail_saved, []) if sp_detail_saved else []
                    note = getattr(info, 'playlist_notes', {}).get(mpls_file)
                    kind = M2TS.classify_tracks_type(playlist.tracks) if playlist else ''
                    startup = (0 < dur <= 60 and os.path.splitext(mpls_file)[0] in getattr(info, 'first_play', ())
                               and not (note and note.has_sp_metadata))
                    category = bonus_category(note, None, '', kind, variant=False, segment=False, startup=startup,
                                              threshold=self.table1.ocr_threshold)
                    exclusion = ''
                    if note and note.identical_to:
                        exclusion = 'An identical playlist is already listed.'
                    elif note and note.content == 'Combined program':
                        exclusion = 'Separate programs are available with compatible audio.'
                    elif len(matching_whole_main_paths) == 1:
                        # Only complete series matches extend the shared main track editor.
                        exclusion = 'Matches a complete main playlist. Additional tracks are handled in the main remux.'
                        try:
                            _register_whole_main_match_tracks(matching_whole_main_paths[0], ch, category)
                        except Exception:
                            print_exc_terminal()
                    entries.append({
                        'bdmv_index': bdmv_index,
                        'mpls_file': os.path.basename(mpls_file_path),
                        'angle': ch.angle,
                        'm2ts_files': m2ts_files,
                        'm2ts_file_detail': sp_detail_saved,
                        'duration': dur,
                        'effective_seconds': dur_for_select,
                        'exclusion': exclusion,
                        'category': category, 'note': note, 'kind': kind, 'startup': startup,
                    })

                # Add remaining m2ts not referenced by any playlist mpls.
                stream_folder = os.path.join(os.path.dirname(playlist_dir), 'STREAM')
                if inventory is not None:
                    standalone = inventory.standalone_streams.items()
                elif disc_files.isdir(stream_folder):
                    try:
                        standalone = (
                            (name, None) for name in sorted(disc_files.listdir(stream_folder))
                            if name.endswith('.m2ts') and name not in all_mpls_m2ts
                        )
                    except OSError:
                        standalone = ()
                else:
                    standalone = ()
                for sf, timing in standalone:
                    yield
                    m2ts_path = os.path.join(stream_folder, sf)
                    if timing is None:
                        clip_tracks = standalone_tracks(m2ts_path)
                        if clip_tracks is None:
                            continue
                        try:
                            size = disc_files.getsize(m2ts_path)
                        except OSError:
                            size = None
                        dur = 0.0
                        reason = 'No usable duration was found for this standalone M2TS.'
                        if size is None:
                            reason = 'The size of this standalone M2TS could not be read.'
                        elif size < SP_ORPHAN_M2TS_SKIP_DURATION_BYTES:
                            reason = 'This standalone M2TS is too small for duration-based selection.'
                        else:
                            try:
                                dur = BluraySubtitle._m2ts_duration_90k(m2ts_path) / 90000.0
                            except Exception:
                                pass
                        orphan_detail = self._sp_m2ts_detail_for_entry(bdmv_index, '', [sf])
                    else:
                        dur, orphan_detail, reason = timing.duration, timing.detail, timing.reason
                        clip_tracks = timing.tracks
                    kind = M2TS.classify_tracks_type(clip_tracks)
                    category = bonus_category(None, None, '', kind, variant=False, segment=False, startup=False,
                                              threshold=self.table1.ocr_threshold)
                    entries.append({
                        'bdmv_index': bdmv_index,
                        'mpls_file': '',
                        'm2ts_files': [sf],
                        'm2ts_file_detail': orphan_detail,
                        'duration': dur,
                        'clip_tracks': clip_tracks, 'category': category, 'm2ts_type': kind,
                        'default_reason': reason if not dur and category == 'unknown' else '',
                    })

            # Reset alternate providers when leaving series mode.
            self._whole_main_match_track_info_by_main = whole_main_track_info
            self._sync_main_track_selection()

            def _sp_entry_sort_key(e: dict[str, object]):
                return (
                    int(e.get('bdmv_index') or 0),
                    1 if not str(e.get('mpls_file') or '').strip() else 0,
                    str(e.get('mpls_file') or ''),
                    e.get('angle', 1), e.get('angle_part', -1),
                    ','.join([str(x) for x in (e.get('m2ts_files') or [])]),
                )

            entries = sorted(entries, key=_sp_entry_sort_key)

            had_rows = self.table3.rowCount() > 0
            old_current_row = self.table3.currentRow()
            old_current_col = self.table3.currentColumn()
            old_h_scroll = self.table3.horizontalScrollBar().value() if self.table3.horizontalScrollBar() else 0
            old_v_scroll = self.table3.verticalScrollBar().value() if self.table3.verticalScrollBar() else 0
            try:
                self._updating_sp_table = True
                # A disc's row number changes on reorder, but its source paths stay the same.
                row_cache: dict[tuple, dict[str, object]] = {}
                sel_col = ENCODE_SP_LABELS.index('select')
                bdmv_col = ENCODE_SP_LABELS.index('bdmv_index')
                mpls_col = ENCODE_SP_LABELS.index('mpls_file')
                m2ts_col = ENCODE_SP_LABELS.index('m2ts_file')
                det_col = ENCODE_SP_LABELS.index('m2ts_file_detail')
                type_col = ENCODE_SP_LABELS.index('m2ts_type')
                dur_col = ENCODE_SP_LABELS.index('duration')
                out_col = ENCODE_SP_LABELS.index('output_name')
                for r in range(self.table3.rowCount()):
                    sel_item = self.table3.item(r, sel_col)
                    out_item = self.table3.item(r, out_col)
                    if (not isinstance(sel_item, SpSelectionItem) or not sel_item.disc_root
                            or self._is_auto_chapter_segment_sp_item(out_item)):
                        continue
                    mpls_item = self.table3.item(r, mpls_col)
                    m2ts_item = self.table3.item(r, m2ts_col)
                    type_item = self.table3.item(r, type_col)
                    source_name = (mpls_item.text() if mpls_item else '') or (m2ts_item.text() if m2ts_item else '')
                    key = (sel_item.disc_root, source_name, getattr(out_item, 'variant', None),
                           getattr(out_item, 'angle', 1), getattr(out_item, 'angle_part', None))
                    if out_item and (edited := out_item.data(Qt.ItemDataRole.UserRole)) and edited.strip():
                        self.table1.sp_name_edits[key] = edited
                    content = getattr(out_item, 'content', None)
                    row_cache[key] = {
                        'manual_selection': (
                            sel_item.checkState() == Qt.CheckState.Checked
                            if sel_item.data(Qt.ItemDataRole.UserRole) == 'user' else None
                        ),
                        'output_text': output_name(out_item).strip() if out_item else '',
                        'special': out_item.data(Qt.ItemDataRole.UserRole + 2) if out_item else '',
                        'content': content if content and not content.missing else None,
                        'segment': out_item.data(Qt.ItemDataRole.UserRole + 3) if out_item else None,
                        'm2ts_type': type_item.text().strip() if type_item else '',
                    }

                play_col = ENCODE_SP_LABELS.index('play')
                self.table3.setRowCount(len(entries))
                for i, e in enumerate(entries):
                    bdmv_index = int(e.get('bdmv_index') or 0)
                    mpls_file = str(e.get('mpls_file') or '')
                    m2ts_files = [str(x) for x in (e.get('m2ts_files') or [])]
                    m2ts_text = ','.join(m2ts_files)
                    dur = float(e.get('duration') or 0.0)
                    sel_item = SpSelectionItem(
                        False, '',
                        disc_root=disc_root_by_bdmv[bdmv_index],
                        allow_default_selection=keep_sp_by_default,
                    )
                    sel_item.exclusion = e.get('exclusion', '')
                    sel_item.effective_seconds = e.get('effective_seconds')
                    sel_item.clip_tracks = e.get('clip_tracks')
                    key = (sel_item.disc_root, mpls_file or m2ts_text, e.get('variant'),
                           e.get('angle', 1), e.get('angle_part'))
                    previous = row_cache.get(key, {})
                    options = self._app_config.disc_selection
                    special = previous.get('special') if self._bdmv_load_dialog is None else ''
                    content = (previous.get('content') if self._bdmv_load_dialog is None
                               and options.recognize_sp_content else None)
                    category = e['category']
                    if (special or content and content.omit) and not e.get('variant') and 'angle_part' not in e:
                        category = bonus_category(
                            e.get('note'), content, special, e.get('kind') or e.get('m2ts_type'), variant=False,
                            segment=False, startup=e.get('startup'), threshold=self.table1.ocr_threshold,
                        )
                    sel_item.classify(category, options, dur)
                    if e.get('default_reason') and (sel_item.default_selected or not dur):
                        sel_item.default_reason = e['default_reason']
                    manual_selection = previous.get('manual_selection')
                    if preserve_manual_selection and isinstance(manual_selection, bool):
                        sel_item.apply_selection(manual_selection)
                    elif e.get('custom_range'):
                        sel_item.apply_selection(True)
                    # Name selected rows from the existing STN or PMT while the remaining
                    # checks are pending. Never reopen an MPLS just to fill the preview.
                    selected = sel_item.checkState() == Qt.CheckState.Checked
                    streams = sel_item.clip_tracks
                    if selected and mpls_file:
                        path = os.path.join(disc_root_by_bdmv[bdmv_index], 'BDMV', 'PLAYLIST', mpls_file)
                        playlist = self._loaded_playlist(path)
                        streams = playlist.tracks if playlist else None
                    if selected and streams and sel_item.category != 'igs' and not special:
                        available, chosen = sp_track_choices(streams, options, self.table1.ocr_threshold)
                        sel_item.track_choices = available, chosen
                        select_all = self.select_all_tracks_checkbox.isChecked()
                        if select_all:
                            chosen = available
                        has_audio = any(track['codec_type'] == 'audio' for track in streams)
                        if not has_output_tracks(has_audio, chosen, sel_item.category, options, select_all=select_all):
                            sel_item.set_default(False, 'No matching tracks under the current filters.')
                    self.table3.setItem(i, sel_col, sel_item)
                    self.table3.setItem(i, bdmv_col, QTableWidgetItem(str(bdmv_index)))
                    self.table3.setItem(i, mpls_col, QTableWidgetItem(mpls_file))
                    self.table3.setItem(i, m2ts_col, QTableWidgetItem(m2ts_text))
                    self.table3.setItem(
                        i, det_col, QTableWidgetItem(str(e.get('m2ts_file_detail') or '').strip()))
                    type_item = QTableWidgetItem(str(e.get('m2ts_type') or previous.get('m2ts_type') or ''))
                    if sel_item.clip_tracks:
                        type_item.setData(SP_STANDALONE_TRACKS_ROLE, sel_item.clip_tracks)
                    self.table3.setItem(i, type_col, type_item)
                    self.table3.setItem(i, dur_col, QTableWidgetItem(get_time_str(dur)))
                    out_item = SpOutputNameItem(str(previous.get('output_text') or ''))
                    out_item.angle = e.get('angle', 1)
                    if 'angle_part' in e:
                        out_item.angle_part = e['angle_part']
                        out_item.setData(SP_CHAPTER_WINDOW_ROLE, e['angle_window'])
                    if e.get('variant'):
                        out_item.variant = e['variant']
                        out_item.setData(SP_CHAPTER_WINDOW_ROLE, out_item.variant.window)
                    out_item.setData(Qt.ItemDataRole.UserRole, self.table1.sp_name_edits.pop(key, None))
                    out_item.content = content
                    out_item.setData(Qt.ItemDataRole.UserRole + 2, special)
                    out_item.setData(Qt.ItemDataRole.UserRole + 3, previous.get('segment'))
                    self.table3.setItem(i, out_col, out_item)
                    tracks_col = ENCODE_SP_LABELS.index('tracks')
                    self.table3.setItem(i, tracks_col, None)
                    btn_tracks = QToolButton(self.table3)
                    btn_tracks.setText(self.t('edit tracks'))
                    btn_tracks.clicked.connect(partial(self.on_edit_tracks_from_sp_table, -1))
                    self.table3.setCellWidget(i, tracks_col, btn_tracks)
                    self.table3.removeCellWidget(i, play_col)
                    for key in ('vpy_path', 'edit_vpy', 'preview_script'):
                        column = ENCODE_SP_LABELS.index(key)
                        self.table3.setItem(i, column, None)
                        self.table3.removeCellWidget(i, column)
                    self.ensure_encode_row_widgets(i, self.table3)
                    yield
                try:
                    self._sync_chapter_checkbox_sp_rows_all_volumes(configuration)
                except Exception:
                    print_exc_terminal()
                self._apply_table3_uncheck_rows_covered_by_table2()
                yield from self._build_sp_output_names()
                if self._is_movie_mode():
                    try:
                        self._set_m2ts_file_detail_columns_visible(True)
                    except Exception:
                        pass
                self._resize_table_columns_for_language(self.table3)
                try:
                    self._reset_table3_column_layout()
                except Exception:
                    pass
                try:
                    if 0 <= old_current_row < self.table3.rowCount() and 0 <= old_current_col < self.table3.columnCount():
                        self.table3.setCurrentCell(old_current_row, old_current_col)
                    else:
                        self.table3.clearSelection()
                    if self.table3.horizontalScrollBar():
                        self.table3.horizontalScrollBar().setValue(old_h_scroll)
                    if self.table3.verticalScrollBar():
                        self.table3.verticalScrollBar().setValue(old_v_scroll)
                except Exception:
                    pass
            finally:
                self._updating_sp_table = False
            if not had_rows:
                self._scroll_table_to_primary_column(self.table3)
            # Start the worker only after row indexes and track keys are stable.
            self._start_sp_table_scan()
        except Exception:
            if self._bdmv_table_updates is not None:
                raise
            print_exc_terminal()
            self.table3.setRowCount(0)
