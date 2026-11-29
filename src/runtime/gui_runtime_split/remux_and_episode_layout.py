"""Target module for remux command and episode-table linkage methods."""
import copy
import os
import threading
import tempfile
import traceback
from collections.abc import Generator
from functools import partial
from time import monotonic
from typing import Optional

from PyQt6.QtCore import Qt, QSignalBlocker, QTimer, QThread, QObject, QModelIndex
from PyQt6.QtWidgets import QTableWidget, QToolButton, QPlainTextEdit, QTableWidgetItem, QComboBox, \
    QAbstractItemView

from src.bdmv import Chapter
from src.core import BDMV_LABELS, DIY_BDMV_LABELS, DIY_REMUX_LABELS, \
    ENCODE_REMUX_LABELS, ENCODE_REMUX_SP_LABELS, SUBTITLE_LABELS, ENCODE_LABELS, \
    REMUX_LABELS, CURRENT_UI_LANGUAGE, ENCODE_SP_LABELS, MPLS_INFO_LABELS, MPLS_INFO_TRACKS_LABELS
from src.domain import Subtitle
from src.domain.subtitles import list_subtitle_files
from src.exports.utils import get_time_str, get_index_to_m2ts_and_offset, print_exc_terminal, parse_time_to_seconds
from src.runtime.gui_runtime_classes.custom_table_widget import SelectionTableWidget, StyledComboBox
from src.runtime.gui_runtime_classes.disc_scan_worker import DiscPlaylists, DiscScanWorker, PlaylistInventory
from src.runtime.gui_runtime_classes.disc_table_widget import DiscCommandEdit
from src.runtime.gui_runtime_classes.file_path_table_widget_item import FilePathTableWidgetItem
from src.runtime.gui_runtime_classes.remux_worker import RemuxWorker
from src.runtime.gui_runtime_classes.scan_progress_dialog import ScanProgressDialog
from src.runtime.sp import SpEntry
from src.runtime.remux import RemuxRequest
from src.runtime.services import BluraySubtitle
from src.runtime.gui_runtime_classes.widget_animations import AnimatedMessageBox
from .gui_base import BluraySubtitleGuiBase


