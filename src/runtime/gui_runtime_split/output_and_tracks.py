"""Target module for output naming and track methods of `BluraySubtitleGUI`."""

import os
from collections import Counter, defaultdict
from collections.abc import Generator
from typing import Optional

from PyQt6.QtCore import QModelIndex, QSignalBlocker, Qt
from PyQt6.QtWidgets import QComboBox, QTableWidgetItem, QTableWidget

from src.bdmv.auto_selection import available_track_ids, covered_tracks
from src.bdmv.metadata import folder_name
from src.bdmv.navigation import MenuTitle
from src.core import disc_files
from src.bdmv.track_names import commentary
from src.core.filenames import episode_prefixes, safe_menu_text
from src.core.settings import ENCODE_DEMUX_LABELS
from src.core import REMUX_LABELS, ENCODE_LABELS, ENCODE_REMUX_LABELS, CURRENT_UI_LANGUAGE, ENCODE_SP_LABELS, \
    MPLS_INFO_LABELS
from src.runtime.gui_runtime_classes.custom_table_widget import READ_ONLY_HINT_ROLE
from src.runtime.gui_runtime_classes.media_names import DiscMediaNames
from src.runtime.gui_runtime_classes.disc_table_widget import (
    MenuFilename, menu_output_caption, selected_playlist_paths, translated_caption,
)
from src.runtime.gui_runtime_classes.disc_translation import translate_loaded_discs
from src.runtime.gui_runtime_classes.sp_table_items import (
    SP_CHAPTER_WINDOW_ROLE, SP_STANDALONE_TRACKS_ROLE, SpHintItem, SpOutputNameItem, SpSelectionItem, output_name as stored_name,
)
from src.runtime.chapter_files import chapter_entries
from src.runtime.services import BluraySubtitle
from src.exports.utils import parse_time_to_seconds
from src.runtime.audio_conversion import is_immersive_audio_codec
from src.runtime.sp import (
    SpEntry, media_track_key, filter_m2ts_file_detail_by_basenames,
    m2ts_file_detail_segments_contained_in,
)
from src.runtime.services_split.misc_workflows import (
    _movie_sp_duration_matches_main,
)
from src.core.disc_options import SP_CATEGORIES
from .gui_base import BluraySubtitleGuiBase


_SP_MAIN_OUTPUT_KEY_ROLE = Qt.ItemDataRole.UserRole + 5


