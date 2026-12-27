"""Gather selected tracks and encoder choices without probing media from the GUI."""

from collections import Counter, defaultdict
from dataclasses import replace
import os

from src.bdmv.track_names import capture_parameters
from src.core import ENCODE_SP_LABELS
from src.runtime.sp import SpEntry, media_track_key
from src.runtime.stream_naming import OutputFormats, selected_formats
from .sp_table_items import SP_STANDALONE_TRACKS_ROLE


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

    def _sp(self, row, entry, *, attached=False):
        type_item = self.gui.table3.item(row, ENCODE_SP_LABELS.index("m2ts_type"))
        streams = type_item.data(SP_STANDALONE_TRACKS_ROLE) if type_item else None
        if streams is None and entry.mpls_file:
            path = os.path.join(entry.bdmv_root, "BDMV", "PLAYLIST", entry.mpls_file)
            streams = self._playlist(path, False)
        output = self.for_row(self.gui.table3, row)
        selected = self.gui._track_selection_config.get(entry.track_key) or {}
        if (not attached and len(selected.get("audio", ())) == 1 and not selected.get("subtitle")
                and streams and not any(s.get("codec_type") == "video" for s in streams)
                and (self.choices or not self.gui.demux_radio.isChecked())):
            # A standalone lossless export follows the chosen file extension, including in Remux.
            output = replace(output, audio=output.audio or "flac", immersive=bool(self.choices) or output.immersive)
        return self._selected(entry.track_key, streams or (), output, attached=attached)

    def sp(self, row):
        entry = SpEntry.from_mapping(self.gui._table3_get_sp_entry_for_row(row))
        return self.rules.summary(*self._sp(row, entry))

    def collect_attachments(self, rows, detail_column):
        if detail_column is None:
            return
        targets = Counter(self._target(r, volume, movie, path, detail_column)
                          for r, volume, movie, path, *_ in rows)
        for row in range(self.gui.table3.rowCount()):
            entry = SpEntry.from_mapping(self.gui._table3_get_sp_entry_for_row(row))
            key = entry.bdmv_index, entry.commentary_main or entry.m2ts_file_detail
            if entry.selected and not entry.chapter_window and key[1] and targets[key] == 1:
                self.attachments[key].append((row, entry))

    def _target(self, row, volume, movie, path, detail_column):
        if movie:
            return volume, os.path.basename(path).removesuffix(".mpls") + ".mpls"
        item = self.gui.table2.item(row, detail_column) if detail_column is not None else None
        return volume, item.text().strip() if item else ""

    def main(self, row, volume, movie, playlist, detail_column):
        path = os.path.normpath(playlist.removesuffix(".mpls") + ".mpls")
        video, audio, subs = self._selected(media_track_key("main", path), self._playlist(path, True),
                                            self.for_row(self.gui.table2, row))
        for sp_row, entry in self.attachments.get(self._target(row, volume, movie, path, detail_column), ()):
            _, more_audio, more_subs = self._sp(sp_row, entry, attached=True)
            audio.extend(more_audio)
            subs.extend(more_subs)
        return self.rules.summary(video, audio, subs)
