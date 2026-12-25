"""Disc selection, preflight and disc authoring workers."""

from collections import Counter, defaultdict
from contextvars import copy_context
from dataclasses import dataclass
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
from src.core.disc_options import PlayerPreferences
from src.bdmv import Chapter, M2TS
from src.bdmv.audio_roles import AudioRole, playlist_audio_roles
from src.bdmv.disc import PLAYBACK_RESTRICTIONS, Disc, Playlist, disc_roots, popup_free_copies, read_disc
from src.bdmv.menu_ocr import MenuOCR
from src.bdmv.navigation import Navigation, read_navigation
from src.bdmv.extra_content import EdgeCards, filter_blank_end_chapters, inspect_edges
from src.bdmv.selection import DiscProfile, PlaylistCandidate, plan_disc
from src.runtime.services import BluraySubtitle
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.exports.utils import get_time_str
from src.runtime import TaskCancelled
from src.runtime.diy import DiyRequest, Preflight, preflight, video_timeline
from src.runtime.disc_author import AuthorRequest, DiscBatch, DiscBatchResult, author_batch, author_disc
from .disc_scan_worker import DISC_READ_ERRORS, log_skipped_disc
from .diy_author import DiyAuthor
from .custom_table_widget import SelectionTableWidget, StyledComboBox
from .execution_button import ExecutionButton


WRITING = (AuthorRequest, DiscBatch)


@dataclass
class Volume:
    disc: Disc
    chapters: dict[str, Chapter]
    selected: tuple[str, ...]
    navigation: Navigation
    audio_roles: dict[str, dict[str, AudioRole]]
    popup_free: dict[str, str]
    profile: DiscProfile
    edge_cards: EdgeCards
    pid: str = ""
    checked: Preflight | None = None


class DiyWorker(QThread):
    progress = pyqtSignal(int, str)
    verified = pyqtSignal(object)

    def __init__(self, request: Path | DiyRequest | AuthorRequest | DiscBatch, parent, *,
                 mode="auto", episode_seconds=None, player=PlayerPreferences(), filter_blank_end_chapters=True):
        super().__init__(parent)
        self.request = request
        self.mode = mode
        self.episode_seconds = episode_seconds
        self.player = player
        self.filter_blank_end_chapters = filter_blank_end_chapters
        self.context = copy_context()
        self.cancel_event = threading.Event()
        self.error = ""
        self.volumes: dict[str, Volume] = {}
        self.skipped_discs = 0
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
        except (OSError, ValueError, RuntimeError) as exc:
            self.error = str(exc)
        except Exception:
            self.error = traceback.format_exc()

    def execute(self):
        if isinstance(self.request, Path):
            roots = disc_roots(self.request, self.check_cancel)
            with MenuOCR(self.check_cancel) as ocr:
                for index, root in enumerate(roots):
                    self.check_cancel()

                    # Inventory, optional blank ends, navigation, main selection, audio, edges and copies.
                    steps = 6 + int(self.filter_blank_end_chapters)
                    step = index * steps

                    def progress(n, total, label):
                        self.update_progress(step * total + n, len(roots) * steps * total,
                                             f"{index + 1}/{len(roots)} · {label}")

                    def stage(label):
                        nonlocal step
                        step += 1
                        text = translate_text(label)
                        progress(0, 1, text)
                        return lambda n, total: progress(n, total, f"{text} · {n}/{total}")

                    try:
                        with disc_files.session(root):
                            disc = read_disc(root, self.check_cancel, progress)
                            if self.filter_blank_end_chapters:
                                filter_blank_end_chapters(
                                    disc.chapters, disc.playlists, self.cancel_event, self.check_cancel,
                                    progress=stage("Checking blank final chapters"),
                                )
                            stage("Reading disc menus and navigation")
                            ordered = sorted(disc.playlists.values(), key=Playlist.sort_key)
                            chapters = {p.name: disc.chapters[p.name] for p in ordered}
                            navigation = read_navigation(disc.root, self.check_cancel, ocr=ocr,
                                                         playlists=disc.playlists, chapters=chapters, preferences=self.player)
                            stage("Identifying main playlists and episodes")
                            candidates = []
                            for p in ordered:
                                path = chapters[p.name].file_path
                                if p.name != navigation.menu:
                                    candidates.append(PlaylistCandidate.from_chapter(
                                        path, chapters[p.name], disc_files.getsize(path), disc.size_of(i.clip for i in p.items),
                                    ))
                            key = str(disc.root.parent)
                            profile, mains = plan_disc(
                                lambda path: BluraySubtitle.resolve_disc_output_title(key, path),
                                key, chapters, navigation, candidates, self.mode, self.episode_seconds, self.check_cancel,
                            )
                            stage("Identifying audio tracks")
                            roles = playlist_audio_roles(disc.root, navigation, disc.playlists,
                                                         {Path(p).stem for p in mains}, chapters, self.check_cancel)
                            edge_cards = inspect_edges(
                                disc.root, ordered, chapters, ocr, self.cancel_event, self.check_cancel,
                                main_names={Path(p).stem for p in mains}, menu=navigation.menu,
                                progress=stage("Checking opening and closing clips"),
                            )
                            stage("Comparing playlist versions")
                            popup_free = popup_free_copies(disc.root, disc.playlists, chapters, self.check_cancel)
                    except DISC_READ_ERRORS as exc:
                        if root == self.request:
                            raise
                        self.skipped_discs += 1
                        log_skipped_disc(root, exc)
                        continue
                    movie = self.mode == "movie" or (self.mode == "auto" and profile.kind == "movie")
                    # DIY cannot author partially overlapping movie cuts together.
                    selected = tuple(Path(path).stem for path in (mains[:1] if movie else mains))
                    if selected and selected[0] in disc.linked_subtitles:
                        selected = tuple(n for n in chapters if n in disc.linked_subtitles)
                    chapters = {name: chapters[name] for name in selected} | chapters
                    self.volumes[key] = Volume(disc, chapters, selected, navigation, roles, popup_free, profile, edge_cards)
                    progress(1, 1, "BDMV")
                    print(translate_text("Disc loaded · {root} · PMT read for {read}/{count} referenced clips").format(
                        root=disc.root, read=len(disc.transport), count=len(disc.references)), flush=True)
        elif isinstance(self.request, DiscBatch):
            self.result = author_batch(self.request, self.cancel_event, self.update_progress, self.verified.emit)
        elif isinstance(self.request, AuthorRequest):
            self.result = author_disc(self.request, self.cancel_event, self.update_progress, self.verified.emit)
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


