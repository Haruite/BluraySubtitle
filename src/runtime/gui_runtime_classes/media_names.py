"""Gather selected tracks and encoder choices without probing media from the GUI."""

from collections import defaultdict
from dataclasses import replace
import os

from src.bdmv.track_names import capture_parameters
from src.core import ENCODE_SP_LABELS
from src.core.media_language import normalize_track_language
from src.runtime.sp import SpEntry, media_track_key
from src.runtime.stream_naming import OutputFormats, selected_formats, single_track_suffix
from .sp_table_items import SP_STANDALONE_TRACKS_ROLE
from .video_container import audio_codec, clear_hint, container_suffix


def disc_track_names(gui):
    names = gui.table1.track_names()
    if not gui.table1.filenames.uses_track_parameters:
        return names
    for disc in gui._bdmv_inventory.values():
        for path, playlist in disc.playlists.items():
            capture_parameters(names, path, playlist.tracks)
    for row in range(gui.table3.rowCount()):
        item = gui.table3.item(row, ENCODE_SP_LABELS.index("m2ts_type"))
        streams = item.data(SP_STANDALONE_TRACKS_ROLE) if item else None
        if not streams:
            continue
        entry = SpEntry.from_mapping(gui._table3_get_sp_entry_for_row(row))
        if entry.selected:
            folder, name = ("PLAYLIST", entry.mpls_file) if entry.mpls_file else ("STREAM", entry.m2ts_files[0])
            capture_parameters(names, os.path.join(entry.bdmv_root, "BDMV", folder, name), streams)
    return names


class DiscOutputSuffixes:
    """Resolve each output from its own selection and any attached non-video tracks."""

    def __init__(self, gui):
        self.gui = gui
        self.encode = gui.get_selected_function_id() == 4
        self.demux = not self.encode and gui.demux_radio.isChecked()
        self.streams = {}

    def suffix(self, key, tracks, *, sp_row=None, attached=(), soft_subtitle=False, item=None):
        if item is not None:
            clear_hint(item)
        if self.demux or tracks.get('video'):
            if self.demux or item is None or self.gui.video_container_combo.currentData() != 'mp4':
                return '.mkv'
            available = self.gui._available_track_selection_config.get(key, {})
            videos = set(tracks['video']) - set(available.get('enhancement', ()))
            # The editor exposes alternate providers and attached commentary in different rows.
            selected = [(key, tracks, sp_row), *attached]
            subtitles = soft_subtitle or any(options.get('subtitle') for _, options, _ in selected)
            codecs = []
            video = ''
            for source, options, row in selected:
                if source not in self.streams:
                    cell = self.gui.table3.item(row, ENCODE_SP_LABELS.index('m2ts_type')) if row is not None else None
                    cached = cell.data(SP_STANDALONE_TRACKS_ROLE) if cell else None
                    self.streams[source] = cached or (self.gui._streams_for_track_config_key(source)
                                                      if source.startswith('main::') else ())
                for stream in self.streams[source]:
                    index = str(stream.get('_mpls_selection_key') or stream.get('index'))
                    codec = str(stream.get('codec_name') or '').lower()
                    if source == key and index in videos and not self.encode:
                        video = codec
                    if index in options.get('audio', ()):
                        codecs.append(audio_codec(self.gui, source, stream))
            return container_suffix(self.gui, item, videos=len(videos), video=video, audio=codecs,
                                    subtitles=subtitles, gaps=not self.encode and self.gui._app_config.remux.save_audio_gaps)
        audio = []
        subtitles = []
        for source, selected, row in [(key, tracks, sp_row), *attached]:
            audio.extend((source, str(value), row) for value in selected.get('audio', ()))
            subtitles.extend((source, str(value), row) for value in selected.get('subtitle', ()))
        if audio and (len(audio) > 1 or subtitles or soft_subtitle):
            return '.mka'
        if len(subtitles) > 1 or soft_subtitle:
            return '.mks'
        if not audio and not subtitles:
            # A checked main row without tracks is rejected at launch. Keep its editable stem.
            return '.mkv' if sp_row is None else ''

        source, index, row = (audio or subtitles)[0]
        container = '.mka' if audio else '.mks'
        if self.gui._track_delay_config.get(source, {}).get(index) is not None:
            return container
        if source not in self.streams:
            item = (self.gui.table3.item(row, ENCODE_SP_LABELS.index('m2ts_type'))
                    if row is not None else None)
            streams = item.data(SP_STANDALONE_TRACKS_ROLE) if item else None
            self.streams[source] = streams or self.gui._streams_for_track_config_key(source)
        stream = next((s for s in self.streams[source] if str(s.get('index')) == index), None)
        if stream is None:
            return container
        language = self.gui._track_language_config.get(source, {}).get(index)
        if language and normalize_track_language(language) != normalize_track_language(stream.get('language')):
            return container
        if self.encode:
            overrides = self.gui._track_lossless_audio_config.get(source, {})
            target = overrides.get(index) or self.gui._current_encode_lossless_audio_codec()
        else:
            target = 'flac' if self.gui.remux_flac_checkbox.isChecked() else ''
        return single_track_suffix(
            stream, lossless_target=target,
            convert_immersive=self.encode or self.gui._app_config.remux.convert_immersive_audio_to_flac,
        )


