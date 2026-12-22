"""Auto-generated split target: misc_workflows."""
import os
from pathlib import Path
import threading
from typing import Optional

from src.bdmv import Chapter
from src.bdmv.episodes import EpisodePlan
from src.core import disc_files
from src.bdmv.extra_content import extra_content
from src.bdmv.menu_ocr import MenuOCR
from src.bdmv.navigation import Navigation, read_navigation
from src.core.app_config import RemuxPreferences
from src.core.filenames import DiscBatchNames, FilenamePreferences, safe_menu_text
from src.core import DEFAULT_APPROX_EPISODE_DURATION_SECONDS
from src.exports.utils import get_time_str
from src.runtime.remux import movie_output_names
from src.runtime.sp import m2ts_file_detail_segments_contained_in, filter_m2ts_file_detail_by_basenames
from .media_info_and_track_mapping import MediaInfoTrackMappingMixin
from .service_base import BluraySubtitleServiceBase
from .. import TaskCancelled

_SP_ORPHAN_M2TS_SKIP_DURATION_BYTES = 512 * 1024
_MOVIE_SP_MAIN_DURATION_EPS = 0.001


def planned_episode_rows(folder, playlist, index, title, plan):
    """Seed the same chapter ranges for output rows and subtitle assignments."""
    for window in plan.windows:
        yield dict(folder=folder, selected_mpls=playlist, bdmv_index=index, chapter_index=window.first,
                   end_at_chapter=window.after, offset=get_time_str(window.offset), disc_output_name=title)


def _movie_sp_duration_matches_main(sp_duration_sec: float, main_duration_sec: float) -> bool:
    """True when SP playlist duration equals main feature (movie mode default-uncheck)."""
    try:
        main_d = float(main_duration_sec)
        sp_d = float(sp_duration_sec)
    except Exception:
        return False
    if main_d < 0:
        return False
    return abs(sp_d - main_d) < _MOVIE_SP_MAIN_DURATION_EPS


def _movie_main_duration_by_bdmv_from_mpls_paths(
        selected_main_by_bdmv: dict[int, list[str]],
) -> dict[int, float]:
    out: dict[int, float] = {}
    for bdmv_index, paths in (selected_main_by_bdmv or {}).items():
        try:
            bi = int(bdmv_index)
        except Exception:
            continue
        if bi <= 0 or bi in out:
            continue
        for p in paths or []:
            mp = os.path.normpath(str(p or ''))
            if not mp or not disc_files.isfile(mp):
                continue
            try:
                out[bi] = float(Chapter(mp).get_total_time())
            except Exception:
                pass
            break
    return out


