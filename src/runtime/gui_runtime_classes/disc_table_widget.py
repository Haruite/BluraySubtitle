"""Disc selection and row moves that retain embedded playlist editors."""

from collections import Counter, defaultdict
from html import escape
from pathlib import Path

from PyQt6.QtCore import QEvent, QPersistentModelIndex, QPoint, QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor, QPainter, QPalette, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QAbstractItemView, QLabel, QStyleOptionViewItem, QTableWidgetItem, QToolTip, QWidget,
)

from src.bdmv.disc import PLAYBACK_RESTRICTIONS, Playlist
from src.bdmv.m2ts import M2TS
from src.core.i18n import translate_text
from src.runtime.diy import video_timeline
from .custom_table_widget import CustomTableWidget, PathCellDelegate


def _stream_codec(stream):
    codec = M2TS._codec_from_stream_type(stream.coding)[1]
    return {
        'h264': 'H.264', 'vc1': 'VC-1', 'mpeg2video': 'MPEG-2', 'pcm_bluray': 'LPCM',
        'truehd': 'TrueHD', 'ac3': 'AC-3', 'eac3': 'E-AC-3', 'dts_hd': 'DTS-HD', 'dts_hd_ma': 'DTS-HD MA',
    }.get(codec, codec.upper())


def audio_role_detail(role, name, t):
    if role.play_item is not None:
        return t('Matches the video and chapter marks of {source}.mpls PlayItem {item} '
                 'with a different audio track in the same language.').format(source=role.source, item=role.play_item)
    if role.source == name:
        return t('Identified from the disc audio menu.')
    return t('All clips and audio PIDs match the audio description in {source}.mpls.').format(source=role.source)