class DiscMediaNames:
    def __init__(self, gui):
        self.gui = gui
        self.rules = gui.table1.filenames.media
        self.playlists = {}
        self.attachments = defaultdict(list)
        self.choices = {}
        keep_dv = gui.mux_dolby_vision_checkbox.isChecked()
        if gui.get_selected_function_id() == 4:
            self.choices = gui._current_encode_device_choices()
            self.output = OutputFormats(audio=gui._current_encode_lossless_audio_codec(),
                                        sdr=gui.hdr_to_sdr_checkbox.isChecked(), keep_dv=keep_dv)
        else:
            self.output = OutputFormats(audio="flac" if gui.remux_flac_checkbox.isChecked() else "",
                                        immersive=gui._app_config.remux.convert_immersive_audio_to_flac,
                                        keep_dv=keep_dv)

    def for_row(self, table, row):
        if not self.choices:
            return self.output
        choice = self.gui._encode_row_video_choice(table, row, self.choices)
        return replace(self.output, video=choice or next(iter(self.choices.values())))

    def track_formats(self, track_key):
        if self.choices:
            table = self.gui.table2 if track_key.startswith("main::") else self.gui.table3
            for row in range(table.rowCount()):
                if table is self.gui.table2:
                    item = self.gui._last_configuration_34.get(row, {})
                    path = str(item.get("selected_mpls") or "").removesuffix(".mpls")
                    key = media_track_key("main", path + ".mpls")
                else:
                    key = SpEntry.from_mapping(self.gui._table3_get_sp_entry_for_row(row)).track_key
                if key == track_key:
                    return self.for_row(table, row)
        return replace(self.output, video=next(iter(self.choices.values()), None))

    def _playlist(self, path, main):
        key = os.path.normcase(os.path.abspath(path))
        if (key, main) not in self.playlists:
            shared = getattr(self.gui, "_whole_main_match_track_info_by_main", {}).get(key) if main else None
            playlist = self.gui._loaded_playlist(path)
            if shared:
                rows = shared["streams"]
            elif not playlist:
                rows = ()
            elif main:
                rows = self.gui._main_mpls_track_rows(path)
            else:
                rows = playlist.tracks
            self.playlists[key, main] = rows
        return self.playlists[key, main]

    def _selected(self, key, streams, output, *, attached=False):
        config = self.gui._track_selection_config.get(key)
        if config is None:
            return None, [], []
        codecs = getattr(self.gui, "_track_lossless_audio_config", {}).get(key) if self.choices else None
        return selected_formats(streams, config, output, codecs, attached=attached)

    def _sp(self, row, *, attached=False):
        entry = SpEntry.from_mapping(self.gui._table3_get_sp_entry_for_row(row))
        type_item = self.gui.table3.item(row, ENCODE_SP_LABELS.index("m2ts_type"))
        streams = type_item.data(SP_STANDALONE_TRACKS_ROLE) if type_item else None
        if streams is None and entry.mpls_file:
            path = os.path.join(entry.bdmv_root, "BDMV", "PLAYLIST", entry.mpls_file)
            streams = self._playlist(path, False)
        output = self.for_row(self.gui.table3, row)
        selected = self.gui._track_selection_config.get(entry.track_key) or {}
        if (self.choices and not attached and len(selected.get("audio", ())) == 1
                and not selected.get("subtitle") and not selected.get("video")):
            output = replace(output, immersive=True)
        return self._selected(entry.track_key, streams or (), output, attached=attached)

    def sp(self, row):
        return self.rules.summary(*self._sp(row))

    def collect_attachments(self):
        column = ENCODE_SP_LABELS.index('select')
        for row in range(self.gui.table3.rowCount()):
            item = self.gui.table3.item(row, column)
            if item and item.tracks_selected and item.attachment:
                self.attachments[item.attachment.row].append(row)

    def main(self, row, playlist):
        path = os.path.normpath(playlist.removesuffix(".mpls") + ".mpls")
        video, audio, subs = self._selected(media_track_key("main", path), self._playlist(path, True),
                                            self.for_row(self.gui.table2, row))
        for sp_row in self.attachments.get(row, ()):
            _, more_audio, more_subs = self._sp(sp_row, attached=True)
            audio.extend(more_audio)
            subs.extend(more_subs)
        return self.rules.summary(video, audio, subs)
