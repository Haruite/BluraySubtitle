"""Inspect physical samples without changing the playlist's logical track selection."""
from base64 import b64decode
from collections import defaultdict
from fractions import Fraction
from functools import partial
from pathlib import Path
import re
import struct

from PyQt6.QtCore import Qt, QThreadPool, QTimer
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QTableWidgetItem, QTextBrowser, QToolButton, QVBoxLayout, QWidget

from src.bdmv.m2ts import M2TS
from src.bdmv.clpi import CLPI, clpi_path_from_m2ts_path
from .disc_inspection_dialog import technical_lines
from src.bdmv.track_names import playlist_key
from src.runtime import TaskCancelled
from src.core.i18n import translate_text as tr
from src.runtime.disc_demux import DiscDemuxer, Source
from src.runtime.services import BluraySubtitle
from src.runtime.matroska_input import first_packet_ns
from src.runtime.video_timeline import track_delay_ms
from src.exports.utils import get_time_str
from .custom_table_widget import StyledComboBox
from .media_read_task import MediaReadTask


def _probe(path, streams, subtitles, cancel):
    def check_cancel():
        if cancel.is_set():
            raise TaskCancelled()

    if streams is None:
        streams = BluraySubtitle._read_media_streams(path, cancel_event=cancel, timeout=12)
        if clip_path := clpi_path_from_m2ts_path(path):
            try:
                clip = CLPI(clip_path)
                streams = [dict(s) for s in streams]
                for stream in streams:
                    check_cancel()
                    if stream.get('codec_type') != 'video':
                        continue
                    pid = BluraySubtitle._stream_service_id(stream)
                    points = clip.angle_points(pid)
                    stream['_clip'] = (len(points), tuple(pts for pts, _ in points[:4]),
                                       len(clip.extents), bool(clip.mvc_cpi), bool(clip.backup))
            except (OSError, ValueError, IndexError, KeyError, struct.error, AssertionError):
                pass
    if subtitles:
        pids = {BluraySubtitle._stream_service_id(s) for s in streams if s.get('codec_name') == 'hdmv_pgs_subtitle'}
        if pids:
            found = M2TS.sample_subtitle_compositions(path, pids, check_cancel)
            streams = [dict(s, **found.get(BluraySubtitle._stream_service_id(s), {})) for s in streams]
    return streams


