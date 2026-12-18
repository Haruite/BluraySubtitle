"""Read-only disc inspection and PGS preflight page."""

from collections import Counter, defaultdict
from contextvars import copy_context
import json
from pathlib import Path
import threading
import traceback

from PyQt6.QtCore import QSignalBlocker, QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy,
    QTabWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from src.core import disc_files
from src.bdmv import M2TS
from src.bdmv.disc import Playlist, disc_roots, read_disc
from src.core.project_documentation import DIY_GUIDES
from src.core.tool_paths import require_tool_path
from src.exports.utils import get_time_str
from src.runtime import TaskCancelled
from src.runtime.diy import DiyRequest, preflight, prepare_preflight
from .custom_table_widget import SelectionTableWidget, StyledComboBox
from .execution_button import ExecutionButton


class DiyWorker(QThread):
    progress = pyqtSignal(int, str)

    def __init__(self, request: Path | DiyRequest, parent):
        super().__init__(parent)
        self.request = request
        self.context = copy_context()
        self.cancel_event = threading.Event()
        self.error = ""
        self.roots = ()
        self.result = None

    def check_cancel(self):
        if self.cancel_event.is_set():
            raise TaskCancelled()

    def update_progress(self, index, count, name):
        self.progress.emit(index * 1000 // count, name)

    def run(self):
        try:
            self.context.run(self.execute)
        except TaskCancelled:
            self.cancel_event.set()
        except (OSError, ValueError) as exc:
            self.error = str(exc)
        except Exception:
            self.error = traceback.format_exc()

    def execute(self):
        if isinstance(self.request, Path):
            self.roots = disc_roots(self.request, self.check_cancel)
            if self.roots:
                self.result = read_disc(self.roots[0], self.check_cancel, self.update_progress)
        else:
            self.result = preflight(self.request, self.cancel_event, self.update_progress)


def _size(value):
    return f"{value / 2**30:.2f} GiB" if value >= 2**30 else f"{value / 2**20:.2f} MiB"


def _stream(stream):
    if not stream:
        return "—"
    codec = M2TS._codec_from_stream_type(stream.coding)[1]
    return f"{codec} {stream.language}".strip()


def _time(value):
    return get_time_str(value / 45000)


def _window(start, end):
    return f"{_time(start)} – {_time(end)}"


def _label():
    label = QLabel()
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


class DiyPage(QWidget):
    def __init__(self, gui):
        super().__init__(gui)
        self.gui = gui
        self.t = gui.t
        self.worker = self.disc = self.result = None
        self.folder = ""
        self.rows = []
        self.headers = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 6)
        toolbar = QHBoxLayout()
        self.roots = StyledComboBox()
        self.roots.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.roots.currentIndexChanged.connect(self._choose_disc)
        toolbar.addWidget(self.roots, 1)
        self.reload_button = QPushButton(self.t("Reload disc"))
        self.reload_button.clicked.connect(self._reload)
        toolbar.addWidget(self.reload_button)
        guide = QPushButton(self.t("DIY guide"))
        guide.clicked.connect(lambda: gui.open_project_documentation(DIY_GUIDES[gui._language_code]))
        toolbar.addWidget(guide)
        self.copy = QPushButton(self.t("Copy report"))
        self.copy.clicked.connect(self._copy_report)
        toolbar.addWidget(self.copy)
        layout.addLayout(toolbar)
        self.summary = _label()
        layout.addWidget(self.summary)
        options = QHBoxLayout()
        options.addWidget(QLabel(self.t("New subtitle PID (hex, optional)")))
        self.pid = QLineEdit()
        self.pid.setMaximumWidth(145)
        self.pid.textChanged.connect(self._invalidate)
        options.addWidget(self.pid)
        hint = _label()
        hint.setText(self.t("The PID identifies the new PGS track in each main clip. Leave blank to find a free PID."))
        options.addWidget(hint, 1)
        layout.addLayout(options)
        self.status = _label()
        layout.addWidget(self.status)
        self.playlists = self._table(
            layout, "Target playlists",
            "Select a row to inspect it. Run DIY preflight to deep-check all clips referenced by checked playlists. No files are changed.",
            ("MPLS", "Duration", "Chapters", "PlayItems", "Clips", "Shared", "Hidden PIDs", "Size",
             "New slot", "Same timeline", "Features"), 240,
        )
        self.playlists.itemChanged.connect(self._invalidate)
        self.playlists.currentCellChanged.connect(self._show_playlist)
        self.preflight_button = ExecutionButton(self.t("Run DIY preflight"))
        self.preflight_button.setObjectName("diyPreflightAction")
        self.preflight_button.clicked.connect(self.preflight)
        layout.addWidget(self.preflight_button)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        detail = QWidget()
        detail_layout = QVBoxLayout(detail)
        self.tabs.addTab(detail, self.t("Structure"))
        self.items = self._table(
            detail_layout, "PlayItems",
            "Times use the source clock. UO combines playlist and PlayItem restrictions. PI numbering starts at zero.",
            ("PI", "M2TS", "IN", "OUT", "CLPI", "STC", "CC", "Uses", "UO", "Other MPLS", "Angles"), 204,
        )
        self.items.currentCellChanged.connect(self._show_tracks)
        self.tracks = self._table(
            detail_layout, "Stream mapping",
            "STN numbers follow playlist order. PMT comes from the M2TS on each row, including menu SubPaths.",
            ("STN", "PID", "M2TS", "SubPath", "MPLS", "CLPI", "PMT"), 245,
        )
        self.checks = self._issues("Preflight", "Selected scope",
                                   "Blockers, warnings and review items appear before passed clips. Double-click a row to locate it.")
        self.baseline = self._issues("Source findings", "Entire disc",
                                     "These findings predate the proposed change. Double-click a finding to locate it.")
        links = QWidget()
        self.tabs.addTab(links, self.t("Clip references"))
        link_layout = QVBoxLayout(links)
        self.links = self._table(
            link_layout, "M2TS and CLPI",
            "References include alternate angles and SubPaths. Unreferenced files may be menu resources.",
            ("Clip", "Size", "CLPI", "MPLS", "Reserved PIDs"), 495,
        )
        link_layout.addStretch()
        self.links.cellDoubleClicked.connect(self._locate_clip)
        self.refresh()

    def _table(self, layout, title, hint, headers, height):
        table = SelectionTableWidget(self)
        table.setColumnCount(len(headers))
        table.verticalHeader().hide()
        table.setSelectionBehavior(table.SelectionBehavior.SelectRows)
        table.setWordWrap(False)
        table.horizontalHeader().setStretchLastSection(True)
        self.gui._set_compact_table(table)
        self.headers[table] = headers
        section, _ = self.gui._create_table_section(table, title, hint, height)
        layout.addWidget(section)
        return table

    def _issues(self, tab, title, hint):
        page = QWidget()
        self.tabs.addTab(page, self.t(tab))
        layout = QVBoxLayout(page)
        table = self._table(layout, title, hint, ("Level", "MPLS", "PI", "Clip", "Finding", "Details"), 495)
        layout.addStretch()
        table.cellDoubleClicked.connect(lambda row, _col: self._locate(table, row))
        return table

    def _fill(self, table, rows, checked=None, current=0):
        with QSignalBlocker(table):
            table.setRowCount(0)
            table.setRowCount(len(rows))
            for index, row in enumerate(rows):
                for col, text in enumerate(row):
                    item = QTableWidgetItem(str(text))
                    if col == 0 and checked is not None:
                        item.setCheckState(Qt.CheckState.Checked if text in checked else Qt.CheckState.Unchecked)
                    if len(str(text)) > 24:
                        item.setToolTip(str(text))
                    table.setItem(index, col, item)
            if rows:
                table.setCurrentCell(max(0, min(current, len(rows) - 1)), 0)
            table.horizontalHeader().setResizeContentsPrecision(60)
            table.resizeColumnsToContents()
            for col in range(table.columnCount()):
                table.setColumnWidth(col, min(430, table.columnWidth(col) + 12))

    def _selected(self):
        return tuple(p.name for row, p in enumerate(self.rows)
                     if self.playlists.item(row, 0).checkState() == Qt.CheckState.Checked)

    def load_folder(self, folder):
        if self.worker:
            self.cancel()
            return
        self.folder = folder
        with QSignalBlocker(self.roots):
            self.roots.clear()
        self._clear()
        path = Path(folder).absolute() if folder else None
        if path and (path.is_dir() or disc_files.is_image(path)):
            self._run(path)
        elif folder:
            self.summary.setText(self.t("Select a BDMV folder or an ISO image."))

    def _reload(self):
        if self.roots.count() and self.folder == self.gui._normalize_path_input(self.gui.bdmv_folder_path.text()):
            self._choose_disc(self.roots.currentIndex())
        else:
            self.gui.on_bdmv_folder_path_change()

    def _choose_disc(self, index):
        if index >= 0:
            self._clear()
            root = self.roots.itemData(index)
            if root.exists():
                self._run(root)
            else:
                self.summary.setText(self.t("The disc is no longer available. Reload the folder."))

    def _clear(self):
        self.disc = self.result = None
        self.rows = []
        for table in self.headers:
            with QSignalBlocker(table):
                table.setRowCount(0)
        self.tabs.setCurrentIndex(0)
        self.refresh()

    def cancel(self):
        if self.worker:
            self.worker.cancel_event.set()
            self.preflight_button.setEnabled(False)
            self.preflight_button.setText(self.t("Canceling..."))

    def preflight(self):
        if self.worker:
            self.cancel()
            return
        if self.gui._close_pending or self.gui._bdmv_load_pending:
            return
        if self.folder != self.gui._normalize_path_input(self.gui.bdmv_folder_path.text()):
            self.gui.on_bdmv_folder_path_change()
            return
        try:
            scope = prepare_preflight(self.disc, self._selected(), self.pid.text())
            if not (scope.disc.image or scope.disc.root).exists():
                raise ValueError("The disc is no longer available. Reload the folder.")
            request = DiyRequest(scope, require_tool_path("TS_MUXER_PATH"))
        except (ValueError, OSError) as exc:
            self._error(str(exc))
            return
        self.result = scope
        self._render_result()
        self._run(request)

    def _error(self, message):
        message = self.t(message)
        print(message, flush=True)
        self.gui._show_error_dialog(message)

    def _set_busy(self, busy):
        # Leave the scroll area, detail tables, tabs and report available during verification.
        for control in (self.playlists, self.roots, self.reload_button, self.gui.bdmv_path_row,
                        self.gui.function_tabbar, self.gui.settings_button, self.gui.language_combo):
            control.setEnabled(not busy)
        self.pid.setReadOnly(busy)

    def _run(self, request):
        self.worker = DiyWorker(request, self)
        self._set_busy(True)
        self.preflight_button.setEnabled(True)
        self.worker.progress.connect(self._progress)
        self.worker.finished.connect(self._finished)
        self._progress(0, self.t("Scanning for Blu-ray discs...") if isinstance(request, Path)
                       else self.t("Running DIY preflight"))
        self.worker.start()

    def _progress(self, value, name):
        if self.worker and not self.worker.cancel_event.is_set():
            self.preflight_button.show_progress(value, name, self.gui._theme_mode, self.t("(click to cancel)"))

    def _finished(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        self.preflight_button.setText(self.t("Run DIY preflight"))
        self.preflight_button.setStyleSheet("")
        self.preflight_button.setEnabled(self.result is not None)
        self._set_busy(False)
        if self.gui._close_pending:
            return
        if self.folder != self.gui._normalize_path_input(self.gui.bdmv_folder_path.text()):
            self.gui.on_bdmv_folder_path_change()
            return
        if worker.roots and not self.roots.count() and not worker.cancel_event.is_set():
            with QSignalBlocker(self.roots):
                for root in worker.roots:
                    self.roots.addItem(str(root if disc_files.is_image(root) else root.parent), root)
        if worker.cancel_event.is_set():
            print(self.t("Canceled."), flush=True)
            self.status.setText(self.t("Canceled.") + " " + self.status.text())
        elif worker.error:
            self._error(worker.error)
        elif isinstance(worker.request, Path):
            if not worker.roots:
                self.summary.setText(self.t("No BDMV directory found."))
                return
            self.disc = worker.result
            self.refresh()
            print(self.t("Disc loaded · {root} · PMT read for {read}/{count} referenced clips").format(
                root=self.disc.root, read=len(self.disc.transport), count=len(self.disc.references)), flush=True)
        else:
            self.result = worker.result
            self._render_result()
            self.tabs.setCurrentIndex(1)
            self.gui.content_scroll.ensureWidgetVisible(self.status)

    def refresh(self):
        self.pid.setPlaceholderText(self.t("Auto"))
        self.copy.setEnabled(self.disc is not None)
        for table, headers in self.headers.items():
            table.setHorizontalHeaderLabels([self.t(label) for label in headers])
        if not self.disc:
            self.preflight_button.setEnabled(False)
            self.tabs.setTabEnabled(1, False)
            self.summary.setText(self.t("Select a BDMV folder, a parent directory or an ISO image."))
            self.status.clear()
            return
        disc = self.disc
        self.summary.setText(self.t(
            "{format} · {titles} titles · {objects} MovieObjects · {lists} MPLS · {clips} M2TS · {info} CLPI · "
            "{changes} BACKUP differences · {total} source findings"
        ).format(format=" / ".join(sorted(disc.features)) or "BDMV", titles=disc.titles, objects=disc.objects,
                 lists=len(disc.playlists), clips=len(disc.media), info=len(disc.clips),
                 changes=disc.backup_changes, total=len(disc.findings)))
        if disc.image:
            size = _size(disc.stamps[disc.image][0])
            self.summary.setText(self.t("ISO size {size} · {info}").format(size=size, info=self.summary.text()))
        checked = self._selected() if self.rows else None
        self.rows = sorted(disc.playlists.values(), key=Playlist.sort_key)
        if checked is None:
            checked = [self.rows[0].name] if self.rows else []
        data = []
        timelines = defaultdict(list)
        for playlist in self.rows:
            timelines[playlist.timeline].append(playlist.name)
        for playlist in self.rows:
            clips = playlist.clips
            hidden = set().union(*(disc.hidden(i) for i in playlist.items))
            shared = sum(len(disc.references[clip]) > 1 for clip in clips)
            data.append((playlist.name, _time(playlist.duration), playlist.chapters, len(playlist.items), len(clips),
                         shared, len(hidden), _size(disc.size_of(clips)),
                         ", ".join(f"PG{slot}" for slot in playlist.next_pg_slots),
                         ", ".join(name for name in timelines[playlist.timeline] if name != playlist.name),
                         " · ".join(self.t(f) for f in sorted(playlist.features))))
        item_row = self.items.currentRow()
        self._fill(self.playlists, data, checked, self.playlists.currentRow())
        self._show_playlist(item_row=item_row)
        self._fill(self.baseline, self._finding_rows(disc.findings))
        links = []
        for name in disc.clip_names:
            clip = disc.clips.get(name)
            windows = ", ".join(_window(*w) for w in clip.windows.values()) if clip else "—"
            references = ", ".join(sorted(disc.references.get(name, ()))) or self.t("Unreferenced")
            reserved = ", ".join(f"0x{pid:04X}" for pid in sorted(disc.reserved.get(name, ())))
            size = _size(disc.size_of([name])) if name in disc.media else "—"
            links.append((name, size, windows, references, reserved))
        self._fill(self.links, links, current=self.links.currentRow())
        if self.result is None:
            self._invalidate()
        else:
            self._render_result()

    def _show_playlist(self, *args, item_row=0):
        row = self.playlists.currentRow()
        if row < 0:
            return
        playlist = self.rows[row]
        uses = Counter(i.clip for i in playlist.items)
        data = []
        for index, item in enumerate(playlist.items):
            source = self.disc.clips.get(item.clip)
            window = source.windows.get(item.stc) if source else None
            others = sorted(self.disc.references[item.clip] - {playlist.name})
            restrictions = [(42, "Audio change"), (37, "PG on/off"), (36, "PG change"), (40, "Angle change")]
            mask = [self.t(label) for bit, label in restrictions if item.mask & (1 << bit)]
            if item.mask:
                mask.append(f"0x{item.mask:016X}")
            data.append((index, item.clip, _time(item.start), _time(item.end), _window(*window) if window else "—",
                         item.stc, item.connection, uses[item.clip], " · ".join(mask), ", ".join(others),
                         ", ".join(item.angles)))
        self._fill(self.items, data, current=item_row)
        self._show_tracks()

    def _show_tracks(self, *args):
        row = self.playlists.currentRow()
        index = self.items.currentRow()
        data = []
        if row >= 0 and index >= 0:
            playlist = self.rows[row]
            data = self._track_rows(playlist, playlist.items[index])
        self._fill(self.tracks, data)

    def _track_rows(self, playlist, item):
        data = []
        transport = self.disc.transport

        def add(slot, pid, source, path, declared):
            clip = self.disc.clips.get(source)
            physical = clip.streams.get(pid) if clip else None
            pmt = _stream(transport[source].get(pid)) if source in transport else self.t("PMT unavailable")
            data.append((slot, f"0x{pid:04X}", source, path, _stream(declared), _stream(physical), pmt))

        for track in item.tracks:
            path = ""
            if track.subpath is not None:
                path = f"#{track.subpath} · {playlist.subpaths[track.subpath][0]}"
            for source in track.sources or ("—",):
                add(track.slot, track.pid, source, path, track.stream)
        for pid in sorted(self.disc.hidden(item)):
            add(self.t("Hidden"), pid, item.clip, "", None)
        return data

    def _finding_rows(self, findings):
        order = {"Blocker": 0, "Warning": 1, "Review": 2}
        return [(self.t(f.level), f.playlist, f.item if f.item is not None else "",
                 f.clip, self.t(f.message), f.detail) for f in sorted(findings, key=lambda f: order[f.level])]

    def _passed_rows(self, result):
        # One row per physical clip. Jump to its first use in the checked playlists.
        locations = {}
        for name in result.playlists:
            for index, item in enumerate(self.disc.playlists[name].items):
                for clip in (item.clip, *item.angles):
                    locations.setdefault(clip, (name, index))
                for track in item.tracks:
                    if track.subpath is not None:
                        for clip in track.sources:
                            locations.setdefault(clip, (name, index))
        for clip in result.passed_clips:
            if result.deep_reports is None:
                check = self.t("PMT and CLPI match")
            else:
                method = result.deep_reports[clip].get("method")
                check = self.t("{method} stream check").format(method=method) if method else self.t("tsMuxeR deep check")
            playlist, index = locations.get(clip, ("", ""))
            detail = self.t("{count} streams · {size}").format(
                count=len(self.disc.transport[clip]), size=_size(self.disc.size_of([clip])))
            yield self.t("Passed"), playlist, index, clip, check, detail

    def _invalidate(self, *_):
        if not self.disc:
            return
        try:
            self.result = prepare_preflight(self.disc, self._selected(), self.pid.text())
        except ValueError as exc:
            self.result = None
            self.status.setText(self.t(str(exc)))
            self._fill(self.checks, [])
            self.preflight_button.setEnabled(False)
            self.tabs.setTabEnabled(1, False)
            return
        self._render_result()

    def _render_result(self):
        result = self.result
        text = self.t(
            "{lists} checked · {count} main clips ({size}) · {extra} other clips · Full copy estimate {total} before adding subtitles"
        ).format(lists=len(result.playlists), count=len(result.clips), size=_size(self.disc.size_of(result.clips)),
                 extra=len(result.check_clips) - len(result.clips), total=_size(self.disc.size))
        if result.deep_reports is None:
            mode = self.t("PMT read for {read}/{count} clips").format(
                read=sum(c in self.disc.transport for c in result.check_clips), count=len(result.check_clips))
        else:
            mode = self.t("Deep check · {verified}/{count} clips verified").format(
                verified=result.verified, count=len(result.check_clips))
        counts = result.counts
        text += "\n" + self.t(
            "{mode} · Blockers {errors} · Warnings {warnings} · For review {notes} · "
            "{related} other playlists affected · Candidate PGS PID {pid}"
        ).format(mode=mode, errors=counts["Blocker"], warnings=counts["Warning"], notes=counts["Review"],
                 related=len(result.related), pid=f"0x{result.candidate:04X}" if result.candidate else "—")
        self.status.setText(text)
        rows = self._finding_rows(result.findings)
        rows.extend(self._passed_rows(result))
        self._fill(self.checks, rows)
        self.preflight_button.setEnabled(True)
        self.tabs.setTabEnabled(1, True)

    def _locate(self, table, row):
        name = table.item(row, 1).text()
        index = table.item(row, 2).text()
        clip = table.item(row, 3).text()
        if not name and clip in self.disc.clip_names:
            self.links.setCurrentCell(self.disc.clip_names.index(clip), 0)
            self.tabs.setCurrentIndex(3)
            return
        for number, playlist in enumerate(self.rows):
            if playlist.name == name:
                self.playlists.setCurrentCell(number, 0)
                target = int(index) if index else next((i for i, item in enumerate(playlist.items)
                                                        if item.clip == clip), 0)
                self.items.setCurrentCell(target, 0)
                self.tabs.setCurrentIndex(0)
                return

    def _locate_clip(self, row, _column):
        clip = self.links.item(row, 0).text()
        for number, playlist in enumerate(self.rows):
            if playlist.name not in self.disc.references.get(clip, ()):
                continue
            self.playlists.setCurrentCell(number, 0)
            index = next((i for i, item in enumerate(playlist.items)
                          if item.clip == clip or any(clip in track.sources for track in item.tracks)), 0)
            self.items.setCurrentCell(index, 0)
            self.tabs.setCurrentIndex(0)
            return

    def _copy_report(self):
        selected = self._selected()
        lines = [str(self.disc.root), self.summary.text(), self.status.text(), ", ".join(selected)]
        for table in (self.playlists, self.links, self.checks, self.baseline):
            lines.append("\t".join(table.horizontalHeaderItem(c).text() for c in range(table.columnCount())))
            for row in range(table.rowCount()):
                lines.append("\t".join(table.item(row, c).text() for c in range(table.columnCount())))
        headers = ["MPLS", "PI", "IN (45 kHz)", "OUT (45 kHz)", "UO"]
        headers.extend(self.tracks.horizontalHeaderItem(c).text() for c in range(self.tracks.columnCount()))
        lines.append("\t".join(headers))
        for name in selected:
            playlist = self.disc.playlists[name]
            for index, item in enumerate(playlist.items):
                prefix = (name, str(index), str(item.start), str(item.end), f"0x{item.mask:016X}")
                for track in self._track_rows(playlist, item):
                    lines.append("\t".join((*prefix, *track)))
        if self.result and self.result.deep_reports:
            lines.append(json.dumps(self.result.deep_reports, ensure_ascii=False, indent=2))
        QApplication.clipboard().setText("\n".join(lines))
        self.gui._show_bottom_message(self.t("Report copied."))
