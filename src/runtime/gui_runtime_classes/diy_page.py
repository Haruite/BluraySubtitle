"""Disc selection, preflight and disc authoring workers."""

from collections import Counter, defaultdict
from contextvars import copy_context
from dataclasses import dataclass, field
import json
from pathlib import Path
import threading
import traceback

from PyQt6.QtCore import QSignalBlocker, QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
    QTabWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from src.core import disc_files
from src.core.disc_options import PlayerPreferences
from src.bdmv import Chapter, M2TS
from src.bdmv.scan_cache import disc_scan
from src.bdmv.audio_roles import AudioRole, playlist_audio_roles
from src.bdmv.disc import PLAYBACK_RESTRICTIONS, Disc, Finding, Playlist, disc_roots, popup_free_copies, read_disc
from src.bdmv.menu_ocr import MenuOCR
from src.bdmv.metadata import DiscMetadata, feature_metadata
from src.bdmv.navigation import Navigation, read_navigation
from src.bdmv.extra_content import EdgeCards, filter_blank_end_chapters, inspect_edges
from src.bdmv.selection import DiscProfile, PlaylistCandidate, plan_disc
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.exports.utils import get_time_str
from src.runtime import TaskCancelled
from src.runtime.disc_errors import DiscErrorLog, diy_errors
from src.runtime.diy import DiyRequest, Preflight, checked_scope, preflight, video_timeline
from src.runtime.diy_inputs import capture_inputs
from src.runtime.diy_menu import menu_references, version_roles
from src.runtime.diy_output import Comparison, HEADERS, require_space, space_estimate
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
    metadata: DiscMetadata | None = None
    independent: set[str] = field(default_factory=set)
    checked: Preflight | None = None
    comparison: Comparison | None = None

    def __post_init__(self):
        for issue in self.navigation.info.validation:
            if issue.details.get("project"):
                finding = Finding(issue.message, issue.location, issue.playlist)
                if finding not in self.disc.findings:
                    self.disc.findings.append(finding)
        self.disc.menu_references = menu_references(self.navigation)
        self.disc.version_roles = version_roles(self.navigation, self.audio_roles, self.popup_free)


