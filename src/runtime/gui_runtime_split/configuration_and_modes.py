"""Target module for configuration and mode-related GUI methods."""
import copy
import math
import os
import traceback
from collections.abc import Generator
from typing import Optional

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import QAbstractItemView, QComboBox, QTableWidgetItem

from src.bdmv.chapter import Chapter
from src.core import ENCODE_LABELS, ENCODE_SP_LABELS, REMUX_LABELS, \
    DEFAULT_APPROX_EPISODE_DURATION_SECONDS, CURRENT_UI_LANGUAGE, EPISODE_LABELS, BDMV_LABELS
from src.core import disc_files
from src.core.episode_files import match_files
from src.exports.utils import print_exc_terminal
from src.runtime.gui_runtime_classes.episode_subtitle import EpisodeSubtitleEdit
from src.runtime.gui_runtime_classes.media_names import disc_track_names
from src.runtime.gui_runtime_classes.sp_table_items import DiscOutputNameItem
from src.runtime.gui_runtime_classes.disc_file_rows import MainOutput, bind_disc_files, episode_numbers
from src.runtime.sp import SpEntry
from .gui_base import BluraySubtitleGuiBase


def _playlist_key(path):
    return os.path.normcase(os.path.normpath(str(path or '').strip()))


def _episodes_in_playlist_order(configuration, selected_mpls):
    """Keep chapter order within each playlist and follow the visible disc and playlist sequence."""
    order = {_playlist_key(path): i for i, (_, path) in enumerate(selected_mpls)}
    rows = sorted(configuration, key=int)
    rows.sort(key=lambda key: order.get(_playlist_key(configuration[key].get('selected_mpls')), len(order)))
    return {i: configuration[key] for i, key in enumerate(rows)}


