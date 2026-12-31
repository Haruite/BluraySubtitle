"""Read the disc and playlist inventory outside the GUI thread."""

from contextvars import copy_context
import os
import struct
import threading
import traceback
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from time import monotonic
from types import MappingProxyType

from PyQt6.QtCore import QThread, pyqtSignal

from src.bdmv import Chapter
from src.bdmv.chapter import PTS_HZ
from src.bdmv.auto_selection import movie_programs, series_programs
from src.runtime.sp_scan import StandaloneStream, prepare_tracks, standalone_streams
from src.bdmv.scan_cache import disc_scan
from src.bdmv.audio_roles import AudioRole, playlist_audio_roles
from src.bdmv.clpi import read_clip
from src.bdmv.closing_notice import ClosingNotice, closing_notice
from src.bdmv.disc import Playlist, has_mgvc, mvc_files, playlist_metadata, popup_free_copies
from src.bdmv.extra_content import EdgeCards, filter_blank_end_chapters, inspect_edges
from src.bdmv.metadata import DiscMetadata, feature_metadata
from src.bdmv.m2ts import M2TSTiming
from src.bdmv.menu_ocr import MenuOCR
from src.bdmv.navigation import Navigation, read_navigation
from src.core.disc_options import PlayerPreferences
from src.bdmv.selection import DiscProfile, bonus_episode_paths, plan_disc
from src.bdmv.track_names import TrackName, playlist_track_names
from src.core import disc_files
from src.core.i18n import translate_text
from src.exports.utils import get_folder_size
from src.runtime import TaskCancelled
from src.runtime.services import BluraySubtitle
from src.runtime.services_split.media_info_and_track_mapping import _read_m2ts_timing
from src.runtime.sp import SpSource


# A malformed disc can fail while unpacking binary metadata as well as during I/O.
DISC_READ_ERRORS = (OSError, ValueError, RuntimeError, IndexError, KeyError, struct.error, AssertionError)


def log_skipped_disc(root, error):
    reason = str(error) or type(error).__name__
    if str(root) not in reason:
        reason = f"{root} · {translate_text(reason)}"
    print(translate_text("Skipped unreadable disc · {reason}").format(reason=reason), flush=True)


@dataclass(frozen=True)
class PlaylistInventory:
    path: str
    chapter: Chapter
    stream_files: tuple[str, ...]
    detail: str
    tracks: list[dict[str, object]]
    stream_timings: Mapping[str, M2TSTiming | None]
    can_preview: bool = False

    def for_angle(self, angle: int):
        chapter = self.chapter.for_angle(angle)
        if chapter is self.chapter:
            return self
        detail = BluraySubtitle.m2ts_file_detail_from_mpls_playlist(
            self.path, chapter=chapter, stream_timings=dict(self.stream_timings))
        return replace(self, chapter=chapter, detail=detail,
                       stream_files=tuple(dict.fromkeys(i.stem + '.m2ts' for i in chapter.timeline.items)))


@dataclass(frozen=True)
class DiscPlaylists:
    source_path: str
    size: str
    chapters: Mapping[str, Chapter]
    main_playlists: frozenset[str]
    navigation: Navigation
    structures: Mapping[str, Playlist]
    audio_roles: dict[str, dict[str, AudioRole]]
    popup_free: dict[str, str]
    profile: DiscProfile
    track_names: dict[str, dict[str, TrackName]] = field(default_factory=dict)
    metadata: DiscMetadata | None = None
    edge_cards: EdgeCards = field(default_factory=dict)
    bonus_episodes: frozenset[str] = frozenset()
    mgvc: bool = False
    closing_notice: ClosingNotice | None = None


@dataclass(frozen=True)
class DiscInventory:
    playlists: dict[str, PlaylistInventory]
    standalone_streams: dict[str, StandaloneStream]
    sp_sources: dict[str, SpSource]