class PlaylistNoteItem(QTableWidgetItem):
    """Keep the menu evidence available for language changes without rescanning."""

    def __init__(self, chapter, playlist: Playlist | None, *, menu, audio_description, language, position,
                 same_as, related, audio_roles, commentaries):
        super().__init__()
        self.filename = Path(chapter.file_path).name
        self.menu = menu
        self.audio_description = audio_description
        self.audio_roles = audio_roles
        self.commentaries = commentaries
        self.language = language
        self.position = position
        self.same_as = same_as
        self.related = related
        self.items = len(chapter.in_out_time)
        self.marks = sum(map(len, chapter.mark_info.values()))
        self.playlist = playlist

    def _structure_details(self, t):
        playlist = self.playlist
        if playlist is None:
            yield t('PlayItems {items} · Marks {marks}').format(items=self.items, marks=self.marks)
            yield t('Detailed playlist structure unavailable.')
            return

        # A logical STN slot may change PID or be absent in some PlayItems.
        slots = {}
        languages = {}
        changes = defaultdict(set)
        masks = Counter(item.mask for item in playlist.items)
        for item in playlist.items:
            for track in item.tracks:
                slots.setdefault(track.slot, track.stream)
                language = track.stream.language.upper()
                if language and language != 'UND':
                    first = languages.setdefault(track.slot, language)
                    if first != language:
                        changes[track.slot].update((first, language))
        groups = {slot: slot.rstrip('0123456789') for slot in slots}
        counts = Counter(groups.values())
        features = playlist.features
        formats = [f for f in ('UHD', '3D', 'HDR10', 'HDR10+', 'DV', 'TextST') if f in features]
        if 'V1' in slots:
            formats.insert(0, _stream_codec(slots['V1']))
        if formats:
            yield ' · '.join(t(f) for f in formats)
        if 'Multi-angle' in features:
            angles = [len(item.angles) + 1 for item in playlist.items if item.angles]
            yield t('Multi-angle · Maximum angles {angles} · PlayItems {items}').format(
                angles=max(angles, default=1), items=len(angles))
            if 0 < len(angles) <= 4:
                clips = [' / '.join((item.clip, *item.angles)) for item in playlist.items if item.angles]
                yield t('Angle clips · {clips}').format(clips=', '.join(clips))
        if 'PiP' in features:
            yield t('Picture-in-picture (PiP) · Secondary video {video} · Audio {audio} · Subtitles {subs}').format(
                video=counts['SV'], audio=counts['SA'], subs=counts['SPG'])
        special = [t(f) for f in ('SubPath', 'Repeated clips', 'Still', 'Partial STN', 'PID changes')
                   if f in features]
        if special:
            yield ' · '.join(special)
        restricted = defaultdict(list)
        for bit, action in PLAYBACK_RESTRICTIONS:
            count = sum(n for mask, n in masks.items() if mask & (1 << bit))
            if count:
                restricted[count].append(t(action))
        for count, actions in restricted.items():
            yield t('Disc playback restrictions (UO) · {count}/{total} PlayItems · {controls}').format(
                count=count, total=self.items, controls=' · '.join(actions))
        yield t('PlayItems {items} · Clips {clips} · Chapters {chapters} · Marks {marks}').format(
            items=self.items, clips=len(playlist.clips), chapters=playlist.chapters, marks=self.marks)
        tracks = t('Audio tracks {audio} · Subtitles {subtitles}').format(
            audio=counts['A'] + counts['SA'], subtitles=counts['PG'] + counts['SPG'])
        if counts['IG']:
            tracks += ' · ' + t('Interactive graphics {count}').format(count=counts['IG'])
        if playlist.subpaths:
            tracks += ' · ' + t('SubPaths {count}').format(count=len(playlist.subpaths))
        yield tracks
        if 'A1' in slots:
            audio = [languages.get('A1'), _stream_codec(slots['A1'])]
            yield t('First primary audio track · {track}').format(track=' · '.join(filter(None, audio)))
        for kinds, template in ((('A', 'SA'), 'Audio languages · {languages}'),
                                (('PG', 'SPG'), 'Subtitle languages · {languages}')):
            if 'A' in kinds and counts['A'] == 1 and not counts['SA']:
                continue
            totals = Counter(lang for slot, lang in languages.items() if groups[slot] in kinds)
            if totals:
                values = [f'{lang} ×{n}' if n > 1 else lang for lang, n in totals.items()]
                yield t(template).format(languages=' · '.join(values))
        if changes:
            tags = [f'{slot} ({"/".join(sorted(values))})' for slot, values in changes.items()]
            yield t('Language tags vary by PlayItem · {slots}').format(slots=', '.join(tags))

    def retranslate(self, t):
        features = self.playlist.features if self.playlist else ()
        commentary = next((role for role in self.audio_roles.values() if role.play_item is not None), None)
        if self.menu:
            label = t('Top menu')
        elif self.audio_description:
            label = t('Audio description')
        elif commentary:
            label = t(commentary.label)
        elif self.language:
            labels = {
                'eng': 'English text', 'fra': 'French text', 'spa': 'Spanish text',
                'jpn': 'Japanese text', 'zho': 'Chinese text', 'deu': 'German text',
                'ita': 'Italian text', 'rus': 'Russian text', 'pol': 'Polish text',
            }
            label = (t(labels[self.language]) if self.language in labels else
                     t('On-screen text · {language}').format(language=self.language.upper()))
        elif self.position:
            label = t('Disc order {number}').format(number=self.position)
        elif self.same_as:
            label = t('Same timeline as {playlist}').format(playlist=self.same_as)
        elif 'Multi-angle' in features:
            label = t('Multi-angle')
        elif 'PiP' in features:
            label = t('PiP')
        else:
            label = ''
        title = self.filename
        if label and (self.menu or self.audio_description or self.language or self.position or commentary):
            title += ' · ' + label
        details = list(self._structure_details(t))
        for slot, role in self.audio_roles.items():
            if role.play_item is not None:
                details.append(audio_role_detail(role, self.playlist.name, t))
            else:
                details.append(f'{t(role.label)} · {slot} · {role.source}.mpls')
        if self.commentaries:
            details.append(t('Likely audio commentary') + ' · ' + ', '.join(self.commentaries))
        if self.related:
            details.append(t('Matching timelines · {playlists}').format(playlists=', '.join(self.related)))
        self.setText(label)
        self.setToolTip('<qt><b>' + escape(title) + '</b><br>' + '<br>'.join(map(escape, details)) + '</qt>')


