"""Disc selection and row moves that retain embedded playlist editors."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from html import escape
import os
from pathlib import Path
from statistics import median

from PyQt6.QtCore import QEvent, QPersistentModelIndex, QPoint, QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor, QPainter, QPalette, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QAbstractItemView, QLabel, QPushButton, QStyle, QVBoxLayout, QStyleOptionViewItem, QTableWidget,
    QTableWidgetItem, QToolButton, QToolTip, QWidget,
)

from src.bdmv.auto_selection import compilation_parts
from src.bdmv.chapter import scene_starts
from src.bdmv.disc import PLAYBACK_RESTRICTIONS, Playlist, mvc_files
from src.bdmv.episodes import EpisodePlan
from src.bdmv.m2ts import M2TS
from src.bdmv.menu_text import menu_vocabulary
from src.bdmv.metadata import folder_name
from src.bdmv.navigation import MenuTitle
from src.bdmv.selection import series_identity, work_title
from src.bdmv.track_names import OutputTrackName, TrackName, accepted_track_name, playlist_key
from src.core import BDMV_LABELS, MPLS_INFO_LABELS
from src.core import disc_files
from src.core.app_config import RemuxPreferences, TablePreferences
from src.core.filenames import ChapterNames, DiscBatchNames, FilenamePreferences
from src.runtime.gui_runtime_classes.sp_table_items import output_name
from src.core.i18n import translate_text
from src.runtime.diy import video_timeline
from src.runtime.disc_errors import scan_errors
from .custom_table_widget import CustomTableWidget, PathCellDelegate, StyledComboBox
from .disc_metadata_dialog import DiscMetadataCell
from .disc_inspection_dialog import DiscInspectionDialog, playback_target, playlist_sources, technical_lines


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
                 content, titles, relation, related, audio_roles, commentaries, variant=None):
        super().__init__()
        self.chapter = chapter
        self.sources = ()
        self.menu_basis = ""
        self.random_menu = False
        self.paged_stills = False
        self.captions: dict[int, MenuTitle] = {}
        self.edits: dict[int, str] = {}
        self.filename = Path(chapter.file_path).name
        self.menu = menu
        self.audio_description = audio_description
        self.audio_roles = audio_roles
        self.track_labels: dict[str, TrackName] = {}
        self.track_edits: dict[str, str] = {}
        self.translations = {}
        self.commentaries = commentaries
        self.language = language
        self.picture_language = language
        self.identical_to = ''
        self.hint = ''
        self.position = position
        self.content = content
        self.group_kind = ''
        self.titles = titles
        self.variant = variant
        self.variant_selection: tuple[bool, ...] | None = None
        self.relation = relation
        self.related = related
        self.items = len(chapter.in_out_time)
        self.marks = len(chapter.raw_marks)
        self.playlist = playlist

    @property
    def has_sp_metadata(self):
        """Disc evidence that takes priority over startup and frame-based guesses."""
        # A generic Play icon can lead to a rights card before the feature.
        # Keep that preview without suppressing recognition of the actual clip.
        return bool(self.menu or self.content or any(t.heading for t in self.titles)
                    or self.audio_roles or self.audio_description or self.variant)

    def audio_role(self, slot, threshold):
        role = self.audio_roles.get(slot)
        label = self.track_labels.get(slot)
        if (role and role.play_item is not None and label and label.accepted(threshold)
                and label.evidence == "Commentary playlist button"):
            return replace(role, label="Audio commentary")
        return role

    def track_name(self, slot, threshold, formats):
        if slot in self.track_edits:
            return OutputTrackName(self.track_edits[slot], manual=True)
        name = accepted_track_name(self.track_labels.get(slot), self.audio_role(slot, threshold),
                                   self.titles, self.chapter, threshold, formats)
        if name and name.text and name.text != name.role and ("tracks", name.text) in self.translations:
            return replace(name, text=self.translations["tracks", name.text])
        return name

    def chapter_names(self, table):
        names = {number: translated_caption(caption, self.translations, "chapters").heading
                 for number, caption in self.captions.items()
                 if caption.heading and caption.can_name(table.ocr_threshold)}
        return ChapterNames(table.filenames.chapter_title, names, dict(self.edits),
                            table.filenames.chapter_title_untitled, blank_end=self.chapter.blank_end)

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
        yield from technical_lines(playlist, t)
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

    def with_duplicate(self, label, t):
        if not self.identical_to:
            return label
        identical = t('Identical to {playlist}').format(playlist=self.identical_to)
        return f'{label} · {identical}' if label else identical

    def retranslate(self, t, threshold):
        features = self.playlist.features if self.playlist else ()
        commentary = next((self.audio_role(slot, threshold) for slot, role in self.audio_roles.items()
                           if role.play_item is not None), None)
        if self.menu:
            label = t('Likely top menu' if self.content == 'Likely top menu' else 'Top menu')
        elif self.random_menu:
            label = t("Random top menu")
        elif self.variant:
            template = ('Episode {number} · Credits on' if self.playlist.name == self.variant.regular
                        else 'Episode {number} · NC version')
            label = t(template).format(number=self.variant.number)
        elif self.audio_description:
            label = t('Audio description')
        elif commentary:
            label = t(commentary.label)
        elif self.picture_language:
            labels = {
                'eng': 'English text', 'fra': 'French text', 'spa': 'Spanish text',
                'jpn': 'Japanese text', 'zho': 'Chinese text', 'deu': 'German text',
                'ita': 'Italian text', 'rus': 'Russian text', 'pol': 'Polish text',
            }
            label = (t(labels[self.picture_language]) if self.picture_language in labels else
                     t('On-screen text · {language}').format(language=self.picture_language.upper()))
        elif self.content or self.position:
            label = t(self.content) if self.content else ''
        elif any(title.heading and title.playlist == Path(self.filename).stem for title in self.titles):
            count = sum(bool(title.start and title.heading) for title in self.titles)
            label = t('Episode titles · {count}').format(count=count) if count else t('Menu title')
        elif self.relation:
            template, name = self.relation
            label = t(template).format(playlist=name)
        elif 'Multi-angle' in features:
            label = t('Multi-angle')
        elif 'PiP' in features:
            label = t('PiP')
        else:
            label = ''
        if self.position:
            position = t('Disc order {number}').format(number=self.position)
            label = f'{label} · {position}' if label else position
        self.hint = label
        label = self.with_duplicate(label, t)
        title = self.filename + (' · ' + label if label else '')
        details = list(self._structure_details(t))
        if self.menu_basis:
            details.insert(0, t(self.menu_basis))
        if self.variant:
            v = self.variant
            details.insert(0, t('Episode {number} from chapter {chapter} · {regular}.mpls ({original}.m2ts) '
                                '→ {alternate}.mpls ({replacement}.m2ts)').format(
                number=v.number, chapter=v.chapter, regular=v.regular, original=v.clips[0],
                alternate=v.alternate, replacement=v.clips[1]))
            details.insert(1, t('Credits are on by default. The other clips are shared.'))
        for caption in self.titles:
            if not caption.heading:
                continue
            text = translated_caption(caption, self.translations).heading
            if text != caption.heading:
                text = f"{text} · {caption.heading}"
            if not caption.can_name(threshold):
                text = t('Uncertain OCR · {text}').format(text=text)
            if caption.confidence_percent is not None:
                text += f' · OCR {caption.confidence_percent:.2f}%'
            if caption.start:
                details.append(t('Chapters {first}–{last} · {title}').format(
                    first=caption.start, last=caption.end - 1, title=text))
            else:
                details.append(text)
        if self.position:
            details.insert(0, t('Episode numbering follows disc order.'))
        for slot, role in self.audio_roles.items():
            if role.play_item is not None:
                details.append(audio_role_detail(role, self.playlist.name, t))
            else:
                details.append(f'{t(role.label)} · {slot} · {role.source}.mpls')
        if self.commentaries:
            details.append(t('Likely audio commentary') + ' · ' + ', '.join(self.commentaries))
        if self.related:
            titles = [f'{name} ({t(content)})' if content else name for name, content in self.related]
            details.append(t('Matching timelines · {playlists}').format(playlists=', '.join(titles)))
        if getattr(self.chapter, 'backup', ''):
            details.append(t('Read from BACKUP'))
        for source, play in self.sources[:4]:
            if play:
                source = self.translations.get(("titles", source), source)
            details.append(f"{source} → {playback_target(play, t)}" if play else source)
        self.setText(label)
        self.setToolTip('<qt><b>' + escape(title) + '</b><br>' + '<br>'.join(map(escape, details)) + '</qt>')


def selected_playlist_paths(table, root):
    """Read checked rows in the indicated episode order, then any other rows in display order."""
    selected = []
    for row in range(table.rowCount()):
        button = table.cellWidget(row, MPLS_INFO_LABELS.index('main'))
        item = table.item(row, 0)
        if not item or not button or not button.isChecked() or button.property('editionMember'):
            continue
        path = item.data(Qt.ItemDataRole.UserRole) or os.path.join(root, 'BDMV', 'PLAYLIST', item.text())
        note = table.item(row, MPLS_INFO_LABELS.index('playlist_notes'))
        selected.append((getattr(note, 'position', None), os.path.normpath(path)))
    selected.sort(key=lambda pair: pair[0] or float('inf'))
    return [path for _, path in selected]


@dataclass(frozen=True)
class MenuFilename:
    """Keep both suggestions so a threshold change needs no new media or OCR scan."""
    caption: MenuTitle | None
    fallback: str
    titled: str

    def select(self, threshold):
        return self.titled if self.caption and self.caption.can_name(threshold) else self.fallback

    @property
    def preview(self):
        return self.caption.preview if self.caption else ''


def translated_caption(caption, translations, field="titles"):
    if not caption or not translations:
        return caption
    return replace(caption, text=translations.get((field, caption.text), caption.text),
                   episode_label=translations.get((field, caption.episode_label), caption.episode_label))


def menu_output_caption(table, volume, mpls, start=0, end=0) -> MenuTitle | None:
    """Find a unique menu image even when the title cannot supply a filename."""
    if not mpls or not 1 <= volume <= table.rowCount():
        return None
    info = table.playlists(volume - 1)
    titles = getattr(info, 'menu_titles', {}).get(Path(mpls).stem, ())
    if not titles:
        return None
    if start:
        # A short final logo can follow the last chapter button. Reject ranges
        # spanning two episode headings even when the first chapter matches.
        matches = [t for t in titles if t.start and t.start <= start < t.end]
        if end and (any(start < t.start < end for t in titles) or any(end > t.end + 1 for t in matches)):
            return None
    else:
        matches = []
    if not matches:
        matches = [t for t in titles if not t.start]
    return matches[0] if len(matches) == 1 else None


def playlist_notes(disc, series, t, threshold):
    """Compare ordered source windows, independently of the audio and subtitle slots."""
    nav = disc.navigation
    sources = playlist_sources(nav.info)
    languages = dict(nav.picture_languages)
    contents = dict(nav.menu_labels)
    extras = {}
    if nav.info.buttons:
        extras = {Path(path).stem: chapter for path, chapter in disc.chapters.items() if path not in disc.main_playlists}
        extras.pop(disc.profile.ranking.primary, None)
    group_kinds = compilation_parts(nav.groups, disc.structures, nav.info.buttons, disc.edge_cards, extras=extras)
    group_kinds.update(nav.info.project.bonus_kinds)
    if nav.alternate and not nav.variant:
        contents.setdefault(nav.alternate, 'Alternate menu version')
    titles = defaultdict(list)
    for title in nav.menu_titles:
        titles[title.playlist].append(title)
    captions_by_playlist = defaultdict(dict)
    for title in nav.chapter_titles:
        captions_by_playlist[title.playlist][title.start] = title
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
    # Only identical files can share a picture label. Keep inferred labels out of
    # navigation ranking and translation hints, even when the copy sorts first.
    picture_languages = defaultdict(set)
    for playlist in disc.structures.values():
        if playlist.items:
            timelines[video_timeline(playlist)].append(playlist.name)
            if playlist.source_digest and (language := languages.get(playlist.name)):
                picture_languages[playlist.source_digest].add(language)
    mains = [path for path in disc.chapters if path in disc.main_playlists]
    main_names = {Path(path).stem for path in mains}
    relations, identical, groups_by_name = {}, {}, {}
    chapters_by_name = {Path(path).stem: chapter for path, chapter in disc.chapters.items()}
    for group in timelines.values():
        group.sort(key=lambda name: (name in disc.popup_free, name not in main_names, name not in languages, name))
        originals = {}
        for name in group:
            groups_by_name[name] = group
            digest = disc.structures[name].source_digest
            if digest and digest in originals:
                identical[name] = originals[digest]
            elif name in disc.popup_free:
                relations[name] = 'No pop-up menu · Same as {playlist}', disc.popup_free[name]
            elif name != group[0]:
                relations[name] = 'Same timeline as {playlist}', group[0]
            if digest:
                originals.setdefault(digest, name)
        # A localized SP may expose different subtitle or secondary audio
        # tracks. Require one actual menu name, identical video windows and
        # the same primary soundtrack. Never transfer an episode or a role.
        if len(group) < 2 or any(n in main_names or n in (nav.menu, nav.feature) for n in group):
            continue
        printed = [t for n in group for t in titles.get(n, ()) if t.heading]
        if len({t.heading for t in printed}) != 1 or any(t.start or t.episode for t in printed):
            continue
        title = next((t for t in printed if t.can_name(threshold) and (
            t.preview or t.playlist in nav.info.project.playlist_titles)), None)
        if (not title or title.playlist in contents or disc.audio_roles.get(title.playlist)
                or title.heading.casefold() in menu_vocabulary().get("controls", ())
                or group_kinds.get(title.playlist) == "compilation"
                or title.playlist not in chapters_by_name):
            continue
        original = disc.structures[title.playlist]
        primary = [next((t for t in item.tracks if t.slot == "A1"), None) for item in original.items]
        if not all(primary) or original.pip or any(item.still for item in original.items):
            continue
        starts = scene_starts(chapters_by_name[title.playlist])
        for name in group:
            other = disc.structures[name]
            if (name in titles or name in contents or name in disc.popup_free or other.pip
                    or name not in chapters_by_name or disc.audio_roles.get(name)
                    or any(item.still for item in other.items)):
                continue
            scenes = scene_starts(chapters_by_name[name])
            if len(starts) <= 1 and len(scenes) <= 1:
                if all(track in item.tracks for track, item in zip(primary, other.items)):
                    titles[name].append(title)
            # A chaptered extra can have a second presentation without
            # interactive graphics. Keep its own chapter table and controls.
            elif (scenes == starts and len(original.items) == len(other.items)
                  and all(kind == 3 for p in (original, other) for kind, _ in p.subpaths)
                  and all(replace(a, mask=b.mask, tracks=tuple(t for t in a.tracks if not t.slot.startswith('IG')))
                          == replace(b, tracks=tuple(t for t in b.tracks if not t.slot.startswith('IG')))
                          for a, b in zip(original.items, other.items))):
                titles[name].append(title)
    positions = {}
    if series and mains:
        sequence = nav.episode_sequence(Path(mains[0]).stem)
        # A verified season finale can occupy a disc by itself. Its full
        # playlist is one episode even without durations from earlier discs.
        if len(mains) > 1 or disc.bonus_episodes or sequence == nav.info.project.episodes:
            positions = {name: i for i, name in enumerate(sequence, 1)}
    # The source table is a file index. Its row numbers are independent of playback order.
    for path, chapter in sorted(disc.chapters.items()):
        name = Path(path).stem
        playlist = disc.structures.get(name)
        group = groups_by_name.get(name, ())
        # A verified pop-up-free copy retains the media, tracks and chapter boundaries.
        # Other playlists with the same video timeline can have different purposes.
        variant = nav.variant if nav.variant and name in (nav.variant.regular, nav.variant.alternate) else None
        origin = variant.regular if variant else disc.popup_free.get(name)
        captions = titles.get(name) or titles.get(origin, ())
        menu_titles = tuple(title for title in captions if title.end <= len(chapter.timeline.marks) + 1)
        item = PlaylistNoteItem(chapter, playlist, menu=name == nav.menu, audio_description=name == nav.audio_description,
                                language=languages.get(name), position=positions.get(name),
                                content=contents.get(name), titles=menu_titles, relation=relations.get(name), variant=variant,
                                related=[(n, contents.get(n)) for n in group if n != name],
                                audio_roles=disc.audio_roles.get(name, {}), commentaries=commentaries[name])
        item.identical_to = identical.get(name, '')
        if playlist and (pictures := picture_languages.get(playlist.source_digest)):
            item.picture_language = next(iter(pictures)) if len(pictures) == 1 else None
        item.sources = sources.get(name, ())
        item.menu_basis = nav.menu_basis if item.menu else ""
        item.random_menu = name in nav.random_menus
        item.paged_stills = name in nav.paged_stills
        item.group_kind = group_kinds.get(name, '')
        item.track_labels = disc.track_names.get(name, {})
        item.captions = captions_by_playlist.get(name) or captions_by_playlist.get(origin, {})
        item.retranslate(t, threshold)
        yield path, chapter, item


class DiscTypeWidget(QWidget):
    """The startup preference only initializes the choice on a new source row."""

    def __init__(self, disc, info, gui):
        super().__init__()
        self.info = info
        self.gui = gui
        self.translations = info.translations = {}
        self.text_language = ""
        self.profile = disc.profile
        # Stereoscopic graphics metadata alone does not supply a second video view.
        self.mvc_playlists = frozenset(name for name, playlist in disc.structures.items()
                                       if "3D" in playlist.features and mvc_files((playlist,)))
        self.root = disc.source_path
        self.edge_cards = disc.edge_cards
        self.metadata = disc.metadata
        self.title_override = self.cover_override = None
        self.override = gui._app_config.startup.episode_mode
        self.kind = self.profile.kind
        self.has_main = False
        self.remux_or_encode = gui.get_selected_function_id() in (3, 4)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(3, 2, 3, 2)
        layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.combo = StyledComboBox(self)
        self.combo.setSizeAdjustPolicy(StyledComboBox.SizeAdjustPolicy.AdjustToContents)
        self.combo.activated.connect(self._choose)
        layout.addWidget(self.combo)
        self.disc = disc
        self.menu_warning = None
        if disc.navigation.info.missing_menu_files:
            self.menu_warning = QPushButton(self)
            self.menu_warning.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning))
            self.menu_warning.clicked.connect(self._show_missing_menu_files)
            layout.addWidget(self.menu_warning)
        if disc.mgvc:
            self.mgvc_label = QLabel(gui.t("MGVC"), self)
            self.mgvc_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(self.mgvc_label)
        self.info.cellMenuCreated.connect(self.add_details_action)
        self.title_cell = self.cover_cell = None
        if self.metadata and self.remux_or_encode:
            self.title_cell = DiscMetadataCell(self)
            self.cover_cell = DiscMetadataCell(self, cover=True)
            self.refresh_metadata()

    @property
    def preferred(self):
        options = self.gui._app_config.remux
        return self.metadata.preferred(options.disc_title_language, options.disc_title_source)

    @property
    def title(self):
        return (self.title_override or self.preferred).text if self.metadata else self.profile.title

    @property
    def output_kind(self):
        """A volume without a selected feature contributes only extras to the batch."""
        return self.kind if self.has_main else 'bonus'

    @property
    def work(self):
        kind = self.kind if self.has_main else self.profile.kind
        return work_title(self.title, self.root, kind=kind)

    @property
    def manual_title(self):
        return bool(self.title_override and not self.title_override.source)

    def display_title(self, text):
        return text if self.manual_title else self.translations.get(("disc", text), text)

    @property
    def preferred_cover(self):
        title = self.title_override or self.preferred
        return self.metadata.artwork(title, self.gui._app_config.remux.disc_cover_source)

    @property
    def cover(self):
        return self.cover_override if self.cover_override is not None else self.preferred_cover

    def refresh_metadata(self):
        if self.title_cell is not None:
            self.title_cell.refresh()
            self.cover_cell.refresh()

    def add_details_action(self, menu):
        menu.addAction(self.gui.t('Disc details')).triggered.connect(self._inspect)

    def _inspect(self):
        dialog = DiscInspectionDialog(self.gui, self.disc, self.info.playlist_notes, self.translations)
        dialog.exec()
        dialog.deleteLater()

    def _show_missing_menu_files(self):
        self.gui._show_task_summary(
            self.menu_warning.text(), "\n".join(self.disc.navigation.info.missing_menu_files),
            hint=self.root + "\n" + self.gui.t(
                "Some chapter and bonus titles may be unavailable. Add these files to BDMV/STREAM and reload the disc."
            ),
        )

    def apply_bonus_episodes(self, as_sp):
        changed = False
        for row in range(self.info.rowCount()):
            path = self.info.item(row, 0).data(Qt.ItemDataRole.UserRole)
            if path not in self.disc.bonus_episodes:
                continue
            button = self.info.cellWidget(row, MPLS_INFO_LABELS.index('main'))
            if not button.property('manualBonus') and button.isChecked() == as_sp:
                button.setChecked(not as_sp)
                changed = True
        if changed:
            self.refresh()
        return changed

    def _choose(self, index):
        self.override = self.combo.itemData(index)
        self.refresh()
        self.gui._apply_episode_mode_to_table2(self.root)

    def refresh(self):
        if self.menu_warning is not None:
            files = self.disc.navigation.info.missing_menu_files
            self.menu_warning.setText(self.gui.t("Missing menu files ({count})").format(count=len(files)))
            self.menu_warning.setToolTip("\n".join(files[:12]) + ("\n\u2026" if len(files) > 12 else ""))
        if self.disc.mgvc:
            self.mgvc_label.setToolTip(self.gui.t(
                "Only the AVC base layer is used. The MGVC enhancement data is omitted from the output."
            ))
        combo = self.combo
        combo.setAccessibleName(self.gui.t('Disc type'))
        combo.clear()
        self.has_main = bool(selected_playlist_paths(self.info, ''))
        if not self.has_main and (self.profile.kind == 'bonus' or not self.remux_or_encode):
            self.kind = 'bonus'
            self.refresh_metadata()
            combo.addItem(self.gui.t('Bonus disc'), 'bonus')
            combo.setEnabled(False)
            return
        detected = 'series' if self.profile.kind == 'series' else 'movie'
        self.kind = detected if self.override == 'auto' else self.override
        self.refresh_metadata()
        combo.addItem(self.gui.t('Auto · Series' if detected == 'series' else 'Auto · Movie'), 'auto')
        combo.addItem(self.gui.t('Series mode'), 'series')
        combo.addItem(self.gui.t('Movie mode'), 'movie')
        combo.setCurrentIndex(combo.findData(self.override))
        combo.setEnabled(True)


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
    playDiscRequested = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None, *, ocr_threshold=RemuxPreferences.ocr_confidence_threshold):
        super().__init__(parent, self._disc_moved)
        self.ocr_threshold = ocr_threshold
        self.filenames = FilenamePreferences()
        self.translation_settings = None
        self.translation_cache = {}
        self.playlist_rows = TablePreferences.playlist_rows
        self._checked_paths: dict[str, bool] = {}
        # Keep only explicit edits while a disc or playlist is temporarily unchecked.
        self.episode_name_edits: dict[tuple[str, int], str] = {}
        self.unchecked_outputs: set[tuple[str, int]] = set()
        self.sp_name_edits: dict[tuple, str] = {}
        self.clip_track_edits: dict[str, dict[str, str]] = {}
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setItemDelegateForColumn(0, PathCellDelegate(self))
        self._fitting = False
        self._auto_path_width = None
        self.horizontalHeader().sectionResized.connect(self._fit_disc_path_heights)
        self.verticalHeader().sectionResized.connect(self._remember_row_height)
        self.verticalHeader().sectionHandleDoubleClicked.connect(self._reset_row_height)
        self.itemChanged.connect(self._disc_checked)
        self.cellMenuCreated.connect(self._disc_context_menu)

    def add_disc(self, row, item):
        self.setItem(row, 0, item)
        cell = QWidget()
        layout = QVBoxLayout(cell)
        layout.setContentsMargins(2, 2, 2, 2)
        button = QToolButton(cell)
        button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        button.clicked.connect(lambda checked=False, path=item.text(): self.playDiscRequested.emit(path))
        layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignCenter)
        self.setCellWidget(row, BDMV_LABELS.index("play"), cell)
        self.refresh_play_hint(row)

    def refresh_play_hint(self, row):
        item = self.item(row, 0)
        cell = self.cellWidget(row, BDMV_LABELS.index("play"))
        if item and cell:
            item.setToolTip(item.text() + "\n" + translate_text("Double-click the disc path to play the disc in mpv."))
            button = cell.findChild(QToolButton)
            title = translate_text("Play disc in mpv")
            button.setAccessibleName(title)
            button.setToolTip(title + "\n" + item.text())

    def mouseDoubleClickEvent(self, event):
        pos = event.position().toPoint()
        index = self.indexAt(pos)
        if event.button() == Qt.MouseButton.LeftButton and index.isValid() and index.column() == 0:
            option = QStyleOptionViewItem()
            self.initViewItemOption(option)
            option.rect = self.visualRect(index)
            self.itemDelegateForColumn(0).initStyleOption(option, index)
            check = self.style().subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, option, self)
            if not check.contains(pos) and index.data():
                self.playDiscRequested.emit(index.data())
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def _disc_context_menu(self, menu, index):
        source = self.disc_type(index.row())
        if source is not None:
            source.add_details_action(menu)

    def disc_type(self, row: int) -> DiscTypeWidget | None:
        return self.cellWidget(row, BDMV_LABELS.index('disc_type'))

    def playlists(self, row: int) -> QTableWidget | None:
        return self.cellWidget(row, BDMV_LABELS.index('info'))

    def selected_discs(self):
        """Yield checked volumes in table order, including those with only SP outputs."""
        for row in range(self.rowCount()):
            item = self.item(row, 0)
            if item is None or item.checkState() != Qt.CheckState.Checked:
                continue
            root = item.text().strip()
            if root:
                info = self.playlists(row)
                paths = selected_playlist_paths(info, root) if info is not None else []
                yield row + 1, root, paths

    def track_providers(self):
        return {playlist_key(note.chapter.file_path): note
                for row in range(self.rowCount()) if (source := self.playlists(row)) is not None
                for note in source.playlist_notes.values()}

    def track_names(self) -> dict[str, dict[str, OutputTrackName]]:
        names = {path: {key: OutputTrackName(text, manual=True) for key, text in edits.items()}
                 for path, edits in self.clip_track_edits.items() if edits}
        for path, note in self.track_providers().items():
            for slot in note.track_labels.keys() | note.track_edits.keys() | note.audio_roles.keys():
                value = note.track_name(slot, self.ocr_threshold, self.filenames)
                if value is not None:
                    names.setdefault(path, {})[slot] = value
        return names

    def chapter_titles(self) -> dict[str, ChapterNames]:
        """Capture the format and source strings, without passing GUI items or menu images."""
        return {os.path.normcase(os.path.normpath(note.chapter.file_path)): note.chapter_names(self)
                for row in range(self.rowCount()) if (source := self.playlists(row)) is not None
                for note in source.playlist_notes.values()}

    def episode_plans(self, selected_mpls) -> dict[str, EpisodePlan]:
        """Only borrow durations from selected volumes of the same series."""
        selected = {path for _, path in selected_mpls}
        plans = {}
        samples = defaultdict(list)
        missing = {}
        for row in range(self.rowCount()):
            source = self.disc_type(row)
            if source is None or source.output_kind != 'series':
                continue
            series = source.profile.series
            for path, plan in self.playlists(row).episode_plans.items():
                if path not in selected:
                    continue
                if plan:
                    plans[path] = plan
                    samples[series].extend(w.seconds for w in plan.windows)
                else:
                    missing[path] = series
        for path, series in missing.items():
            if series and samples[series]:
                plans[path] = EpisodePlan((), median(samples[series]))
        return plans

    def disc_errors(self):
        return tuple(error for row in range(self.rowCount())
                     if self.item(row, 0).checkState() == Qt.CheckState.Checked
                     and (source := self.disc_type(row)) is not None
                     for error in scan_errors(Path(source.root) / 'BDMV', source.disc.navigation.info))

    def disc_covers(self, playlists):
        roots = {os.path.normcase(os.path.abspath(root)) for root, _ in playlists}
        result = {}
        for row in range(self.rowCount()):
            source = self.disc_type(row)
            if not source or not source.has_main:
                continue
            root = os.path.normcase(os.path.abspath(source.root))
            if root not in roots:
                continue
            cover = source.cover
            if cover and (not disc_files.isfile(cover.path) or disc_files.signature(cover.path) != cover.signature):
                raise ValueError(translate_text("Cover image unavailable · {path}").format(path=cover.path))
            result[root] = cover.path if cover else ''
        return result

    def batch_names(self):
        volumes = []
        works = {}
        folders = {}
        for row in range(self.rowCount()):
            source = self.disc_type(row)
            if source is None or self.item(row, 0).checkState() != Qt.CheckState.Checked:
                continue
            # Switching title language changes the spelling, not the series.
            identity = source.profile.series
            if source.title_override and not source.title_override.source:
                identity = series_identity(source.title, source.root)
            disc = (source.title_override or source.preferred).disc_text if source.metadata else ""
            folders[row + 1] = folder_name(source.root)
            volumes.append((row + 1, source.display_title(disc), source.output_kind, identity))
            works[row + 1] = source.display_title(source.work)
        return DiscBatchNames.from_volumes(volumes, works=works, folders=folders)

    def remember_episode_name(self, item: QTableWidgetItem | None) -> None:
        key = getattr(item, 'episode_key', None)
        if key is None:
            return
        text = output_name(item).strip()
        if text and text != item.data(Qt.ItemDataRole.UserRole):
            self.episode_name_edits[key] = text
        else:
            self.episode_name_edits.pop(key, None)

    def _remember_row_height(self, row, _old_height, height):
        if not self._fitting and (item := self.item(row, 0)) is not None:
            item.preferred_height = height

    def _reset_row_height(self, row):
        if (item := self.item(row, 0)) is not None:
            item.preferred_height = None
            self.fit_disc_rows()

    def fit_path_width(self):
        # Reserve room for a title and the checkbox even when the playlist needs horizontal scrolling.
        preferred = max(300, min(440, self.fontMetrics().horizontalAdvance('0') * 36 + 32))
        other_columns = sum(self.columnWidth(column) for column in range(1, self.columnCount()))
        self._auto_path_width = max(preferred, self.viewport().width() - other_columns)
        self.setColumnWidth(0, self._auto_path_width)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # A manually resized path column keeps its width as the viewport changes.
        if self.columnWidth(0) == self._auto_path_width:
            self.fit_path_width()

    def _fit_disc_path_heights(self, column, _old_width, width):
        if column == 0 and width > 0:
            self.fit_disc_rows()

    def fit_disc_rows(self):
        if self._fitting:
            return
        option = QStyleOptionViewItem()
        self.initViewItemOption(option)
        option.rect = QRect(0, 0, self.columnWidth(0), self.verticalHeader().defaultSectionSize())
        delegate = self.itemDelegateForColumn(0)
        self._fitting = True
        try:
            for row in range(self.rowCount()):
                item = self.item(row, 0)
                child = self.playlists(row)
                if item is None or child is None:
                    continue
                height = getattr(item, 'preferred_height', None)
                if height is None:
                    # Leave the remaining entries in the nested playlist's scroll area.
                    height = child.horizontalHeader().height() + 2 * child.frameWidth() + 1
                    height += sum(child.rowHeight(i) for i in range(min(self.playlist_rows, child.rowCount())))
                    if child.horizontalScrollBar().maximum():
                        height += child.horizontalScrollBar().sizeHint().height()
                height = max(height, delegate.sizeHint(option, self.indexFromItem(item)).height())
                source = self.disc_type(row)
                if source is not None:
                    height = max(height, source.sizeHint().height() + 1)
                self.setRowHeight(row, height)
        finally:
            self._fitting = False

    def _drag_preview(self, row: int) -> QPixmap:
        item = self.item(row, 0)
        path = item.text() if item is not None else ''
        margin = 8
        pointer_gap = 12
        width = 240
        dpr = self.devicePixelRatioF()
        playlist = self.playlists(row)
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
        self.fit_disc_rows()
        row = self.currentRow()
        item = self.item(row, 0)
        path = item.text() if item is not None else ''
        self.discsChanged.emit()
        if path and self.isVisible():
            message = translate_text('Moved {disc} to row {row}.').format(
                disc=path, row=row + 1,
            )
            QToolTip.showText(QCursor.pos(), f'<qt>{escape(message)}</qt>', self, msecShowTime=3000)