class DiscScanWorker(QThread):
    progress = pyqtSignal(str, int, int, int, int)
    sources_found = pyqtSignal(object)
    playlists_ready = pyqtSignal(int, object)

    def __init__(self, source_folder: str, function_id: int, mode: str,
                 previous_order: list[str], parent=None, *,
                 episode_seconds: float | None = None, player=PlayerPreferences(), bonus_episodes_as_sp=True,
                 filter_blank_end_chapters=True, naming_details=False):
        super().__init__(parent)
        self._context = copy_context()
        self.source_folder = source_folder
        self.function_id = function_id
        self.mode = mode
        self.episode_seconds = episode_seconds
        self.player = player
        self.bonus_episodes_as_sp = bonus_episodes_as_sp
        self.filter_blank_end_chapters = filter_blank_end_chapters
        self.naming_details = naming_details
        self._previous_positions = {path: index for index, path in enumerate(previous_order)}
        self.cancel_event = threading.Event()
        self.discs: dict[str, DiscInventory] = {}
        self.skipped_rows: list[int] = []
        self.error = ''
        self.was_canceled = False
        self._notice_recordings = []

    def check_canceled(self) -> None:
        if self.cancel_event.is_set():
            raise TaskCancelled()

    def run(self) -> None:
        self._context.run(self._run)

    def _run(self) -> None:
        try:
            sources = sorted(
                disc_files.sources(self.source_folder, self.check_canceled, allow_playlists=self.function_id in (1, 2)),
                key=lambda path: (self._previous_positions.get(os.path.normpath(path), len(self._previous_positions)),
                                  os.path.normpath(path)),
            )
            self.sources_found.emit(tuple(sources))
            service = BluraySubtitle(self.source_folder, disc_folders=[])
            with MenuOCR(self.check_canceled) as ocr:
                for index, root in enumerate(sources, start=1):
                    self.check_canceled()
                    self.progress.emit('Opening disc', index, len(sources), 0, 0)
                    try:
                        with disc_scan(), disc_files.session(root) as image:
                            self._read_disc(service, root, index, len(sources), image, ocr)
                    except DISC_READ_ERRORS as exc:
                        if disc_files.is_image(self.source_folder):
                            raise
                        self.skipped_rows.append(index - 1)
                        log_skipped_disc(root, exc)
            self.check_canceled()
        except TaskCancelled:
            self.was_canceled = True
        except Exception:
            self.error = traceback.format_exc()
        finally:
            self._notice_recordings.clear()

    def _read_disc(self, service, root, index, total, image, ocr):
        def stage(label, completed=0, count=0):
            self.progress.emit(label, index, total, completed, count)

        iso_size = f"{os.path.getsize(root) / 1024 ** 3:.2f} GiB" if image else None
        loose = self.function_id in (1, 2) and Path(root).name.upper() == 'PLAYLIST' and not (
            (Path(root) / 'BDMV' / 'PLAYLIST').is_dir() or (Path(root) / 'BDMV' / 'BACKUP' / 'PLAYLIST').is_dir()
        )
        bdmv = Path(root).parent if loose else Path(root) / 'BDMV'
        playlist_dir = root if loose else str(bdmv / 'PLAYLIST')
        stream_dir = str(bdmv / 'STREAM')
        chapters: dict[str, Chapter] = {}
        structures = {}
        tracks = {}
        sp_sources = {}
        try:
            names = disc_files.playlist_names(playlist_dir)
        except FileNotFoundError:
            names = []
        if not names:
            raise ValueError(translate_text("No Blu-ray playlists found in {path}").format(path=root))
        stage('Reading playlists', 0, len(names))
        next_update = monotonic() + 0.2
        for number, name in enumerate(names, start=1):
            self.check_canceled()
            playlist_path = os.path.normpath(os.path.join(playlist_dir, name))
            chapters[playlist_path], structure, mpls = playlist_metadata(playlist_path)
            if structure is not None:
                structures[structure.name] = structure
            if self.function_id in (3, 4) and mpls is not None:
                tracks[playlist_path] = service._mpls_track_streams(playlist_path, mpls=mpls)
                if source := SpSource.capture(playlist_path, tracks[playlist_path], chapters[playlist_path]):
                    sp_sources[name] = source
            if number == len(names) or monotonic() >= next_update:
                stage('Reading playlists', number, len(names))
                next_update = monotonic() + 0.2
        # Missing video must not bias playlist ranking on a reduced copy with intact menus.
        clips = {clip for chapter in chapters.values() for clip, _, _ in chapter.in_out_time}
        available_clips = set()
        if not loose:
            stage('Checking M2TS and CLPI files')
            for clip in clips:
                self.check_canceled()
                if disc_files.isfile(os.path.join(stream_dir, clip + '.m2ts')):
                    available_clips.add(clip)
        use_playlist_only = loose or clips != available_clips
        # Frame navigation also needs the clip clock and video PID from CLIPINF.
        preview_clips = {clip for clip in available_clips
                         if disc_files.control_exists(bdmv / 'CLIPINF' / (clip + '.clpi'))}
        by_name = {Path(p).stem: chapter for p, chapter in chapters.items()}
        if self.filter_blank_end_chapters and not loose:
            filter_blank_end_chapters(
                by_name, structures, self.cancel_event, self.check_canceled,
                progress=lambda done, count: stage('Checking blank final chapters', done, count),
            )
        stage('Reading disc menus and navigation')
        navigation = read_navigation(bdmv, self.check_canceled, ocr=ocr,
                                     playlists=structures, chapters=by_name, preferences=self.player)
        # Retain the original MPLS and its validation finding. Only the
        # playback timeline should stop at the verified physical end.
        stream_timings: dict[str, M2TSTiming | None] = {}
        for issue in navigation.info.validation:
            fields = issue.details
            if 'clipEnd' not in fields or fields['playlistOut'] - fields['clipEnd'] < PTS_HZ:
                continue
            item_index = fields['playItem']
            item = structures[issue.playlist].items[item_index]
            if item.angles or item.still or item.clip not in available_clips or item.start * 2 < fields['clipStart']:
                continue
            filename = item.clip + '.m2ts'
            path = bdmv / 'STREAM' / filename
            clip = read_clip(bdmv / 'CLIPINF' / (item.clip + '.clpi'))
            # A stale CLPI or a partial copy is not evidence for clipping.
            if (clip.data['NumberOfSourcePackets'] * 192 != disc_files.getsize(path)
                    or sum(len(a['STCSequences']) for a in clip.data['SequenceInfo']['ATCSequences']) != 1):
                continue
            if filename not in stream_timings:
                stream_timings[filename] = _read_m2ts_timing(str(path), check_canceled=self.check_canceled)
            origin, duration = stream_timings[filename] or (None, None)
            if origin is not None and duration and abs(origin + duration - fields['clipEnd']) < PTS_HZ:
                by_name[issue.playlist].limit_clip_end(item_index, fields['clipEnd'] // 2)
        stage('Identifying main playlists and episodes')
        candidates = service.playlist_candidates(root, use_playlist_only, navigation, chapters, self.check_canceled)
        metadata = None

        def primary_title(path):
            nonlocal metadata
            playlist = structures.get(Path(path).name)
            metadata = feature_metadata(root, playlist, navigation.info.catalog, artwork=self.function_id in (3, 4))
            return metadata.preferred().text

        profile, main = plan_disc(primary_title, root, by_name, navigation, candidates,
                                  self.mode, self.episode_seconds, self.check_canceled)
        if len(main) == 1 and profile.kind == 'movie' and self.mode != 'series':
            main, navigation = movie_programs(main, navigation, by_name, tracks)
        elif profile.kind == 'series' and self.mode != 'movie':
            main, navigation = series_programs(main, navigation, by_name, structures, tracks)
        # The source table displays filenames, but the episode planner follows the playback chain.
        if len(main) > 1:
            chapters = {path: chapters[path] for path in main} | chapters
        extras = frozenset()
        if profile.kind == 'series' and self.mode != 'movie':
            extras = bonus_episode_paths(main, navigation)
            if self.bonus_episodes_as_sp:
                main = [path for path in main if path not in extras]
        main_names = {Path(p).stem for p in main}
        stage('Identifying audio and subtitle tracks' if self.function_id in (3, 4) else 'Identifying audio tracks')
        roles = playlist_audio_roles(bdmv, navigation, structures, main_names,
                                     by_name, self.check_canceled)
        track_names = {}
        if self.function_id in (3, 4):
            track_names = playlist_track_names(navigation, structures, main_names, roles)
            if use_playlist_only:
                # Menu labels still belong to the authored feature. Only
                # preselect and probe outputs whose video clips are available.
                main = [p for p in main if all(clip in available_clips for clip, _, _ in chapters[p].in_out_time)]
                main_names = {Path(p).stem for p in main}
            prepare_tracks(service, stream_dir, tracks, by_name, main_names, roles, track_names, navigation,
                           self.cancel_event, naming_details=self.naming_details)
        stage('Comparing playlist versions')
        popup_free = popup_free_copies(bdmv, structures, by_name, self.check_canceled)
        size = iso_size
        if size is None:
            stage('Calculating disc size')
            size = get_folder_size(root, check_canceled=self.check_canceled)
        edge_cards = {}
        notice = None
        if self.function_id in (3, 4):
            stage('Checking opening and closing clips')
            edge_cards = inspect_edges(
                bdmv, structures.values(), by_name, ocr, self.cancel_event, self.check_canceled,
                main_names=main_names, menu=navigation.menu,
                following={a.following for a in navigation.info.buttons if a.following},
                progress=lambda done, count: stage('Checking opening and closing clips', done, count),
            )
            index_name = navigation.episode_index
            if index_name in main_names:
                self.check_canceled()
                notice = closing_notice(by_name[index_name], structures[index_name], ocr,
                                        self.cancel_event, self._notice_recordings)
        # Show the playlist metadata while the worker reads stream timing.
        disc = DiscPlaylists(root, size, MappingProxyType(chapters), frozenset(main), navigation,
                             MappingProxyType(structures), roles, popup_free, profile, track_names, metadata, edge_cards,
                             extras, mgvc=not loose and has_mgvc(Path(root)), closing_notice=notice)
        stage('Reading M2TS timestamps' if self.function_id in (3, 4) else 'Preparing playlist details')
        self.playlists_ready.emit(index - 1, disc)
        playlists = self._read_playlists(chapters, tracks, preview_clips, stream_timings)
        standalone = {}
        if self.function_id in (3, 4):
            stage('Checking standalone M2TS files')
            referenced = mvc_files(structures.values())
            referenced.update(stem + '.m2ts' for chapter in chapters.values() for group in chapter.sources
                              for stem, _ in group)
            standalone = dict(standalone_streams(stream_dir, referenced, self.check_canceled))
            for name, stream in standalone.items():
                if source := SpSource.capture(os.path.join(stream_dir, name), stream.tracks):
                    sp_sources[name] = source
        self.discs[os.path.normpath(root)] = DiscInventory(playlists, standalone, sp_sources)

    def _read_playlists(self, chapters: dict[str, Chapter], tracks, preview_clips,
                        stream_timings) -> dict[str, PlaylistInventory]:
        playlists = {}
        timings_view = MappingProxyType(stream_timings)
        for path, chapter in chapters.items():
            self.check_canceled()
            stream_files = tuple(dict.fromkeys(f'{clip}.m2ts' for clip, _, _ in chapter.in_out_time))
            detail = ''
            if self.function_id in (3, 4):
                detail = BluraySubtitle.m2ts_file_detail_from_mpls_playlist(
                    path, chapter=chapter, check_canceled=self.check_canceled,
                    stream_timings=stream_timings,
                )
                for angle in range(2, chapter.angle_count + 1):
                    BluraySubtitle.m2ts_file_detail_from_mpls_playlist(
                        path, chapter=chapter.for_angle(angle), check_canceled=self.check_canceled,
                        stream_timings=stream_timings)
            can_preview = bool(stream_files) and all(clip in preview_clips for clip, _, _ in chapter.in_out_time)
            playlists[path] = PlaylistInventory(path, chapter, stream_files, detail, tracks.get(path, []),
                                                timings_view, can_preview)
        return playlists