class MiscWorkflowsMixin(BluraySubtitleServiceBase):
    @staticmethod
    def _group_selected_mpls_by_folder_runs(selected_mpls: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
        if not selected_mpls:
            return []
        groups: list[list[tuple[str, str]]] = []
        cur_fn = os.path.normpath(str(selected_mpls[0][0]))
        cur: list[tuple[str, str]] = [selected_mpls[0]]
        for t in selected_mpls[1:]:
            fn = os.path.normpath(str(t[0]))
            if fn == cur_fn:
                cur.append(t)
            else:
                groups.append(cur)
                cur_fn = fn
                cur = [t]
        groups.append(cur)
        return groups

    def _volume_configuration_no_sub_files(
            self,
            volume_selected: list[tuple[str, str]],
            cancel_event: Optional[threading.Event] = None,
            episode_plans: dict[str, EpisodePlan] | None = None,
    ) -> dict[int, dict[str, int | str]]:
        """Episode rows for one disc's selected main MPLS list (no subtitle files). Keys 0..n-1 local."""
        if self.sub_files:
            raise ValueError('_volume_configuration_no_sub_files requires empty sub_files')
        if not volume_selected:
            return {}
        configuration: dict[int, dict[str, int | str]] = {}
        sub_index = 0
        fallback = float(
            getattr(self, 'approx_episode_duration_seconds', DEFAULT_APPROX_EPISODE_DURATION_SECONDS)
            or DEFAULT_APPROX_EPISODE_DURATION_SECONDS)
        folder_to_bdmv_index: dict[str, int] = {}
        for i, f in enumerate(getattr(self, 'bluray_folders', []) or []):
            try:
                folder_to_bdmv_index[os.path.normpath(str(f))] = int(i + 1)
            except Exception:
                pass
        for folder, selected_mpls_no_ext in volume_selected:
            if cancel_event and cancel_event.is_set():
                raise TaskCancelled()
            folder_n = os.path.normpath(str(folder))
            if folder_n not in folder_to_bdmv_index:
                folder_to_bdmv_index[folder_n] = len(folder_to_bdmv_index) + 1
            bdmv_index = folder_to_bdmv_index[folder_n]
            disc_output_name = self._resolve_disc_output_name(selected_mpls_no_ext)
            plan = (episode_plans or {}).get(selected_mpls_no_ext)
            if plan and plan.windows:
                for row in planned_episode_rows(folder, selected_mpls_no_ext, bdmv_index, disc_output_name, plan):
                    configuration[sub_index] = row
                    sub_index += 1
                continue
            approx_end_time = plan.seconds if plan else fallback
            chapter = Chapter(selected_mpls_no_ext + '.mpls')
            start_time = 0
            sub_end_time = approx_end_time
            left_time = chapter.get_total_time()
            configuration[sub_index] = {'folder': folder, 'selected_mpls': selected_mpls_no_ext,
                                        'bdmv_index': bdmv_index, 'chapter_index': 1, 'offset': '0',
                                        'disc_output_name': disc_output_name}
            j = 1
            for i, play_item_in_out_time in enumerate(chapter.in_out_time):
                play_item_marks = chapter.mark_info.get(i)
                chapter_num = len(play_item_marks or [])
                if play_item_marks:
                    play_item_duration_time = play_item_in_out_time[2] - play_item_in_out_time[1]
                    time_shift = (start_time + play_item_marks[0] - play_item_in_out_time[1]) / 45000
                    if time_shift > sub_end_time - 300:
                        if left_time > approx_end_time - 180:
                            sub_index += 1
                            sub_end_time = (time_shift + approx_end_time)
                            configuration[sub_index] = {'folder': folder, 'selected_mpls': selected_mpls_no_ext,
                                                        'bdmv_index': bdmv_index, 'chapter_index': j,
                                                        'offset': get_time_str(time_shift),
                                                        'disc_output_name': disc_output_name}

                    if play_item_duration_time / 45000 > 2600 and sub_end_time - time_shift < 1800:
                        k = j
                        for mark in play_item_marks[1:]:
                            k += 1
                            time_shift = (start_time + mark - play_item_in_out_time[1]) / 45000
                            if time_shift > sub_end_time and (
                                    play_item_in_out_time[2] - mark) / 45000 > 1200:
                                sub_index += 1
                                sub_end_time = (time_shift + approx_end_time)
                                configuration[sub_index] = {'folder': folder, 'selected_mpls': selected_mpls_no_ext,
                                                            'bdmv_index': bdmv_index, 'chapter_index': k,
                                                            'offset': get_time_str(time_shift),
                                                            'disc_output_name': disc_output_name}

                j += chapter_num
                start_time += play_item_in_out_time[2] - play_item_in_out_time[1]
                left_time += (play_item_in_out_time[1] - play_item_in_out_time[2]) / 45000

            sub_index += 1
        return configuration


    def _sp_m2ts_detail_for_entry(self, bdmv_index: int, mpls_file: str, m2ts_files: list[str]) -> str:
        mpls_name = str(mpls_file or '').strip()
        playlist_dir = os.path.normpath(
            os.path.join(str(self.bdmv_path or ''), 'BDMV', 'PLAYLIST'))
        if mpls_name and disc_files.isdir(playlist_dir):
            mpls_path = os.path.normpath(os.path.join(playlist_dir, mpls_name))
            if disc_files.isfile(mpls_path):
                try:
                    detail = MediaInfoTrackMappingMixin.m2ts_file_detail_from_mpls_playlist(mpls_path).strip()
                    if detail and m2ts_files:
                        detail = filter_m2ts_file_detail_by_basenames(detail, m2ts_files)
                    return detail
                except Exception:
                    return ''
        stream_dir = os.path.normpath(os.path.join(str(self.bdmv_path or ''), 'BDMV', 'STREAM'))
        paths: list[str] = []
        for bn in m2ts_files or []:
            bn = str(bn or '').strip()
            if bn and stream_dir:
                paths.append(os.path.normpath(os.path.join(stream_dir, bn)))
        if paths:
            try:
                return MediaInfoTrackMappingMixin.m2ts_file_detail_for_standalone_m2ts_paths(paths).strip()
            except Exception:
                pass
        return ''

    def _movie_sp_covered_by_table2(self, bdmv_index: int, sp_detail: str, table2_details: list[str]) -> bool:
        sp_detail = str(sp_detail or '').strip()
        if not sp_detail:
            return False
        for ep_detail in table2_details:
            ep_detail = str(ep_detail or '').strip()
            if not ep_detail:
                continue
            if sp_detail == ep_detail:
                return True
            if m2ts_file_detail_segments_contained_in(sp_detail, ep_detail):
                return True
        return False

    def build_movie_mode_configuration(
        self, selected_mpls: list[tuple[str, str]], formats: FilenamePreferences = FilenamePreferences(),
    ) -> tuple[dict[int, dict[str, int | str]], list[str]]:
        """Create one movie row for each selected cut, including titles without chapter marks."""
        indexes = {os.path.normpath(path): i for i, path in enumerate(self.bluray_folders, 1)}
        disc_rows = []
        for folder, playlist in selected_mpls:
            folder = os.path.normpath(folder)
            disc_rows.append((indexes.setdefault(folder, len(indexes) + 1), folder, playlist))
        disc_rows.sort(key=lambda row: row[0])
        names = movie_output_names(disc_rows, self._resolve_disc_output_name, formats)
        configuration: dict[int, dict[str, int | str]] = {}
        for row_i, (bdmv_index, folder, playlist) in enumerate(disc_rows):
            configuration[row_i] = {
                'folder': folder,
                'selected_mpls': playlist,
                'bdmv_index': bdmv_index,
                'chapter_index': 1,
                'offset': '0',
                'disc_output_name': names[row_i][0],
                'output_name': names[row_i][1],
            }
        return configuration, [name for _, name in names]

    def _assign_movie_sp_output_names(self, entries, configuration, formats) -> None:
        main_names = {}
        volumes = {}
        for row in configuration.values():
            index = int(row['bdmv_index'])
            volumes[index] = str(row['disc_output_name'])
            main_names.setdefault(index, os.path.splitext(str(row['output_name']))[0])
        batch = DiscBatchNames.from_volumes((i, title, 'movie', '') for i, title in volumes.items())
        selected_by_bdmv: dict[int, list[dict[str, object]]] = {}
        for e in entries:
            if not bool(e.get('selected', True)):
                continue
            try:
                bi = int(e.get('bdmv_index') or 0)
            except Exception:
                bi = 0
            if bi <= 0:
                continue
            selected_by_bdmv.setdefault(bi, []).append(e)
        for bdmv_index, items in selected_by_bdmv.items():
            digits = max(2, len(str(len(items))))
            for seq, e in enumerate(items, start=1):
                sp_no = str(seq).zfill(digits)
                mpls_file = str(e.get('mpls_file') or '').strip()
                m2ts_text = str(e.get('m2ts_file') or '').strip()
                m2ts_files = [x.strip() for x in m2ts_text.split(',') if x.strip()]
                if not mpls_file and not m2ts_files:
                    e['output_name'] = ''
                    e['selected'] = False
                    continue
                stem = f'SP{sp_no}' if mpls_file else os.path.splitext(os.path.basename(m2ts_files[0]))[0]
                _, name = batch.sp_names(formats, bdmv_index, main_names.get(bdmv_index),
                                         os.path.splitext(mpls_file)[0] or stem, sp_no, stem, '', e.get('title', ''))
                if mpls_file:
                    e['output_name'] = f'SPs/{name}.mkv'
                    continue
                stream_dir = os.path.normpath(os.path.join(str(self.bdmv_path or ''), 'BDMV', 'STREAM'))
                src = os.path.join(stream_dir, m2ts_files[0]) if stream_dir else ''
                ext = '.mka'
                if src and disc_files.isfile(src):
                    try:
                        if not MediaInfoTrackMappingMixin._is_audio_only_media(src):
                            ext = '.mkv'
                    except Exception:
                        ext = '.mkv'
                e['output_name'] = f'SPs/{name}{ext}'

    def build_movie_mode_sp_entries(
        self, configuration: dict[int, dict[str, int | str]], formats: FilenamePreferences = FilenamePreferences(),
        *, navigation: Navigation | None = None, ocr_threshold: float = RemuxPreferences.ocr_confidence_threshold,
        chapters: dict[str, Chapter] | None = None,
    ) -> list[dict[str, int | str]]:
        """Default table3 SP rows for movie remux (same rules as GUI refresh_sp_table)."""
        playlist_dir = os.path.join(self.bdmv_path, 'BDMV', 'PLAYLIST')
        selected_main_by_bdmv: dict[int, list[str]] = {}
        table2_detail_by_bdmv: dict[int, list[str]] = {}
        for row in configuration.values():
            index = int(row['bdmv_index'])
            path = self._resolve_mpls_path_from_conf(row, self.bdmv_path)
            selected_main_by_bdmv.setdefault(index, []).append(path)
            detail = self.m2ts_file_detail_from_mpls_playlist(path).strip()
            if detail:
                table2_detail_by_bdmv.setdefault(index, []).append(detail)
        main_duration_by_bdmv = _movie_main_duration_by_bdmv_from_mpls_paths(selected_main_by_bdmv)
        entries: list[dict[str, object]] = []
        selected_main_basename_set = {
            os.path.basename(p) for paths in selected_main_by_bdmv.values() for p in paths
        }
        all_mpls_m2ts: set[str] = set()
        chapters = dict(chapters or {})
        standalone_seconds = {}
        for mpls_file in sorted(disc_files.listdir(playlist_dir)):
            if not str(mpls_file).lower().endswith('.mpls'):
                continue
            mpls_file_path = os.path.join(playlist_dir, mpls_file)
            try:
                ch = chapters.get(Path(mpls_file).stem) or Chapter(mpls_file_path)
                m2ts_files = list(dict.fromkeys(f'{stem}.m2ts' for stem, _, _ in ch.in_out_time))
                chapters[Path(mpls_file).stem] = ch
            except Exception:
                continue
            for bn in m2ts_files:
                if bn:
                    all_mpls_m2ts.add(bn)
            if os.path.basename(mpls_file_path) in selected_main_basename_set:
                continue
            default_selected = True
            try:
                dur_for_select = float(ch.get_total_time_no_repeat())
            except Exception:
                dur_for_select = float(ch.get_total_time())
            if len(set(m2ts_files)) < 3 and dur_for_select < 30:
                default_selected = False
            main_dur = main_duration_by_bdmv.get(1)
            if default_selected and main_dur is not None and _movie_sp_duration_matches_main(
                    float(dur_for_select), main_dur):
                default_selected = False
            sp_detail = ''
            try:
                bdmv_index = 1
                sp_detail = self._sp_m2ts_detail_for_entry(
                    bdmv_index, os.path.basename(mpls_file_path), m2ts_files)
                if default_selected and self._movie_sp_covered_by_table2(
                        bdmv_index, sp_detail, table2_detail_by_bdmv.get(bdmv_index, [])):
                    default_selected = False
            except Exception:
                pass
            entries.append({
                'bdmv_index': 1,
                'mpls_file': os.path.basename(mpls_file_path),
                'm2ts_file': ','.join(m2ts_files),
                'm2ts_file_detail': sp_detail,
                'selected': bool(default_selected),
                'output_name': '',
                'bdmv_root': str(self.bdmv_path or ''),
            })

        stream_folder = os.path.normpath(os.path.join(str(self.bdmv_path or ''), 'BDMV', 'STREAM'))
        if disc_files.isdir(stream_folder):
            for sf in sorted(disc_files.listdir(stream_folder)):
                if not sf.endswith('.m2ts') or sf in all_mpls_m2ts:
                    continue
                m2ts_path = os.path.join(stream_folder, sf)
                try:
                    sz = disc_files.getsize(m2ts_path)
                except Exception:
                    sz = 0
                if sz < _SP_ORPHAN_M2TS_SKIP_DURATION_BYTES:
                    dur = 0.0
                else:
                    try:
                        dur = MediaInfoTrackMappingMixin._m2ts_duration_90k(m2ts_path) / 90000.0
                    except Exception:
                        dur = 0.0
                standalone_seconds[sf] = dur
                orphan_selected = False
                if dur >= 30.0:
                    try:
                        orphan_selected = any(
                            str(stream.get('codec_type') or '') in ('video', 'audio')
                            for stream in MediaInfoTrackMappingMixin._m2ts_track_streams(m2ts_path) or []
                        )
                    except Exception:
                        pass
                main_dur = main_duration_by_bdmv.get(1)
                if orphan_selected and main_dur is not None and _movie_sp_duration_matches_main(
                        float(dur), main_dur):
                    orphan_selected = False
                orphan_detail = ''
                if orphan_selected:
                    try:
                        orphan_detail = self._sp_m2ts_detail_for_entry(1, '', [sf])
                        if self._movie_sp_covered_by_table2(1, orphan_detail, table2_detail_by_bdmv.get(1, [])):
                            orphan_selected = False
                    except Exception:
                        pass
                entries.append({
                    'bdmv_index': 1,
                    'mpls_file': '',
                    'm2ts_file': sf,
                    'm2ts_file_detail': orphan_detail,
                    'selected': bool(orphan_selected),
                    'output_name': '',
                    'bdmv_root': str(self.bdmv_path or ''),
                })

        # Batch Remux builds defaults here. Interactive jobs already carry the
        # user's final checkbox state and must never re-run the content filter.
        with MenuOCR() as ocr:
            if navigation is None:
                navigation = read_navigation(Path(self.bdmv_path) / 'BDMV', ocr=ocr, chapters=chapters)
            titles = {t.playlist: t for t in navigation.menu_titles if not t.start}
            labels = dict(navigation.menu_labels)
            seen_playlists = set()
            cache = {}
            for entry in entries:
                if not entry['selected']:
                    continue
                name = Path(entry['mpls_file']).stem
                paths = [os.path.join(stream_folder, s) for s in entry['m2ts_file'].split(',') if s]
                if not all(disc_files.isfile(path) for path in paths):
                    entry['selected'] = False
                    continue
                if labels.get(name) == 'Audio commentary':
                    entry['selected'] = False
                    continue
                if name:
                    # Identical clip timelines can still expose different tracks.
                    # Suppress a repeat only when the complete playlist bytes match.
                    data = disc_files.read_bytes(Path(playlist_dir) / entry['mpls_file'])
                    if data in seen_playlists:
                        entry['selected'] = False
                        continue
                    seen_playlists.add(data)
                if name and (name == navigation.menu or labels.get(name) == 'Interactive menu'):
                    entry['title'] = 'Menu'
                    continue
                if name in titles:
                    if titles[name].can_name(ocr_threshold):
                        entry['title'] = safe_menu_text(titles[name].heading)
                    continue
                if name in labels or (name and name == navigation.audio_description):
                    continue
                chapter = chapters.get(name)
                seconds = chapter.get_total_time() if chapter else standalone_seconds.get(entry['m2ts_file'], 0)
                if not 0 < seconds <= 75:
                    continue
                durations = {os.path.join(stream_folder, stem + '.m2ts'): (end - start) / 45000
                             for stem, start, end in chapter.in_out_time} if chapter else {}
                hint = extra_content(paths, seconds, MediaInfoTrackMappingMixin._m2ts_track_streams, ocr,
                                     startup=name in navigation.first_play and seconds <= 60,
                                     durations=durations, cache=cache)
                if hint.omit:
                    entry['selected'] = False
        self._assign_movie_sp_output_names(entries, configuration, formats)
        return [dict(e) for e in entries]