class DiyWorker(QThread):
    progress = pyqtSignal(int, str)
    verified = pyqtSignal(object)
    review_fonts = pyqtSignal(str, str)
    compared = pyqtSignal(object)

    def __init__(self, request: Path | DiyRequest | AuthorRequest | DiscBatch, parent, *,
                 mode="auto", episode_seconds=None, player=PlayerPreferences(), filter_blank_end_chapters=True,
                 disc_errors=None):
        super().__init__(parent)
        self.request = request
        self.disc_errors = disc_errors
        self.mode = mode
        self.episode_seconds = episode_seconds
        self.player = player
        self.filter_blank_end_chapters = filter_blank_end_chapters
        self.context = copy_context()
        self.cancel_event = threading.Event()
        self.fonts_accepted = threading.Event()
        self.error = ""
        self.volumes: dict[str, Volume] = {}
        self.skipped_discs = 0
        self.result = None

    def check_cancel(self):
        if self.cancel_event.is_set():
            raise TaskCancelled()

    def update_progress(self, index, count, name):
        self.progress.emit(index * 1000 // count, name)

    def _before_writing(self, scope):
        self.verified.emit(scope)
        missing = [f.detail for f in scope.findings if f.message == "Missing ASS font"]
        if missing and not scope.blocked:
            self.check_cancel()
            self.fonts_accepted.clear()
            volume = ""
            if isinstance(self.request, DiscBatch):
                volume = next(name for name, request in self.request.volumes
                              if isinstance(request, AuthorRequest) and request.scope.disc is scope.disc)
            self.review_fonts.emit(volume, "\n".join(missing))
            while not self.fonts_accepted.wait(0.1):
                self.check_cancel()
            self.check_cancel()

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
                        with disc_scan(), disc_files.session(root):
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
                                                         playlists=disc.playlists, chapters=chapters, preferences=self.player,
                                                         inventory=disc)
                            stage("Identifying main playlists and episodes")
                            # On a reduced copy the surviving menu clips must
                            # not outweigh a feature with missing video.
                            menus = navigation.menu_playlists
                            candidates = []
                            for p in ordered:
                                if p.name in menus:
                                    continue
                                chapter = chapters[p.name]
                                size = 1 if navigation.info.missing else disc.size_of(i.clip for i in p.items)
                                candidates.append(PlaylistCandidate.from_chapter(
                                    chapter.file_path, chapter, disc_files.getsize(chapter.backup or chapter.file_path), size,
                                ))
                            key = str(disc.root.parent)
                            metadata = None

                            def primary_title(path):
                                nonlocal metadata
                                metadata = feature_metadata(key, disc.playlists.get(Path(path).name),
                                                            navigation.info.catalog, artwork=False)
                                return metadata.preferred().text

                            profile, mains = plan_disc(
                                primary_title, key, chapters, navigation, candidates, self.mode, self.episode_seconds,
                                self.check_cancel,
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
                    # Start with the main cut, but keep separate films on a collection disc.
                    if movie and not navigation.info.project.movies:
                        mains = mains[:1]
                    selected = tuple(Path(path).stem for path in mains)
                    if selected and selected[0] in disc.linked_subtitles:
                        selected = tuple(n for n in chapters if n in disc.linked_subtitles)
                    chapters = {name: chapters[name] for name in selected} | chapters
                    self.volumes[key] = Volume(disc, chapters, selected, navigation, roles, popup_free, profile,
                                               edge_cards, metadata)
                    progress(1, 1, "BDMV")
                    print(translate_text("Disc loaded · {root} · PMT read for {read}/{count} referenced clips").format(
                        root=disc.root, read=len(disc.transport), count=len(disc.references)), flush=True)
        elif isinstance(self.request, WRITING):
            # The output tree is published atomically and may never exist on failure.
            log = (DiscErrorLog(self.request.destination.parent, self.disc_errors)
                   if self.disc_errors is not None else None)
            write = author_batch if isinstance(self.request, DiscBatch) else author_disc
            self.result = write(self.request, self.cancel_event, self.update_progress, self._before_writing,
                                error_log=log, compared=self.compared.emit)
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
        self.status = _label()
        layout.addWidget(self.status)
        self.playlists = self._table(
            layout, "diyPlaylistTable", "Target playlists",
            "Check the playlists to inspect. Identical timelines share edits unless you check Independent. Preflight reads each clip once.",
            ("MPLS", "Independent", "Duration", "Chapters", "PlayItems", "Clips", "Shared", "Hidden PIDs", "Size",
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
        self.author.output_mode.currentIndexChanged.connect(self._output_changed)
        self.comparison_tab = QWidget()
        self.tabs.addTab(self.comparison_tab, self.t("Output comparison"))
        comparison_layout = QVBoxLayout(self.comparison_tab)
        bar = QHBoxLayout()
        self.report_path = _label()
        bar.addWidget(self.report_path, 1)
        self.copy_comparison = QPushButton(self.t("Copy comparison"))
        self.copy_comparison.clicked.connect(self._copy_comparison)
        bar.addWidget(self.copy_comparison)
        comparison_layout.addLayout(bar)
        self.comparison = self._table(
            comparison_layout, "diyComparisonTable", "Source and output",
            "Last verified output for this volume. Hover over a cell to see its full value.", HEADERS, 640)
        comparison_layout.addStretch()
        self.refresh()

    def _output_changed(self):
        if self.disc:
            # Discard the previous space estimate. The per-clip cache remains valid.
            self.checked = None
            self.volumes[str(self.disc.root.parent)].checked = None
            self._invalidate()

    def _compared(self, report):
        volume = self.volumes.get(str(report.source))
        if volume:
            volume.comparison = report
            if volume.disc is self.disc:
                self._show_comparison()
            self.author.compare_button.setEnabled(True)

    def _show_comparison(self):
        volume = self.volumes.get(self.roots.currentData())
        report = volume.comparison if volume else None
        self.report_path.setText(str(report.path) if report else self.t("No verified output for this volume."))
        self.copy_comparison.setEnabled(bool(report))
        self.author.compare_button.setEnabled(any(v.comparison for v in self.volumes.values()))
        self._fill(self.comparison, report.rows if report else ())

    def _copy_comparison(self):
        report = self.volumes[self.roots.currentData()].comparison
        if report:
            QApplication.clipboard().setText(report.text())

    def show_comparison(self):
        volume = self.volumes.get(self.roots.currentData())
        if not volume or not volume.comparison:
            key = next((k for k, v in self.volumes.items() if v.comparison), None)
            if key is None:
                return
            self.roots.setCurrentIndex(self.roots.findData(key))
        self.gui.diy_tabs.setCurrentWidget(self)
        self.tabs.setCurrentWidget(self.comparison_tab)
        self.gui.content_scroll.ensureWidgetVisible(self.report_path)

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
                    elif table is self.playlists and col == 1 and not text:
                        independent = self.volumes[str(self.disc.root.parent)].independent
                        item.setCheckState(Qt.CheckState.Checked if row[0] in independent else Qt.CheckState.Unchecked)
                        item.setToolTip(self.t("Edit this playlist separately from others on the same timeline."))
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
        if item.column() == 1:
            name = self.rows[item.row()].name
            independent = self.volumes[str(self.disc.root.parent)].independent
            if item.checkState() == Qt.CheckState.Checked:
                independent.add(name)
            else:
                independent.discard(name)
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
        self.tabs.setCurrentIndex(0)
        self.refresh()

    def _clear(self):
        self.disc = self.result = self.checked = None
        self.volumes.clear()
        self.author.clear()
        self._show_comparison()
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
            scope = checked_scope(self.author.scope(), self._selected())
            if not (scope.disc.image or scope.disc.root).exists():
                raise ValueError("The disc is no longer available. Reload the folder.")
            settings = self.gui._app_config.diy
            capture_inputs(scope, settings.font_directory, settings.srt_style)
            if scope.write_playlists:
                font_size = len(self.author._font(settings.text_font)) if any(e.text for e in scope.edits) else 0
                mode = self.author.output_mode.currentData()
                if mode == "iso":
                    require_tool_path("LIBUDFREAD_PATH")
                peak, retained = space_estimate(scope, mode, font_size)
                destination = self.author.output.text().strip()
                if destination and Path(destination).expanduser().parent.is_dir():
                    require_space(Path(destination).expanduser().parent, peak)
                scope.findings.append(Finding("Estimated peak space and final size", f"{_size(peak)} / {_size(retained)}"))
            request = DiyRequest(scope, require_tool_path("TS_MUXER_PATH"))
        except (ValueError, OSError, RuntimeError) as exc:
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
        self.author.episodes.setEnabled(not busy)
        self.author.setEnabled(not busy)
        self.author.audio.setEnabled(not busy)
        self.author.footer.setEnabled(not busy)
        self.gui.exe_button.setEnabled(busy and self.worker is not None and isinstance(self.worker.request, WRITING))
        if not busy:
            self.author.update_button()

    def _run(self, request):
        writing = isinstance(request, WRITING)
        errors = None
        if writing and self.gui._app_config.remux.save_disc_error_log:
            requests = [r for _, r in request.volumes] if isinstance(request, DiscBatch) else [request]
            discs = [r.scope.disc if isinstance(r, AuthorRequest) else r.disc for r in requests]
            errors = tuple(error for disc in discs
                           for error in diy_errors(disc, self.volumes[str(disc.root.parent)].navigation.info))
        self.worker = DiyWorker(request, self, mode=self.gui._app_config.startup.episode_mode,
                                player=self.gui._app_config.player,
                                disc_errors=errors,
                                filter_blank_end_chapters=self.gui._app_config.remux.filter_blank_end_chapters,
                                episode_seconds=self.gui._get_approx_episode_duration_seconds())
        if writing:
            self.gui._current_cancel_event = self.worker.cancel_event
        self._set_busy(True)
        self.preflight_button.setEnabled(not writing)
        self.worker.verified.connect(self._verified)
        self.worker.review_fonts.connect(self._review_fonts)
        self.worker.compared.connect(self._compared)
        self.worker.progress.connect(self._progress)
        self.worker.finished.connect(self._finished)
        self._progress(0, self.t("Scanning for Blu-ray discs...") if isinstance(request, Path)
                       else self.t("Start Blu-ray DIY") if writing else self.t("Running DIY preflight"))
        self.worker.start()

    def _review_fonts(self, volume, report):
        worker = self.worker
        if worker is None or worker is not self.sender() or worker.cancel_event.is_set():
            return
        title = self.t("Missing ASS fonts")
        if volume:
            title += " · " + volume
        accepted = False
        try:
            accepted = self.gui._show_task_summary(
                title, report,
                hint=self.t(
                    "libass could not find these fonts. Continuing may change the appearance of the subtitles. "
                    "To add fonts, cancel and set the extra ASS font folder in Blu-ray DIY settings."
                ),
                confirm=self.t("Continue with substitute fonts"),
            )
        finally:
            if accepted:
                worker.fonts_accepted.set()
            else:
                worker.cancel_event.set()

    def _verified(self, result):
        key = str(result.disc.root.parent)
        if key in self.volumes:
            self.volumes[key].checked = result
        if result.blocked and result.disc is not self.disc and not isinstance(getattr(self.worker, "request", None), DiscBatch):
            self.roots.setCurrentIndex(self.roots.findData(key))
        if result.disc is self.disc:
            self.checked = result
            self.result = checked_scope(result, self._selected())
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
                    volume.selected, volume.independent = previous.selected, previous.independent
                    volume.disc.deep_checks = previous.disc.deep_checks
                    volume.disc.input_checks = previous.disc.input_checks
                    volume.comparison = previous.comparison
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
        self._show_comparison()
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
            peers = [n for n in timelines[video_timeline(playlist)] if n != playlist.name]
            independent = "" if peers and playlist.name not in disc.linked_subtitles else "—"
            data.append((playlist.name, independent, _time(playlist.duration), playlist.chapters, len(playlist.items), len(clips),
                         shared, len(hidden), _size(disc.size_of(clips)),
                         ", ".join(f"PG{slot}" for slot in playlist.next_pg_slots),
                         ", ".join(peers),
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
                kind = (playlist.subpaths[track.subpath][0] if 0 <= track.subpath < len(playlist.subpaths)
                        else self.t("Invalid SubPath reference"))
                path = f"#{track.subpath} · {kind}"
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
        for name, detail in result.verified_inputs:
            yield self.t("Passed"), name, "", "", self.t("Verified external track"), detail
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
            self.author.sync()
            scope = checked_scope(self.author.scope(), volume.selected)
            if (self.checked and not self.checked.blocked and not scope.blocked
                    and self.checked.disc is scope.disc and self.checked.compatible == scope.compatible
                    and self.checked.playlists == scope.playlists
                    and self.checked.write_playlists == scope.write_playlists
                    and self.checked.edits == scope.edits and self.checked.audio_edits == scope.audio_edits
                    and self.checked.font_directory == self.gui._app_config.diy.font_directory
                    and self.checked.srt_style == self.gui._app_config.diy.srt_style
                    and self.checked.targets == scope.targets and self.checked.menu_fields == scope.menu_fields
                    and self.checked.pg_orders == scope.pg_orders
                    and self.checked.audio_targets == scope.audio_targets
                    and self.checked.audio_orders == scope.audio_orders
                    and self.checked.written_pids == scope.written_pids
                    and self.checked.removals == scope.removals and self.checked.findings[:len(scope.findings)] == scope.findings):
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
        extra_checks = result.write_playlists and result.write_playlists != result.playlists
        self.author.show_plan(self.author.scope() if extra_checks else result)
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
            "{related} other playlists share clips · Reused checks {reused} · Clips to mux {mux}"
        ).format(mode=mode, errors=counts["Blocker"], warnings=counts["Warning"], notes=counts["Review"],
                 related=len(result.related), reused=len(result.reused_clips),
                 mux=len(result.written_pids.keys() | result.removals.keys()))
        if self.author.group_warning:
            text += "\n" + self.author.group_warning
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
        if self.result:
            lines.append(self.t("Playlists to write") + " · " + (", ".join(self.result.write_playlists) or "—"))
            lines.append(self.t("Clips to check") + " · " + ", ".join(self.result.check_clips))
            for clip in sorted(self.result.written_pids.keys() | self.result.removals.keys()):
                changes = [f"+0x{pid:04X}" for pid in sorted(self.result.written_pids.get(clip, ()))]
                changes.extend(f"−0x{pid:04X}" for pid in sorted(self.result.removals.get(clip, ())))
                lines.append(f"{clip}.m2ts · " + ", ".join(changes))
        info = self.volumes[str(self.disc.root.parent)].navigation.info
        lines.extend(f"{e.playlist} · {e.location} · {self.t(e.message)}" for e in info.validation)
        for table in (self.playlists, self.links, self.checks, self.baseline):
            lines.append("\t".join(table.horizontalHeaderItem(c).text() for c in range(table.columnCount())))
            for row in range(table.rowCount()):
                values = [table.item(row, c).text() for c in range(table.columnCount())]
                if table is self.playlists and table.item(row, 1).checkState() == Qt.CheckState.Checked:
                    values[1] = "✓"
                lines.append("\t".join(values))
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