class DiyTabs(QTabWidget):
    """Size the outer scroll area for the active page, including resizable disc tables."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("diyTabs")
        self.currentChanged.connect(self.updateGeometry)

    def minimumSizeHint(self):
        size = super().minimumSizeHint()
        if page := self.currentWidget():
            size.setHeight(self.tabBar().sizeHint().height() + page.minimumSizeHint().height() + 6)
        return size

    def heightForWidth(self, width):
        page = self.currentWidget()
        if not page or not page.hasHeightForWidth():
            return self.minimumSizeHint().height()
        return self.tabBar().sizeHint().height() + page.heightForWidth(max(1, width - 4)) + 6

    def sizeHint(self):
        return self.minimumSizeHint()


class DiyPage(QWidget):
    def __init__(self, gui, parents):
        super().__init__(gui)
        self.gui = gui
        self.t = gui.t
        self.worker = self.disc = self.result = self.checked = None
        self.volumes: dict[str, Volume] = {}
        self.folder = ""
        self.rows = []
        self.headers = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 6)
        toolbar = QHBoxLayout()
        layout.addLayout(toolbar)
        toolbar.setContentsMargins(8, 0, 8, 0)
        self.roots = StyledComboBox()
        self.roots.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.roots.currentIndexChanged.connect(self._choose_disc)
        toolbar.addWidget(self.roots, 1)
        self.reload_button = QPushButton(self.t("Reload disc"))
        self.reload_button.clicked.connect(self._reload)
        toolbar.addWidget(self.reload_button)
        self.play_disc = QPushButton(self.t("Play disc in mpv"))
        self.play_disc.clicked.connect(self._play_disc)
        toolbar.addWidget(self.play_disc)
        self.copy = QPushButton(self.t("Copy report"))
        self.copy.clicked.connect(self._copy_report)
        toolbar.addWidget(self.copy)
        self.author = DiyAuthor(self, parents)
        self.summary = _label()
        layout.addWidget(self.summary)
        options = QHBoxLayout()
        options.addWidget(QLabel(self.t("New subtitle PID (hex, optional)")))
        self.pid = QLineEdit()
        self.pid.setMaximumWidth(145)
        self.pid.textChanged.connect(self._invalidate)
        options.addWidget(self.pid)
        hint = _label()
        hint.setText(self.t("Optional PID for the first new PGS per timeline. Additional PIDs are assigned automatically."))
        options.addWidget(hint, 1)
        layout.addLayout(options)
        self.status = _label()
        layout.addWidget(self.status)
        self.playlists = self._table(
            layout, "diyPlaylistTable", "Target playlists",
            "Select a row to inspect it. Run DIY preflight to deep-check all clips referenced by checked playlists. No files are changed.",
            ("MPLS", "Duration", "Chapters", "PlayItems", "Clips", "Shared", "Hidden PIDs", "Size",
             "New slot", "Same timeline", "Features"), 500,
        )
        self.playlists.itemChanged.connect(self._select_playlist)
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
            detail_layout, "diyPlayItemTable", "PlayItems",
            "Times use the source clock. UO combines playlist and PlayItem restrictions. PI numbering starts at zero.",
            ("PI", "M2TS", "IN", "OUT", "CLPI", "STC", "CC", "Uses", "UO", "Other MPLS", "Angles"), 420,
        )
        self.items.currentCellChanged.connect(self._show_tracks)
        self.tracks = self._table(
            detail_layout, "diyStreamTable", "Stream mapping",
            "STN numbers follow playlist order. PMT comes from the M2TS on each row, including menu SubPaths.",
            ("STN", "PID", "M2TS", "SubPath", "MPLS", "CLPI", "PMT"), 500,
        )
        detail_layout.addStretch()
        self.checks = self._issues("diyCheckTable", "Preflight", "Selected scope",
                                   "Blockers, warnings and review items appear before passed clips. Double-click a row to locate it.")
        self.baseline = self._issues("diyFindingTable", "Source findings", "Entire disc",
                                     "These findings predate the proposed change. Double-click a finding to locate it.")
        links = QWidget()
        self.tabs.addTab(links, self.t("Clip references"))
        link_layout = QVBoxLayout(links)
        self.links = self._table(
            link_layout, "diyReferenceTable", "M2TS and CLPI",
            "References include alternate angles and SubPaths. Unreferenced files may be menu resources.",
            ("Clip", "Size", "CLPI", "MPLS", "Reserved PIDs"), 720,
        )
        link_layout.addStretch()
        self.links.cellDoubleClicked.connect(self._locate_clip)
        self.refresh()

    def _table(self, layout, name, title, hint, headers, height):
        table = SelectionTableWidget(self)
        table.setObjectName(name)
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

    def _issues(self, name, tab, title, hint):
        page = QWidget()
        self.tabs.addTab(page, self.t(tab))
        layout = QVBoxLayout(page)
        table = self._table(layout, name, title, hint, ("Level", "MPLS", "PI", "Clip", "Finding", "Details"), 720)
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

    def _select_playlist(self, item):
        if item.column() == 0 and item.text() in self.disc.linked_subtitles:
            with QSignalBlocker(self.playlists):
                for row, playlist in enumerate(self.rows):
                    if playlist.name in self.disc.linked_subtitles:
                        self.playlists.item(row, 0).setCheckState(item.checkState())
        self._invalidate()

    def _selected(self):
        checked = {p.name for row, p in enumerate(self.rows)
                   if self.playlists.item(row, 0).checkState() == Qt.CheckState.Checked}
        volume = self.volumes[str(self.disc.root.parent)]
        return tuple(name for name in volume.chapters if name in checked)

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

    def _play_disc(self):
        if not self.disc:
            return
        self.gui._play_disc_root(str(self.disc.root.parent))

    def _reload(self):
        if self.disc and self.folder == self.gui._normalize_path_input(self.gui.bdmv_folder_path.text()):
            self._run(self.disc.image or self.disc.root)
        else:
            self.gui.on_bdmv_folder_path_change()

    def set_volume_order(self, keys):
        if keys == [self.roots.itemData(i) for i in range(self.roots.count())]:
            return
        selected = self.roots.currentData()
        with QSignalBlocker(self.roots):
            self.roots.clear()
            for index, key in enumerate(keys, 1):
                self.roots.addItem(f"{index} · {key}", key)
            if selected in keys:
                self.roots.setCurrentIndex(keys.index(selected))

    def _choose_disc(self, index):
        if index < 0:
            return
        volume = self.volumes[self.roots.itemData(index)]
        self.disc = volume.disc
        self.checked = volume.checked
        self.result = None
        self.rows = []
        with QSignalBlocker(self.pid):
            self.pid.setText(volume.pid)
        self.tabs.setCurrentIndex(0)
        self.refresh()

    def _clear(self):
        self.disc = self.result = self.checked = None
        self.volumes.clear()
        self.author.clear()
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
            scope = self.author.scope()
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
        self.author.episodes.setEnabled(not busy)
        self.author.setEnabled(not busy)
        self.author.audio.setEnabled(not busy)
        self.gui.exe_button.setEnabled(busy and self.worker is not None and isinstance(self.worker.request, WRITING))
        if not busy:
            self.author.update_button()

    def _run(self, request):
        self.worker = DiyWorker(request, self, mode=self.gui._app_config.startup.episode_mode,
                                player=self.gui._app_config.player,
                                filter_blank_end_chapters=self.gui._app_config.remux.filter_blank_end_chapters,
                                episode_seconds=self.gui._get_approx_episode_duration_seconds())
        writing = isinstance(request, WRITING)
        if writing:
            self.gui._current_cancel_event = self.worker.cancel_event
        self._set_busy(True)
        self.preflight_button.setEnabled(not writing)
        self.worker.verified.connect(self._verified)
        self.worker.progress.connect(self._progress)
        self.worker.finished.connect(self._finished)
        self._progress(0, self.t("Scanning for Blu-ray discs...") if isinstance(request, Path)
                       else self.t("Start Blu-ray DIY") if writing else self.t("Running DIY preflight"))
        self.worker.start()

    def _verified(self, result):
        key = str(result.disc.root.parent)
        if key in self.volumes:
            self.volumes[key].checked = result
        if result.blocked and result.disc is not self.disc and not isinstance(getattr(self.worker, "request", None), DiscBatch):
            self.roots.setCurrentIndex(self.roots.findData(key))
        if result.disc is self.disc:
            self.result = self.checked = result
            self._render_result()

    def _progress(self, value, name):
        if self.worker and not self.worker.cancel_event.is_set():
            if isinstance(self.worker.request, WRITING):
                self.gui._update_exe_button_progress(value, name)
            else:
                self.preflight_button.show_progress(value, name, self.gui._theme_mode, self.t("(click to cancel)"))

    def _finished(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        writing = isinstance(worker.request, WRITING)
        if writing:
            self.gui._current_cancel_event = None
            self.gui._reset_exe_button()
        self.preflight_button.setText(self.t("Run DIY preflight"))
        self.preflight_button.setStyleSheet("")
        self.preflight_button.setEnabled(self.result is not None)
        self._set_busy(False)
        if self.gui._close_pending:
            return
        if self.folder != self.gui._normalize_path_input(self.gui.bdmv_folder_path.text()):
            self.gui.on_bdmv_folder_path_change()
            return
        if worker.cancel_event.is_set():
            print(self.t("Canceled."), flush=True)
            self.status.setText(self.t("Canceled.") + " " + self.status.text())
            if isinstance(worker.request, DiscBatch):
                self.author.status.setText(self.t("Canceled. Any completed discs have been kept."))
            elif writing:
                self.author.status.setText(self.t("Canceled."))
        elif worker.error:
            if writing and self.result and self.result.blocked:
                self.gui.diy_tabs.setCurrentWidget(self)
                self.tabs.setCurrentIndex(1)
            self._error(worker.error)
        elif isinstance(worker.result, DiscBatchResult):
            message = worker.result.summary()
            self.author.status.setText(message)
            if worker.result.failures:
                self.gui._show_task_summary(self.t("Blu-ray DIY"), worker.result.report())
            else:
                self.gui._show_bottom_message(message)
        elif writing:
            message = self.t("Blu-ray DIY completed: {path}").format(path=worker.result)
            self.author.status.setText(message)
            self.gui._show_bottom_message(message)
        elif isinstance(worker.request, Path):
            if worker.skipped_discs:
                message = self.t("Skipped unreadable discs ({count}). See the log for details.").format(
                    count=worker.skipped_discs)
                if not worker.volumes:
                    self.summary.setText(message)
                    return
                self.gui._show_bottom_message(message)
            elif not worker.volumes:
                self.summary.setText(self.t("No BDMV directory found."))
                return
            if self.volumes:
                key = self.roots.currentData()
                if key not in worker.volumes:
                    self._error(self.t("The disc is no longer available. Reload the folder."))
                    return
                previous = self.volumes[key]
                volume = worker.volumes[key]
                if previous.disc.stamps == volume.disc.stamps:
                    volume.selected, volume.pid = previous.selected, previous.pid
                else:
                    self.author.forget_volume(key)
                self.volumes[key] = volume
                self.author.load(key)
                self._choose_disc(self.roots.currentIndex())
                return
            self.volumes = worker.volumes
            self.set_volume_order(list(self.volumes))
            self.author.load()
            self._choose_disc(0)
        else:
            self._verified(worker.result)
            self.tabs.setCurrentIndex(1)
            self.gui.content_scroll.ensureWidgetVisible(self.status)

    def refresh(self):
        self.author.retranslate()
        self.pid.setPlaceholderText(self.t("Auto"))
        self.play_disc.setEnabled(self.disc is not None)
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
        volume = self.volumes[str(disc.root.parent)]
        self.rows = sorted(disc.playlists.values(), key=Playlist.sort_key)
        if checked is None:
            checked = volume.selected
        data = []
        timelines = defaultdict(list)
        for playlist in self.rows:
            timelines[video_timeline(playlist)].append(playlist.name)
        for playlist in self.rows:
            clips = playlist.clips
            hidden = set().union(*(disc.hidden(i) for i in playlist.items))
            shared = sum(len(disc.references[clip]) > 1 for clip in clips)
            data.append((playlist.name, _time(playlist.duration), playlist.chapters, len(playlist.items), len(clips),
                         shared, len(hidden), _size(disc.size_of(clips)),
                         ", ".join(f"PG{slot}" for slot in playlist.next_pg_slots),
                         ", ".join(name for name in timelines[video_timeline(playlist)] if name != playlist.name),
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
            mask = [self.t(label) for bit, label in PLAYBACK_RESTRICTIONS if item.mask & (1 << bit)]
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
        if not self.disc or self.author.syncing:
            return
        try:
            key = str(self.disc.root.parent)
            volume = self.volumes[key]
            volume.selected = self._selected()
            volume.pid = self.pid.text()
            self.author.sync()
            edits = self.author.edits(key)
            self.pid.setEnabled((not edits and not self.author.orders(key)
                                 and not self.author.audio.edits(key) and not self.author.audio.orders(key))
                                or any(not (e.text or e.replace_slot or e.delete_slot) for e in edits))
            scope = self.author.scope()
            if (self.checked and not self.checked.blocked and not scope.blocked
                    and self.checked.disc is scope.disc and self.checked.compatible == scope.compatible
                    and self.checked.playlists == scope.playlists
                    and self.checked.targets == scope.targets and self.checked.menu_fields == scope.menu_fields
                    and self.checked.pg_orders == scope.pg_orders
                    and self.checked.audio_targets == scope.audio_targets
                    and self.checked.audio_orders == scope.audio_orders
                    and self.checked.clip_pids == scope.clip_pids):
                scope = self.checked
            self.result = scope
        except ValueError as exc:
            self.result = None
            self.status.setText(self.t(str(exc)))
            self.author.show_plan(None)
            self._fill(self.checks, [])
            self.preflight_button.setEnabled(False)
            self.tabs.setTabEnabled(1, False)
            return
        self._render_result()

    def _render_result(self):
        result = self.result
        self.author.show_plan(result)
        text = self.t(
            "{lists} checked · {count} main clips ({size}) · {extra} other clips · Full copy estimate {total} before adding tracks"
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
                 related=len(result.related), pid=", ".join(f"0x{pid:04X}" for pid in sorted({p for ids in result.clip_pids.values() for p in ids}))
            if not result.blocked and result.clip_pids else "—")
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
