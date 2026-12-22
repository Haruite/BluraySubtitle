"""Auto-generated split target: misc_workflows."""
import os
from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Optional

from src.bdmv import Chapter
from src.bdmv.episodes import EpisodePlan
from src.core import disc_files
from src.bdmv.auto_selection import bonus_category, compilation_parts, covered_tracks
from src.bdmv.disc import Playlist, playlist_metadata
from src.core.disc_options import DiscSelection, sp_default
from src.runtime.sp_scan import has_output_tracks, movie_commentary_target, scan_extras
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

_MOVIE_SP_MAIN_DURATION_EPS = 0.001


@dataclass(frozen=True)
class BatchPlaylist:
    chapter: Chapter
    playlist: Playlist | None
    menu: bool
    audio_description: bool
    audio_roles: dict
    content: str | None
    titles: tuple
    group_kind: str | None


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
            if not bool(e.get('selected', True)) or e.get('commentary_main'):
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
                if e.get('special') == 'single_frame':
                    ext = '.png'
                elif e.get('special') == 'multi_frame' or e.get('m2ts_type') == 'igs_menu':
                    ext = ''
                elif e.get('m2ts_type') in ('audio_only', 'audio_with_subtitle'):
                    ext = '.mka'
                elif e.get('m2ts_type') == 'subtitle_only':
                    ext = '.mks'
                else:
                    ext = '.mkv'
                e['output_name'] = f'SPs/{name}{ext}'

    def build_movie_mode_sp_entries(
        self, configuration: dict[int, dict[str, int | str]], formats: FilenamePreferences = FilenamePreferences(),
        *, navigation: Navigation | None = None, ocr_threshold: float = RemuxPreferences.ocr_confidence_threshold,
        chapters: dict[str, Chapter] | None = None, options: DiscSelection = DiscSelection(),
        structures=None, tracks=None, roles=None, main_tracks=None,
    ) -> list[dict[str, object]]:
        """Resolve batch movie extras with the desktop media probes and selection rules."""
        bd = Path(self.bdmv_path) / 'BDMV'
        chapters = dict(chapters or {})
        structures = dict(structures or {})
        tracks = dict(tracks or {})
        if not chapters:
            for filename in sorted(disc_files.listdir(bd / 'PLAYLIST')):
                if filename.lower().endswith('.mpls'):
                    chapter, structure, _ = playlist_metadata(str(bd / 'PLAYLIST' / filename))
                    chapters[Path(filename).stem] = chapter
                    if structure:
                        structures[structure.name] = structure
        mains = {self._resolve_mpls_path_from_conf(row, self.bdmv_path): row for row in configuration.values()}
        movies = {Path(path).name: structures.get(Path(path).stem) for path in mains}
        outputs = {Path(path).name: row['output_name'] for path, row in mains.items()}
        main_details = [self.m2ts_file_detail_from_mpls_playlist(path) for path in mains]
        main_duration = _movie_main_duration_by_bdmv_from_mpls_paths({1: list(mains)}).get(1)
        entries, rows, evidence = [], [], {}
        referenced = set()
        with MenuOCR() as ocr:
            if navigation is None:
                navigation = read_navigation(bd, ocr=ocr, chapters=chapters, playlists=structures)
            groups = compilation_parts(navigation.groups, structures)
            labels = dict(navigation.menu_labels)
            seen = set()
            for name, chapter in sorted(chapters.items()):
                files = list(dict.fromkeys(f'{stem}.m2ts' for stem, _, _ in chapter.in_out_time))
                referenced.update(files)
                path = chapter.file_path
                if path in mains:
                    continue
                title = next((t for t in navigation.menu_titles if t.playlist == name and not t.start), None)
                note = BatchPlaylist(chapter, structures.get(name), name == navigation.menu,
                                     name == navigation.audio_description, (roles or {}).get(name, {}),
                                     labels.get(name), (title,) if title else (), groups.get(name))
                if note.content == 'Combined program':
                    continue
                data = disc_files.read_bytes(path)
                if data in seen:
                    continue
                seen.add(data)
                detail = self.m2ts_file_detail_from_mpls_playlist(path, chapter=chapter)
                if self._movie_sp_covered_by_table2(1, detail, main_details) and bonus_category(
                        note, None, '', '', variant=False, segment=False, startup=False, threshold=ocr_threshold
                ) != 'commentary':
                    continue
                evidence[len(entries)] = note
                protected = bool(note.menu or note.content or note.titles or note.audio_description)
                seconds = chapter.get_total_time()
                items = chapter.timeline.items
                longest = max(items, key=lambda item: item.end - item.start, default=None)
                rows.append(dict(row=len(entries), mpls_path=path, duration=seconds, protected=protected,
                                 m2ts_paths=[str(bd / 'STREAM' / file) for file in files],
                                 mpls_tracks=tracks[path] if path in tracks else self._mpls_track_streams(path),
                                 representative=str(bd / 'STREAM' / (longest.stem + '.m2ts')) if longest else '',
                                 startup=not protected and name in navigation.first_play and 0 < seconds <= 60,
                                 durations={str(bd / 'STREAM' / (i.stem + '.m2ts')): (i.end - i.start) / 90000
                                            for i in items}))
                caption = safe_menu_text(title.heading) if title and title.can_name(ocr_threshold) else ''
                menu = note.menu or note.content == 'Interactive menu'
                entries.append(dict(bdmv_index=1, bdmv_root=self.bdmv_path, mpls_file=Path(path).name,
                                    m2ts_file=','.join(files), m2ts_file_detail=detail, selected=False,
                                    title='Menu' if menu else caption, menu_images=menu, output_name=''))

            if disc_files.isdir(bd / 'STREAM'):
                for file in sorted(disc_files.listdir(bd / 'STREAM')):
                    if not file.endswith('.m2ts') or file in referenced:
                        continue
                    path = str(bd / 'STREAM' / file)
                    seconds, detail = self._standalone_m2ts_timing(path)
                    if self._movie_sp_covered_by_table2(1, detail, main_details):
                        continue
                    rows.append(dict(row=len(entries), duration=seconds, m2ts_paths=[path]))
                    entries.append(dict(bdmv_index=1, bdmv_root=self.bdmv_path, mpls_file='', m2ts_file=file,
                                        m2ts_file_detail=detail, selected=False, output_name=''))

            for i, disabled, special, payload in scan_extras(rows, options, ocr_threshold, ocr, threading.Event()):
                if disabled:
                    continue
                entry = entries[i]
                note = evidence.get(i)
                category = bonus_category(note, payload['content'], special, payload['classified_type'],
                                          variant=False, segment=False, startup=payload['startup'],
                                          threshold=ocr_threshold)
                duration = note.chapter.get_total_time_no_repeat() if note else payload['duration']
                if category == 'unknown' and main_duration and _movie_sp_duration_matches_main(duration, main_duration):
                    continue
                chosen = payload['tracks']
                if not sp_default(category, options, duration)[0]:
                    continue
                if not special and category != 'igs' and not has_output_tracks(payload, chosen, category, options):
                    continue
                if category == 'commentary':
                    target = movie_commentary_target(note.playlist, movies)
                    if target:
                        selected = set(chosen['audio'] + chosen['subtitle'])
                        extra = [row for row in rows[i]['mpls_tracks'] if str(row['index']) in selected]
                        if covered_tracks((main_tracks or {}).get(target, ()), extra, options, True):
                            continue
                        entry.update(commentary_main=target, output_name=outputs[target])
                entry.update(selected=True, tracks=chosen, special=special, m2ts_type=payload['m2ts_type'])
        self._assign_movie_sp_output_names(entries, configuration, formats)
        return entries