class RemuxEpisodeLayoutMixin(BluraySubtitleGuiBase):
    @staticmethod
    def _main_mpls_abs_path_for_remux_cmd_lookup(conf: dict[str, int | str]) -> str:
        """Match ``cmd_map`` keys from table1: normpath(root/BDMV/PLAYLIST/<file>.mpls)."""
        raw = str(conf.get('selected_mpls') or '').strip()
        if not raw:
            return ''
        raw_n = os.path.normpath(raw.replace('/', os.sep))
        low = raw_n.lower()
        if low.endswith('.mpls') and os.path.isabs(raw_n):
            return raw_n
        stem = os.path.splitext(os.path.basename(raw_n))[0]
        pl_name = f'{stem}.mpls'
        folder = str(conf.get('folder') or '').strip()
        if not folder:
            return os.path.normpath(pl_name)
        folder_n = os.path.normpath(folder.replace('/', os.sep))
        return os.path.normpath(os.path.join(folder_n, 'BDMV', 'PLAYLIST', pl_name))

    def _apply_main_remux_cmds_to_configuration(self, configuration: dict[int, dict[str, int | str]]):
        cmd_map = self._collect_main_remux_cmd_map_from_table1()
        if not cmd_map:
            return
        for _, conf in configuration.items():
            if not isinstance(conf, dict):
                continue
            mpls_path = self._main_mpls_abs_path_for_remux_cmd_lookup(conf)
            if not mpls_path:
                continue
            cmd = cmd_map.get(mpls_path, '')
            if cmd:
                conf['main_remux_cmd'] = cmd

    def _bdmv_index_for_table1_folder_norm(self, folder_norm: str) -> int:
        try:
            fn = os.path.normpath(str(folder_norm or ''))
            for r in range(self.table1.rowCount()):
                it = self.table1.item(r, 0)
                if not it or not str(it.text() or '').strip():
                    continue
                if os.path.normpath(it.text().strip()) == fn:
                    return int(r + 1)
        except Exception:
            pass
        return 0

    def _bdmv_to_first_main_mpls_from_table1(self) -> dict[int, str]:
        """table1 row order -> first selected main mpls (no ext) for that disc; matches bdmv_index column."""
        out: dict[int, str] = {}
        try:
            selected = self.get_selected_mpls_no_ext()
            for r in range(self.table1.rowCount()):
                it = self.table1.item(r, 0)
                if not it or not str(it.text() or '').strip():
                    continue
                root = os.path.normpath(it.text().strip())
                bi = int(r + 1)
                for folder, m in selected:
                    if os.path.normpath(str(folder)) == root:
                        out[bi] = str(m).strip()
                        break
        except Exception:
            pass
        return out

    def _collect_main_remux_cmd_map_from_table1(self) -> dict[str, str]:
        out: dict[str, str] = {}
        if not hasattr(self, 'table1') or not self.table1:
            return out
        cmd_col = BDMV_LABELS.index('remux_cmd') if 'remux_cmd' in BDMV_LABELS else -1
        if cmd_col < 0:
            return out
        for r in range(self.table1.rowCount()):
            root_item = self.table1.item(r, 0)
            if not root_item or root_item.checkState() != Qt.CheckState.Checked:
                continue
            root = root_item.text().strip()
            info = self.table1.cellWidget(r, 2)
            if not isinstance(info, QTableWidget):
                continue
            selected_paths: list[str] = []
            for i in range(info.rowCount()):
                btn = info.cellWidget(i, MPLS_INFO_LABELS.index('main'))
                if isinstance(btn, QToolButton) and btn.isChecked():
                    item = info.item(i, 0)
                    if item and item.text().strip():
                        selected_paths.append(
                            os.path.normpath(os.path.join(root, 'BDMV', 'PLAYLIST', item.text().strip())))
            if not selected_paths:
                continue
            editor = self.table1.cellWidget(r, cmd_col)
            lines = (
                [line.strip() for line in editor.toPlainText().splitlines() if line.strip()]
                if isinstance(editor, QPlainTextEdit)
                else []
            )
            if len(lines) != len(selected_paths):
                raise ValueError(self.t(
                    'The number of remux commands ({command_count}) must match the number of selected main '
                    'playlists ({playlist_count})'
                ).format(command_count=len(lines), playlist_count=len(selected_paths)))
            # Command lines and selected playlists use the same visible table order.
            for mpls_path, command in zip(selected_paths, lines):
                out[mpls_path] = command
        return out

    def _build_main_remux_cmd_template(
            self,
            mpls_path: str,
            bdmv_index: int,
            root: str,
            *,
            name_seq_index: int = 0,
            name_seq_total: int = 1,
    ) -> str:
        try:
            output_folder = self._remux_dst_folder_for_cmd_template(root)
        except Exception:
            output_folder = ''
        confs: list[dict[str, int | str]] = []
        target_mpls_no_ext = os.path.normpath(str(mpls_path or '').strip())
        if target_mpls_no_ext.lower().endswith('.mpls'):
            target_mpls_no_ext = target_mpls_no_ext[:-5]
        try:
            latest = getattr(self, '_last_configuration_34', {}) or {}
            for _, conf in latest.items():
                try:
                    conf_mpls_no_ext = os.path.normpath(str(conf.get('selected_mpls') or '').strip())
                    if int(conf.get('bdmv_index') or 0) == int(bdmv_index) and conf_mpls_no_ext == target_mpls_no_ext:
                        # Use a detached copy; never mutate shared configuration in cmd preview generation.
                        confs.append(dict(conf))
                except Exception:
                    pass
        except Exception:
            confs = []
        try:
            latest = getattr(self, '_last_configuration_34', {}) or {}
            disc_count = len({int(v.get('bdmv_index') or 0) for v in latest.values() if isinstance(v, dict)}) or 1
        except Exception:
            disc_count = 1
        if not confs:
            # Initial table scanning can request a preview before episode configuration exists.
            # Preserve the row's discovered disc root instead of resolving the MPLS from the top-level input folder.
            confs = [{'folder': root, 'selected_mpls': mpls_path[:-5], 'chapter_index': 1}]
        try:
            confs = sorted(confs, key=lambda c: int(c.get('chapter_index') or 0))
        except Exception:
            pass
        seq_tag = ''
        if int(name_seq_total) > 1:
            try:
                seq_tag = f'_{int(name_seq_index) + 1}'
            except Exception:
                seq_tag = ''
        try:
            try:
                top = os.path.normpath(self.bdmv_folder_path.text().strip()) if hasattr(self,
                                                                                        'bdmv_folder_path') else ''
            except Exception:
                top = ''
            bs = BluraySubtitle(top or root, [], False, None, movie_mode=self._is_movie_mode(), disc_folders=[])
            bs.track_selection_config = getattr(self, '_track_selection_config', {}) or {}
            bs.movie_mode = bool(self._is_movie_mode())
            cmd, _m2ts, _vol, _out, _mpls, _a, _s = bs._make_main_mpls_remux_cmd(
                confs,
                output_folder or '',
                int(bdmv_index),
                disc_count,
            )
            # Captured movie output names already include any playlist suffix.
            if seq_tag and not (self._is_movie_mode() and str(confs[0].get('output_name') or '').strip()):
                def _inject_seq_into_output_path(text: str) -> str:
                    marker = '-o "'
                    p0 = text.find(marker)
                    if p0 < 0:
                        return text
                    p0 += len(marker)
                    p1 = text.find('"', p0)
                    if p1 < 0:
                        return text
                    out_path = text[p0:p1]
                    stem, ext = os.path.splitext(out_path)
                    new_out = f'{stem}{seq_tag}{ext or ".mkv"}'
                    return text[:p0] + new_out + text[p1:]

                cmd = _inject_seq_into_output_path(cmd)
            return cmd
        except Exception:
            # An empty preview is rejected before execution; never replace a failed build with an incomplete command.
            print_exc_terminal()
            return ''

    def _folder_path_for_bdmv_index_from_table1(self, bdmv_index: int) -> str:
        """Bluray root folder for disc column bdmv_index (1-based, same as table1 row + 1)."""
        try:
            r = int(bdmv_index) - 1
            if 0 <= r < self.table1.rowCount():
                it = self.table1.item(r, 0)
                t = str(it.text() or '').strip() if it else ''
                if t:
                    return os.path.normpath(t)
        except Exception:
            pass
        return ''

    @staticmethod
    def _folder_set_mains_from_configuration(last_cfg: dict[int, dict[str, int | str]]) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for _, c in (last_cfg or {}).items():
            if not isinstance(c, dict):
                continue
            fn = os.path.normpath(str(c.get('folder') or ''))
            m = os.path.normpath(str(c.get('selected_mpls') or ''))
            if fn and m:
                out.setdefault(fn, set()).add(m)
        return out

    @staticmethod
    def _folder_set_mains_from_selected(selected: list[tuple[str, str]]) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for folder, m in selected or []:
            fn = os.path.normpath(str(folder))
            out.setdefault(fn, set()).add(os.path.normpath(str(m)))
        return out

    def _folders_with_changed_main_selection(
            self,
            selected: list[tuple[str, str]],
            last_cfg: dict[int, dict[str, int | str]],
    ) -> set[str]:
        cur = self._folder_set_mains_from_selected(selected)
        prev = self._folder_set_mains_from_configuration(last_cfg)
        keys = set(cur.keys()) | set(prev.keys())
        return {fn for fn in keys if cur.get(fn, set()) != prev.get(fn, set())}

    def _get_remux_source_path_from_table2_row(self, row_index: int) -> str:
        try:
            out_col = ENCODE_REMUX_LABELS.index('output_name')
        except Exception:
            out_col = 3
        item = self.table2.item(row_index, out_col)
        if item:
            data = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(data, str) and data:
                return os.path.normpath(data)
        if hasattr(self, 'remux_folder_path'):
            folder = self._normalize_path_input(self.remux_folder_path.text())
            if folder and item and item.text().strip():
                return os.path.normpath(os.path.join(folder, item.text().strip()))
        return ''

    def _get_remux_source_path_from_table3_row(self, row_index: int) -> str:
        try:
            out_col = ENCODE_REMUX_SP_LABELS.index('output_name')
        except Exception:
            out_col = 1
        item = self.table3.item(row_index, out_col)
        if item:
            data = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(data, str) and data:
                return os.path.normpath(data)
        if hasattr(self, 'remux_folder_path'):
            folder = self._normalize_path_input(self.remux_folder_path.text())
            sp_folder = os.path.join(folder, 'SPs') if folder else ''
            if sp_folder and item and item.text().strip():
                return os.path.normpath(os.path.join(sp_folder, item.text().strip()))
        return ''

    def _get_selected_main_mpls_paths(self) -> list[str]:
        out: list[str] = []
        for bdmv_index in range(self.table1.rowCount()):
            info = self.table1.cellWidget(bdmv_index, 2)
            if not isinstance(info, QTableWidget):
                continue
            root_item = self.table1.item(bdmv_index, 0)
            root = root_item.text().strip() if root_item and root_item.text() else ''
            if not root or root_item.checkState() != Qt.CheckState.Checked:
                continue
            for mpls_index in range(info.rowCount()):
                main_btn = info.cellWidget(mpls_index, MPLS_INFO_LABELS.index('main'))
                if isinstance(main_btn, QToolButton) and main_btn.isChecked():
                    mpls_item = info.item(mpls_index, 0)
                    if mpls_item and mpls_item.text():
                        out.append(os.path.normpath(os.path.join(root, 'BDMV', 'PLAYLIST', mpls_item.text().strip())))
        return out

    def _merge_volume_part_from_last_cfg(
            self,
            part: dict[int, dict[str, int | str]],
            last_cfg: dict[int, dict[str, int | str]],
            bdmv_index: int,
    ) -> None:
        """Restore end_at_chapter / disc_output_name on regenerated no-sub rows when episode keys match."""
        if not part or not last_cfg or bdmv_index <= 0:
            return
        prev_rows = [
            dict(v)
            for _, v in sorted(last_cfg.items(), key=lambda kv: int(kv[0]))
            if int(v.get('bdmv_index') or 0) == int(bdmv_index)
        ]
        if not prev_rows:
            return


        def _copy_prefs(new_c: dict[str, int | str], pr: dict[str, int | str]) -> None:
            don = str(pr.get('disc_output_name') or '').strip()
            if don:
                new_c['disc_output_name'] = don
            try:
                ei = int(pr.get('end_at_chapter'))
                st = int(new_c.get('chapter_index') or 1)
                try:
                    tr = int(self._chapter_node_data(str(new_c.get('selected_mpls') or '').strip()).get('rows') or 0)
                except Exception:
                    tr = 0
                if tr > 0 and ei > st and ei <= tr + 1:
                    new_c['end_at_chapter'] = ei
            except Exception:
                pass

        items = sorted(part.items(), key=lambda kv: int(kv[0]))
        if len(items) == len(prev_rows):
            seq_ok = True
            for (_, nc), pr in zip(items, prev_rows):
                if str(nc.get('selected_mpls') or '').strip() != str(pr.get('selected_mpls') or '').strip():
                    seq_ok = False
                    break
                if int(nc.get('chapter_index') or 1) != int(pr.get('chapter_index') or 1):
                    seq_ok = False
                    break
            if seq_ok:
                for (_, new_c), pr in zip(items, prev_rows):
                    _copy_prefs(new_c, pr)
                return

        used: set[int] = set()
        for _, new_c in items:
            mpl_n = str(new_c.get('selected_mpls') or '').strip()
            if not mpl_n:
                continue
            ch_n = int(new_c.get('chapter_index') or 1)
            strict = [
                j
                for j, pr in enumerate(prev_rows)
                if j not in used
                   and str(pr.get('selected_mpls') or '').strip() == mpl_n
                   and int(pr.get('chapter_index') or 1) == ch_n
            ]
            pick = strict[0] if len(strict) == 1 else -1
            if pick < 0:
                for j, pr in enumerate(prev_rows):
                    if j in used:
                        continue
                    if str(pr.get('selected_mpls') or '').strip() == mpl_n:
                        pick = j
                        break
            if pick < 0:
                continue
            used.add(pick)
            pr = prev_rows[pick]
            _copy_prefs(new_c, pr)

    def _refresh_movie_subtitle_table2(self, rows: Optional[list[tuple[str, str]]] = None):
        if self.get_selected_function_id() != 1:
            return
        selected_mpls = self.get_selected_mpls_no_ext()
        if not selected_mpls:
            return

        discs: list[tuple[int, str]] = []
        for folder, mpls_no_ext in selected_mpls:
            discs.append((self._bdmv_index_for_table1_folder_norm(folder), mpls_no_ext))
        discs.sort(key=lambda x: x[0])

        file_rows: list[tuple[str, str, Optional[float]]] = []
        if rows:
            for p, d in rows:
                if not p:
                    continue
                dur_str = str(d or '').strip()
                file_rows.append((str(p).strip(), dur_str, parse_time_to_seconds(dur_str, None)))
        else:
            folder = self.subtitle_folder_path.text().strip()
            if folder and os.path.isdir(folder):
                paths = list_subtitle_files(folder)
                for p in paths:
                    try:
                        sec = float(Subtitle(p).max_end_time())
                        file_rows.append((p, get_time_str(sec), sec))
                    except Exception:
                        file_rows.append((p, 'Unknown', None))

        sub_duration_col = SUBTITLE_LABELS.index('sub_duration')
        ep_duration_col = SUBTITLE_LABELS.index('ep_duration')
        bdmv_col = SUBTITLE_LABELS.index('bdmv_index')
        chapter_col = SUBTITLE_LABELS.index('chapter_index')
        offset_col = SUBTITLE_LABELS.index('offset')
        warn_col = SUBTITLE_LABELS.index('warning')

        self.table2.clear()
        self.table2.setColumnCount(len(SUBTITLE_LABELS))
        self._set_table_headers(self.table2, SUBTITLE_LABELS)
        self._set_table2_subtitle_column_order()
        self.table2.setRowCount(len(discs))

        for i, (bdmv_index, mpls_no_ext) in enumerate(discs):
            check_item = QTableWidgetItem()
            check_item.setFlags(check_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            check_item.setCheckState(Qt.CheckState.Checked)
            self.table2.setItem(i, 0, check_item)

            if i < len(file_rows):
                p, dur, sub_sec = file_rows[i]
                self.table2.setItem(i, 1, FilePathTableWidgetItem(p))
                self.table2.setItem(i, sub_duration_col, QTableWidgetItem(dur))
            else:
                self.table2.setItem(i, 1, FilePathTableWidgetItem(''))
                self.table2.setItem(i, sub_duration_col, QTableWidgetItem(''))
                sub_sec = None

            try:
                total_time = Chapter(mpls_no_ext + '.mpls').get_total_time()
                self.table2.setItem(i, ep_duration_col, QTableWidgetItem(get_time_str(total_time)))
            except Exception:
                self.table2.setItem(i, ep_duration_col, QTableWidgetItem('Unknown'))
                total_time = None

            bdmv_item = QTableWidgetItem(str(bdmv_index))
            bdmv_item.setData(Qt.ItemDataRole.UserRole, str(mpls_no_ext))
            self.table2.setItem(i, bdmv_col, bdmv_item)

            chapter_combo = StyledComboBox(self.table2)
            chapter_combo.addItems(['1'])
            chapter_combo.setCurrentIndex(0)
            chapter_combo.setEnabled(False)
            self.table2.setCellWidget(i, chapter_col, chapter_combo)

            self.table2.setItem(i, offset_col, QTableWidgetItem('0'))

            warn_item = QTableWidgetItem('')
            try:
                if isinstance(sub_sec, (int, float)) and isinstance(total_time, (int, float)) and total_time > 0:
                    if float(sub_sec) <= float(total_time) / 2.0:
                        warn_item.setText('!')
                        warn_item.setToolTip(self.t('May require series mode'))
            except Exception:
                pass
            self.table2.setItem(i, warn_col, warn_item)

        self.sub_check_state = [2 for _ in range(self.table2.rowCount())]
        try:
            self.table2.cellClicked.disconnect(self.on_subtitle_select)
        except Exception:
            pass
        self.table2.cellClicked.connect(self.on_subtitle_select)

        self._resize_table_columns_for_language(self.table2)
        self._scroll_table_to_primary_column(self.table2)
        self._update_main_row_play_button()

    def _refresh_movie_table2(self):
        """Rebuild movie-mode table2 and then refresh table3 exactly once.

        Explicit language and output-name edits are preserved while automatic
        values are regenerated. ``_movie_configuration`` records the resulting
        visible rows for task capture; ``refresh_sp_table`` is called only after
        table2 and that configuration are complete.
        """
        function_id = self.get_selected_function_id()
        if function_id not in (3, 4, 5):
            return
        selected_mpls = self.get_selected_mpls_no_ext()
        if function_id == 4:
            labels = ENCODE_LABELS
        elif function_id == 5:
            labels = DIY_REMUX_LABELS
        else:
            labels = REMUX_LABELS
        duration_col = labels.index('ep_duration')
        bdmv_col = labels.index('bdmv_index')

        m2ts_col = labels.index('m2ts_file')
        m2ts_detail_col = labels.index('m2ts_file_detail') if 'm2ts_file_detail' in labels else -1
        language_col = labels.index('language')
        output_col = labels.index('output_name') if 'output_name' in labels else -1
        play_col = labels.index('play') if 'play' in labels else -1

        prev_lang_by_mpls: dict[str, str] = {}
        prev_auto_lang_by_mpls: dict[str, str] = {}
        prev_name_by_mpls: dict[str, tuple[str, str]] = {}
        try:
            for r in range(self.table2.rowCount()):
                bdmv_item = self.table2.item(r, bdmv_col)
                if not bdmv_item or not bdmv_item.text().strip():
                    continue
                mpls_key = str(bdmv_item.data(Qt.ItemDataRole.UserRole) or '')
                if not mpls_key:
                    continue
                w = self.table2.cellWidget(r, language_col)
                if isinstance(w, QComboBox):
                    prev_lang_by_mpls[mpls_key] = w.currentText().strip()
                    prev_auto_lang_by_mpls[mpls_key] = str(getattr(w, '_auto_lang', '') or '')
                if output_col >= 0:
                    it = self.table2.item(r, output_col)
                    if it and it.text():
                        auto = it.data(Qt.ItemDataRole.UserRole)
                        prev_name_by_mpls[mpls_key] = (it.text().strip(), auto if isinstance(auto, str) else '')
        except Exception:
            pass

        disc_rows: list[tuple[int, str, str]] = []
        playlist_counts_by_disc: dict[int, int] = {}
        for folder, mpls_no_ext in selected_mpls:
            bdmv_index = self._bdmv_index_for_table1_folder_norm(folder)
            disc_rows.append((bdmv_index, folder, mpls_no_ext))
            playlist_counts_by_disc[bdmv_index] = playlist_counts_by_disc.get(bdmv_index, 0) + 1
        disc_rows.sort(key=lambda x: x[0])
        single_volume = len(playlist_counts_by_disc) == 1
        playlist_sequence_by_disc: dict[int, int] = {}

        sub_files_in_folder: list[str] = []
        if self.subtitle_folder_path.text().strip():
            try:
                sub_files_in_folder = list_subtitle_files(self.subtitle_folder_path.text().strip())
            except Exception:
                pass

        auto_lang = 'eng' if getattr(self, '_language_code', CURRENT_UI_LANGUAGE) != 'zh' else 'chi'
        configuration: dict[int, dict[str, int | str]] = {}

        self.table2.setRowCount(len(disc_rows))
        for row_i, (bdmv_index, folder, mpls_no_ext) in enumerate(disc_rows):
            mpls_path = mpls_no_ext + '.mpls'
            playlist_dir = self._get_playlist_dir_for_bdmv_index(bdmv_index)
            mpls_full = mpls_path
            if playlist_dir:
                mpls_full = os.path.normpath(
                    os.path.join(playlist_dir, os.path.basename(mpls_path)))
            chapter = Chapter(mpls_full if os.path.isfile(mpls_full) else mpls_path)
            total_time = chapter.get_total_time()
            m2ts_files = list(
                dict.fromkeys([f'{stem}.m2ts' for stem, _, _ in (chapter.in_out_time or [])]))
            disc_name = self._resolve_output_name_from_mpls(mpls_no_ext)
            bdmv_vol = f'{bdmv_index:03d}'
            name_stem = disc_name if single_volume else f'{disc_name}_BD_Vol_{bdmv_vol}'
            if playlist_counts_by_disc[bdmv_index] > 1:
                sequence = playlist_sequence_by_disc.get(bdmv_index, 0) + 1
                playlist_sequence_by_disc[bdmv_index] = sequence
                name_stem += f'_{sequence}'
            auto_name = f'{name_stem}.mkv'

            if sub_files_in_folder and row_i < len(sub_files_in_folder):
                self.table2.setItem(row_i, 0, FilePathTableWidgetItem(sub_files_in_folder[row_i]))

            bdmv_item = QTableWidgetItem(str(bdmv_index))
            bdmv_item.setData(Qt.ItemDataRole.UserRole, str(mpls_no_ext or ''))
            self.table2.setItem(row_i, bdmv_col, bdmv_item)
            self._apply_movie_mode_table2_chapter_widgets(
                row_i, labels, mpls_no_ext, connect_end_handler=True)
            self.table2.setItem(row_i, m2ts_col, QTableWidgetItem(', '.join(m2ts_files)))
            if m2ts_detail_col >= 0:
                detail_txt = ''
                try:
                    detail_txt = self._m2ts_file_detail_from_mpls_path(mpls_full)
                except Exception:
                    detail_txt = ''
                self.table2.setItem(row_i, m2ts_detail_col, QTableWidgetItem(detail_txt))
            self.table2.setItem(row_i, duration_col, QTableWidgetItem(get_time_str(total_time)))

            prev_lang = prev_lang_by_mpls.get(mpls_no_ext, '').strip()
            prev_auto_lang = prev_auto_lang_by_mpls.get(mpls_no_ext, '').strip()
            if prev_lang and prev_auto_lang and prev_lang != prev_auto_lang:
                final_lang = prev_lang
            elif prev_lang and not prev_auto_lang:
                final_lang = prev_lang
            else:
                final_lang = auto_lang
            lang_combo = self.create_language_combo(final_lang)
            lang_combo._auto_lang = auto_lang
            self.table2.setItem(row_i, language_col, None)
            self.table2.setCellWidget(row_i, language_col, lang_combo)

            prev_name, prev_auto = prev_name_by_mpls.get(mpls_no_ext, ('', ''))
            if prev_name and prev_auto and prev_name != prev_auto:
                final_text = prev_name
            else:
                final_text = auto_name
            if output_col >= 0:
                out_item = QTableWidgetItem(final_text)
                out_item.setData(Qt.ItemDataRole.UserRole, auto_name)
                self.table2.setItem(row_i, output_col, out_item, editable=True)

            if function_id == 4:
                self.ensure_encode_row_widgets(row_i)
            if play_col >= 0:
                btn_play = QToolButton(self.table2)
                btn_play.setText(self.t('play'))
                btn_play.clicked.connect(partial(self.on_play_table2_disc_row, row_i, bdmv_col, m2ts_col))
                self.table2.setItem(row_i, play_col, None)
                self.table2.setCellWidget(row_i, play_col, btn_play)

            configuration[row_i] = {
                'folder': folder,
                'selected_mpls': mpls_no_ext,
                'bdmv_index': bdmv_index,
                'chapter_index': 1,
                'offset': '0',
                'disc_output_name': disc_name,
                'output_name': final_text,
            }

        self._movie_configuration = configuration
        try:
            self._last_configuration_34 = {int(k): dict(v) for k, v in configuration.items()}
        except Exception:
            self._last_configuration_34 = dict(configuration)
        if function_id in (3, 4, 5):
            self.refresh_sp_table(configuration)
        self._update_language_combo_enabled_state()
        self._finalize_movie_mode_table2_layout(labels)

    def _refresh_table1_remux_cmds(self):
        for _ in self._build_table1_remux_cmds():
            pass

    def _build_table1_remux_cmds(self) -> Generator[None, None, None]:
        if not hasattr(self, 'table1') or not self.table1:
            return
        cmd_col = BDMV_LABELS.index('remux_cmd')
        if self.table1.columnCount() <= cmd_col:
            return
        for row in range(self.table1.rowCount()):
            root_item = self.table1.item(row, 0)
            root = root_item.text().strip() if root_item and root_item.text() else ''
            if not root:
                continue
            info = self.table1.cellWidget(row, 2)
            if not isinstance(info, QTableWidget):
                continue
            selected_mpls_paths: list[str] = []
            for i in range(info.rowCount()):
                main_btn = info.cellWidget(i, MPLS_INFO_LABELS.index('main'))
                if isinstance(main_btn, QToolButton) and main_btn.isChecked():
                    mpls_item = info.item(i, 0)
                    if mpls_item and mpls_item.text().strip():
                        selected_mpls_paths.append(
                            os.path.normpath(os.path.join(root, 'BDMV', 'PLAYLIST', mpls_item.text().strip())))
            editor = self.table1.cellWidget(row, cmd_col)
            if not isinstance(editor, DiscCommandEdit):
                editor = DiscCommandEdit('', self.t('remux cmd'), self.table1)
                self.table1.setCellWidget(row, cmd_col, editor)
                self.table1.setRowHeight(row, max(self.table1.rowHeight(row), 220))
            if not selected_mpls_paths:
                editor.update_generated_command('', reset=True)
                yield
                continue
            auto_cmd_lines: list[str] = []
            total_paths = len(selected_mpls_paths)
            for idx_path, selected_mpls_path in enumerate(selected_mpls_paths):
                resolved_bdmv_index = self._resolve_bdmv_index_for_main_mpls(selected_mpls_path, row + 1)
                auto_cmd_lines.append(
                    self._build_main_remux_cmd_template(
                        selected_mpls_path,
                        resolved_bdmv_index,
                        root,
                        name_seq_index=idx_path,
                        name_seq_total=total_paths,
                    )
                )
                yield
            auto_cmd = '\n'.join([x for x in auto_cmd_lines if str(x).strip()])
            editor.update_generated_command(auto_cmd)

    def _resolve_bdmv_index_for_main_mpls(self, mpls_path: str, fallback_index: int) -> int:
        """Resolve bdmv_index from latest configuration using selected main mpls path."""
        try:
            target = os.path.normpath(str(mpls_path or '').strip())
        except Exception:
            target = ''
        if not target:
            return int(fallback_index)
        try:
            latest = getattr(self, '_last_configuration_34', {}) or {}
            for conf in latest.values():
                if not isinstance(conf, dict):
                    continue
                conf_mpls = os.path.normpath(str(conf.get('selected_mpls') or '') + '.mpls')
                if conf_mpls == target:
                    val = int(conf.get('bdmv_index') or 0)
                    if val > 0:
                        return val
        except Exception:
            pass
        return int(fallback_index)

    def _resolve_remux_output_folder(self, base_folder: str) -> str:
        if self.get_selected_function_id() == 4 and getattr(self, '_encode_input_mode', 'bdmv') == 'remux':
            remux_folder = self._normalize_path_input(
                self.remux_folder_path.text() if hasattr(self, 'remux_folder_path') else '')
            if remux_folder:
                folder_name = os.path.basename(remux_folder.rstrip(os.sep))
                if folder_name:
                    return os.path.join(base_folder, folder_name)
        return base_folder

    def _remux_dst_folder_for_cmd_template(self, root: str) -> str:
        """Folder passed to ``_make_main_mpls_remux_cmd`` when generating table1 remux text.

        Blu-ray Encode (function 4, Blu-ray source): mux into
        ``<output>/_encode_remux_stage/<disc-folder-name>/`` so it matches
        ``episodes_encode`` (the disc folder is ``basename(bdmv_path)``, using the main
        ``bdmv_folder_path`` rather than a table1 row root such as a product-code subfolder).
        """
        base_out = os.path.normpath(self.output_folder_path.text().strip()) if hasattr(self,
                                                                                        'output_folder_path') else ''
        if not base_out:
            return ''
        if self.get_selected_function_id() == 4 and getattr(self, '_encode_input_mode', 'bdmv') == 'bdmv':
            try:
                top = os.path.normpath(self.bdmv_folder_path.text().strip()) if hasattr(self,
                                                                                         'bdmv_folder_path') else ''
            except Exception:
                top = ''
            disc_bn = os.path.basename(os.path.normpath((top or root or '')).rstrip(os.sep)) or 'BDMV'
            return os.path.normpath(os.path.join(base_out, '_encode_remux_stage', disc_bn))
        return os.path.normpath(self._resolve_remux_output_folder(base_out))

    def _resync_episode_tables_from_main_mpls_selection(self) -> None:
        """After main MPLS toggles, refresh only affected main-mpls configuration."""
        if self.get_selected_function_id() not in (3, 4, 5) or self._is_movie_mode():
            return
        try:
            selected = self.get_selected_mpls_no_ext()
            if not selected:
                self.table2.setRowCount(0)
                self.refresh_sp_table({})
                self._last_configuration_34 = {}
                self._selected_main_mpls_prev = set()
                return
            current_set = {os.path.normpath(str(m)) for _, m in selected}
            prev_set = set(getattr(self, '_selected_main_mpls_prev', set()) or set())
            last_cfg = dict(getattr(self, '_last_configuration_34', {}) or {})
            sub_files: list[str] = []
            selected_fid = self.get_selected_function_id()
            if selected_fid == 4:
                labels = ENCODE_LABELS
            elif selected_fid == 5:
                labels = DIY_REMUX_LABELS
            else:
                labels = REMUX_LABELS
            try:
                sub_col = labels.index('sub_path')
                for r in range(self.table2.rowCount()):
                    it = self.table2.item(r, sub_col)
                    p = it.text().strip() if it and it.text() else ''
                    if p:
                        sub_files.append(p)
            except Exception:
                sub_files = []
            bs = BluraySubtitle(
                self.bdmv_folder_path.text(),
                sub_files,
                self.checkbox1.isChecked(),
                None,
                approx_episode_duration_seconds=self._get_approx_episode_duration_seconds(),
            )
            bs.bluray_folders = self._table1_bluray_folder_order()
            prev_folder_mains = self._folder_set_mains_from_configuration(last_cfg)
            cur_folder_mains = self._folder_set_mains_from_selected(selected)
            affected = self._folders_with_changed_main_selection(selected, last_cfg)
            if sub_files or not last_cfg or not prev_set:
                full_cfg = (
                    self._generate_configuration_from_ui_inputs()
                    if self.table2.rowCount() > 0
                    else bs.generate_configuration_from_selected_mpls(selected)
                )
                configuration = {
                    i: dict(c) if isinstance(c, dict) else c
                    for i, (_, c) in enumerate(sorted((full_cfg or {}).items(), key=lambda kv: int(kv[0])))
                }
            else:
                if not affected:
                    configuration = {
                        i: dict(c) if isinstance(c, dict) else c
                        for i, (_, c) in enumerate(sorted(last_cfg.items(), key=lambda kv: int(kv[0])))
                    }
                else:
                    merged_list: list[dict[str, int | str]] = []
                    for folder_norm in self._table1_bluray_folder_order():
                        if folder_norm in affected:
                            vol_pairs = [(f, m) for f, m in selected if os.path.normpath(str(f)) == folder_norm]
                            if vol_pairs:
                                part = bs._volume_configuration_no_sub_files(vol_pairs, cancel_event=None)
                                bi_merge = self._bdmv_index_for_table1_folder_norm(folder_norm)
                                if bi_merge > 0:
                                    self._merge_volume_part_from_last_cfg(part, last_cfg, bi_merge)
                                for _, c in sorted(part.items(), key=lambda kv: int(kv[0])):
                                    merged_list.append(dict(c))
                        else:
                            bi = self._bdmv_index_for_table1_folder_norm(folder_norm)
                            if bi <= 0:
                                continue
                            for _, c in sorted(last_cfg.items(), key=lambda kv: int(kv[0])):
                                if not isinstance(c, dict):
                                    continue
                                try:
                                    cbi = int(c.get('bdmv_index') or 0)
                                except Exception:
                                    cbi = 0
                                if cbi == bi:
                                    merged_list.append(dict(c))
                    configuration = {i: c for i, c in enumerate(merged_list)}
                    configuration = BluraySubtitle._finalize_configuration_episode_rows(configuration)
            self._selected_main_mpls_prev = current_set
            if configuration:
                # Keep table2 regeneration, but reconnect main-toggle path to incremental table3 updates.
                self.on_configuration(configuration, update_sp_table=False)
                # Recompute SP rows only for affected volumes using existing incremental methods.
                for folder_norm in sorted(affected):
                    bdmv_index = self._bdmv_index_for_table1_folder_norm(folder_norm)
                    if bdmv_index <= 0:
                        continue
                    prev_mains = set(prev_folder_mains.get(folder_norm, set()))
                    cur_mains = set(cur_folder_mains.get(folder_norm, set()))
                    to_add_sp = sorted(prev_mains - cur_mains)
                    to_remove_sp = sorted(cur_mains - prev_mains)

                    for mpls_no_ext in to_add_sp:
                        try:
                            self._add_or_update_table3_mpls_as_sp(int(bdmv_index), str(mpls_no_ext) + '.mpls')
                        except Exception:
                            print_exc_terminal()
                    for mpls_no_ext in to_remove_sp:
                        try:
                            self._remove_table3_rows_for_main_mpls(int(bdmv_index), str(mpls_no_ext) + '.mpls')
                        except Exception:
                            print_exc_terminal()
                try:
                    self._recompute_sp_output_names()
                except Exception:
                    pass
            else:
                self.table2.setRowCount(0)
                self.refresh_sp_table({})
        except Exception:
            print_exc_terminal()

    def _remove_table3_rows_for_main_mpls(self, bdmv_index: int, mpls_path: str):
        """Remove table3 rows that correspond to a now-selected main MPLS."""
        if not hasattr(self, 'table3') or not self.table3:
            return
        if self.table3.columnCount() <= 0:
            return
        try:
            bdmv_col = ENCODE_SP_LABELS.index('bdmv_index')
            mpls_col = ENCODE_SP_LABELS.index('mpls_file')
            m2ts_col = ENCODE_SP_LABELS.index('m2ts_file')
            out_col = ENCODE_SP_LABELS.index('output_name')
        except Exception:
            return
        try:
            chapter = Chapter(mpls_path)
            idx_to_m2ts, _ = get_index_to_m2ts_and_offset(chapter)
            ordered: list[str] = []
            for k in sorted(idx_to_m2ts.keys()):
                v = str(idx_to_m2ts.get(k) or '').strip()
                if v and v not in ordered:
                    ordered.append(v)
            target_m2ts = ','.join(ordered)
        except Exception:
            target_m2ts = ''
        target_mpls = os.path.basename(mpls_path)
        for r in range(self.table3.rowCount() - 1, -1, -1):
            try:
                rb = int(self.table3.item(r, bdmv_col).text().strip()) if self.table3.item(r, bdmv_col) else 0
            except Exception:
                rb = 0
            if rb != int(bdmv_index):
                continue
            rm = self.table3.item(r, mpls_col).text().strip() if self.table3.item(r, mpls_col) else ''
            if rm != target_mpls:
                continue
            out_item = self.table3.item(r, out_col)
            if self._is_auto_chapter_segment_sp_item(out_item):
                continue
            r2 = self.table3.item(r, m2ts_col).text().strip() if self.table3.item(r, m2ts_col) else ''
            if target_m2ts and r2 != target_m2ts:
                continue
            self.table3.removeRow(r)

    def _align_output_rows_to_selected_discs(self) -> None:
        """Keep edited output cells with their source before regenerating names."""
        labels = ENCODE_LABELS if self.get_selected_function_id() == 4 else (
            DIY_REMUX_LABELS if self.get_selected_function_id() == 5 else REMUX_LABELS)
        bdmv_col = labels.index('bdmv_index')
        selected = self.get_selected_mpls_no_ext()
        selected_order = {os.path.normpath(path): index for index, (_, path) in enumerate(selected)}
        disc_indices = {os.path.normpath(path): self._bdmv_index_for_table1_folder_norm(folder)
                        for folder, path in selected}
        retained = []
        for row in reversed(range(self.table2.rowCount())):
            item = self.table2.item(row, bdmv_col)
            source = str(item.data(Qt.ItemDataRole.UserRole) or '') if item else ''
            key = os.path.normpath(source) if source else ''
            if key not in selected_order:
                self.table2.removeRow(row)
                continue
            item.setText(str(disc_indices[key]))
            retained.append((selected_order[key], row, item))
        for target, (_, _, item) in enumerate(sorted(retained, key=lambda entry: entry[:2])):
            source = item.row()
            if source != target:
                self.table2.model().moveRows(QModelIndex(), source, 1, QModelIndex(), target)

    def on_disc_table_changed(self) -> None:
        """Rebuild derived outputs from the visible disc selection and order."""
        if getattr(self, '_disc_refresh_active', False):
            self._disc_refresh_pending = True
            return
        self._disc_refresh_active = True
        try:
            self.altered = True
            self._retire_sp_table_scan()
            function_id = self.get_selected_function_id()
            if function_id in (3, 4, 5):
                self._align_output_rows_to_selected_discs()
                self._refresh_track_selection_config_for_selected_main()
                self._full_refresh_remux_encode_tables_for_mode()
                self._refresh_table1_remux_cmds()
            elif function_id == 1 and self.table2.rowCount():
                if not self.get_selected_mpls_no_ext():
                    for row in range(self.table2.rowCount()):
                        for label in ('bdmv_index', 'chapter_index', 'offset', 'ep_duration'):
                            column = SUBTITLE_LABELS.index(label)
                            self.table2.removeCellWidget(row, column)
                            self.table2.setItem(row, column, None)
                elif self._is_movie_mode():
                    self._refresh_movie_subtitle_table2()
                else:
                    self.on_subtitle_drop()
        finally:
            self._disc_refresh_active = False
            # Busy-dialog updates can deliver another checkbox or sort event.
            # Rebuild once more from the final state after the outer refresh.
            if getattr(self, '_disc_refresh_pending', False):
                self._disc_refresh_pending = False
                QTimer.singleShot(0, self.on_disc_table_changed)

    def _table1_bluray_folder_order(self) -> list[str]:
        out: list[str] = []
        try:
            for r in range(self.table1.rowCount()):
                it = self.table1.item(r, 0)
                if it and str(it.text() or '').strip():
                    out.append(os.path.normpath(it.text().strip()))
        except Exception:
            pass
        return out

    def _update_main_row_play_button(self):
        subtitle = self._has_subtitle_in_table2()
        for bdmv_index in range(self.table1.rowCount()):
            info: QTableWidget = self.table1.cellWidget(bdmv_index, 2)
            if not info:
                continue
            for mpls_index in range(info.rowCount()):
                main_btn: QToolButton = info.cellWidget(mpls_index, MPLS_INFO_LABELS.index('main'))
                if main_btn and main_btn.isChecked():
                    play_btn = info.cellWidget(mpls_index, MPLS_INFO_LABELS.index('play'))
                    if play_btn:
                        play_btn.setProperty('action', 'preview' if subtitle else 'play')
                        play_btn.setText(self.t('preview') if subtitle else self.t('play'))
                        info.resizeColumnsToContents()

    def get_mkv_files_in_table_order(self):
        """Return MKV paths in their current visible table order."""
        path_col = 0 if self.get_selected_function_id() == 2 else 1
        mkv_files = []
        for row_index in range(self.table2.rowCount()):
            item = self.table2.item(row_index, path_col)
            if item and item.text():
                mkv_files.append(item.text())
        return mkv_files

    def on_bdmv_folder_path_change(self):
        if self._close_pending:
            return
        self._bdmv_load_pending = True
        self._bdmv_load_replaced = self._bdmv_load_dialog is not None
        self._cancel_subtitle_folder_scan()
        self._remux_cmd_refresh_timer.stop()
        if self._disc_scan_worker is not None:
            self._disc_scan_worker.cancel_event.set()
        elif self._bdmv_load_dialog is not None:
            if self._bdmv_table_updates is not None:
                self._bdmv_source_state_path = None
            self._retire_sp_table_scan()
            self._finish_bdmv_load()
        self._bdmv_load_timer.start()

    def _start_bdmv_load(self) -> None:
        if self._close_pending or self._disc_scan_worker is not None or self._bdmv_load_dialog is not None:
            return
        raw = self.bdmv_folder_path.text()
        path = self._normalize_path_input(raw)
        if raw.strip().startswith('file://') and path and path != raw.strip():
            with QSignalBlocker(self.bdmv_folder_path):
                self.bdmv_folder_path.setText(path)

        function_id = self.get_selected_function_id()
        self._retire_sp_table_scan()
        if function_id == 4 and self._encode_input_mode == 'remux':
            self._bdmv_load_pending = False
            return
        if not path:
            if function_id == 4:
                self._vpy_scope = None
            self._bdmv_load_pending = False
            self._bdmv_source_state_path = ''
            self._clear_bdmv_tables(keep_secondary_table=function_id in (1, 2))
            output = self.output_folder_path.text().strip()
            if output == self._auto_output_folders.get(function_id):
                self._auto_output_folders[function_id] = ''
                self.output_folder_path.clear()
                self._remux_cmd_refresh_timer.stop()
            if self.subtitle_folder_path.text().strip():
                self.on_subtitle_folder_path_change()
            return

        self._bdmv_load_replaced = False
        self._bdmv_load_dialog = ScanProgressDialog(self, self.t('Loading...'), self.t('Cancel'))
        self._bdmv_load_dialog.setLabelText(self.t('Scanning for Blu-ray discs...'))
        self._apply_window_opacity(self._bdmv_load_dialog)
        self._bdmv_load_dialog.cancel_requested.connect(self._cancel_bdmv_load)
        self._bdmv_load_dialog.finished.connect(self._on_bdmv_progress_finished)
        if function_id == 1 and self._iso_playlist_temp is None:
            try:
                self._iso_playlist_temp = tempfile.TemporaryDirectory(prefix='bluraysubtitle-playlists-')
            except OSError as error:
                self._bdmv_source_state_path = ''
                self._clear_bdmv_tables(keep_secondary_table=True)
                self._finish_bdmv_load(str(error))
                return
        temporary_folder = self._iso_playlist_temp.name if self._iso_playlist_temp is not None else ''
        state_path = os.path.normcase(os.path.abspath(path))
        previous_order = self._table1_bluray_folder_order() if state_path == self._bdmv_source_state_path else []
        for table in (self.table1, self.table2, self.table3):
            table.setEnabled(False)
        worker = DiscScanWorker(
            path, function_id, self._is_movie_mode(), temporary_folder, self._iso_playlist_cache, previous_order, self,
        )
        self._disc_scan_worker = worker
        self._bdmv_load_cancel_event = worker.cancel_event
        worker.progress.connect(self._on_bdmv_scan_progress)
        worker.sources_found.connect(self._on_bdmv_sources_found)
        worker.playlists_ready.connect(self._on_bdmv_playlists_ready)
        worker.finished.connect(self._on_bdmv_scan_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _cancel_bdmv_load(self) -> None:
        cancel_event = self._bdmv_load_cancel_event
        if cancel_event is not None:
            cancel_event.set()
        self._bdmv_load_dialog.setLabelText(self.t('Canceling...'))
        self._bdmv_load_dialog.bar.setRange(0, 0)

    def _on_bdmv_scan_progress(self, text: str, values: object) -> None:
        worker = self._disc_scan_worker
        if worker is not None and worker is self.sender() and not worker.cancel_event.is_set():
            self._bdmv_load_dialog.setLabelText(self.t(text).format(**values))

    def _on_bdmv_sources_found(self, sources: tuple[str, ...]) -> None:
        worker = self._disc_scan_worker
        if worker is None or worker is not self.sender() or worker.cancel_event.is_set():
            return
        state_path = os.path.normcase(os.path.abspath(worker.source_folder))
        function_id = worker.function_id

        def add_sources() -> Generator[None, None, None]:
            source_changed = state_path != self._bdmv_source_state_path
            self._bdmv_source_state_path = None
            previous_checks = {
                self.table1.item(row, 0).text(): self.table1.item(row, 0).checkState()
                for row in range(self.table1.rowCount()) if self.table1.item(row, 0)
            } if not source_changed else {}
            if source_changed or not sources:
                self._clear_bdmv_tables(keep_secondary_table=function_id in (1, 2))
            table1_labels = DIY_BDMV_LABELS if function_id == 5 else BDMV_LABELS
            self.table1.setColumnCount(len(table1_labels))
            self._set_table_headers(self.table1, table1_labels)
            self.table1.setRowCount(0)
            self.table1.setRowCount(len(sources))
            self.table1.horizontalScrollBar().setValue(0)
            for row, source in enumerate(sources):
                source_item = QTableWidgetItem(os.path.normpath(source))
                source_item.setToolTip(source_item.text())
                source_item.setFlags(source_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                source_item.setCheckState(previous_checks.get(source_item.text(), Qt.CheckState.Checked))
                with QSignalBlocker(self.table1):
                    self.table1.setItem(row, 0, source_item)
                self.table1.setRowHeight(row, 220)
                yield
            self._resize_table_columns_for_language(self.table1)

        self._run_bdmv_table_updates(add_sources())

    def _on_bdmv_playlists_ready(self, row: int, disc: DiscPlaylists) -> None:
        worker = self._disc_scan_worker
        if worker is not None and worker is self.sender() and not worker.cancel_event.is_set():
            self._run_bdmv_table_updates(self._build_disc_row(row, disc, worker.function_id))

    def _on_bdmv_scan_finished(self) -> None:
        worker = self.sender()
        if worker is None or worker is not self._disc_scan_worker:
            return
        self._disc_scan_worker = None
        self._iso_playlist_cache = worker.cache
        current_path = self._normalize_path_input(self.bdmv_folder_path.text())
        self._bdmv_load_replaced |= (
            current_path != worker.source_folder or self.get_selected_function_id() != worker.function_id
            or self._is_movie_mode() != worker.movie_mode
            or (worker.function_id == 4 and self._encode_input_mode == 'remux')
        )
        if self._close_pending or self._bdmv_load_replaced:
            self._finish_bdmv_load()
            return
        error = self._bdmv_load_error or worker.error
        function_id = worker.function_id
        if worker.was_canceled or worker.cancel_event.is_set() or error:
            self._bdmv_source_state_path = ''
            self._clear_bdmv_tables(keep_secondary_table=function_id in (1, 2))
            self._finish_bdmv_load(error)
            return

        self._bdmv_load_dialog.setLabelText(self.t('Updating table rows...'))
        self._bdmv_inventory = worker.discs
        has_discs = bool(worker.discs)
        output = self.output_folder_path.text().strip()
        if not output or output == self._auto_output_folders.get(function_id):
            auto_output = os.path.normpath(os.path.dirname(current_path))
            self._auto_output_folders[function_id] = auto_output
            self.output_folder_path.setText(auto_output)
            self._remux_cmd_refresh_timer.stop()

        def apply_inventory() -> Generator[None, None, None]:
            self._bdmv_source_state_path = os.path.normcase(os.path.abspath(current_path))
            self._resize_table_columns_for_language(self.table1)
            self._scroll_table_to_primary_column(self.table1)
            self.table1.sync_selection()
            self.altered = True
            if has_discs and function_id in (3, 4, 5):
                yield
                self._refresh_track_selection_config_for_selected_main()
                yield
                yield from self._build_remux_encode_tables_for_mode()
                if self._is_movie_mode():
                    yield from self._build_table1_remux_cmds()
            elif has_discs and function_id == 1:
                # Preserve manually loaded subtitle rows and bind them to the new main playlists.
                if self._is_movie_mode():
                    rows = self._subtitle_durations_from_table()
                    if rows or not self.subtitle_folder_path.text().strip():
                        self._refresh_movie_subtitle_table2([(path, get_time_str(value)) for path, value in rows.items()])
                elif self.table2.rowCount() and not self.subtitle_folder_path.text().strip():
                    self.on_subtitle_drop()

        self._run_bdmv_table_updates(apply_inventory())

    def _run_bdmv_table_updates(self, updates: Generator[None, None, None]) -> None:
        """Populate widgets in short turns so the scan dialog can paint and cancel."""
        if self._bdmv_table_updates is not None:
            # New results can arrive while the previous disc's rows are still being added.
            self._bdmv_table_update_queue.append(updates)
            return
        self._bdmv_table_updates = updates

        def apply_batch():
            if self._bdmv_table_updates is not updates:
                return
            if self._bdmv_load_cancel_event.is_set():
                if self._disc_scan_worker is None:
                    self._bdmv_source_state_path = ''
                    self._clear_bdmv_tables(keep_secondary_table=self.get_selected_function_id() in (1, 2))
                    self._finish_bdmv_load()
                return
            deadline = monotonic() + 0.012
            try:
                while self._bdmv_table_updates is updates and monotonic() < deadline:
                    next(updates)
            except StopIteration:
                if self._bdmv_table_updates is updates:
                    self._bdmv_table_updates = None
                    if self._bdmv_table_update_queue:
                        self._run_bdmv_table_updates(self._bdmv_table_update_queue.popleft())
                    elif self._disc_scan_worker is None and getattr(self, '_sp_scan_thread', None) is None:
                        self._finish_bdmv_load()
                return
            except Exception:
                if self._bdmv_table_updates is not updates:
                    return
                error = traceback.format_exc()
                if self._disc_scan_worker is not None:
                    self._bdmv_load_error = error
                    self._bdmv_load_cancel_event.set()
                else:
                    self._bdmv_source_state_path = ''
                    self._clear_bdmv_tables(keep_secondary_table=self.get_selected_function_id() in (1, 2))
                    self._finish_bdmv_load(error)
                return
            if self._bdmv_table_updates is updates:
                QTimer.singleShot(1, apply_batch)
            else:
                updates.close()

        QTimer.singleShot(0, apply_batch)

    def _finish_bdmv_load(self, error: str = '') -> None:
        self._bdmv_table_update_queue.clear()
        updates, self._bdmv_table_updates = self._bdmv_table_updates, None
        if updates is not None and not updates.gi_running:
            updates.close()
        dialog = self._bdmv_load_dialog
        if dialog is not None:
            if error and not self._close_pending and not self._bdmv_load_replaced:
                dialog.finished.connect(lambda: QTimer.singleShot(0, lambda: self._show_error_dialog(error)))
            dialog.finish()

    def _on_bdmv_progress_finished(self) -> None:
        self._bdmv_load_dialog = None
        self._bdmv_load_cancel_event = None
        self._bdmv_load_error = ''
        self._bdmv_inventory = {}
        for table in (self.table1, self.table2, self.table3):
            table.setEnabled(True)
        self._bdmv_load_pending = self._bdmv_load_replaced and not self._close_pending
        self._bdmv_load_replaced = False
        if self._bdmv_load_pending:
            self._bdmv_load_timer.start()
        elif (not self._close_pending and self.subtitle_folder_path.text().strip()
              and (self._bdmv_source_state_path or self.get_selected_function_id() in (1, 2))):
            self.on_subtitle_folder_path_change()
        if self.get_selected_function_id() == 4 and not self._bdmv_load_pending:
            self._refresh_encode_vpy_bindings()

    def _loaded_playlist(self, path: str) -> PlaylistInventory | None:
        if not self._bdmv_inventory:
            return None
        path = os.path.normpath(path)
        root = self._bdmv_root_from_mpls_path(path)
        disc = self._bdmv_inventory.get(root)
        return disc.playlists.get(path) if disc is not None else None

    def _clear_bdmv_tables(self, *, keep_secondary_table: bool = False) -> None:
        with QSignalBlocker(self.table1):
            self.table1.setRowCount(0)
        self.table1.sync_selection()
        if not keep_secondary_table:
            self.table2.setRowCount(0)
        self.table3.setRowCount(0)
        self._last_configuration_34 = {}
        self._last_config_inputs = {}
        self._movie_configuration = {}
        self._whole_main_match_track_info_by_main = {}
        self._selected_main_mpls_prev = set()
        self._available_track_selection_config = {}
        self._track_selection_config = {}
        self._track_convert_config = {}
        self._track_lossless_audio_config = {}
        self._track_language_config = {}
        self._sp_index_by_bdmv = {}
        self._sp_scan_completed = False
        self._sp_scan_error = ''
        self.altered = True

    def _build_disc_row(self, row: int, disc: DiscPlaylists, function_id: int) -> Generator[None, None, None]:
        info_headers = list(MPLS_INFO_TRACKS_LABELS if function_id in (3, 4, 5) else MPLS_INFO_LABELS)
        chapter_label = self.t('view chapters')
        timing_label = self.t('view timing')
        main_label = self.t('main')
        play_label = self.t('play')
        track_label = self.t('edit tracks')
        show_tracks = function_id != 5 or self.diy_simple_radio.isChecked()
        source_path = disc.source_path
        table_widget = SelectionTableWidget()
        table_widget.setObjectName('playlistTable')
        table_widget.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._set_compact_table(table_widget, row_height=20, header_height=20)
        table_widget.setColumnCount(len(info_headers))
        self._set_table_headers(table_widget, info_headers)
        table_widget.setRowCount(len(disc.chapters))
        self.table1.setItem(row, 1, QTableWidgetItem(disc.size))
        self.table1.setCellWidget(row, 2, table_widget)
        for mpls_n, (mpls_path, chapter) in enumerate(disc.chapters.items()):
            mpls_file = os.path.basename(mpls_path)
            table_widget.setItem(mpls_n, 0, QTableWidgetItem(mpls_file))
            table_widget.item(mpls_n, 0).setData(Qt.ItemDataRole.UserRole, mpls_path)
            table_widget.setItem(mpls_n, 1, QTableWidgetItem(get_time_str(chapter.get_total_time())))
            btn1 = QToolButton()
            btn1.setText(chapter_label)
            btn1.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            table_widget.setCellWidget(mpls_n, info_headers.index('chapters'), btn1)
            timing_button = QToolButton()
            timing_button.setText(timing_label)
            timing_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            timing_button.clicked.connect(partial(self.on_view_mpls_play_items, mpls_path))
            table_widget.setCellWidget(mpls_n, info_headers.index('m2ts_timing'), timing_button)
            btn2 = QToolButton()
            btn2.setObjectName('mainPlaylistToggle')
            btn2.setCheckable(True)
            btn2.setToolTip(main_label)
            btn2.setAccessibleName(main_label)
            btn2.setChecked(mpls_path in disc.main_playlists)
            btn2.clicked.connect(partial(self.on_button_main, mpls_path))
            btn1.clicked.connect(
                lambda _checked=False, path=mpls_path, source=source_path, main=btn2:
                self.on_button_click(path, main.isChecked(),
                                     self._bdmv_index_for_table1_folder_norm(source)))
            table_widget.setCellWidget(mpls_n, info_headers.index('main'), btn2)
            btn3 = QToolButton()
            btn3.setText(play_label)
            btn3.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn3.setProperty('action', 'play')
            btn3.setEnabled(disc.root == source_path)
            if disc.root != source_path:
                btn3.setToolTip(self.t('ISO input does not support preview'))
            btn3.clicked.connect(partial(self.on_button_play, mpls_path, btn3))
            table_widget.setCellWidget(mpls_n, info_headers.index('play'), btn3)
            if function_id in (3, 4, 5):
                btn4 = QToolButton()
                btn4.setText(track_label)
                if show_tracks:
                    btn4.clicked.connect(partial(self.on_edit_tracks_from_mpls, mpls_path))
                else:
                    btn4.setEnabled(False)
                table_widget.setCellWidget(mpls_n, info_headers.index('tracks'), btn4)
            yield
        self._resize_table_columns_for_language(table_widget)
        if function_id in (3, 4):
            self.table1.setCellWidget(
                row, BDMV_LABELS.index('remux_cmd'), DiscCommandEdit('', self.t('remux cmd'), self.table1),
            )

    def remux_episodes(self):
        """Capture the ready Remux GUI state into one request and start its worker.

        ``main`` calls this only after the BDMV SP scan has completed. This
        method must not refresh table1/table2/table3: it snapshots their current
        visible values, performs deterministic preflight, and gives the immutable
        request to the worker.
        """
        if (
                bool(getattr(self, '_close_pending', False))
                or getattr(self, '_current_cancel_event', None) is not None
        ):
            return False
        try:
            output_folder = os.path.normpath(
                self.output_folder_path.text().strip()
            ) if hasattr(self, 'output_folder_path') else ''
            if not output_folder:
                raise ValueError(self.t('Output folder is not selected'))
            if not os.path.isdir(output_folder):
                raise FileNotFoundError(self.t('Output folder does not exist'))

            selected_mpls = self.get_selected_mpls_no_ext()
            normalized_selected_mpls: list[tuple[str, str]] = []
            for folder, mpls_no_extension in selected_mpls:
                folder_path = os.path.normpath(str(folder or '').strip())
                playlist_path = os.path.normpath(str(mpls_no_extension or '').strip())
                playlist_file = playlist_path if playlist_path.lower().endswith('.mpls') else f'{playlist_path}.mpls'
                if not os.path.isfile(playlist_file):
                    raise FileNotFoundError(
                        self.t('Selected main playlist does not exist: {path}').format(path=playlist_file)
                    )
                normalized_selected_mpls.append((folder_path, os.path.splitext(playlist_file)[0]))

            configuration = (
                self._configuration_for_service_run()
                if selected_mpls or self.table2.rowCount()
                else {}
            )
            sub_files = [
                self.table2.item(row, 0).text() if self.table2.item(row, 0) else ''
                for row in range(self.table2.rowCount())
            ]
            episode_output_names = self._get_episode_output_names_from_table2()
            episode_subtitle_languages = self._get_episode_subtitle_languages_from_table2()

            sp_entries = (
                [
                    SpEntry.from_mapping(self._table3_get_sp_entry_for_row(row))
                    for row in range(self.table3.rowCount())
                ]
                if hasattr(self, 'table3')
                else []
            )
            if not configuration and not any(
                    entry.selected and entry.output_name for entry in sp_entries):
                raise ValueError(self.t('Task configuration is empty'))
            if len(episode_output_names) != len(configuration):
                raise ValueError(self.t(
                    'The number of episode output names ({name_count}) must match the task row count ({row_count})'
                ).format(name_count=len(episode_output_names), row_count=len(configuration)))
            if len(episode_subtitle_languages) != len(configuration):
                raise ValueError(self.t(
                    'The number of subtitle languages ({language_count}) must match the task row count ({row_count})'
                ).format(language_count=len(episode_subtitle_languages), row_count=len(configuration)))
            for row_number, output_name in enumerate(episode_output_names, start=1):
                if not str(output_name or '').strip():
                    raise ValueError(
                        self.t('Episode output name is empty in row {row}').format(row=row_number)
                    )

            dovi_checkbox = getattr(self, 'mux_dolby_vision_checkbox', None)
            flac_checkbox = getattr(self, 'remux_flac_checkbox', None)
            if dovi_checkbox is None:
                raise RuntimeError(self.t('Dolby Vision option is unavailable'))
            if flac_checkbox is None:
                raise RuntimeError(self.t('FLAC audio conversion option is unavailable'))
            request = RemuxRequest(
                bdmv_path=os.path.normpath(self.bdmv_folder_path.text().strip()),
                subtitle_files=tuple(sub_files),
                complete_bluray_folder=bool(self.checkbox1.isChecked()),
                output_folder=output_folder,
                configuration=copy.deepcopy(configuration),
                selected_mpls=tuple(normalized_selected_mpls),
                sp_entries=tuple(sp_entries),
                episode_output_names=tuple(episode_output_names),
                episode_subtitle_languages=tuple(episode_subtitle_languages),
                language_code=str(
                    getattr(self, '_language_code', CURRENT_UI_LANGUAGE) or CURRENT_UI_LANGUAGE
                ),
                movie_mode=bool(self._is_movie_mode()),
                mux_dolby_vision=bool(dovi_checkbox.isChecked()),
                convert_lossless_audio_to_flac=bool(flac_checkbox.isChecked()),
                convert_immersive_audio_to_flac=(
                    self._app_config.remux.convert_immersive_audio_to_flac
                ),
                save_audio_gaps=self._app_config.remux.save_audio_gaps,
                allow_partial_missing_non_video_tracks=(
                    bool(getattr(
                        getattr(self._app_config, 'remux', None),
                        'allow_partial_missing_non_video_tracks',
                        False,
                    ))
                ),
                audio_encoding=self._captured_audio_encoding_settings(),
                track_selection_config=copy.deepcopy(getattr(self, '_track_selection_config', {}) or {}),
                track_language_config=copy.deepcopy(getattr(self, '_track_language_config', {}) or {}),
                main_alternate_mpls={
                    str(main_path): tuple(
                        os.path.normpath(str(path))
                        for path in (info.get('mpls_paths') or ())
                        if str(path).strip()
                    )
                    for main_path, info in (
                        getattr(self, '_whole_main_match_track_info_by_main', {}) or {}
                    ).items()
                },
            )
        except Exception:
            self._show_error_dialog(
                f"{self.t('Failed to build the task from the current GUI configuration')}"
                f"\n\n{traceback.format_exc()}"
            )
            return False

        cancel_event = threading.Event()
        self._current_cancel_event = cancel_event
        self._exe_button_default_text = self.exe_button.text()
        self._update_exe_button_progress(0, 'Preparing')

        self._remux_thread = QThread(self)
        self._remux_worker = RemuxWorker(request, cancel_event)
        self._remux_worker.moveToThread(self._remux_thread)
        self._remux_thread.started.connect(self._remux_worker.run)
        self._remux_worker.progress.connect(self._on_exe_button_progress_value)
        self._remux_worker.label.connect(self._on_exe_button_progress_text)

        if isinstance(self._remux_worker, QObject):
            for terminal_signal in (
                    self._remux_worker.finished,
                    self._remux_worker.finished_with_warnings,
                    self._remux_worker.canceled,
                    self._remux_worker.failed,
            ):
                terminal_signal.connect(self._remux_worker.deleteLater)
                terminal_signal.connect(self._remux_thread.quit)
            self._remux_thread.finished.connect(self._remux_thread.deleteLater)

        def cleanup():
            self._current_cancel_event = None
            self._reset_exe_button()
            self.exe_button.setEnabled(True)
            self._remux_thread = None
            self._remux_worker = None

        def on_finished():
            cleanup()
            self._show_bottom_message('Blu-ray remux completed!')

        def on_canceled():
            cleanup()

        def on_finished_with_warnings(message: str):
            cleanup()
            title = self.t('Blu-ray remux completed with warnings')
            self._show_bottom_message('Blu-ray remux completed with warnings')
            AnimatedMessageBox.warning(self, title, message)

        def on_failed(message: str):
            cleanup()
            self._show_error_dialog(message)

        self._remux_worker.finished.connect(on_finished)
        self._remux_worker.finished_with_warnings.connect(on_finished_with_warnings)
        self._remux_worker.canceled.connect(on_canceled)
        self._remux_worker.failed.connect(on_failed)
        self._remux_thread.start()
        return True