class OutputTracksMixin(BluraySubtitleGuiBase):
    def _apply_filename_preferences(self) -> None:
        threshold = self._app_config.remux.ocr_confidence_threshold
        self.table1.ocr_threshold = threshold
        self.table1.filenames = self._app_config.filenames
        translate_loaded_discs(self)
        for volume in range(self.table1.rowCount()):
            source = self.table1.disc_type(volume)
            if source is not None:
                source.refresh_metadata()
            info = self.table1.playlists(volume)
            if not isinstance(info, QTableWidget):
                continue
            for row in range(info.rowCount()):
                note = info.item(row, MPLS_INFO_LABELS.index('playlist_notes'))
                if getattr(note, 'titles', ()) or getattr(note, 'sources', ()):
                    note.retranslate(self.t, threshold)

        if self.get_selected_function_id() == 5:
            self.diy_page.author.refresh_output()
            return
        self._sync_output_folder()
        labels = self._table2_labels_for_current_mode()
        if labels not in (REMUX_LABELS, ENCODE_LABELS):
            return
        if not self.table1.filenames.uses_media_names:
            self._refresh_episode_output_names(labels)
        self._recompute_sp_output_names()

    def _refresh_media_names(self) -> None:
        if (self.get_selected_function_id() not in (3, 4) or not self.table1.filenames.uses_media_names
                or not self._bdmv_source_state_path or self._bdmv_load_pending or getattr(self, "_sp_scan_in_progress", False)
                or (self.get_selected_function_id() == 4 and self._encode_input_mode != 'bdmv')
                or (self.get_selected_function_id() == 3 and self.mux_files_radio.isChecked())):
            return
        self._recompute_sp_output_names()

    def _refresh_episode_output_names(self, labels: list[str]) -> None:
        column = labels.index('output_name')
        menu_names = {}
        names = self._build_episode_output_name_map(
            getattr(self, '_last_configuration_34', {}) or {}, menu_names,
            detail_column=labels.index('m2ts_file_detail'))
        # A generated edit must not recursively refresh the SP table as a manual rename.
        with QSignalBlocker(self.table2.model()):
            for row, name in names.items():
                item = self.table2.item(row, column)
                if item is None:
                    continue
                saved = item.data(Qt.ItemDataRole.UserRole)
                item.menu_filename = menu_names[row]
                item.menu_preview = item.menu_filename.preview
                item.setData(Qt.ItemDataRole.UserRole, name)
                if stored_name(item) == saved:
                    item.setText(name)
        self.table2.viewport().update()

    def _build_episode_output_name_map(self, configuration: dict[int, dict[str, int | str]],
                                       menu_names: dict[int, MenuFilename] | None = None, *,
                                       detail_column: int | None = None) -> dict[int, str]:
        # Rows already follow the disc's playback sequence, including non-numeric MPLS order.
        batch = self.table1.batch_names()
        counts = Counter(int(con.get('bdmv_index') or 0) for con in configuration.values())
        rows = []
        ordinals = defaultdict(list)
        for row_index in sorted(configuration):
            con = configuration[row_index]
            bdmv_index = int(con.get('bdmv_index') or 0)
            movie = bool(con.get('movie') or bdmv_index in batch.movies)
            playlist = str(con.get('selected_mpls') or '')
            start = int(con.get('start_at_chapter') or con.get('chapter_index') or 1)
            end = int(con.get('end_at_chapter') or 0)
            if detail_column is not None and not movie:
                detail = self.table2.item(row_index, detail_column)
                start, end = getattr(detail, 'menu_chapters', (start, end))
            caption = menu_output_caption(self.table1, bdmv_index, playlist, 0 if movie else start, end)
            # A commentary shortcut to the movie is a track label, not a title for the entire film.
            if movie and caption and commentary(caption.heading):
                caption = None
            series = batch.series.get(bdmv_index, bdmv_index)
            rows.append((row_index, bdmv_index, movie, playlist, caption, series))
            if not movie:
                ordinal = caption.output_ordinal if caption and caption.can_name(self.table1.ocr_threshold) else ''
                ordinals[series].append(ordinal)

        media = DiscMediaNames(self) if self.table1.filenames.uses_media_names else None
        if media:
            media.collect_attachments(rows, detail_column)
        prefixes = {series: iter(episode_prefixes(numbers, mixed=False)) for series, numbers in ordinals.items()}
        sequence = Counter()
        result: dict[int, str] = {}
        for row_index, bdmv_index, movie, playlist, caption, series in rows:
            sequence[bdmv_index] += 1
            source_name = batch.folders.get(bdmv_index)
            if not source_name:
                row = configuration[row_index]
                source_name = folder_name(row.get('folder') or '') or str(row.get('disc_output_name') or '')
            if caption:
                info = self.table1.playlists(bdmv_index - 1)
                caption = translated_caption(caption, getattr(info, 'translations', {}))
            title = safe_menu_text(caption.heading) if caption else ''
            fallback, named = batch.main_names(
                self.table1.filenames, bdmv_index, source_name, os.path.splitext(os.path.basename(playlist))[0], movie,
                '' if movie else next(prefixes[series]), sequence[bdmv_index], counts[bdmv_index], title,
                media=media.main(row_index, bdmv_index, movie, playlist, detail_column) if media else None,
            )
            menu_name = MenuFilename(caption, fallback, named)
            if menu_names is not None:
                menu_names[row_index] = menu_name
            result[row_index] = menu_name.select(self.table1.ocr_threshold)
        return result

    def _get_episode_output_names_from_table2(self) -> list[str]:
        function_id = self.get_selected_function_id()
        labels = self._table2_labels_for_current_mode()
        if not labels:
            return []
        column = labels.index('output_name')
        names = [
            stored_name(item) if (item := self.table2.item(row, column)) is not None else ''
            for row in range(self.table2.rowCount())
        ]
        if function_id == 3:
            return names
        names = [name.strip() for name in names]
        if all(names) or self._is_movie_mode():
            return names
        configuration = getattr(self, '_last_configuration_34', None) or getattr(self, 'configuration', None)
        if not isinstance(configuration, dict) or not configuration:
            return names
        try:
            defaults = self._build_episode_output_name_map(
                configuration, detail_column=labels.index('m2ts_file_detail'))
        except Exception:
            return names
        return [name or defaults.get(row, '') for row, name in enumerate(names)]

    def _get_episode_subtitle_languages_from_table2(self) -> list[str]:
        langs: list[str] = []
        labels = self._table2_labels_for_current_mode()
        if not labels:
            return langs
        col = labels.index('language')
        default_lang = 'eng' if getattr(self, '_language_code', CURRENT_UI_LANGUAGE) != 'zh' else 'chi'
        for i in range(self.table2.rowCount()):
            w = self.table2.cellWidget(i, col)
            if isinstance(w, QComboBox):
                v = w.currentText().strip()
            else:
                it = self.table2.item(i, col)
                v = it.text().strip() if it and it.text() else ''
            langs.append(v or default_lang)
        return langs

    def _table3_get_sp_entry_for_row(self, row: int) -> dict[str, object]:
        bdmv_col = ENCODE_SP_LABELS.index('bdmv_index')
        mpls_col = ENCODE_SP_LABELS.index('mpls_file')
        m2ts_col = ENCODE_SP_LABELS.index('m2ts_file')
        type_col = ENCODE_SP_LABELS.index('m2ts_type')
        out_col = ENCODE_SP_LABELS.index('output_name')
        sel_col = ENCODE_SP_LABELS.index('select')
        bdmv_item = self.table3.item(row, bdmv_col)
        mpls_item = self.table3.item(row, mpls_col)
        m2ts_item = self.table3.item(row, m2ts_col)
        type_item = self.table3.item(row, type_col)
        out_item = self.table3.item(row, out_col)
        sel_item = self.table3.item(row, sel_col)
        try:
            bi = int(bdmv_item.text()) if bdmv_item and bdmv_item.text() else 0
        except Exception:
            bi = 0
        bdmv_root = ''
        if bi > 0:
            try:
                bdmv_root = str(self._get_disc_root_for_bdmv_index(bi) or '').strip()
            except Exception:
                bdmv_root = ''
        det_txt = ''
        try:
            if 'm2ts_file_detail' in ENCODE_SP_LABELS:
                dc = ENCODE_SP_LABELS.index('m2ts_file_detail')
                dit = self.table3.item(row, dc)
                det_txt = dit.text().strip() if dit and dit.text() else ''
        except Exception:
            det_txt = ''
        hint = self.table3.item(row, ENCODE_SP_LABELS.index('playlist_notes'))
        note = getattr(hint, 'note', None)
        mpls_file = mpls_item.text().strip() if mpls_item else ''
        m2ts_file = m2ts_item.text().strip() if m2ts_item else ''
        disc = self._bdmv_inventory.get(os.path.normpath(bdmv_root))
        return {
            'bdmv_index': bi,
            'mpls_file': mpls_file,
            'm2ts_file': m2ts_file,
            'source': disc.sp_sources.get(mpls_file or m2ts_file) if disc else None,
            'm2ts_file_detail': det_txt,
            'chapter_window': out_item.data(SP_CHAPTER_WINDOW_ROLE) if out_item else None,
            'angle': getattr(out_item, 'angle', 1),
            'commentary_main': getattr(out_item, 'commentary_main', ''),
            'ocr_threshold': self.table1.ocr_threshold,
            'filenames': self.table1.filenames,
            'text_language': (getattr(self.table1.disc_type(bi - 1), 'text_language', '')
                              if bi and self.table1.filenames.translation.active else ''),
            'menu_images': bool(note and (note.menu or note.content == 'Interactive menu')),
            'm2ts_type': type_item.text().strip() if type_item and type_item.text() else '',
            'output_name': stored_name(out_item).strip() if out_item else '',
            'selected': bool(
                sel_item and sel_item.flags() & Qt.ItemFlag.ItemIsEnabled and sel_item.checkState() == Qt.CheckState.Checked),
            'bdmv_root': bdmv_root,
        }

    def _m2ts_file_detail_from_mpls_path(self, mpls_path: str) -> str:
        """Full path to ``*.mpls``; detail string follows README ``in_out_time`` + first_pts formula."""
        mp = str(mpls_path or '').strip()
        playlist = self._loaded_playlist(mp)
        if playlist is not None:
            return playlist.detail
        if not mp or not disc_files.isfile(mp):
            return ''
        return BluraySubtitle.m2ts_file_detail_from_mpls_playlist(mp)

    def _m2ts_file_detail_for_sp_table_row(self, row: int) -> str:
        if row < 0 or not hasattr(self, 'table3') or not self.table3:
            return ''
        bdmv_col = ENCODE_SP_LABELS.index('bdmv_index')
        mpls_col = ENCODE_SP_LABELS.index('mpls_file')
        m2ts_col = ENCODE_SP_LABELS.index('m2ts_file')
        bdmv_item = self.table3.item(row, bdmv_col)
        try:
            bdmv_index = int(bdmv_item.text().strip()) if bdmv_item and bdmv_item.text() else 0
        except Exception:
            bdmv_index = 0
        mpls_file = self.table3.item(row, mpls_col).text().strip() if self.table3.item(row, mpls_col) else ''
        m2ts_text = self.table3.item(row, m2ts_col).text().strip() if self.table3.item(row, m2ts_col) else ''
        m2ts_files = self._split_m2ts_files(m2ts_text)
        return self._sp_m2ts_detail_for_entry(bdmv_index, mpls_file, m2ts_files)

    def _table2_labels_for_current_mode(self):
        fid = self.get_selected_function_id()
        if fid == 3:
            return REMUX_LABELS
        if fid == 4:
            return {'remux': ENCODE_REMUX_LABELS, 'demux': ENCODE_DEMUX_LABELS}.get(self._encode_input_mode, ENCODE_LABELS)
        return None

    def _selected_playlist_tracks(self, path, key, *, main=False):
        """Resolve selected STN slots against the same providers as the track editor."""
        if not path or key not in self._track_selection_config:
            return None
        config = self._track_selection_config[key]
        selected = {str(v) for kind in ('audio', 'subtitle') for v in config.get(kind, ())}
        if main:
            shared = self._whole_main_match_track_info_by_main.get(os.path.normcase(os.path.abspath(path)))
            rows = shared['streams'] if shared else self._main_mpls_track_rows(path)
        else:
            rows = self._read_mpls_track_info(path)
        result = [row for row in rows if str(row['index']) in selected]
        return result if len(result) == len(selected) else None

    def _iter_table2_episode_m2ts_details(self, bdmv_index: int):
        """Yield (m2ts_file_detail, main_mpls_full_path) for table2 rows on this disc."""
        labels = self._table2_labels_for_current_mode()
        if not labels or 'm2ts_file_detail' not in labels:
            return
        try:
            det_col = labels.index('m2ts_file_detail')
            bdmv_col = labels.index('bdmv_index')
        except Exception:
            return
        bi = int(bdmv_index)
        for r in range(self.table2.rowCount()):
            try:
                b_item = self.table2.item(r, bdmv_col)
                row_bdmv = int(b_item.text().strip()) if b_item and b_item.text() else 0
            except Exception:
                row_bdmv = 0
            if row_bdmv != bi:
                continue
            it_det = self.table2.item(r, det_col)
            det = (it_det.text() if it_det and it_det.text() else '').strip()
            if not det:
                continue
            mpls_stem = ''
            try:
                if b_item:
                    mpls_stem = str(b_item.data(Qt.ItemDataRole.UserRole) or '').strip()
            except Exception:
                mpls_stem = ''
            if not mpls_stem:
                try:
                    mpls_stem = str(self._bdmv_to_first_main_mpls_from_table1().get(bi, '') or '').strip()
                except Exception:
                    mpls_stem = ''
            if not mpls_stem:
                yield det, ''
                continue
            mpls_full = mpls_stem if mpls_stem.lower().endswith('.mpls') else f'{mpls_stem}.mpls'
            playlist_dir = self._get_playlist_dir_for_bdmv_index(bi)
            if playlist_dir and not os.path.isabs(mpls_full):
                mpls_full = os.path.normpath(os.path.join(playlist_dir, os.path.basename(mpls_full)))
            else:
                mpls_full = os.path.normpath(mpls_full)
            yield det, mpls_full

    def _m2ts_detail_for_stream_on_disc_playlists(
        self, bdmv_index: int, m2ts_files: list[str],
    ) -> str:
        """Match orphan STREAM clips to a playlist ``in_out_time`` window before whole-file fallback."""
        playlist_dir = self._get_playlist_dir_for_bdmv_index(int(bdmv_index))
        if not playlist_dir or not disc_files.isdir(playlist_dir):
            return ''
        segments: list[str] = []
        for bn in m2ts_files or []:
            bn = os.path.basename(str(bn or '').strip())
            if not bn:
                continue
            found = ''
            try:
                for mpls in sorted(os.listdir(playlist_dir)):
                    if not str(mpls).lower().endswith('.mpls'):
                        continue
                    mp = os.path.normpath(os.path.join(playlist_dir, mpls))
                    if not disc_files.isfile(mp):
                        continue
                    full = BluraySubtitle.m2ts_file_detail_from_mpls_playlist(mp).strip()
                    if not full:
                        continue
                    filt = filter_m2ts_file_detail_by_basenames(full, [bn])
                    if filt:
                        found = filt
                        break
            except Exception:
                found = ''
            if found:
                segments.extend([p.strip() for p in found.split(',') if p.strip()])
        return ','.join(segments)

    def _sp_m2ts_detail_for_entry(self, bdmv_index: int, mpls_file: str, m2ts_files: list[str]) -> str:
        """SP ``m2ts_file_detail``: MPLS rows use ``in_out_time`` via ``m2ts_file_detail_from_mpls_playlist``."""
        mpls_name = str(mpls_file or '').strip()
        inventory = getattr(self, '_bdmv_inventory', None)
        if inventory:
            root = self._get_disc_root_for_bdmv_index(int(bdmv_index))
            disc = inventory.get(root)
            if disc is not None and not mpls_name and all(name in disc.standalone_streams for name in m2ts_files):
                return ','.join(disc.standalone_streams[name].detail for name in m2ts_files)
        playlist_dir = self._get_playlist_dir_for_bdmv_index(int(bdmv_index))
        if mpls_name and playlist_dir:
            mpls_path = os.path.normpath(os.path.join(playlist_dir, mpls_name))
            playlist = self._loaded_playlist(mpls_path)
            if playlist is not None:
                return filter_m2ts_file_detail_by_basenames(playlist.detail, m2ts_files) if m2ts_files else playlist.detail
            if disc_files.control_exists(mpls_path):
                try:
                    detail = BluraySubtitle.m2ts_file_detail_from_mpls_playlist(mpls_path).strip()
                    if detail and m2ts_files:
                        detail = filter_m2ts_file_detail_by_basenames(detail, m2ts_files)
                    return detail
                except Exception:
                    return ''
            return ''
        disc_detail = self._m2ts_detail_for_stream_on_disc_playlists(bdmv_index, m2ts_files)
        if disc_detail:
            return disc_detail
        paths: list[str] = []
        stream_dir = self._get_stream_dir_for_bdmv_index(int(bdmv_index))
        for bn in m2ts_files or []:
            bn = str(bn or '').strip()
            if not bn:
                continue
            if stream_dir:
                paths.append(os.path.normpath(os.path.join(stream_dir, bn)))
        if paths:
            try:
                return BluraySubtitle.m2ts_file_detail_for_standalone_m2ts_paths(paths).strip()
            except Exception:
                pass
        return ''

    def _sp_covered_by_table2_movie_row(self, bdmv_index: int, sp_detail: str) -> bool:
        """Movie mode: SP redundant when m2ts_detail equals or is contained in some table2 row (no track check)."""
        sp_detail = str(sp_detail or '').strip()
        if not sp_detail:
            return False
        for ep_detail, _main_mpls in self._iter_table2_episode_m2ts_details(bdmv_index):
            ep_detail = str(ep_detail or '').strip()
            if not ep_detail:
                continue
            if sp_detail == ep_detail:
                return True
            if m2ts_file_detail_segments_contained_in(sp_detail, ep_detail):
                return True
        return False

    def _sp_coverage_reason(self, bdmv_index, sp_detail, sp_track_key, sp_mpls_path, commentary_main=None):
        if commentary_main is not None:
            # The movie match is based on the full disc timeline, even after trimming.
            if not commentary_main:
                return ''
            candidates = [(os.path.join(os.path.dirname(sp_mpls_path), commentary_main), True)]
        elif not sp_detail:
            return ''
        elif self._is_movie_mode(bdmv_index):
            return ('Its timeline is already covered by the main movie.'
                    if self._sp_covered_by_table2_movie_row(bdmv_index, sp_detail) else '')
        else:
            candidates = [(path, detail == sp_detail) for detail, path in self._iter_table2_episode_m2ts_details(bdmv_index)
                          if detail == sp_detail or m2ts_file_detail_segments_contained_in(sp_detail, detail)]
            exact = [path for path, match in candidates if match]
            if len(exact) == 1 and sp_mpls_path:
                # A matching episode can provide new tracks only through disjoint physical PID mappings.
                main_pairs = {pair for stream in self._main_mpls_track_rows(exact[0])
                              if stream.get('codec_type') in ('audio', 'subtitle', 'subtitles')
                              for pair in BluraySubtitle._mpls_track_mapping_signature(stream)}
                for stream in self._main_mpls_track_rows(sp_mpls_path):
                    if (stream.get('codec_type') in ('audio', 'subtitle', 'subtitles')
                            and stream.get('_mpls_append_compatible') is not False):
                        pairs = BluraySubtitle._mpls_track_mapping_signature(stream)
                        if pairs and main_pairs.isdisjoint(pairs):
                            break
                else:
                    return 'Matches one episode with no additional audio or subtitle tracks found.'
        for main_mpls, exact_match in candidates:
            extra = self._selected_playlist_tracks(sp_mpls_path, sp_track_key)
            main = self._selected_playlist_tracks(main_mpls, media_track_key('main', main_mpls), main=True)
            if extra is None or main is None:
                continue
            options = self._app_config.disc_selection
            # Apply per-language limits only to automatic attachments.
            attached = (exact_match and not self.select_all_tracks_checkbox.isChecked()
                        and os.path.normcase(os.path.abspath(sp_mpls_path)) not in self._manual_sp_tracks)
            if reason := covered_tracks(main, extra, options, attached):
                return reason
        return ''

    def _movie_main_duration_map_from_table1(self) -> dict[int, float]:
        result = {}
        for row in range(self.table1.rowCount()):
            root = self.table1.item(row, 0)
            if root and root.checkState() == Qt.CheckState.Checked and self._is_movie_mode(row + 1):
                table = self.table1.playlists(row)
                if table is not None:
                    for path in selected_playlist_paths(table, root.text()):
                        if playlist := self._loaded_playlist(path):
                            result[row + 1] = playlist.chapter.get_total_time()
                            break
        return result

    def _apply_table3_uncheck_rows_covered_by_table2(self, only_bdmv_index=None) -> None:
        """Uncheck auto SP rows whose content is already muxed via a table2 episode row."""
        if not hasattr(self, 'table3') or not self.table3:
            return
        if self.get_selected_function_id() not in (3, 4):
            return
        try:
            sel_col = ENCODE_SP_LABELS.index('select')
            bdmv_col = ENCODE_SP_LABELS.index('bdmv_index')
            mpls_col = ENCODE_SP_LABELS.index('mpls_file')
            m2ts_col = ENCODE_SP_LABELS.index('m2ts_file')
            det_col = ENCODE_SP_LABELS.index('m2ts_file_detail')
            dur_col = ENCODE_SP_LABELS.index('duration')
        except Exception:
            return
        main_duration_by_bdmv = self._movie_main_duration_map_from_table1()
        for r in range(self.table3.rowCount()):
            sel_item = self.table3.item(r, sel_col)
            if not isinstance(sel_item, SpSelectionItem):
                continue
            try:
                bdmv_index = int(self.table3.item(r, bdmv_col).text().strip())
            except Exception:
                continue
            if only_bdmv_index is not None and bdmv_index != only_bdmv_index:
                continue
            if sel_item.uncovered_default is not None:
                with QSignalBlocker(self.table3):
                    sel_item.set_default(*sel_item.uncovered_default)
                sel_item.uncovered_default = None
            if not sel_item.default_selected:
                continue
            mpls_item = self.table3.item(r, mpls_col)
            mpls_file = mpls_item.text().strip() if mpls_item and mpls_item.text() else ''
            m2ts_item = self.table3.item(r, m2ts_col)
            m2ts_text = m2ts_item.text().strip() if m2ts_item and m2ts_item.text() else ''
            det_item = self.table3.item(r, det_col)
            sp_detail = det_item.text().strip() if det_item and det_item.text() else ''
            if not sp_detail:
                sp_detail = self._m2ts_file_detail_for_sp_table_row(r).strip()
            entry = {'bdmv_index': bdmv_index, 'mpls_file': mpls_file, 'm2ts_file': m2ts_text, 'output_name': ''}
            sp_key = SpEntry.from_mapping(entry).track_key
            sp_mpls = ''
            if mpls_file:
                playlist_dir = self._get_playlist_dir_for_bdmv_index(bdmv_index)
                if playlist_dir:
                    sp_mpls = os.path.normpath(os.path.join(playlist_dir, mpls_file))
            output = self.table3.item(r, ENCODE_SP_LABELS.index('output_name'))
            reason = self._sp_coverage_reason(bdmv_index, sp_detail, sp_key, sp_mpls,
                                              getattr(output, 'commentary_main', None))
            if not reason and (main_dur := main_duration_by_bdmv.get(bdmv_index)) is not None:
                dur_item = self.table3.item(r, dur_col)
                dur_sec = parse_time_to_seconds(dur_item.text()) if dur_item else 0.0
                if sel_item.category == 'unknown' and _movie_sp_duration_matches_main(dur_sec, main_dur):
                    reason = 'Its duration is close to the main movie.'
            if reason:
                with QSignalBlocker(self.table3):
                    sel_item.uncovered_default = (sel_item.default_selected, sel_item.default_reason)
                    sel_item.set_default(False, reason)

    def _attachment_output_names(self, previews: dict[tuple[int, str], str] | None = None
                                 ) -> dict[tuple[int, str], str | None]:
        """Key movies by the matched playlist and episodes by the visible source interval."""
        labels = self._table2_labels_for_current_mode()
        if not labels or 'm2ts_file_detail' not in labels:
            return {}
        detail_col = labels.index('m2ts_file_detail')
        disc_col = labels.index('bdmv_index')
        names: dict[tuple[int, str], str | None] = {}
        for row, output_name in enumerate(self._get_episode_output_names_from_table2()):
            disc_item = self.table2.item(row, disc_col)
            detail_item = self.table2.item(row, detail_col)
            if disc_item is None or detail_item is None:
                continue
            try:
                disc = int(disc_item.text())
            except ValueError:
                continue
            detail = detail_item.text().strip()
            if self._is_movie_mode(disc):
                stem = os.path.basename(str(disc_item.data(Qt.ItemDataRole.UserRole) or ''))
                detail = stem.removesuffix('.mpls') + '.mpls' if stem else ''
            if disc > 0 and detail:
                key = (disc, detail)
                name = output_name.strip()
                if name and not name.lower().endswith('.mkv'):
                    name += '.mkv'
                # Duplicate episode details have no unique attachment target.
                names[key] = None if key in names else name
                if previews is not None and names[key]:
                    item = self.table2.item(row, labels.index('output_name'))
                    previews[key] = getattr(item, 'menu_preview', '')
        return names

    def _on_main_output_name_changed(self, first: QModelIndex, last: QModelIndex, roles: list[int]) -> None:
        # Row population emits dataChanged without roles. Its normal refresh handles SP membership.
        if Qt.ItemDataRole.EditRole not in roles or not getattr(self, 'table3', None):
            return
        labels = self._table2_labels_for_current_mode()
        if not labels:
            return
        output_col = labels.index('output_name')
        if not first.column() <= output_col <= last.column():
            return
        if labels not in (REMUX_LABELS, ENCODE_LABELS):
            return
        if any(self._is_movie_mode(int(item.text())) for row in range(first.row(), last.row() + 1)
               if (item := self.table2.item(row, labels.index('bdmv_index'))) is not None):
            self._recompute_sp_output_names()
            return
        names = self._attachment_output_names()
        if not names:
            return
        sp_output_col = ENCODE_SP_LABELS.index('output_name')
        for row in range(self.table3.rowCount()):
            item = self.table3.item(row, sp_output_col)
            if item is not None and (name := names.get(item.data(_SP_MAIN_OUTPUT_KEY_ROLE))) is not None:
                item.setText(name)

    def _refresh_table3_m2ts_file_detail(self, only_bdmv_index: Optional[int] = None):
        if not hasattr(self, 'table3') or not self.table3:
            return
        bdmv_col = ENCODE_SP_LABELS.index('bdmv_index')
        for r in range(self.table3.rowCount()):
            if only_bdmv_index is not None:
                try:
                    if int(self.table3.item(r, bdmv_col).text().strip()) != int(only_bdmv_index):
                        continue
                except Exception:
                    continue
            self._sync_sp_table_row_m2ts_column_from_detail(r)

    def _sync_sp_table_row_m2ts_column_from_detail(self, row: int) -> None:
        """Fill ``m2ts_file_detail``; set ``m2ts_file`` from MPLS ``in_out_time`` order (clip stem → ``.m2ts``)."""
        if row < 0 or not hasattr(self, 'table3') or not self.table3:
            return
        det_col = ENCODE_SP_LABELS.index('m2ts_file_detail')
        m2_col = ENCODE_SP_LABELS.index('m2ts_file')
        mpls_col = ENCODE_SP_LABELS.index('mpls_file')
        bdmv_col = ENCODE_SP_LABELS.index('bdmv_index')
        try:
            bdmv_index = int(self.table3.item(row, bdmv_col).text().strip())
        except Exception:
            bdmv_index = 0
        mpls_item = self.table3.item(row, mpls_col)
        mpls_file = mpls_item.text().strip() if mpls_item and mpls_item.text() else ''
        dit = self.table3.item(row, det_col)
        output = self.table3.item(row, ENCODE_SP_LABELS.index('output_name'))
        if getattr(output, 'variant', None) or hasattr(output, 'angle_part'):
            return
        if self._bdmv_inventory and dit is not None and dit.text().strip():
            # The disc worker already read this row's detail and clip order.
            return
        playlist_dir = self._get_playlist_dir_for_bdmv_index(bdmv_index)
        sp_mpls = os.path.normpath(os.path.join(playlist_dir, mpls_file)) if playlist_dir and mpls_file else ''

        txt = self._m2ts_file_detail_for_sp_table_row(row).strip()
        if not dit:
            dit = QTableWidgetItem('')
            self.table3.setItem(row, det_col, dit)
        dit.setText(txt)

        extracted: list[str] = []
        if sp_mpls and disc_files.control_exists(sp_mpls):
            extracted = list(BluraySubtitle.m2ts_file_basenames_from_mpls_playlist(sp_mpls))
        elif not mpls_file:
            m2ts_text = self.table3.item(row, m2_col).text().strip() if self.table3.item(row, m2_col) else ''
            for f in self._split_m2ts_files(m2ts_text):
                bn = os.path.basename(f.strip())
                if bn.lower().endswith('.m2ts') and bn not in extracted:
                    extracted.append(bn)

        if extracted:
            self.table3.setItem(row, m2_col, QTableWidgetItem(','.join(extracted)))

    def _recompute_sp_output_names(self, only_bdmv_index: Optional[int] = None):
        for _ in self._build_sp_output_names(only_bdmv_index):
            pass

    def _build_sp_output_names(self, only_bdmv_index: Optional[int] = None) -> Generator[None, None, None]:
        """Recompute names that depend on the current main rows and SP scan data.

        The scan completion boundary calls this after every row result has been
        applied. Interactive edits may call it again later, but task startup must
        only consume the resulting visible names and must not invoke it.
        """
        if not hasattr(self, 'table3') or not self.table3:
            return
        function_id = self.get_selected_function_id()
        if function_id not in (3, 4) or (function_id == 4 and self._encode_input_mode != 'bdmv'):
            return
        labels = ENCODE_SP_LABELS
        try:
            self._refresh_table3_m2ts_file_detail(only_bdmv_index)
        except Exception:
            pass
        out_col = labels.index('output_name')
        detail_col = labels.index('m2ts_file_detail')
        sel_col = labels.index('select')
        bdmv_col = labels.index('bdmv_index')
        mpls_col = labels.index('mpls_file')
        m2ts_col = labels.index('m2ts_file')
        type_col = labels.index('m2ts_type')
        dur_col = labels.index('duration')
        batch = self.table1.batch_names()
        formats = self.table1.filenames
        sp_folder = formats.label("SP folder")
        sp_prefix = formats.label("SP prefix")
        media = DiscMediaNames(self) if formats.uses_media_names else None
        main_names = {}
        main_labels = self._table2_labels_for_current_mode()
        if media and main_labels in (REMUX_LABELS, ENCODE_LABELS):
            self._refresh_episode_output_names(main_labels)
        for row in range(self.table2.rowCount()):
            volume = self.table2.item(row, main_labels.index('bdmv_index'))
            output = self.table2.item(row, main_labels.index('output_name'))
            if volume and output and int(volume.text()) in batch.movies:
                stem = os.path.basename(stored_name(output).strip())
                if stem.lower().endswith('.mkv'):
                    stem = stem[:-4]
                main_names.setdefault(int(volume.text()), stem)
        rows_by_vol: dict[int, list[int]] = {}
        for r in range(self.table3.rowCount()):
            try:
                bdmv_index = int(self.table3.item(r, bdmv_col).text().strip())
            except Exception:
                bdmv_index = 0
            rows_by_vol.setdefault(bdmv_index, []).append(r)
        if only_bdmv_index is not None:
            rows_by_vol = {k: v for k, v in rows_by_vol.items() if int(k) == int(only_bdmv_index)}

        main_previews = {}
        attachment_names = self._attachment_output_names(main_previews)
        audio_only_cache: dict[tuple[int, str], bool] = {}
        single_audio_ext_cache: dict[tuple[int, str, str], str] = {}
        single_sub_ext_cache: dict[tuple[int, str, str], str] = {}
        cfg = self._track_selection_config or {}
        export_chapters = function_id == 3 and self.demux_radio.isChecked() and self.export_chapters_checkbox.isChecked()
        for bdmv_index, rows in rows_by_vol.items():
            linked_keys: dict[int, tuple[int, str]] = {}
            standalone_count = 0
            for r in rows:
                it = self.table3.item(r, sel_col)
                detail_item = self.table3.item(r, detail_col)
                output = self.table3.item(r, out_col)
                target = getattr(output, 'commentary_main', '')
                attachment_key = (bdmv_index, target or (detail_item.text().strip() if detail_item else ''))
                window = output.data(SP_CHAPTER_WINDOW_ROLE) if output else None
                attached = window is None and attachment_names.get(attachment_key) is not None
                if it and it.media_key and it.media_key in cfg:
                    available = any(cfg[it.media_key].get(kind) for kind in ('video', 'audio', 'subtitle'))
                    if not available and export_chapters and not attached:
                        # A Demux row may export just the authored chapters.
                        name = self.table3.item(r, mpls_col).text()
                        note = self.table1.playlists(bdmv_index - 1).playlist_notes.get(name)
                        if note:
                            timeline = note.chapter.timeline
                            start, end = window or (0, timeline.duration)
                            available = bool(chapter_entries(timeline, start, end, note.chapter_names(self.table1),
                                                             omit_empty=True))
                    with QSignalBlocker(self.table3):
                        it.update_availability(available)
                if attached:
                    linked_keys[r] = attachment_key
                    continue
                if it and it.flags() & Qt.ItemFlag.ItemIsEnabled and it.checkState() == Qt.CheckState.Checked:
                    standalone_count += 1
            digits = max(2, len(str(standalone_count)))
            seq = 0
            for r in rows:
                yield
                out_item = self.table3.item(r, out_col)
                if not out_item:
                    out_item = SpOutputNameItem('')
                    self.table3.setItem(r, out_col, out_item)

                sel_it = self.table3.item(r, sel_col)
                can_select = bool(sel_it and sel_it.flags() & Qt.ItemFlag.ItemIsEnabled)
                selected = can_select and sel_it.checkState() == Qt.CheckState.Checked
                out_item.setData(READ_ONLY_HINT_ROLE, 'Select this item first.' if can_select and not selected else None)
                attachment_key = linked_keys.get(r)
                linked_name = attachment_names[attachment_key] if attachment_key is not None else None
                out_item.setData(_SP_MAIN_OUTPUT_KEY_ROLE, None)
                out_item.menu_filename = None
                out_item.menu_preview = main_previews.get(attachment_key, '') if linked_name is not None else ''
                flags = out_item.flags() & ~Qt.ItemFlag.ItemIsEditable
                if selected and linked_name is None:
                    flags |= Qt.ItemFlag.ItemIsEditable
                out_item.setFlags(flags)
                special = str(out_item.data(Qt.ItemDataRole.UserRole + 2) or '')
                segment = out_item.data(Qt.ItemDataRole.UserRole + 3)
                name_suffix = formats.segment_suffix(*segment) if segment else ''
                mpls_file = self.table3.item(r, mpls_col).text().strip() if self.table3.item(r, mpls_col) else ''
                m2ts_text = self.table3.item(r, m2ts_col).text().strip() if self.table3.item(r, m2ts_col) else ''
                type_item = self.table3.item(r, type_col)
                m2ts_type = type_item.text().strip() if type_item else ''
                video_only = bool(type_item and type_item.data(Qt.ItemDataRole.UserRole))

                def _set_sp_out(rel: str):
                    # Galleries and menu images retain their literal file or folder name.
                    out_item.track_output = rel.lower().endswith('.mkv')
                    if not rel:
                        path = ''
                    elif linked_name is None:
                        edited_name = out_item.data(Qt.ItemDataRole.UserRole)
                        path = f'{sp_folder}/{rel}'
                        if caption:
                            # Keep the extension chosen from the selected tracks for both names.
                            extension = rel[len(base_with_suffix):]
                            out_item.menu_filename = MenuFilename(caption, f'{sp_folder}/{fallback}{extension}', path)
                            path = out_item.menu_filename.select(self.table1.ocr_threshold)
                        if edited_name is not None:
                            path = edited_name
                            if path and out_item._demux() and not path.lower().endswith('.mkv'):
                                path += '.mkv'
                    else:
                        out_item.setData(_SP_MAIN_OUTPUT_KEY_ROLE, attachment_key)
                        path = linked_name
                    out_item.setText(path)
                    if function_id == 4:
                        self._update_encode_device_cell(self.table3, r)
                        self._sync_encode_row_vpy(self.table3, r)

                m2ts_files = [x.strip() for x in m2ts_text.split(',') if x.strip()]
                m2ts_files_unique = list(dict.fromkeys(m2ts_files))

                if selected and linked_name is None:
                    seq += 1
                sp_no = str(seq).zfill(digits)
                base_name = sp_prefix + sp_no
                clip_name = os.path.splitext(os.path.basename(m2ts_files[0]))[0] if m2ts_files else ''
                if not mpls_file and clip_name and not special and m2ts_type != 'igs_menu':
                    base_name = clip_name
                caption = None
                menu_title = fallback_title = ''
                is_menu = False
                source = self.table1.playlists(bdmv_index - 1)
                note = getattr(source, 'playlist_notes', {}).get(mpls_file)
                translations = getattr(source, 'translations', {})
                content = getattr(out_item, 'content', None)
                label = content.label if content else ''
                references = content.missing if content else ()
                if content and content.preview:
                    out_item.menu_preview = content.preview
                variant = getattr(out_item, 'variant', None)
                if hasattr(out_item, 'angle_part'):
                    label = self.t('Angle {number}').format(number=out_item.angle)
                    if out_item.angle_part:
                        label += ' · ' + self.t('Difference {number}').format(number=out_item.angle_part)
                    else:
                        label += ' · ' + self.t('Full playlist')
                    angle = formats.label('Angle {number}', number=out_item.angle)
                    part = (formats.label('Difference {number}', number=out_item.angle_part) if out_item.angle_part
                            else formats.label('Full playlist'))
                    menu_title = fallback_title = ' · '.join(filter(None, (angle, part)))
                elif variant:
                    start, end = variant.window
                    original_start, original_end = note.variant.window
                    clean = mpls_file == variant.alternate + '.mpls'
                    version = 'NC' if clean else self.t('Credits on')
                    output_version = formats.label('NC' if clean else 'Credits on')
                    if variant.window != note.variant.window:
                        first, after = note.chapter.timeline.covered_chapters(start, end)
                        if after == first + 1:
                            label = self.t('Ch. {number}').format(number=first)
                            part = formats.label('Ch. {number}', number=first)
                        else:
                            label = self.t('Chapters {first}–{last}').format(first=first, last=after - 1)
                            part = formats.label('Chapters {first}–{last}', first=first, last=after - 1)
                        if start < original_end and end > original_start:
                            label = f'{version} · {label}'
                            part = ' · '.join(filter(None, (output_version, part)))
                        caption = menu_output_caption(self.table1, bdmv_index, mpls_file, first, after)
                        caption = translated_caption(caption, translations)
                        fallback_title = part
                        menu_title = safe_menu_text(f'{caption.heading} {part}') if caption else part
                    else:
                        label = version
                        number = formats.label('Episode {number}', number=variant.number)
                        fallback_title = ' '.join(filter(None, (number, output_version)))
                        caption = menu_output_caption(self.table1, bdmv_index, variant.regular, variant.chapter)
                        caption = translated_caption(caption, translations)
                        title = translations.get(("titles", variant.title), variant.title)
                        menu_title = (safe_menu_text(f'{caption.episode_label or number} {title} {output_version}')
                                      if caption else fallback_title)
                elif mpls_file and (linked_name is None or getattr(out_item, 'commentary_main', '')):
                    bounds = getattr(out_item, 'menu_chapters', ())
                    if (getattr(source, 'menu_playlist', '') == os.path.splitext(mpls_file)[0]
                            or note and note.content == 'Interactive menu'):
                        is_menu = True
                    else:
                        caption = menu_output_caption(self.table1, bdmv_index, mpls_file, *bounds)
                        if caption:
                            caption = translated_caption(caption, translations)
                            menu_title = safe_menu_text(caption.heading)
                elif not mpls_file and m2ts_type == 'igs_menu':
                    parents = sorted(getattr(source, 'subpath_sources', {}).get(clip_name, ()))
                    references = [name + '.mpls' for name in parents]
                    top = getattr(source, 'menu_playlist', '')
                    if top and top in parents:
                        label, menu_title = 'Top menu', formats.label('Top menu')
                    elif references:
                        label, menu_title = 'Pop-up menu', formats.label('Pop-up menu')
                    else:
                        label, menu_title = 'IGS menu', formats.label('Menu')
                if not caption and content and content.title:
                    title = translations.get(('titles', content.title), content.title)
                    caption = MenuTitle.from_ocr('', title, content.confidence, content.preview)
                    menu_title = safe_menu_text(caption.heading)
                if caption:
                    out_item.menu_preview = caption.preview or out_item.menu_preview
                if note and note.content == 'Script gallery':
                    fallback_title = formats.label('Script gallery')
                    label = note.content
                if not menu_title and not caption and not variant and not hasattr(out_item, 'angle_part'):
                    menu_title = formats.sp_label(note.content if note else '', menu=is_menu)
                if not label and special and not (caption and caption.heading and note and note.text()):
                    label = 'Still image' if special == 'single_frame' else 'Image gallery'
                if not label and not (note and note.text()):
                    if m2ts_type in ('audio_only', 'subtitle_only', 'audio_with_subtitle'):
                        label = {'audio_only': 'Audio only', 'subtitle_only': 'Subtitles only',
                                 'audio_with_subtitle': 'Audio with subtitles'}[m2ts_type]
                    elif can_select:
                        duration_item = self.table3.item(r, dur_col)
                        seconds = parse_time_to_seconds(duration_item.text()) if duration_item else 0
                        label = 'Video only' if video_only else 'Short clip' if 0 < seconds < 30 else 'Video clip'
                category = getattr(sel_it, 'category', '')
                if category in ('part', 'compilation') and (not note or not note.text()):
                    label = SP_CATEGORIES[category]
                if (category in ('loop', 'music', 'featurette', 'opening', 'ending', 'trailer', 'episode', 'recap')
                        and not (note and note.menu) and not (caption and caption.heading and note and note.text())):
                    label = SP_CATEGORIES[category]
                self.table3.setItem(r, labels.index('playlist_notes'), SpHintItem(
                    note, label, caption, out_item.menu_preview, references, category))
                if not selected:
                    _set_sp_out('')
                    continue
                # Generated labels such as angle numbers still belong to the SP
                # suggestion, but cannot supply a recognized disc title.
                if not caption:
                    fallback_title, menu_title = menu_title or fallback_title, ''
                fallback, base_with_suffix = batch.sp_names(
                    formats, bdmv_index, main_names.get(bdmv_index),
                    os.path.splitext(mpls_file)[0], sp_no, base_name + name_suffix,
                    fallback_title, menu_title, media=media.sp(r) if media and not special and m2ts_type != "igs_menu" else None,
                )

                eff_special = special
                if special == 'single_frame' and len(m2ts_files_unique) > 1:
                    eff_special = 'multi_frame'
                    try:
                        out_item.setData(Qt.ItemDataRole.UserRole + 2, 'multi_frame')
                    except Exception:
                        pass
                if eff_special == 'single_frame':
                    _set_sp_out(f'{base_with_suffix}.png')
                    continue
                if eff_special == 'multi_frame':
                    _set_sp_out(f'{base_with_suffix}')
                    continue
                if (not mpls_file) and m2ts_type == 'igs_menu':
                    _set_sp_out(f'{base_with_suffix}')
                    continue
                # Standalone subtitle and audio streams can report zero duration.
                # Only a verified gallery or IG menu gets a directory instead of a file.
                key = sel_it.media_key or SpEntry.from_mapping(self._table3_get_sp_entry_for_row(r)).track_key
                if sel_it.track_choices and key not in cfg:
                    available, tr = sel_it.track_choices
                    if self.select_all_tracks_checkbox.isChecked():
                        tr = available
                elif key in cfg:
                    tr = cfg[key]
                    available = self._available_track_selection_config.get(key)
                else:
                    # A row without parsed tracks still needs its worker result.
                    _set_sp_out('')
                    continue
                if function_id == 3 and self.demux_radio.isChecked():
                    # Keep the shared output identity for matching attached SP tracks.
                    _set_sp_out(f'{base_with_suffix}.mkv')
                    continue
                sel_audio = list(tr.get('audio') or [])
                sel_sub = list(tr.get('subtitle') or [])
                if (not sel_audio) and (not sel_sub):
                    # Filters control the default check. A manually selected video is still an MKV.
                    _set_sp_out(f'{base_with_suffix}.mkv' if tr.get('video') else '')
                    continue
                is_audio_only = bool(available and available.get('audio') and not available.get('video'))
                if m2ts_files and available is None:
                    src = os.path.join(self._get_stream_dir_for_bdmv_index(bdmv_index), m2ts_files[0])
                    cache_key = (int(bdmv_index), os.path.normpath(src))
                    if cache_key in audio_only_cache:
                        is_audio_only = bool(audio_only_cache[cache_key])
                    else:
                        is_audio_only = BluraySubtitle._is_audio_only_media(src)
                        audio_only_cache[cache_key] = bool(is_audio_only)
                if len(sel_audio) == 1 and len(sel_sub) == 0 and is_audio_only:
                    # Single audio -> extract raw elementary stream.
                    ext = 'audio'
                    if m2ts_files:
                        src = os.path.join(self._get_stream_dir_for_bdmv_index(bdmv_index), m2ts_files[0])
                        ext_cache_key = (int(bdmv_index), os.path.normpath(src), str(sel_audio[0]))
                        if ext_cache_key in single_audio_ext_cache:
                            ext = str(single_audio_ext_cache[ext_cache_key] or 'audio')
                        else:
                            streams = type_item.data(SP_STANDALONE_TRACKS_ROLE) if type_item else None
                            if streams is None:
                                if mpls_file:
                                    playlist_dir = self._get_playlist_dir_for_bdmv_index(bdmv_index)
                                    streams = self._read_mpls_track_info(os.path.join(playlist_dir, mpls_file))
                                elif str(src).lower().endswith('.m2ts'):
                                    streams = self._read_m2ts_track_info(src)
                                else:
                                    streams = BluraySubtitle._read_media_streams(src)
                            for s in streams:
                                if str(s.get('codec_type') or '') != 'audio':
                                    continue
                                if str(s.get('index', '')) == str(sel_audio[0]):
                                    c = str(s.get('codec_name') or '').lower()
                                    if (
                                            self.get_selected_function_id() == 4
                                            and self._is_lossless_audio_stream_dict(s)
                                    ):
                                        configured_targets = (
                                            getattr(self, '_track_lossless_audio_config', {}) or {}
                                        ).get(key, {}) or {}
                                        target_codec = str(
                                            configured_targets.get(str(sel_audio[0]))
                                            or self._current_encode_lossless_audio_codec()
                                        ).strip().lower()
                                        ext = {'aac': 'm4a'}.get(target_codec, target_codec)
                                    elif self._is_lossless_audio_stream_dict(s):
                                        immersive_audio = is_immersive_audio_codec(
                                            c,
                                            s.get('profile'),
                                            s.get('track_name'),
                                        )
                                        convert_immersive = bool(
                                            self._app_config.remux.convert_immersive_audio_to_flac
                                        )
                                        if immersive_audio and not convert_immersive:
                                            ext = 'dts' if 'dts' in c else 'thd'
                                        else:
                                            ext = 'flac'
                                    elif c in ('dts', 'dts_hd'):
                                        ext = 'dts'
                                    elif c in ('truehd', 'mlp'):
                                        ext = 'flac'
                                    else:
                                        ext = {'aac': 'm4a'}.get(c, c or 'audio')
                                    break
                            single_audio_ext_cache[ext_cache_key] = ext
                    _set_sp_out(f'{base_with_suffix}.{ext}')
                    continue
                if len(sel_audio) > 1 and len(sel_sub) == 0 and is_audio_only:
                    _set_sp_out(f'{base_with_suffix}.mka')
                    continue
                if not mpls_file:
                    if m2ts_type in ('private_or_other', 'mixed_non_video'):
                        _set_sp_out('')
                        continue
                    if m2ts_type == 'audio_with_subtitle':
                        _set_sp_out(f'{base_with_suffix}.mka')
                        continue
                    if m2ts_type == 'subtitle_only':
                        if len(sel_sub) <= 0:
                            _set_sp_out('')
                            continue
                        if len(sel_sub) == 1:
                            ext = 'sup'
                            if m2ts_files:
                                src = os.path.join(self._get_stream_dir_for_bdmv_index(bdmv_index), m2ts_files[0])
                                ext_cache_key = (int(bdmv_index), os.path.normpath(src), str(sel_sub[0]))
                                if ext_cache_key in single_sub_ext_cache:
                                    ext = str(single_sub_ext_cache[ext_cache_key] or 'sup')
                                else:
                                    streams = type_item.data(SP_STANDALONE_TRACKS_ROLE) if type_item else None
                                    if streams is None:
                                        streams = self._read_m2ts_track_info(src) if str(src).lower().endswith(
                                            '.m2ts') else BluraySubtitle._read_media_streams(src)
                                    for s in streams:
                                        if str(s.get('codec_type') or '') not in ('subtitle', 'subtitles'):
                                            continue
                                        if str(s.get('index', '')) == str(sel_sub[0]):
                                            c = str(s.get('codec_name') or '').lower()
                                            if c == 'textst':
                                                ext = 'mks'
                                            elif c in ('subrip', 'srt'):
                                                ext = 'srt'
                                            else:
                                                ext = 'sup'
                                            break
                                    single_sub_ext_cache[ext_cache_key] = ext
                            _set_sp_out(f'{base_with_suffix}.{ext}')
                            continue
                        _set_sp_out(f'{base_with_suffix}.mks')
                        continue
                _set_sp_out(f'{base_with_suffix}.mkv')

        # The scan can add a media type to a duplicate hint after initial sizing.
        if self._bdmv_load_dialog is not None or self._sp_scan_in_progress:
            column = labels.index('playlist_notes')
            self.table3.setColumnWidth(column, max(self.table3.columnWidth(column), self.table3.sizeHintForColumn(column)))

    def _cache_available_track_ids(
            self, key: str, streams: list[dict[str, object]],
    ) -> dict[str, list[str]]:
        available = getattr(self, '_available_track_selection_config', None)
        if not isinstance(available, dict):
            available = {}
            self._available_track_selection_config = available
        snapshot = available_track_ids(streams)
        available[str(key)] = snapshot
        return snapshot

    def _apply_select_all_tracks_to_main_and_sp(self):
        if not isinstance(getattr(self, '_track_selection_config', None), dict):
            self._track_selection_config = {}
        if not getattr(self, 'select_all_tracks_checkbox', None) or (not self.select_all_tracks_checkbox.isChecked()):
            return
        available = getattr(self, '_available_track_selection_config', None)
        if not isinstance(available, dict):
            return
        visible_keys: set[str] = set()
        if self.get_selected_function_id() == 4 and getattr(self, '_encode_input_mode', 'bdmv') == 'remux':
            for row in range(self.table2.rowCount()):
                source = self._get_remux_source_path_from_table2_row(row)
                if source:
                    visible_keys.add(media_track_key('mkv', source))
        else:
            for mpls_path in self._get_selected_main_mpls_paths():
                visible_keys.add(media_track_key('main', mpls_path))
            if hasattr(self, 'table3') and self.table3 and self.table3.isVisible():
                select_column = ENCODE_SP_LABELS.index('select')
                for row in range(self.table3.rowCount()):
                    select_item = self.table3.item(row, select_column)
                    if isinstance(select_item, SpSelectionItem) and select_item.no_tracks:
                        visible_keys.add(select_item.media_key)
                        continue
                    if not (
                            select_item
                            and select_item.flags() & Qt.ItemFlag.ItemIsEnabled
                            and select_item.checkState() == Qt.CheckState.Checked
                    ):
                        continue
                    entry = self._table3_get_sp_entry_for_row(row)
                    visible_keys.add(SpEntry.from_mapping(entry).track_key)

        for key in visible_keys:
            track_ids = available.get(key)
            if not isinstance(track_ids, dict):
                continue
            self._track_selection_config[key] = {
                'video': list(track_ids.get('video') or []),
                'audio': list(track_ids.get('audio') or []),
                'subtitle': list(track_ids.get('subtitle') or []),
            }

        try:
            self._recompute_sp_output_names()
        except Exception:
            pass

    def _on_select_all_tracks_toggled(self, checked: bool):
        try:
            if checked:
                self._apply_select_all_tracks_to_main_and_sp()
            elif (self._bdmv_source_state_path and self.get_selected_function_id() in (3, 4)
                  and not (self.get_selected_function_id() == 4 and self._encode_input_mode != 'bdmv')):
                self.refresh_sp_table(self._last_configuration_34)
        except Exception as exc:
            self._show_error_dialog(str(exc))

    def _set_sp_selection(self, selected: bool | None) -> None:
        labels = self.table3.property('columnKeys') or ()
        if 'select' not in labels:
            return
        column = labels.index('select')
        changed = False
        with QSignalBlocker(self.table3):
            for row in range(self.table3.rowCount()):
                item = self.table3.item(row, column)
                if isinstance(item, SpSelectionItem) and item.flags() & Qt.ItemFlag.ItemIsEnabled:
                    previous = item.checkState()
                    item.apply_selection(selected)
                    changed = changed or item.checkState() != previous
        if changed:
            self._refresh_sp_outputs_after_selection_change()

    def _refresh_sp_outputs_after_selection_change(self) -> None:
        try:
            if self.select_all_tracks_checkbox.isChecked():
                self._apply_select_all_tracks_to_main_and_sp()
            else:
                self._recompute_sp_output_names()
        except Exception as error:
            self._show_error_dialog(str(error))

    def _on_table3_item_changed(self, item: QTableWidgetItem):
        if getattr(self, '_updating_sp_table', False):
            return
        function_id = self.get_selected_function_id()
        if not item or function_id not in (3, 4) or (function_id == 4 and self._encode_input_mode != 'bdmv'):
            return
        if item.column() == ENCODE_SP_LABELS.index('select'):
            with QSignalBlocker(self.table3):
                item.setData(Qt.ItemDataRole.UserRole, 'user')
            self._refresh_sp_outputs_after_selection_change()