def playlist_notes(disc, series, t):
    """Compare ordered source windows, independently of the audio and subtitle slots."""
    nav = disc.navigation
    languages = dict(nav.picture_languages)
    # In these localized BD-J projects the unqualified main feature is the
    # English presentation unless English has its own explicit branch.
    if nav.feature and languages and 'eng' not in languages.values():
        languages.setdefault(nav.feature, 'eng')
    timelines = defaultdict(list)
    commentaries = defaultdict(list)
    for name, slots in disc.audio_roles.items():
        for role in slots.values():
            if role.play_item is not None:
                commentaries[role.source].append(f'{name}.mpls')
    for playlist in disc.structures.values():
        if playlist.items:
            timelines[video_timeline(playlist)].append(playlist.name)
    mains = [path for path in disc.chapters if path in disc.main_playlists]
    main_names = {Path(path).stem for path in mains}
    for group in timelines.values():
        group.sort(key=lambda name: name not in main_names)
    positions = {}
    if series and len(mains) > 1:
        sequence = nav.episode_sequence(Path(mains[0]).stem)
        positions = {name: i for i, name in enumerate(sequence, 1)}
    for path, chapter in disc.chapters.items():
        name = Path(path).stem
        playlist = disc.structures.get(name)
        group = timelines[video_timeline(playlist)] if playlist and playlist.items else ()
        match = group[0] if group and group[0] != name else ''
        item = PlaylistNoteItem(chapter, playlist, menu=name == nav.menu, audio_description=name == nav.audio_description,
                                language=languages.get(name), position=positions.get(name), same_as=match,
                                related=[other for other in group if other != name],
                                audio_roles=disc.audio_roles.get(name, {}), commentaries=commentaries[name])
        item.retranslate(t)
        yield path, chapter, item