def _summary(stream, container):
    codec = stream.get('codec_name') or stream.get('codec_id') or ''
    kind = stream.get('codec_type')
    profile = stream.get('profile')
    name = {'hevc': 'HEVC', 'h264': 'H.264', 'pcm_bluray': 'LPCM', 'truehd': 'TrueHD',
            'ac3': 'AC-3', 'eac3': 'E-AC-3', 'hdmv_pgs_subtitle': 'PGS'}.get(codec, codec.upper())
    values = [name]
    if profile and profile.lower() not in (codec.lower(), 'unknown'):
        values.append(profile)
    width = stream.get('width') or stream.get('pixel_width')
    height = stream.get('height') or stream.get('pixel_height')
    if width and height:
        values.append(f'{width} × {height}')
    if kind == 'video':
        if data := stream.get('_clip'):
            count, times, extents, mvc, backup = data
            if count:
                values.append(tr('Angle change points · {count}').format(count=count))
                values.append('PTS ' + ', '.join(f'{pts / 90000:.3f}' for pts in times) + ' s' + ('…' if count > len(times) else ''))
            if extents:
                values.append(tr('3D extents · {count}').format(count=extents))
            if mvc:
                values.append('MVC CPI')
            if backup:
                values.append('CLPI · ' + tr('Read from BACKUP'))
        rate = stream.get('avg_frame_rate') or stream.get('r_frame_rate')
        if rate and rate != '0/0':
            try:
                values.append(f'{float(Fraction(rate)):.5g} fps')
            except (ValueError, ZeroDivisionError):
                pass
        values.extend(stream.get(k) for k in ('pix_fmt', 'color_space', 'color_transfer', 'color_primaries'))
        if stream.get('color_transfer') == 'smpte2084':
            values.append('HDR (PQ)')
        elif stream.get('color_transfer') == 'arib-std-b67':
            values.append('HLG')
        for side in stream.get('side_data_list', ()):
            if 'dv_profile' in side:
                values.append(f"Dolby Vision P{side['dv_profile']}")
            if '2094-40' in side.get('side_data_type', ''):
                values.append('HDR10+')
    if kind == 'audio':
        layout = stream.get('channel_layout')
        if layout:
            values.append({'stereo': '2.0', 'mono': '1.0'}.get(layout, layout))
        elif stream.get('channels'):
            values.append(tr('{count} channels').format(count=stream['channels']))
        if str(stream.get('sample_rate')).isdigit() and int(stream['sample_rate']):
            values.append(f"{int(stream['sample_rate']) / 1000:g} kHz")
    depth = stream.get('bits_per_raw_sample') or stream.get('bits_per_sample')
    if not depth and (match := re.search(r'p(\d+)(?:le|be)$', stream.get('pix_fmt', ''))):
        depth = match[1]
    if str(depth).isdigit() and int(depth):
        values.append(f'{depth} bit')
    if kind == 'subtitle':
        forced = stream.get('disposition', {}).get('forced')
        values.append(tr('Forced subtitle') if forced or stream.get('forced_object') else
                      tr('Not forced') if container and forced == 0 else tr('Forced status unknown'))
    tags = stream.get('tags', {})
    bitrate = stream.get('bit_rate') or tags.get('BPS') or tags.get('BPS-eng')
    if str(bitrate).isdigit() and int(bitrate):
        values.append(f'{int(bitrate) / 1000:g} kbps')
    elif kind in ('video', 'audio'):
        values.append(tr('Bitrate unknown'))
    return ' · '.join(str(v) for v in values if v and v != 'unknown')


def main_ranges(gui):
    labels = gui._table2_labels_for_current_mode()
    result = defaultdict(list)
    if not labels or 'm2ts_file_detail' not in labels or 'bdmv_index' not in labels:
        return result
    for row in range(gui.table2.rowCount()):
        disc = gui.table2.item(row, labels.index('bdmv_index'))
        item = gui.table2.item(row, labels.index('m2ts_file_detail'))
        path = disc.data(Qt.ItemDataRole.UserRole) if disc else None
        bounds = item.data(Qt.ItemDataRole.UserRole) if item else None
        if path and isinstance(bounds, tuple) and len(bounds) == 2:
            result[playlist_key(str(path).removesuffix('.mpls') + '.mpls')].append(bounds)
    return result


class TrackDelayItem(QTableWidgetItem):
    """The main video is fixed at zero. Clearing another cell restores its own delay."""

    def __init__(self, stream, override, reference):
        super().__init__()
        self.is_reference = stream is reference
        if self.is_reference:
            self.original = '0'
            self.setToolTip(tr('Main video. Other audio and video delays are relative to this track.'))
            self.setFlags(self.flags() & ~Qt.ItemFlag.ItemIsEditable)
        elif stream['codec_type'] in ('subtitle', 'subtitles'):
            self.original = '0'
            self.setToolTip(tr('Move all subtitle cues together. Zero keeps their original display times.'))
        else:
            self.setToolTip(tr(
                'Delay relative to the main video. Negative values play earlier. Clear to restore the original timing.'
            ) if reference else tr('Start time from the beginning of the file. Clear to restore the original timing.'))
            if stream.get('_mpls_pid_row'):
                self.original = '…'
                self.setFlags(self.flags() & ~Qt.ItemFlag.ItemIsEditable)
            else:
                origin = reference.get('minimum_timestamp') if reference else 0
                delay = track_delay_ms(stream.get('minimum_timestamp'), origin, 1_000_000)
                self.original = tr('unknown') if delay is None else str(delay)
        self.setText(self.original if self.is_reference or override is None else str(override))

    def set_delays(self, delays, error):
        if self.is_reference:
            return
        values = [tr('unknown') if ms is None else str(ms) for ms in delays]
        mixed = len(set(values)) > 1
        original = ' / '.join(values) if mixed else values[0]
        if self.text() == self.original:
            self.setText(original)
        self.original = original
        self.setFlags(self.flags() | Qt.ItemFlag.ItemIsEditable)
        if mixed:
            self.setToolTip(tr('Delays in output order: {values} ms. Enter one value for all outputs, '
                               'or clear to restore each original delay.').format(values=original))
        if error:
            self.setToolTip(self.toolTip() + '\n' + error)

    def override(self):
        text = self.text().strip()
        if self.is_reference or not text or text == self.original:
            return None
        value = int(text)
        if not -2_147_483_648 <= value <= 2_147_483_647:
            raise ValueError
        return value if str(value) != self.original else None


