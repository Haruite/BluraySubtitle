"""Primary audio editing, asynchronous external track selection and mpv comparison."""

from functools import partial
from pathlib import Path

from PyQt6.QtCore import QProcess, QProcessEnvironment, QSignalBlocker
from PyQt6.QtWidgets import QLabel, QPushButton, QTableWidgetItem

from src.core import disc_files
from src.core.app_config import application_support_directory
from src.core.tool_paths import require_tool_path
from src.exports.utils import system_tool_environment
from src.runtime.diy_audio import AUDIO_EXTENSIONS, AudioEdit, AudioPart, audio_error, audio_tracks, probe_arguments
from .custom_table_widget import StyledComboBox
from .diy_tracks import TrackEditor


class AudioEditor(TrackEditor):
    def __init__(self, owner):
        super().__init__(owner.page, owner)
        self.cache = {}
        self.pending = {}
        self.probing = None
        self.original = QPushButton(self.t("Listen to disc audio"))
        self.original.clicked.connect(self.preview_original)
        self.bar.insertWidget(3, self.original)
        self.point = StyledComboBox()
        for key in ("Beginning", "Middle", "End"):
            self.point.addItem(self.t(key))
        self.options.insertWidget(1, QLabel(self.t("Listen from")))
        self.options.insertWidget(2, self.point)
        self.apply_delay = QPushButton(self.t("Apply offset to matched rows"))
        self.apply_delay.clicked.connect(self._apply_delay)
        self.options.insertWidget(3, self.apply_delay)
        self.table.setColumnCount(11)
        header = self.table.horizontalHeader()
        for destination, col in enumerate((0, 1, 2, 3, 4, 7, 5, 6, 10, 9, 8)):
            header.moveSection(header.visualIndex(col), destination)
        self.original.setEnabled(False)

    def retranslate(self):
        self.tracks.setHorizontalHeaderLabels([self.t(s) for s in (
            "bdmv index", "MPLS", "Disc audio track", "PID", "Format", "Audio language", "Action", "Output track", "Status")])
        self.table.setHorizontalHeaderLabels([self.t(s) for s in (
            "bdmv index", "MPLS", "Episode", "Playlist interval", "Audio file", "Audio language",
            "Offset (ms)", "External audio track", "Listen", "Disc audio track", "End difference")])
        self.table.horizontalHeaderItem(10).setToolTip(self.t(
            "External audio end minus interval end. Positive values extend past the interval."))
        self._buttons()

    def clear_tracks(self):
        self.pending.clear()
        self.cache.clear()
        self.original.setEnabled(False)
        super().clear_tracks()

    def _probe_next(self):
        if self.probing is not None or not self.pending:
            return
        key = next(iter(self.pending))
        tool = self.pending.pop(key)
        self.probing = key
        process = QProcess(self)
        environment = QProcessEnvironment()
        for name, value in system_tool_environment().items():
            environment.insert(name, value)
        process.setProcessEnvironment(environment)
        process.setStandardInputFile(QProcess.nullDevice())

        def finish(code, *_):
            if self.probing != key:
                return
            self.probing = None
            choices = ()
            try:
                if code:
                    raise ValueError(bytes(process.readAllStandardError()).decode("utf-8", "replace")
                                     or process.errorString())
                choices = audio_tracks(bytes(process.readAllStandardOutput()), key[1])
                error = "" if choices else self.t("No audio tracks found.")
            except (ValueError, KeyError, TypeError, ZeroDivisionError) as exc:
                error = str(exc)
            self.cache[key] = choices, error
            process.deleteLater()
            # A user may have changed tabs or selected another track during probing.
            if len(choices) == 1 and choices[0].supported:
                for row in self.track_rows:
                    for k, (path, delay, selected) in row.files.matches.items():
                        if not selected and path == key[0]:
                            row.files.matches[k] = path, delay, choices[0]
            self.changed()
            self._probe_next()

        process.finished.connect(finish)
        process.errorOccurred.connect(lambda error: finish(-1) if error == QProcess.ProcessError.FailedToStart else None)
        process.start(tool, probe_arguments(Path(key[0]).absolute()))

    def _choices(self, path):
        if not path:
            return (), self.t("Select audio file")
        file = Path(path)
        if file.suffix.lower() not in AUDIO_EXTENSIONS or not file.is_file():
            return (), self.t("Select an AC-3, DTS, MKV or MKA file.")
        try:
            key = path, disc_files.signature(file)
            if key in self.cache:
                return self.cache[key]
            if key != self.probing and key not in self.pending:
                self.pending[key] = require_tool_path("FFPROBE_PATH")
        except (OSError, ValueError) as exc:
            return (), str(exc)
        return (), self.t("Reading audio tracks…")

    def _set_choices(self, combo, filename, previous):
        tracks, reason = self._choices(filename)
        with QSignalBlocker(combo):
            combo.clear()
            if len(tracks) != 1 or not tracks[0].supported:
                combo.addItem(reason or self.t("Select audio track"), None)
            for track in tracks:
                combo.addItem(track.label, track)
                item = combo.model().item(combo.count() - 1)
                item.setToolTip(track.label)
                if not track.supported:
                    item.setEnabled(False)
                    item.setToolTip(self.t("Select a 48 kHz AC-3 or DTS core track."))
                if track == previous and track.supported:
                    combo.setCurrentIndex(combo.count() - 1)
            combo.setEnabled(bool(tracks))
            combo.setToolTip(reason or "\n".join(track.label for track in tracks))

    def changed(self):
        if not self.owner.attached or not self.page.volumes:
            return
        for i, (group, (key, start, end), path, _, delay, combo) in enumerate(self.rows):
            filename = path.text().strip()
            path.setToolTip(filename)
            previous, _, track = self.current.matches.get(key, ("", 0, None))
            if previous != filename:
                track = None
            if not combo.count() or previous != filename or (not combo.isEnabled() and combo.currentData() is None):
                self._set_choices(combo, filename, track)
            selected = combo.currentData()
            self.current.matches[key] = filename, delay.value(), selected
            if self.table.cellWidget(i, 9) is None:
                source = StyledComboBox()
                for row in self.by_group[group]:
                    if row.source and row.source.slots[0] and len(row.source.pids) == 1:
                        source.addItem(f"A{row.source.slots[0]} · {' / '.join(row.source.languages)}", row.source.pids[0])
                        if row is self._selected():
                            source.setCurrentIndex(source.count() - 1)
                if key in self.current.references:
                    source.setCurrentIndex(source.findData(self.current.references[key]))
                source.currentIndexChanged.connect(partial(self._reference_changed, self.current, key, source))
                self.table.setCellWidget(i, 9, source)
            self.table.cellWidget(i, 8).setEnabled(selected is not None)
            delta = "—"
            if selected and selected.duration:
                diff = (selected.duration + selected.offset - (end - start)) / 90 + delay.value()
                delta = f"{diff:+.0f} ms"
                if diff < -32:
                    delta += " · " + self.t("Audio ends early")
            if selected:
                delay.setToolTip(self.t("Source offset {source:+.1f} ms · adjusted {total:+.1f} ms").format(
                    source=selected.offset / 90, total=selected.offset / 90 + delay.value()))
            else:
                delay.setToolTip("")
            self.table.setItem(i, 10, QTableWidgetItem(delta))
        self.apply_delay.setEnabled(len(self.rows) > 1)
        self._probe_next()
        self.page._invalidate()

    @staticmethod
    def _reference_changed(files, key, combo):
        files.references[key] = combo.currentData()

    def _apply_delay(self):
        index = self.table.currentRow()
        if index < 0:
            self.page._error(self.t("Select the row whose offset you want to copy."))
            return
        value = self.rows[index][4].value()
        for _, _, path, _, delay, _ in self.rows:
            if path.text().strip():
                with QSignalBlocker(delay):
                    delay.setValue(value)
        self.changed()

    def edits(self, root):
        edits = []
        intervals = {}
        for n, row in enumerate(self.track_rows, 1):
            if row.group[0] != root or row.action in ("", "Keep"):
                continue
            names = row.group[1]
            if row.action == "Delete":
                edits.append(AudioEdit(names, (), delete_slot=row.source.slots[0], operation=n))
                continue
            files = row.files
            if files not in intervals:
                parts = {}
                for group, key, start, end in self.owner._intervals(files):
                    path, delay, track = files.matches.get(key, ("", 0, None))
                    parts.setdefault(group, []).append(AudioPart(start, end, path, track, delay))
                intervals[files] = parts
            edits.append(AudioEdit(names, tuple(intervals[files].get(row.group, ())),
                                   self._language_for(row.group, files).strip().lower(),
                                   replace_slot=row.source.slots[0] if row.source else 0,
                                   operation=n, append_position=0 if row.source else row.source_position))
        return tuple(edits)

    def file_error(self, root, edit):
        return audio_error(edit, self.page.volumes[root].disc.playlists[edit.names[0]])

    def show_plan(self, edits, targets, orders):
        self._buttons()
        selected = self._selected()
        self.original.setEnabled(bool(selected and selected.source and selected.source.slots[0]
                                      and len(selected.source.pids) == 1))
        deleted = {group: [set() for _ in group[1]] for group in self.owner.groups}
        counts = {group: sum(row.action != "Delete" for row in self.by_group[group]) for group in self.owner.groups}
        for row in self.track_rows:
            if row.action == "Delete":
                for slots, slot in zip(deleted[row.group], row.source.slots):
                    slots.add(slot)
        notes = []
        for n, row in enumerate(self.track_rows, 1):
            root = row.group[0]
            edit = edits.get(n)
            reason = self._restriction(row)
            action = self.tracks.cellWidget(n - 1, 6)
            if row.source and action:
                last = counts[row.group] == 1 and row.action != "Delete"
                option = action.model().item(action.findData("Delete"))
                option.setEnabled(not last)
                option.setToolTip(self.t("Keep at least one primary audio track.") if last else "")
                if last and row.action == "Keep":
                    reason = self.t("Keep at least one primary audio track.")
            elif not row.source and action:
                removable = counts[row.group] > 1 or not any(self.limits[row.group].counts)
                action.setEnabled(removable)
                action.setToolTip("" if removable else self.t("Keep at least one primary audio track."))
            if not reason and edit:
                reason = self.file_error(root, edit)
                if not reason:
                    for part in edit.parts:
                        end = part.track.duration + part.track.offset + part.delay_ms * 90
                        gap = part.end - part.start - end
                        if part.track.duration and gap > 2880:
                            notes.append(f"MPLS {edit.names[0]} · {Path(part.path).name} · " + self.t(
                                "Audio ends {seconds:.3f} s early. Its original duration will be preserved."
                            ).format(seconds=gap / 90000))
            self._track_status(n - 1, row, edit, targets.get(n), deleted[row.group], orders.get(root, {}), reason)
        if selected:
            issue = self._add_restriction(selected.group)
            if issue:
                notes.append(issue)
            if selected.uses_files:
                notes.append(self.t(
                    "Positive offsets delay external audio. Press F8 in mpv to switch between disc and external audio."))
            if selected.action == "Delete":
                notes.append(self.t("Deletion renumbers later audio slots. Other playlists keep any shared data."))
        if any(any(p.track and p.track.offset + p.delay_ms * 90 > 0 for p in edit.parts[1:])
               for edit in edits.values()):
            notes.append(self.t("Delayed episodes start with a gap. Continuous playback may report a timestamp jump."))
        if not self.compatible.isChecked():
            notes.append(self.t("Software playback · transport ceiling 256 Mbit/s"))
        self.note.setText("\n".join(notes))

    def preview_original(self):
        row = self._selected()
        root, names = row.group
        playlist = self.page.volumes[root].disc.playlists[names[0]]
        self._play(row.group, 0, playlist.duration * 2, row.source.pids[0])

    def preview(self, n):
        group, (_, start, end), path, _, shift, choice = self.rows[n]
        track = choice.currentData()
        if track:
            self._play(group, start, end, self.table.cellWidget(n, 9).currentData(),
                       path.text().strip(), track, shift.value())

    def _play(self, group, start, end, pid, path="", track=None, delay=0):
        root, names = group
        mpls = self.page.volumes[root].chapters[names[0]].file_path
        try:
            script = application_support_directory() / "resource/mpv/diy_audio.lua"
            if not script.is_file():
                raise FileNotFoundError(str(script))
            position = start
            args = ["--no-resume-playback", "--audio-file-auto=no", f"--script={script}"]
            options = [f"diy_audio-pid={pid or 0}",
                       f"diy_audio-missing={self.t('The selected audio track is unavailable in mpv.')}",
                       f"diy_audio-disc={self.t('Disc audio track')}",
                       f"diy_audio-external={self.t('External audio track')}"]
            if track:
                if disc_files.signature(path) != track.stamp:
                    raise ValueError(self.t("Input changed during DIY: {path}").format(path=path))
                position = (start, (start + end) // 2, max(start, end - 30 * 90000))[self.point.currentIndex()]
                args.append(f"--audio-file={Path(path).absolute()}")
                options.extend([f"diy_audio-index={track.index}",
                                f"diy_audio-delay={(start + track.rebase) / 90000 + delay / 1000:.6f}"])
            args.extend([f"--start={position / 90000:.6f}", f"--end={end / 90000:.6f}"])
            player = require_tool_path("MPV_PATH")
            if Path(player).name in ("iina-cli", "iina"):
                args.append("--script-opts=" + ",".join(options))
            else:
                args.extend("--script-opts-append=" + option for option in options)
            self.gui._start_mpv_playback(player, args, mpls, bluray_playlist=True)
        except (ValueError, OSError) as exc:
            self.page._error(str(exc))