class ConfigurationModesMixin(BluraySubtitleGuiBase):
    def _update_3d_controls(self, *, reset: bool = False) -> None:
        function = self.get_selected_function_id()
        direct = function == 3 and not self.demux_radio.isChecked() and not self.mux_files_radio.isChecked()
        mvc = False
        if not reset and (direct or function == 4):
            if function == 4 and self._encode_input_mode == 'remux':
                mvc = self.table2.rowCount() > 0 and any(file.has_mvc for file in self._matroska_inputs.values())
            elif self._bdmv_source_state_path:
                mvc = any(getattr(self.table1.disc_type(row), 'mvc_playlists', ())
                          for row in range(self.table1.rowCount()))
        self.preserve_mvc_checkbox.setVisible(direct and mvc)
        self.stereo_label.setVisible(function == 4 and mvc)
        self.stereo_combo.setVisible(function == 4 and mvc)

    def _apply_remux_mode(self, *, switched: bool = False):
        active = self.get_selected_function_id() == 3
        mux = self.mux_files_radio.isChecked()
        for table in (self.table2, self.table3):
            table.setProperty('demuxOutputs', active and self.demux_radio.isChecked())
            table.viewport().update()
        from src.runtime.gui_runtime_classes.edition_selection import enabled
        self.editions_button.setVisible(enabled(self))
        self.remux_mode_row.setVisible(active)
        self.video_container_row.setVisible(
            self.get_selected_function_id() == 4 or (active and not (mux or self.demux_radio.isChecked())))
        if active:
            self.disc_tasks.setVisible(not mux)
        loose = self.get_selected_function_id() == 4 and self._encode_input_mode == 'demux'
        tracks = (active and mux) or loose
        self.track_file_panel.setVisible(tracks)
        self.bdmv_path_row.setVisible(not tracks)
        if tracks:
            self.track_file_panel.retranslate()
        if not active:
            return
        if switched and self._sp_scan_pending_function_id == 3:
            # A queued click belongs to the previous operation.
            self._sp_scan_pending_function_id = None
            self._reset_exe_button()
        demux = self.demux_radio.isChecked()
        self.export_chapters_checkbox.setVisible(demux)
        self._update_3d_controls()
        for widget in (self.episode_length_row, self.select_all_tracks_row,
                       self.label1_container, self.label2_container):
            widget.setVisible(not mux)
        if switched and not mux:
            if self._bdmv_source_state_path is None and self.bdmv_folder_path.text().strip():
                self.on_bdmv_folder_path_change()
            elif (self.table2.rowCount() or self.table3.rowCount()) and not getattr(self, '_sp_scan_thread', None):
                self._recompute_sp_output_names()
        if switched:
            self._sync_output_folder()
            if not mux:
                self.disc_tasks.update_remux_outputs()
            self._refresh_table_descriptions()
        if getattr(self, '_current_cancel_event', None) is None:
            self._exe_button_default_text = self.t('Start muxing' if mux else 'Start Demux' if demux else 'Start Remux')
            self.exe_button.setText(self._exe_button_default_text)

    def _apply_encode_input_mode_ui(self):
        if getattr(self, '_language_updating', False):
            return
        self._update_3d_controls(reset=self._encode_input_mode != 'bdmv' or not self._bdmv_source_state_path)
        allow_iso = self.get_selected_function_id() in (1, 2, 3, 4, 5)
        self.bdmv_folder_path.directory = None if allow_iso else True
        self.bdmv_folder_path.setPlaceholderText(self.t(
            'Drop a disc folder, PLAYLIST or ISO here' if self.get_selected_function_id() in (1, 2)
            else 'Drop a folder or ISO here' if allow_iso else 'Drop a folder here'))
        if hasattr(self, 'iso_button'):
            self.iso_button.setVisible(allow_iso)
        if self.get_selected_function_id() != 4:
            try:
                if hasattr(self, 'bdmv_path_label') and self.bdmv_path_label:
                    self.bdmv_path_label.setText(
                        self.t('BDMV, PLAYLIST or ISO') if self.get_selected_function_id() in (1, 2)
                        else self.t('BDMV folder or ISO')
                    )
                if hasattr(self, 'remux_path_box') and self.remux_path_box:
                    self.remux_path_box.setVisible(False)
                if hasattr(self, 'bluray_path_box') and self.bluray_path_box:
                    self.bluray_path_box.setVisible(True)
                if hasattr(self, 'table1') and self.table1:
                    self.table1.setVisible(True)
                if hasattr(self, 'label1_container') and self.label1_container:
                    self.label1_container.setVisible(self.get_selected_function_id() != 5)
                if hasattr(self, 'auto_trim_checkbox') and self.auto_trim_checkbox:
                    self.auto_trim_checkbox.setVisible(self.get_selected_function_id() in (3, 5))
                if hasattr(self, 'mux_dolby_vision_checkbox') and self.mux_dolby_vision_checkbox:
                    self.mux_dolby_vision_checkbox.setVisible(self.get_selected_function_id() == 3)
                if hasattr(self, 'remux_flac_checkbox') and self.remux_flac_checkbox:
                    self.remux_flac_checkbox.setVisible(self.get_selected_function_id() == 3)
            except Exception:
                pass
            return

        demux = self._encode_input_mode == 'demux'
        files = self._encode_input_mode != 'bdmv'
        self._apply_remux_mode()
        try:
            self.label1.setText(self.t("Select folder"))
        except Exception:
            pass

        try:
            if hasattr(self, 'bluray_path_box') and self.bluray_path_box:
                self.bluray_path_box.setVisible(not files)
            if hasattr(self, 'remux_path_box') and self.remux_path_box:
                self.remux_path_box.setVisible(files and not demux)
            if hasattr(self, 'bdmv_path_label') and self.bdmv_path_label:
                self.bdmv_path_label.setText(
                    self.t('Select the remux folder') if files else self.t('BDMV folder or ISO')
                )
            if hasattr(self, 'table1') and self.table1:
                self.table1.setVisible(not files)
            if hasattr(self, 'label1_container') and self.label1_container:
                self.label1_container.setVisible(not files)
            if hasattr(self, 'select_all_tracks_row') and self.select_all_tracks_row:
                self.select_all_tracks_row.setVisible(not demux)
            if hasattr(self, 'auto_trim_checkbox') and self.auto_trim_checkbox:
                self.auto_trim_checkbox.setVisible(not files)
            if hasattr(self, 'mux_dolby_vision_checkbox') and self.mux_dolby_vision_checkbox:
                self.mux_dolby_vision_checkbox.setVisible(not files)
            if hasattr(self, 'remux_flac_checkbox') and self.remux_flac_checkbox:
                self.remux_flac_checkbox.setVisible(False)
        except Exception:
            pass
        self.episode_length_row.setVisible(not files)
        self.table3_section.setVisible(not files)
        self._cancel_matroska_scan()

        if files:
            if self._bdmv_load_pending:
                self.on_bdmv_folder_path_change()
            self._bdmv_source_state_path = None
            self._retire_sp_table_scan()
            self.table2.setRowCount(0)
            self.table3.setRowCount(0)
            labels = self._table2_labels_for_current_mode()
            self.table2.setColumnCount(len(labels))
            for column in range(self.table2.columnCount()):
                self.table2.showColumn(column)
            self._set_table_headers(self.table2, labels)
            self._set_table2_default_column_order()
            self._update_language_combo_enabled_state()
            if demux:
                self.track_file_panel.update_outputs()
            else:
                self._populate_encode_from_remux_folder()
        else:
            # BDMV vs remux use different column counts and semantics (ENCODE_LABELS has bdmv/chapter/m2ts;
            # ENCODE_REMUX has output/vpy earlier + mkv track buttons). If we only resize columns, old
            # QTableWidgetItem / cellWidget stay at the same (row,col) and appear under wrong headers.
            self.table2.setColumnCount(len(ENCODE_LABELS))
            for c in range(self.table2.columnCount()):
                self.table2.setColumnHidden(c, False)
            self._set_table_headers(self.table2, ENCODE_LABELS)
            self.table3.setColumnCount(len(ENCODE_SP_LABELS))
            self._set_table_headers(self.table3, ENCODE_SP_LABELS)
            self.table2.setRowCount(0)
            self.table3.setRowCount(0)
            self._set_table2_default_column_order()
            self._update_language_combo_enabled_state()
            try:
                cfg = getattr(self, '_last_configuration_34', None)
                if self._bdmv_source_state_path is None:
                    self.on_bdmv_folder_path_change()
                elif isinstance(cfg, dict) and cfg:
                    self.on_configuration(cfg, update_sp_table=True)
                else:
                    self._full_refresh_remux_encode_tables_for_mode()
            except Exception:
                print_exc_terminal()
            try:
                self._resize_table_columns_for_language(self.table2)
                if self._is_movie_mode():
                    self._finalize_movie_mode_table2_layout(ENCODE_LABELS)
                else:
                    self._scroll_table_to_primary_column(self.table2)
                self._resize_table_columns_for_language(self.table3)
                self._scroll_table_to_primary_column(self.table3)
            except Exception:
                pass

        self._refresh_table_descriptions()

    def _apply_episode_mode_to_table2(self, root: str):
        function = self.get_selected_function_id()
        if function == 5:
            self.diy_page.author.update_mode()
        elif function != 4 or self._encode_input_mode == 'bdmv':
            self._resync_episode_tables_from_main_mpls_selection(changed_disc=root)

    def _collect_config_inputs(self, *, include_rows: bool = True) -> dict[str, object]:
        function = self.get_selected_function_id()
        labels = EPISODE_LABELS if function in (1, 2) else (ENCODE_LABELS if function == 4 else REMUX_LABELS)
        selected_mpls = (self.diy_page.author.selected_playlists() if function == 5
                         else self.get_selected_mpls_no_ext())
        start_values, end_values, row_bdmv, row_mpls = {}, {}, {}, {}
        for row in range(self.table2.rowCount() if include_rows else 0):
            source = self.table2.item(row, labels.index('bdmv_index'))
            start = self.table2.cellWidget(row, labels.index('start_at_chapter'))
            end = self.table2.cellWidget(row, labels.index('end_at_chapter'))
            if source is None or start is None or end is None:
                raise ValueError(self.t('Invalid task configuration in row {row}').format(row=row + 1))
            row_bdmv[row] = int(source.text())
            row_mpls[row] = source.data(Qt.ItemDataRole.UserRole)
            start_values[row] = start.currentData()
            end_values[row] = end.currentData()
        nodes = {path: self._chapter_node_data(path) for _, path in selected_mpls}
        segment_states: dict[str, list[bool]] = {}
        for mpls_no_ext, node in nodes.items():
            mpls_path = mpls_no_ext + '.mpls'
            rows = node['rows']
            saved = list(self._chapter_checkbox_states.get(mpls_path, []))
            if len(saved) < rows:
                saved += [True] * (rows - len(saved))
            segment_states[mpls_no_ext] = saved[:rows]
        return {
            'approx_episode_seconds': self._get_approx_episode_duration_seconds(),
            'selected_mpls': selected_mpls,
            'row_bdmv': row_bdmv,
            'row_mpls': row_mpls,
            'start': start_values,
            'end': end_values,
            'segments': segment_states,
            'nodes': nodes,
        }

    def _on_auto_trim_toggled(self, _checked: bool = False) -> None:
        if self.get_selected_function_id() == 5:
            self.diy_page.author.refresh_intervals()
            return
        labels = self._table2_labels_for_current_mode()
        if labels and 'adjust_time' in labels and self._last_configuration_34:
            # Update the visible ranges without regrouping episodes or resetting chapter edits.
            self._refresh_table2_m2ts_duration_from_widgets(labels)
            self._refresh_adjusted_outputs(labels)

    def _movie_playlists(self, selected_mpls) -> frozenset[str]:
        return frozenset(path for folder, path in selected_mpls
                         if self._is_movie_mode(self._bdmv_index_for_table1_folder_norm(folder)))

    def _split_disc_outputs(self, selected_mpls):
        """A film has exactly one editable window per selected cut, with no episode expansion."""
        episodes, movies = [], []
        for folder, path in selected_mpls:
            index = self._bdmv_index_for_table1_folder_norm(folder)
            if not self._is_movie_mode(index):
                episodes.append((folder, path))
                continue
            info = self.table1.playlists(index - 1)
            first, after = info.movie_ranges[path]
            movies.append(dict(folder=folder, selected_mpls=path, bdmv_index=index, movie=True,
                               chapter_index=first, start_at_chapter=first, end_at_chapter=after,
                               disc_output_name=self.table1.disc_type(index - 1).title))
        return episodes, movies

    def _bind_disc_files(self):
        if self.get_selected_function_id() in (1, 2):
            bind_disc_files(self)

    def _disc_episode_configuration(self, inputs=None, *, rebuild=None, edit=None):
        """Keep unaffected ranges and split only the checked remainder of each playlist."""
        if inputs is None:
            inputs = self._collect_config_inputs(include_rows=False)
        selected = inputs['selected_mpls']
        series, movies = self._split_disc_outputs(selected)
        manual = inputs['approx_episode_seconds']
        if rebuild is None:
            rebuild = set(inputs['segments'])
        plans = self.table1.episode_plans(series) if manual is None and (rebuild or edit) else {}
        existing = {}
        for row, path in inputs['row_mpls'].items():
            existing.setdefault(path, []).append(row)
        rows = {}
        for folder, path in series:
            index = self._bdmv_index_for_table1_folder_norm(folder)
            title = self.table1.disc_type(index - 1).title
            node = inputs['nodes'][path]
            checked = inputs['segments'][path]
            ranges = []
            resume = 1 if path in rebuild else None
            if resume is None:
                for row in existing.get(path, ()):
                    first, after = inputs['start'][row], inputs['end'][row]
                    if edit and row == edit[1]:
                        # A start edit replaces the current episode. An end edit keeps it.
                        if edit[0] == 'start':
                            resume = first
                        else:
                            ranges.append((first, after))
                            resume = after
                        break
                    ranges.append((first, after))

            if resume is not None:
                plan = plans.get(path)
                seconds = plan.seconds if plan else (manual or DEFAULT_APPROX_EPISODE_DURATION_SECONDS)
                starts = plan.starts if plan else ()
                first = resume
                while first <= len(checked):
                    if not checked[first - 1]:
                        first += 1
                        continue
                    after = self._closest_endpoint(first, seconds, node['offsets'], node['m2ts'], checked, starts)
                    ranges.append((first, after))
                    first = after

            for first, after in ranges:
                rows[len(rows)] = dict(
                    folder=folder, selected_mpls=path, bdmv_index=index, chapter_index=first,
                    start_at_chapter=first, end_at_chapter=after, disc_output_name=title,
                )
        rows.update(enumerate(movies, len(rows)))
        return _episodes_in_playlist_order(rows, selected)

    def _generate_configuration_from_ui_inputs(self) -> dict[int, dict[str, int | str]]:
        busy = self._begin_delayed_busy(self.t('Regenerating configuration...'))
        try:
            inputs = self._collect_config_inputs()
            previous = self._last_config_inputs
            edit = self._pending_chapter_edit
            self._pending_chapter_edit = None
            self._last_config_inputs = inputs
            # A later start also unchecks the skipped chapters. Keep the explicit edit in that case.
            if edit:
                rebuild = set()
            elif inputs['approx_episode_seconds'] != previous.get('approx_episode_seconds'):
                rebuild = set(inputs['segments'])
            else:
                before = previous.get('segments', {})
                rebuild = {path for path, states in inputs['segments'].items() if states != before.get(path)}
            return self._disc_episode_configuration(inputs, rebuild=rebuild, edit=edit)
        finally:
            self._end_delayed_busy(busy)

    def _configuration_for_service_run(self) -> dict[int, dict[str, int | str]]:
        """Capture the current visible task without rebuilding any GUI table.

        Table1, table2, and table3 have already been refreshed before the Execute
        button becomes useful. Calling ``on_configuration`` or a movie/series
        refresh here would rebuild table3 and start a new SP scan after ``main``
        has passed its readiness gate. The returned copy is therefore created
        only from the configuration represented by the current visible controls.
        """
        configuration = self._generate_configuration_from_ui_inputs()
        if not isinstance(configuration, dict) or not configuration:
            raise ValueError(self.t('Task configuration is empty'))
        configuration = copy.deepcopy(configuration)
        labels = self._table2_labels_for_current_mode()
        if labels and 'm2ts_file_detail' in labels:
            if len(configuration) != self.table2.rowCount():
                row = min(len(configuration), self.table2.rowCount()) + 1
                raise ValueError(self.t('Invalid task configuration in row {row}').format(row=row))
            detail_col = labels.index('m2ts_file_detail')
            # Keep original row keys so a gap never shifts subtitles, cuts or per-row encoders.
            for table_row in range(self.table2.rowCount()):
                selection = self.table2.item(table_row, labels.index('select'))
                if selection is None or table_row not in configuration:
                    raise ValueError(self.t('Invalid task configuration in row {row}').format(row=table_row + 1))
                if selection.checkState() != Qt.CheckState.Checked:
                    del configuration[table_row]
                    continue
                detail_item = self.table2.item(table_row, detail_col)
                configuration[table_row]['m2ts_file_detail'] = (
                    detail_item.text().strip()
                    if detail_item and detail_item.text()
                    else ''
                )
                if 'adjust_time' in labels:
                    interval = detail_item.data(Qt.ItemDataRole.UserRole) if detail_item else None
                    if not interval or interval[0] >= interval[1]:
                        raise ValueError(self.t('Invalid or overlapping time range in row {row}').format(row=table_row + 1))
                    row = configuration[table_row]
                    row['cut_start_pts'], row['cut_end_pts'] = interval
                    row['angle'] = getattr(detail_item, 'angle', 1)
        return configuration

    def _capture_main_outputs(
            self, sp_entries: tuple[SpEntry, ...], *, demux: bool = False,
    ) -> tuple[list[MainOutput], tuple[tuple[str, str], ...]]:
        configuration = self._configuration_for_service_run() if self.table2.rowCount() else {}
        if not configuration:
            if not any(entry.selected for entry in sp_entries):
                raise ValueError(self.t('Select at least one main output or bonus feature (SP).'))
            return [], ()
        names = self._get_episode_output_names_from_table2()
        languages = self._get_episode_subtitle_languages_from_table2()
        sub_col = self._table2_labels_for_current_mode().index('sub_path')
        outputs = []
        for row, entry in configuration.items():
            subtitle = self.table2.item(row, sub_col)
            outputs.append(MainOutput(row, entry, names[row], subtitle.text().strip() if subtitle else '', languages[row]))
        playlists = tuple(dict.fromkeys(
            (str(entry['folder']), str(entry['selected_mpls'])) for entry in configuration.values()
        ))
        for _, playlist in playlists:
            path = playlist + '.mpls'
            if not disc_files.control_exists(path):
                raise FileNotFoundError(self.t('Selected main playlist does not exist: {path}').format(path=path))
        if not demux:
            self._validate_main_audio(playlists)
        return outputs, playlists

    def _capture_media_options(self, playlists: tuple[tuple[str, str], ...] | None) -> dict[str, object]:
        """None denotes file input. An empty playlist tuple can still have selected SP rows."""
        remux = self._app_config.remux
        options = dict(
            compress_pgs=remux.compress_pgs,
            save_disc_error_log=remux.save_disc_error_log,
            allow_partial_missing_non_video_tracks=remux.allow_partial_missing_non_video_tracks,
            track_formats=self.table1.filenames,
        )
        if playlists is not None:
            from src.runtime.gui_runtime_classes.edition_selection import capture
            options.update(
                editions=capture(self),
                selected_mpls=playlists,
                movie_mode=self._is_movie_mode(),
                chapter_titles=self.table1.chapter_titles(),
                disc_covers=self.table1.disc_covers(playlists),
                disc_errors=self.table1.disc_errors() if remux.save_disc_error_log else (),
                track_names=disc_track_names(self),
                main_alternate_mpls={
                    path: tuple(info['mpls_paths']) for path, info in self._whole_main_match_track_info_by_main.items()
                },
            )
        return options

    def _get_approx_episode_duration_seconds(self) -> float | None:
        """None selects authored episode boundaries, including unusually long episodes."""
        combo = getattr(self, 'approx_episode_minutes_combo', None)
        if not isinstance(combo, QComboBox):
            return None
        try:
            seconds = float(combo.currentText().strip()) * 60
        except ValueError:
            return None
        return seconds if math.isfinite(seconds) and seconds > 0 else None

    def _is_movie_mode(self, bdmv_index: int = 0) -> bool:
        table = getattr(self, 'table1', None)
        if table is None:
            return False
        if bdmv_index:
            return getattr(table.disc_type(bdmv_index - 1), 'output_kind', None) == 'movie'
        kinds = {source.kind for row in range(table.rowCount())
                 if (source := table.disc_type(row)) is not None and source.has_main
                 and table.item(row, 0).checkState() == Qt.CheckState.Checked}
        return kinds == {'movie'}

    def _full_refresh_remux_encode_tables_for_mode(self) -> None:
        for _ in self._build_remux_encode_tables_for_mode():
            pass

    def _build_remux_encode_tables_for_mode(self) -> Generator[None, None, None]:
        """Build the episode rows once and start the SP scan after their widgets are ready."""
        if self.get_selected_function_id() not in (3, 4):
            return
        if not self.bdmv_folder_path.text().strip() or self.table1.rowCount() == 0:
            return
        try:
            yield from self._apply_configuration(self._disc_episode_configuration())
        except Exception:
            if self._bdmv_table_updates is not None:
                raise
            print_exc_terminal()

    def _rebuild_configuration_for_function_34(self):
        combo = self.approx_episode_minutes_combo
        if self._get_approx_episode_duration_seconds() is None and combo.currentText() != combo.itemText(0):
            invalid = bool(combo.currentText().strip())
            combo.setCurrentText(combo.itemText(0))
            if invalid:
                self._show_error_dialog(self.t('Choose Auto-detect or enter a positive episode length in minutes.'))
        if self.get_selected_function_id() == 5:
            self.diy_page.author.update_mode()
            return
        if self.get_selected_function_id() in (1, 2):
            self._bind_disc_files()
            return
        if self.get_selected_function_id() not in (3, 4):
            return
        if not self.bdmv_folder_path.text().strip():
            return
        if self.table1.rowCount() == 0:
            return
        try:
            if self.table2.rowCount() > 0:
                self.on_configuration(self._generate_configuration_from_ui_inputs())
            else:
                self._full_refresh_remux_encode_tables_for_mode()
        except Exception:
            print_exc_terminal()

    def on_configuration(self, configuration: dict[int, dict[str, int | str]], update_sp_table: bool = True):
        for _ in self._apply_configuration(configuration, update_sp_table):
            pass

    def _apply_configuration(
            self, configuration: dict[int, dict[str, int | str]], update_sp_table: bool = True,
    ) -> Generator[None, None, None]:
        """Refresh SP only after the episode rows and their final time windows are ready."""
        busy: Optional[dict[str, object]] = None
        try:
            function_id = self.get_selected_function_id()
            if function_id in (3, 4):
                if bool(update_sp_table):
                    busy = self._begin_delayed_busy(self.t('Updating table rows...'))
                selected_mpls = self.get_selected_mpls_no_ext()
                configuration = _episodes_in_playlist_order(configuration, selected_mpls)
                self._last_configuration_34 = configuration
                if not configuration:
                    self.table2.setRowCount(0)
                    self._last_config_inputs = self._collect_config_inputs()
                    if update_sp_table:
                        self.refresh_sp_table()
                    return
                chapter_cache: dict[str, Chapter] = {}

                def _chapter_cached(mpls_no_ext: str) -> Chapter:
                    key = str(mpls_no_ext or '').strip()
                    if key in chapter_cache:
                        return chapter_cache[key]
                    path = key + '.mpls'
                    playlist = self._loaded_playlist(path)
                    ch_obj = playlist.chapter if playlist is not None else Chapter(path)
                    chapter_cache[key] = ch_obj
                    return ch_obj

                labels = ENCODE_LABELS if function_id == 4 else REMUX_LABELS
                bdmv_col = labels.index('bdmv_index')
                language_col = labels.index('language')
                output_col = labels.index('output_name')
                old_keys = []
                for row in range(self.table2.rowCount()):
                    item = self.table2.item(row, output_col)
                    old_keys.append(getattr(item, 'episode_key', None))
                    self.table1.remember_episode_name(item)
                self.table2.setRowCount(len(configuration))
                for row_index, con in configuration.items():
                    if int(row_index) % 2 == 0:
                        self._tick_delayed_busy(busy, self.t('Updating table rows...'))
                    bdmv_item = QTableWidgetItem(str(con['bdmv_index']))
                    bdmv_item.setData(Qt.ItemDataRole.UserRole, str(con.get('selected_mpls') or ''))
                    self.table2.setItem(row_index, bdmv_col, bdmv_item)
                    chapter = _chapter_cached(str(con['selected_mpls']))
                    j1 = con['start_at_chapter']
                    j2 = con['end_at_chapter']
                    self._set_output_chapter_widgets(row_index, labels, chapter, j1, j2)

                    prev_lang_widget = self.table2.cellWidget(row_index, language_col)
                    prev_lang = ''
                    prev_auto_lang = ''
                    if isinstance(prev_lang_widget, QComboBox):
                        prev_lang = prev_lang_widget.currentText().strip()
                        prev_auto_lang = str(getattr(prev_lang_widget, '_auto_lang', 'chi') or 'chi')
                    auto_lang = 'eng' if getattr(self, '_language_code', CURRENT_UI_LANGUAGE) != 'zh' else 'chi'
                    if prev_lang and prev_lang != prev_auto_lang:
                        final_lang = prev_lang
                    else:
                        final_lang = auto_lang
                    lang_combo = self.create_language_combo(final_lang)
                    lang_combo._auto_lang = auto_lang
                    self.table2.setItem(row_index, language_col, None)
                    self.table2.setCellWidget(row_index, language_col, lang_combo)
                    yield
                self._sync_end_chapter_min_constraints(labels)
                self._apply_start_chapter_constraints(labels)
                yield
                yield from self._build_table2_m2ts_duration_from_widgets(labels)

                # Only the resolved output window knows which menu chapters survive trimming.
                menu_names = {}
                auto_output_name_map = self._build_episode_output_name_map(
                    configuration, menu_names, detail_column=labels.index('m2ts_file_detail'))
                sub_col = labels.index('sub_path')
                subtitles = self._episode_folder_subtitles
                if subtitles:
                    positions = match_files(subtitles, episode_numbers(self, list(configuration.values())))
                    bound = [''] * len(configuration)
                    for path, position in zip(subtitles, positions):
                        if position is not None:
                            bound[position] = path
                    subtitles = bound
                keys = [
                    (_playlist_key(con['selected_mpls']), 0 if con.get('movie') else
                     self.table2.cellWidget(row, labels.index('start_at_chapter')).currentData())
                    for row, con in configuration.items()
                ]
                # Keep an edited boundary with its row. On splits or merges prefer exact chapter matches.
                edits = self._episode_subtitle_edits
                unchecked = self.table1.unchecked_outputs
                if (edits or unchecked) and len(keys) == len(old_keys):
                    added, removed = set(keys) - set(old_keys), set(old_keys) - set(keys)
                    for old, new in zip(old_keys, keys):
                        if not old or old not in removed or new not in added or old[0] != new[0]:
                            continue
                        if old in edits and new not in edits:
                            edits[new] = edits.pop(old)
                        if old in unchecked:
                            unchecked.remove(old)
                            unchecked.add(new)
                for row_index, key in enumerate(keys):
                    selection = QTableWidgetItem()
                    selection.episode_key = key
                    selection.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                                       | Qt.ItemFlag.ItemIsUserCheckable)
                    selection.setCheckState(Qt.CheckState.Unchecked if key in unchecked else Qt.CheckState.Checked)
                    with QSignalBlocker(self.table2):
                        self.table2.setItem(row_index, labels.index('select'), selection)
                    auto_name = auto_output_name_map[row_index]
                    matched = subtitles[row_index] if row_index < len(subtitles) else ''
                    editor = EpisodeSubtitleEdit(self, key, row_index, sub_col,
                                                 self.table2.cellWidget(row_index, language_col), matched)
                    self.table2.setCellWidget(row_index, sub_col, editor)
                    final_text = self.table1.episode_name_edits.pop(key, auto_name)
                    new_item = DiscOutputNameItem(final_text)
                    new_item.episode_key = key
                    new_item.menu_filename = menu_names[row_index]
                    new_item.menu_preview = new_item.menu_filename.preview
                    new_item.setData(Qt.ItemDataRole.UserRole, auto_name)
                    self.table2.setItem(row_index, output_col, new_item, editable=True)
                    self.ensure_encode_row_widgets(row_index)
                    self._set_episode_play_button(row_index, labels)
                    yield
                self._resize_table_columns_for_language(self.table2)
                self._update_language_combo_enabled_state()
                if self._is_movie_mode():
                    self._finalize_movie_mode_table2_layout(labels)
                else:
                    self._scroll_table_to_primary_column(self.table2)
                    # Continuation rows may have been regenerated from the edited bound. Compare the next user
                    # action with these visible rows, not with the pre-regeneration snapshot.
                    self._last_config_inputs = self._collect_config_inputs()
                yield
                if update_sp_table:
                    self._tick_delayed_busy(busy, self.t('Refreshing SP table...'))
                    self.refresh_sp_table()
            elif function_id in (1, 2):
                bind_disc_files(self, configuration)
        except Exception:
            if self._bdmv_table_updates is not None:
                raise
            self._show_error_dialog(traceback.format_exc())
            if hasattr(self, 'table3'):
                self.table3.setRowCount(0)
            return
        finally:
            self._end_delayed_busy(busy)

    def on_select_function(self, force: bool = False, keep_inputs: bool = False, keep_state: bool = False):
        if getattr(self, '_language_updating', False):
            keep_inputs = True
            keep_state = True
        function_id = self.get_selected_function_id()
        last_function_id = int(getattr(self, '_selected_function_id', 0) or 0)
        function_changed = last_function_id != function_id
        if not force and not function_changed:
            return
        if function_changed:
            self.disc_tasks.leave()
            self._chapter_combo_debounce.stop()
            self._pending_chapter_edit = None
            if last_function_id:
                self._input_folder_values[last_function_id] = (
                    self.bdmv_folder_path.text(), self.subtitle_folder_path.text(),
                )
            self._cancel_matroska_scan()
            self._cancel_subtitle_folder_scan()
            # The shared tables are rebuilt even when both pages use the same directory.
            self._bdmv_source_state_path = None
            if last_function_id in (3, 4):
                self._retire_sp_table_scan()
        self._selected_function_id = function_id
        if function_changed:
            self._refresh_function_page_colors()
        for option in self.chapter_modes.values():
            option.setVisible(function_id == 2)
        self.chapter_format.setVisible(function_id == 2)
        self.undo_chapters_button.setVisible(function_id == 2)
        self.diy_tabs.setVisible(function_id == 5)
        self.diy_page.author.footer.setVisible(function_id == 5)
        for field in ('title', 'cover'):
            self.table1.setColumnHidden(BDMV_LABELS.index(field), function_id not in (3, 4))
        self.diy_page.author.attach(function_id == 5)
        if last_function_id == 5 and function_changed and getattr(self, "_current_cancel_event", None) is None:
            self.exe_button.setEnabled(True)
        self.label2_container.setVisible(function_id != 5)
        if function_id == 5:
            self.label1_container.hide()
            self.merge_options_row.hide()
            self.encode_box.hide()
            if getattr(self, "_current_cancel_event", None) is None:
                self._reset_exe_button()
            if keep_state:
                self.diy_page.refresh()

        if hasattr(self, 'output_folder_row') and self.output_folder_row:
            self.output_folder_row.setVisible(function_id in (3, 4))
        if hasattr(self, 'select_all_tracks_row') and self.select_all_tracks_row:
            visible = function_id in (3, 4)
            self.select_all_tracks_row.setVisible(visible)
        if hasattr(self, 'remux_flac_checkbox') and self.remux_flac_checkbox:
            self.remux_flac_checkbox.setVisible(function_id == 3)
        self.episode_length_row.show()
        if hasattr(self, 'encode_source_row') and self.encode_source_row:
            self.encode_source_row.setVisible(function_id == 4)
        if hasattr(self, 'table3'):
            self.table3_section.setVisible(function_id == 3 or (function_id == 4 and self._encode_input_mode == "bdmv"))
            try:
                labels = ENCODE_SP_LABELS
                if self.table3.columnCount() != len(labels):
                    self.table3.setColumnCount(len(labels))
                    self._set_table_headers(self.table3, labels)
                is_encode = function_id == 4
                if 'vpy_path' in labels:
                    self.table3.setColumnHidden(labels.index('vpy_path'), not is_encode)
                if 'edit_vpy' in labels:
                    self.table3.setColumnHidden(labels.index('edit_vpy'), not is_encode)
                if 'preview_script' in labels:
                    self.table3.setColumnHidden(labels.index('preview_script'), not is_encode)
                try:
                    self._set_m2ts_file_detail_columns_visible(False)
                except Exception:
                    pass
                self._scroll_table_to_primary_column(self.table3)
            except Exception:
                pass

        if function_id in (3, 4):
            try:
                if self.table1.columnCount() != len(BDMV_LABELS):
                    self.table1.setColumnCount(len(BDMV_LABELS))
                    self._set_table_headers(self.table1, BDMV_LABELS)
            except Exception:
                pass
        matching = function_id in self.match_panels
        for widget in self.subtitle_path_rows:
            widget.setVisible(function_id in (3, 4))
        for mode, panel in self.match_panels.items():
            panel.section.setVisible(mode == function_id)
        self.table2.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop if matching
                                    else QAbstractItemView.DragDropMode.InternalMove)
        if matching:
            self.exe_button.setText(self.t('Generate Subtitles' if function_id == 1 else 'Add Chapters'))
            self.encode_box.hide()
            self.checkbox1.setVisible(function_id == 1)
            self.checkbox1.setText(self.t('Complete Blu-ray Folder'))
            self.merge_options_row.show()
            self.subtitle_suffix_label.setVisible(function_id == 1)
            self.subtitle_suffix_combo.setVisible(function_id == 1)
            if not keep_state:
                self.table1.clear()
                self.table1.setRowCount(0)
                self.table1.setColumnCount(len(BDMV_LABELS))
                self._set_table_headers(self.table1, BDMV_LABELS)
                self.table2.clear()
                self.table2.setRowCount(0)
                self.table2.setColumnCount(len(EPISODE_LABELS))
                self._set_table_headers(self.table2, EPISODE_LABELS)
                self._set_table2_default_column_order()
            panel = self.match_panels[function_id]
            self._set_table_headers(panel.table, panel.keys)
            panel.rematch()

        if function_id == 3:
            self.label2.setText(self.t("Select the subtitle folder (optional)"))
            self.encode_box.setVisible(False)
            self.checkbox1.setVisible(False)
            if hasattr(self, 'merge_options_row') and self.merge_options_row:
                self.merge_options_row.setVisible(False)
            if not keep_state:
                self.table1.clear()
                self.table1.setRowCount(0)
                self.table1.setColumnCount(len(BDMV_LABELS))
                self._set_table_headers(self.table1, BDMV_LABELS)
                self.table2.clear()
                self.table2.setRowCount(0)
                self.table2.setColumnCount(len(REMUX_LABELS))
                self._set_table_headers(self.table2, REMUX_LABELS)
                for c in range(self.table2.columnCount()):
                    self.table2.setColumnHidden(c, False)
                try:
                    self._set_m2ts_file_detail_columns_visible(False)
                except Exception:
                    pass
                self._set_table2_default_column_order()
                if hasattr(self, 'table3'):
                    self.table3.clear()
                    self.table3.setRowCount(0)
                    self.table3.setColumnCount(len(ENCODE_SP_LABELS))
                    self._set_table_headers(self.table3, ENCODE_SP_LABELS)

        if function_id == 4:
            self.label2.setText(self.t("Select the subtitle folder (optional)"))
            self.exe_button.setText(self.t("Start Encode"))
            self.checkbox1.setVisible(False)
            if hasattr(self, 'merge_options_row') and self.merge_options_row:
                self.merge_options_row.setVisible(False)
            self.encode_box.setVisible(True)
            if not keep_state:
                self.table1.clear()
                self.table1.setRowCount(0)
                self.table1.setColumnCount(len(BDMV_LABELS))
                self._set_table_headers(self.table1, BDMV_LABELS)
                self.table2.clear()
                self.table2.setRowCount(0)
                self.table2.setColumnCount(len(ENCODE_LABELS))
                for c in range(self.table2.columnCount()):
                    self.table2.setColumnHidden(c, False)
                self._set_table_headers(self.table2, ENCODE_LABELS)
                try:
                    self._set_m2ts_file_detail_columns_visible(False)
                except Exception:
                    pass
                self._set_table2_default_column_order()
                if hasattr(self, 'table3'):
                    self.table3.clear()
                    self.table3.setRowCount(0)
                    self.table3.setColumnCount(len(ENCODE_SP_LABELS))
                    self._set_table_headers(self.table3, ENCODE_SP_LABELS)

        if function_changed and not keep_inputs:
            bdmv_path, subtitle_path = self._input_folder_values.get(function_id, ('', ''))
            # Load sources after both fields and the new table layouts are in place.
            with QSignalBlocker(self.bdmv_folder_path), QSignalBlocker(self.subtitle_folder_path):
                self.bdmv_folder_path.setText(bdmv_path)
                self.subtitle_folder_path.setText(subtitle_path)
        try:
            self._apply_encode_input_mode_ui()
        except Exception:
            pass
        if not keep_state:
            self.disc_tasks.enter()
        if function_changed and function_id in (1, 2, 5):
            self.on_bdmv_folder_path_change()
        self._reposition_subtitle_path_box()
        self._apply_remux_mode()
        self._sync_output_folder()
        self._refresh_table_descriptions()
        if self.encode_box.isVisible():
            self._refresh_encode_tool_dependent_ui(False)

    def get_selected_function_id(self) -> int:
        if self.function_tabbar is None or self.function_tabbar.currentIndex() < 0:
            return self._selected_function_id or 3
        return self.function_tabbar.tabData(self.function_tabbar.currentIndex())

    def get_selected_mpls_no_ext(self) -> list[tuple[str, str]]:
        return [(root, os.path.splitext(path)[0]) for _, root, paths in self.table1.selected_discs() for path in paths]