class RowDragTable(CustomTableWidget):
    """Drag a row by its number or a cell without losing embedded controls."""

    def __init__(self, parent=None, on_drop=None):
        super().__init__(parent, on_drop)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._header_press_position: QPoint | None = None
        self._header_press_row = -1
        self._dragged_row = QPersistentModelIndex()
        self._row_drag_preview: QLabel | None = None
        self._drag_scroll = QTimer(self)
        self._drag_scroll.setInterval(40)
        self._drag_scroll.timeout.connect(self._scroll_while_dragging)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        header = self.verticalHeader()
        header.sectionPressed.connect(self._on_row_header_pressed)
        self._row_header_viewport = header.viewport()
        self._row_header_viewport.installEventFilter(self)
        self.horizontalHeader().setSectionsClickable(False)

    def currentChanged(self, current, previous):
        cell = self.indexWidget(current)
        if (
            self.hasAutoScroll() and cell is not None and cell.hasFocus()
            and self.viewport().rect().intersects(self.visualRect(current))
        ):
            # An embedded control can take focus while its row is only partly visible.
            self.setAutoScroll(False)
            try:
                super().currentChanged(current, previous)
            finally:
                self.setAutoScroll(True)
            return
        super().currentChanged(current, previous)

    def _on_row_header_pressed(self, row: int) -> None:
        # Qt emits sectionPressed on the row body and handles its resize grip separately.
        self._header_press_row = row if self.item(row, 0) is not None else -1

    def _filter_row_header_event(self, event) -> bool:
        event_type = event.type()
        if event_type == QEvent.Type.MouseButtonPress:
            self._header_press_row = -1
            self._header_press_position = None
            if event.button() == Qt.MouseButton.LeftButton:
                self._header_press_position = event.position().toPoint()
        elif event_type == QEvent.Type.MouseButtonRelease:
            self._header_press_position = None
        elif event_type == QEvent.Type.MouseMove:
            origin = self._header_press_position
            if (
                origin is not None
                and self._header_press_row >= 0
                and event.buttons() & Qt.MouseButton.LeftButton
                and (event.position().toPoint() - origin).manhattanLength() >= QApplication.startDragDistance()
            ):
                self._header_press_position = None
                self._start_row_drag(self._header_press_row)
                return True
        return False

    def eventFilter(self, watched, event):
        preview = getattr(self, '_row_drag_preview', None)
        if preview is not None and self._filter_row_drag(preview, watched, event):
            return True
        if watched is getattr(self, '_row_header_viewport', None) and self._filter_row_header_event(event):
            return True
        return super().eventFilter(watched, event)

    def _start_row_drag(self, row: int) -> None:
        if not 0 <= row < self.rowCount() or not QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            return

        # This reorder stays in the table. Native XWayland drags can show a
        # compositor rejection cursor even when Qt accepts the move.
        pixmap = self._drag_preview(row)
        preview = QLabel(self.window())
        preview.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        preview.setPixmap(pixmap)
        preview.resize(pixmap.deviceIndependentSize().toSize())

        self._dragged_row = QPersistentModelIndex(self.model().index(row, 0))
        self._row_drag_preview = preview
        # Qt's implicit mouse grab continues sending the drag to the pressed widget.
        QApplication.instance().installEventFilter(self)
        QApplication.setOverrideCursor(Qt.CursorShape.ForbiddenCursor)
        self._update_row_drag(preview, QCursor.pos())
        preview.show()
        preview.raise_()

    def _row_drop_target(self, position: QPoint) -> int | None:
        viewport = self.viewport()
        header = self._row_header_viewport
        window = self.window()
        hovered = window.childAt(window.mapFromGlobal(position))
        if hovered is None or not (
            hovered in (viewport, header) or viewport.isAncestorOf(hovered) or header.isAncestorOf(hovered)
        ):
            return None
        source = self._dragged_row.row()
        target = self._insertion_row_at(viewport.mapFromGlobal(position).y())
        return target if self._can_drop(source, target) else None

    def _can_drop(self, source: int, target: int) -> bool:
        return source >= 0 and target not in (source, source + 1)

    def _scroll_while_dragging(self):
        point = self.viewport().mapFromGlobal(self._drag_position)
        bar = self.verticalScrollBar()
        previous = bar.value()
        bar.setValue(previous + (12 if point.y() > self.viewport().height() // 2 else -12))
        if bar.value() == previous:
            self._drag_scroll.stop()
        elif self._row_drag_preview is not None:
            self._update_row_drag(self._row_drag_preview, self._drag_position)

    def _update_row_drag(self, preview: QLabel, position: QPoint) -> None:
        self._drag_position = position
        point = self.viewport().mapFromGlobal(position)
        height = self.viewport().height()
        if (-self.verticalHeader().width() <= point.x() < self.viewport().width()
                and 0 <= point.y() < height and min(point.y(), height - point.y()) < 18):
            if not self._drag_scroll.isActive():
                self._drag_scroll.start()
        else:
            self._drag_scroll.stop()
        preview.move(preview.parentWidget().mapFromGlobal(position))
        target = self._row_drop_target(position)
        if target is None:
            self._drop_indicator.hide()
            QApplication.changeOverrideCursor(Qt.CursorShape.ForbiddenCursor)
        else:
            self._show_drop_indicator(target)
            QApplication.changeOverrideCursor(Qt.CursorShape.ClosedHandCursor)

    def _finish_row_drag(self, preview: QLabel) -> None:
        self._drag_scroll.stop()
        self._row_drag_preview = None
        self._dragged_row = QPersistentModelIndex()
        QApplication.instance().removeEventFilter(self)
        QApplication.restoreOverrideCursor()
        self._drop_indicator.hide()
        preview.hide()
        preview.deleteLater()

    def _filter_row_drag(self, preview: QLabel, watched, event) -> bool:
        event_type = event.type()
        if event_type == QEvent.Type.MouseMove:
            if event.buttons() & Qt.MouseButton.LeftButton:
                self._update_row_drag(preview, event.globalPosition().toPoint())
                return True
            self._finish_row_drag(preview)
        elif event_type == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
            source = self._dragged_row.row()
            target = self._row_drop_target(event.globalPosition().toPoint())
            self._finish_row_drag(preview)
            if target is not None and self._move_row(source, target) and self.on_drop is not None:
                self.on_drop()
        elif event_type in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) and event.key() == Qt.Key.Key_Escape:
            if event_type == QEvent.Type.KeyPress:
                self._finish_row_drag(preview)
            event.accept()
            return True
        elif (
            (event_type == QEvent.Type.Hide and watched is self)
            or (event_type == QEvent.Type.WindowDeactivate and watched is self.window())
        ):
            self._finish_row_drag(preview)
        return False

    def _drag_preview(self, row: int) -> QPixmap:
        return self.viewport().grab(QRect(0, self.rowViewportPosition(row),
                                         min(self.viewport().width(), 500), self.rowHeight(row)))


class DiscTableWidget(RowDragTable):
    discsChanged = pyqtSignal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent, self._disc_moved)
        self._checked_paths: dict[str, bool] = {}
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setItemDelegateForColumn(0, PathCellDelegate(self))
        self.horizontalHeader().sectionResized.connect(self._fit_disc_path_heights)
        self.itemChanged.connect(self._disc_checked)

    def _fit_disc_path_heights(self, column: int, _old_width: int, width: int) -> None:
        if column != 0 or width <= 0:
            return
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        option.rect = QRect(0, 0, width, self.verticalHeader().defaultSectionSize())
        delegate = self.itemDelegateForColumn(0)
        for row in range(self.rowCount()):
            item = self.item(row, 0)
            if item is None:
                continue
            # Restore the user's row height once the complete path fits again.
            current = self.rowHeight(row)
            preferred, previous = getattr(item, '_path_heights', (current, current))
            if current != previous:
                preferred = current
            height = max(preferred, delegate.sizeHint(option, self.indexFromItem(item)).height())
            if height != current:
                self.setRowHeight(row, height)
                item._path_heights = preferred, height

    def _drag_preview(self, row: int) -> QPixmap:
        item = self.item(row, 0)
        path = item.text() if item is not None else ''
        margin = 8
        pointer_gap = 12
        width = 240
        dpr = self.devicePixelRatioF()
        playlist = self.cellWidget(row, 2)
        thumbnail = QPixmap()
        if playlist is not None:
            crop = QRect(0, 0, min(playlist.width(), 480), min(playlist.height(), 160))
            thumbnail = playlist.grab(crop).scaled(
                round((width - 2 * margin) * dpr), round(76 * dpr),
                Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
            )
            thumbnail.setDevicePixelRatio(dpr)

        metrics = self.fontMetrics()
        title_height = metrics.height() + 2 * margin
        height = title_height
        if not thumbnail.isNull():
            height += round(thumbnail.deviceIndependentSize().height()) + margin
        pixmap = QPixmap(round((width + pointer_gap) * dpr), round((height + pointer_gap) * dpr))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        # The preview needs a solid surface even when the table's stylesheet is transparent.
        palette = QApplication.palette()
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(palette.color(QPalette.ColorRole.Accent))
        painter.setBrush(palette.color(QPalette.ColorRole.Base))
        painter.drawRoundedRect(pointer_gap, pointer_gap, width - 1, height - 1, 5, 5)
        painter.setPen(palette.color(QPalette.ColorRole.Text))
        painter.setFont(self.font())
        text_rect = QRect(pointer_gap + margin, pointer_gap, width - 2 * margin, title_height)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter, metrics.elidedText(
            path, Qt.TextElideMode.ElideMiddle, text_rect.width(),
        ))
        if not thumbnail.isNull():
            painter.drawPixmap(QPoint(pointer_gap + margin, pointer_gap + title_height), thumbnail)
        painter.end()
        return pixmap

    def sync_selection(self) -> None:
        self._checked_paths = {}
        for row in range(self.rowCount()):
            item = self.item(row, 0)
            if item is None:
                continue
            checked = item.checkState() == Qt.CheckState.Checked
            self._checked_paths[item.text()] = checked
            for column in range(1, self.columnCount()):
                widget = self.cellWidget(row, column)
                if widget is not None:
                    widget.setEnabled(checked)

    def _disc_checked(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        checked = item.checkState() == Qt.CheckState.Checked
        if self._checked_paths.get(item.text()) == checked:
            return
        self.sync_selection()
        self.discsChanged.emit()

    def _disc_moved(self) -> None:
        row = self.currentRow()
        item = self.item(row, 0)
        path = item.text() if item is not None else ''
        self.discsChanged.emit()
        if path and self.isVisible():
            message = translate_text('Moved {disc} to row {row}.').format(
                disc=path, row=row + 1,
            )
            QToolTip.showText(QCursor.pos(), f'<qt>{escape(message)}</qt>', self, msecShowTime=3000)