class TrackDetails(QWidget):
    def __init__(self, gui, dialog, table, streams, cols, providers, mkv):
        super().__init__(dialog)
        self.table, self.streams, self.cols = table, streams, cols
        self.providers = providers
        self.ranges = main_ranges(gui) if providers else {}
        self.mkv = mkv
        self.cache = {}
        self.sampled = set()
        self.cancel = None
        self.path = ''
        self.pending = QTimer(self)
        self.pending.setSingleShot(True)
        self.pending.timeout.connect(self._load)
        dialog.finished.connect(self.stop)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.toggle = QToolButton(self)
        self.toggle.setText(tr('Track details'))
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.setCheckable(True)
        bar.addWidget(self.toggle)
        self.clips = StyledComboBox(self)
        self.clips.setMinimumContentsLength(15)
        self.clips.setSizeAdjustPolicy(StyledComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        bar.addWidget(self.clips, 1)
        layout.addLayout(bar)
        self.body = QWidget(self)
        body = QHBoxLayout(self.body)
        body.setContentsMargins(4, 0, 4, 0)
        self.details = QTextBrowser(self.body)
        self.details.setObjectName('trackDetails')
        self.details.setFrameShape(QFrame.Shape.NoFrame)
        self.details.viewport().setAutoFillBackground(False)
        self.details.setFixedHeight(self.fontMetrics().lineSpacing() * 6 + 12)
        body.addWidget(self.details, 1)
        self.image = QLabel(self.body)
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.addWidget(self.image)
        layout.addWidget(self.body)
        self.row = 0
        self.clips.currentIndexChanged.connect(self._select_clip)
        self.toggle.toggled.connect(self._toggle)
        table.currentCellChanged.connect(self.select_row)
        table.cellClicked.connect(self.select_row)
        self.toggle.setChecked(True)

    def load_playlist_delays(self, gui, dialog, cells, track_key, sp_entry):
        groups = defaultdict(list)
        for stream in self.streams:
            if str(stream['index']) in cells and stream['codec_type'] in ('audio', 'video'):
                groups[stream['_mpls_source_path']].append(dict(stream, type=stream['codec_type']))
        if not groups:
            return
        path = track_key.removeprefix('main::') if not sp_entry else next(iter(groups))
        playlist = self.providers.get(playlist_key(path)) or gui._loaded_playlist(path)
        if not playlist:
            for source in groups.values():
                for slot in source:
                    cells[str(slot['index'])].set_delays([None], tr('Stream parameters unavailable'))
            return
        chapter = playlist.chapter
        angle = sp_entry.angle if sp_entry else chapter.angle
        if sp_entry:
            ranges = (sp_entry.chapter_window or (0, chapter.timeline.duration),)
        else:
            ranges = tuple(self.ranges.get(playlist_key(path), ())) or ((0, chapter.timeline.duration),)
        sources = tuple(Source(provider, tuple(rows), angle=angle if playlist_key(provider) == playlist_key(path) else 1)
                        for provider, rows in groups.items())
        cache = gui._track_timing_cache
        key = (ranges, tuple(s.selection() for s in sources), tuple(cells))

        def display(results, error=''):
            for source in sources:
                for slot in source.slots:
                    tid = str(slot['index'])
                    cells[tid].set_delays([times.get(tid) for times in results], error)
            self.table.resizeColumnToContents(self.cols.index('track_delay'))

        if key in cache:
            display(cache[key])
            return

        def loaded(cancel, results, error):
            if not cancel.is_set():
                if results:
                    cache[key] = results
                display(results or ({},), error)

        items = tuple(chapter.timeline.items)
        task = MediaReadTask(lambda cancel: DiscDemuxer(None, cancel).opening_times(sources, ranges, items), loaded)
        dialog.finished.connect(lambda: task.cancel.set())
        QThreadPool.globalInstance().start(task)

    def stop(self):
        self.pending.stop()
        if self.cancel:
            self.cancel.set()
            self.cancel = None

    def _toggle(self, opened):
        self.toggle.setArrowType(Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow)
        self.body.setVisible(opened)
        if opened:
            self._populate()
        else:
            self.clips.hide()
            self.stop()

    def select_row(self, row):
        if row >= 0 and row != self.row:
            self.row = row
            if self.toggle.isChecked():
                self._populate()

    def _populate(self):
        if not self.streams:
            return
        row = self.streams[self.row]
        source = row.get('_mpls_source_path')
        note = self.providers.get(playlist_key(source)) if source else None
        ranges = self.ranges.get(playlist_key(source), ()) if source else ()
        self.extra = []
        self.image.hide()
        for key in ('track_name', 'track_status'):
            if key in self.cols:
                item = self.table.item(self.row, self.cols.index(key))
                if item and item.toolTip() and item.toolTip() not in self.extra:
                    self.extra.append(item.toolTip())
                if item and getattr(item, 'menu_preview', None):
                    pixmap = QPixmap()
                    pixmap.loadFromData(b64decode(item.menu_preview))
                    width = min(max(220, self.table.window().width() // 3), pixmap.width())
                    self.image.setPixmap(pixmap.scaled(width, self.details.height(),
                                                       Qt.AspectRatioMode.KeepAspectRatio,
                                                       Qt.TransformationMode.SmoothTransformation))
                    self.image.setToolTip(f'<img src="data:image/png;base64,{item.menu_preview}">')
                    self.image.show()
        self.clips.blockSignals(True)
        self.clips.clear()
        best, longest = 0, -1
        fields = row.get('_mpls_incompatible_fields', ())
        active = []
        for i, occ in enumerate(row.get('_mpls_occurrences', ())):
            if not occ or not note:
                continue
            item = note.chapter.timeline.items[i]
            duration = sum(max(0, min(item.end, b) - max(item.start, a)) for a, b in ranges) if ranges else item.end - item.start
            if duration:
                active.append(occ)
            if 'subpath' in occ:
                self.extra.append(f"SubPath {occ['subpath']} · SubClip {occ['subclip']}")

            clips = [sub[0] for sub in occ['subclips']] if 'subclips' in occ else [item.stem]
            for clip in clips:
                path = Path(source).parents[1] / 'STREAM' / (clip + '.m2ts')
                pid = occ['pid']
                label = f"{Path(source).name} · PlayItem {i + 1} · {path.name} · PID {pid} · {occ['language']}"
                if not duration:
                    label += ' · ' + tr('Outside main output')
                if duration > longest:
                    best, longest = self.clips.count(), duration
                self.clips.addItem(label, (str(path), pid))
        if row.get('_mpls_excluded_fields') and not fields:
            self.extra.insert(0, tr('Parameters are compatible within each selected output.'))
        elif fields and ranges and active and all(len({occ.get(f) for occ in active}) == 1 for f in fields):
            self.extra.insert(0, tr('Parameters agree in the main output. Other clips disable this track.'))
        self.extra = list(dict.fromkeys(self.extra))
        if row.get('_mpls_bucket') == 'SecondaryVideoStreamEntries':
            self.extra.insert(0, tr('PiP video'))
        elif row.get('_mpls_bucket') == 'SecondaryAudioStreamEntries':
            self.extra.insert(0, tr('Secondary audio'))
        elif row.get('_mpls_bucket') == 'SecondaryPGStreamEntries':
            self.extra.insert(0, tr('PiP subtitles'))
        if row.get('_mpls_bucket') == 'DVStreamEntries':
            self.extra.insert(0, tr('Dolby Vision enhancement layer'))
        if row.get('codec_type') == 'video' and note and note.playlist:
            self.extra.extend(technical_lines(note.playlist, tr))
            formats = [f for f in ('HDR10', 'HDR10+', 'DV', '3D') if f in note.playlist.features]
            if formats:
                self.extra.insert(0, 'MPLS · ' + ' · '.join(formats))
        self.clips.setCurrentIndex(best)
        self.clips.blockSignals(False)
        self.clips.setVisible(bool(self.clips.count()))
        self._select_clip()

    def _select_clip(self):
        self.stop()
        if not self.streams:
            return
        row = self.streams[self.row]
        self.path, self.pid = self.clips.currentData() or ('', row.get('pid'))
        self.subtitles = row.get('codec_name') == 'pgs' and self.path not in self.sampled
        if (self.mkv and row.get('minimum_timestamp') is None and self.row not in self.cache
                and row.get('_detail_streams')):
            self._render()
            self.pending.start(90)
        elif self.path and (self.path not in self.cache or self.subtitles):
            self._display(tr('Reading stream parameters…'))
            self.pending.start(90)
        else:
            self._render()

    def _load(self):
        if self.mkv:
            stream = self.streams[self.row]['_detail_streams'][0]
            operation = partial(first_packet_ns, self.mkv, stream['index'])
        else:
            operation = partial(_probe, self.path, self.cache.get(self.path), self.subtitles)
        task = MediaReadTask(operation, self._loaded)
        self.cancel = task.cancel
        QThreadPool.globalInstance().start(task)

    def _loaded(self, cancel, streams, error):
        if cancel is self.cancel and not cancel.is_set():
            self.cancel = None
            if self.mkv:
                self.cache[self.row] = streams
                self._render()
                return
            if self.subtitles:
                self.sampled.add(self.path)
            if streams is not None:
                self.cache[self.path] = streams
            elif self.path not in self.cache:
                self._display(tr('Stream parameters unavailable'))
                return
            self._render()

    def _render(self):
        row = self.streams[self.row]
        if self.path:
            candidates = [s for s in self.cache[self.path] if BluraySubtitle._stream_service_id(s) == self.pid]
        else:
            candidates = row.get('_detail_streams', [row])
        if not candidates:
            self._display(tr('Stream parameters unavailable'))
            return
        # TrueHD and its AC-3 compatibility stream can use the same transport PID.
        truehd = any(s.get('codec_name') == 'truehd' for s in candidates)
        summaries = []
        if self.mkv:
            start = row.get('minimum_timestamp')
            if start is None:
                start = self.cache.get(self.row)
            time = tr('unknown')
            if start is not None:
                time = ('-' if start < 0 else '') + (get_time_str(abs(start) / 1e9) if start else '00:00:00.000')
            uid = row.get('track_uid') or tr('unknown')
            summaries.append(f"{tr('Track UID')}  {uid}  ·  {tr('Original start time')}  {time}")
        for stream in candidates:
            summary = _summary(stream, bool(self.mkv))
            if truehd and stream.get('codec_name') == 'ac3':
                summary = tr('Compatibility audio') + ' · ' + summary
            summaries.append(summary)
        self._display('\n'.join(summaries))

    def _display(self, summary):
        self.details.setPlainText('\n'.join([summary, *self.extra]))
