"""Table items for SP selection and output naming."""

from html import escape
import os
from typing import NamedTuple

from PyQt6 import sip
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QTableWidgetItem

from src.bdmv.chapter import PTS_HZ
from src.core.disc_options import SP_CATEGORIES, sp_default
from src.core.i18n import translate_text
from src.runtime.stream_naming import disc_track_name

SP_CHAPTER_WINDOW_ROLE = Qt.ItemDataRole.UserRole + 4
SP_STANDALONE_TRACKS_ROLE = Qt.ItemDataRole.UserRole + 6


class MainAttachment(NamedTuple):
    row: int
    selected: bool
    episode_detail: str = ""
    commentary_window: tuple[int, int] | None = None


class SpSelectionItem(QTableWidgetItem):
    def __init__(
            self, selected: bool, reason: str, *, disc_root: str, allow_default_selection: bool,
    ):
        super().__init__()
        self.disc_root = os.path.normcase(os.path.normpath(disc_root)) if disc_root else ''
        self.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
        self.category = ''
        self.clip_tracks = None
        self.track_choices = None
        self.media_key = ''
        self.scan_disabled = False
        self.no_tracks = False
        self.main_match: MainAttachment | None = None
        self.manual_selection: bool | None = None
        self.playback_source = ''
        self.exclusion = ''
        self.effective_seconds = None
        self.uncovered_default = None
        self._allow_default_selection = allow_default_selection
        self.set_default(selected, reason)

    def classify(self, category, preferences, seconds):
        self.category = category
        if self.exclusion:
            self.set_default(False, self.exclusion)
        else:
            duration = self.effective_seconds if self.effective_seconds is not None else seconds
            self.set_default(*sp_default(category, preferences, duration))

    def set_default(self, selected: bool, reason: str) -> None:
        if selected and not self._allow_default_selection:
            selected = False
            reason = 'Automatic SP selection is turned off in Settings.'
        self.default_selected = selected
        self.default_reason = reason
        self._sync_selection()

    @property
    def attachment(self) -> MainAttachment | None:
        """Only a checked main output can receive tracks from this SP."""
        return self.main_match if self.main_match and self.main_match.selected else None

    def update_availability(self, match: MainAttachment | None, *, tracks: bool) -> None:
        self.no_tracks = not tracks
        self.main_match = match
        self._sync_selection()

    def apply_selection(self, selected: bool | None) -> None:
        self.manual_selection = selected
        self._sync_selection()

    @property
    def tracks_selected(self) -> bool:
        selected = self.default_selected if self.manual_selection is None else self.manual_selection
        return selected and not self.scan_disabled and not self.no_tracks

    def _sync_selection(self) -> None:
        enabled = not (self.scan_disabled or self.no_tracks)
        flag = Qt.ItemFlag.ItemIsEnabled
        if enabled != bool(self.flags() & flag):
            self.setFlags(self.flags() | flag if enabled else self.flags() & ~flag)
        self.setCheckState(Qt.CheckState.Checked if self.tracks_selected else Qt.CheckState.Unchecked)

    def data(self, role: int):
        if role == Qt.ItemDataRole.ToolTipRole:
            if not self.flags() & Qt.ItemFlag.ItemIsEnabled:
                status = translate_text('Unavailable for selection')
            elif self.default_selected:
                status = translate_text('Checked by default')
            else:
                status = translate_text('Unchecked by default')
            category = translate_text(SP_CATEGORIES[self.category]) + ' · ' if self.category else ''
            if self.no_tracks:
                reason = translate_text('No tracks selected. Choose tracks in Edit tracks.')
            elif self.main_match and not self.main_match.selected and not self.scan_disabled:
                reason = translate_text('Main output {row} is unchecked. Select this SP to export it separately.').format(
                    row=self.main_match.row + 1)
            elif self.attachment and self.attachment.commentary_window and self.tracks_selected:
                start, end = self.attachment.commentary_window
                reason = translate_text('Commentary for output {row} · Source range {start:.3f}–{end:.3f} s').format(
                    row=self.attachment.row + 1, start=start / PTS_HZ, end=end / PTS_HZ)
            else:
                reason = translate_text(self.default_reason)
            return f'{category}{status}\n{reason}'
        return super().data(role)


class SpHintItem(QTableWidgetItem):
    """Keep the explanation and original image visible even on unchecked rows."""

    def __init__(self, note, label, caption, preview, references, category):
        super().__init__()
        self.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
        self.note = note
        self.label = label
        self.caption = caption
        self.preview = preview
        self.references = references
        self.category = category

    def data(self, role):
        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return super().data(role)
        text = translate_text(self.label) if self.label else ''
        # Playlists already own translated details for commentary, alternate
        # tracks, identical timelines, and menu button titles.
        note = self.note if self.note is not None and not sip.isdeleted(self.note) else None
        if note is not None:
            text = text or note.hint
        if text == translate_text('Menu title') and self.caption and self.caption.heading:
            title = self.caption.heading
            text = title if len(title) <= 14 else title[:13] + chr(0x2026)
        if note is not None:
            text = note.with_duplicate(text, translate_text)
        if role == Qt.ItemDataRole.DisplayRole:
            return text
        category = translate_text(SP_CATEGORIES[self.category]) if self.category else ''
        details = [escape(text)] if text else []
        if category and category != text:
            details.append(escape(category))
        if self.references:
            details.append(escape(', '.join(self.references)))
        if self.caption and self.caption.heading:
            details.append(escape(self.caption.heading))
            if self.caption.confidence_percent is not None:
                details.append(f'OCR {self.caption.confidence_percent:.2f}%')
        if self.preview:
            details.append(f'<img src="data:image/png;base64,{self.preview}">')
        if note is not None:
            details.append(note.toolTip().removeprefix('<qt>').removesuffix('</qt>'))
        return '<qt>' + '<br>'.join(filter(None, details)) + '</qt>'


class DiscOutputNameItem(QTableWidgetItem):
    """Keep the shared main/SP identity independent of the Demux suffix preview."""

    track_suffix = '.mkv'

    def set_track_suffix(self, suffix: str) -> None:
        self.track_suffix = suffix
        self.setText(disc_track_name(output_name(self), suffix))
        suggested = self.data(Qt.ItemDataRole.UserRole)
        if suggested:
            self.setData(Qt.ItemDataRole.UserRole, disc_track_name(suggested, suffix))

    def _demux(self):
        table = self.tableWidget()
        return self.track_suffix and table is not None and table.property('demuxOutputs')

    def data(self, role):
        value = super().data(role)
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole) and value and self._demux():
            prefix = os.path.splitext(value)[0]
            return prefix + ('.*' if role == Qt.ItemDataRole.DisplayRole else '')
        return value

    def setData(self, role, value):
        if role == Qt.ItemDataRole.EditRole and value and self.track_suffix:
            if self._demux():
                value = value.removesuffix('.*')
            value = disc_track_name(value, self.track_suffix)
        super().setData(role, value)


class SpOutputNameItem(DiscOutputNameItem):
    def setData(self, role, value):
        super().setData(role, value)
        if role == Qt.ItemDataRole.EditRole:
            super().setData(Qt.ItemDataRole.UserRole, output_name(self))


def output_name(item: QTableWidgetItem) -> str:
    return QTableWidgetItem.data(item, Qt.ItemDataRole.DisplayRole) or ''
