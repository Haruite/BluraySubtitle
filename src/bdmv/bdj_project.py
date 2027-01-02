"""Interpret authored BD-J project playlists and track tables without executing a JAR."""

from collections import Counter, defaultdict
import csv
from dataclasses import dataclass, field, replace
from hashlib import sha256
from io import StringIO
import math
import re
import struct

import pycountry

from src.core import disc_files
from src.core.media_language import normalize_track_language
from .access_points import VIDEO_FRAME_RATES
from .auto_selection import compilation_parts
from .chapter import PTS_HZ, scene_starts
from .control_data import Reader
from .project_resources import (
    ResourceTitle, feature_tag, label_role, menu_background, playback_key, playlist_resources, project_documents,
    project_files, project_marks, project_records, properties, timed_cards,
)
from .scan_cache import current_scan
from .track_names import TrackName, _compatible, _language, commentary


@dataclass
class MenuProject:
    resources: list[ResourceTitle] = field(default_factory=list)
    tracks: dict[tuple[str, str], TrackName] = field(default_factory=dict)
    global_tracks: dict[str, TrackName] = field(default_factory=dict)
    description_menu: bool = False
    descriptions: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    scenes: dict[str, dict[int, str]] = field(default_factory=dict, repr=False)
    scene_titles: dict[tuple[str, int], TrackName] = field(default_factory=dict, repr=False)
    conflicts: list[tuple[str, str, str, str]] = field(default_factory=list)
    credits: list[str] = field(default_factory=list)
    subtitle_hints: list[tuple[str, str, str]] = field(default_factory=list)
    branches: list[tuple[str, str]] = field(default_factory=list)
    episodes: tuple[str, ...] = ()
    episode_numbers: tuple[int, ...] = ()
    episode_states: dict[str, set[str]] = field(default_factory=dict)
    bonus_states: dict[str, set[str]] = field(default_factory=dict)
    printed_episodes: dict[str, int] = field(default_factory=dict)
    movies: tuple[str, ...] = ()
    playlist_titles: dict[str, TrackName] = field(default_factory=dict)
    bonus_kinds: dict[str, str] = field(default_factory=dict)
    backups: list[str] = field(default_factory=list)

    def add_track(self, name, slot, label):
        previous = self.tracks.get((name, slot))
        if previous and previous.text != label.text:
            label = replace(previous, uncertain=True)
        self.tracks[name, slot] = label

    def match_bonus_buttons(self, titles, page=()):
        """Resolve OnQ production keys against the actual text or image buttons."""
        if not titles:
            return

        def key(text):
            text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
            return "".join(w for w in re.findall(r"[^\W_]+", text.casefold()) if w not in ("and", "the", "of", "on"))

        buttons = {t.text: t for t in titles}
        captions = {text: key(text) for text in buttons}
        episodes = dict(zip(self.episode_numbers, self.episodes))
        for entry in self.resources:
            if entry.reason or entry.caption or entry.name in self.playlist_titles:
                continue
            match = re.fullmatch(r"AV_?(\d{1,5})_(.+)", entry.text, re.I)
            if not match or not entry.source.lower().endswith("/playlists.xml"):
                continue
            number, value = int(match[1]), key(match[2])
            # A submenu prefix may be abbreviated in the key or a long
            # caption shortened. Never publish the identifier itself.
            choices = [buttons[t] for t, k in captions.items() if k and (
                value == k or min(len(k), len(value)) >= 10 and (value.endswith(k) or k.startswith(value)))]
            if not choices and 0 < number <= len(page):
                # The menu may rearrange the words of a production key.
                # Only use the ordinal if the words identify that button alone.
                words = set(re.findall(r"[a-z]{4,}", match[2].casefold()))
                hits = [t for t in page if len(words.intersection(re.findall(r"[a-z]+", t.casefold()))) >= 2]
                if hits == [page[number - 1]]:
                    choices = [buttons[" ".join(hits[0].split())]]
            if len(choices) == 1:
                self.playlist_titles[entry.name] = choices[0]
            elif part := re.fullmatch(r"(.+)_(\d{1,4})", match[2]):
                # A per-episode extra has both a series button and a child
                # named after the episode on the same volume.
                episode = self.playlist_titles.get(episodes.get(int(part[2])))
                parents = [buttons[t] for t, k in captions.items() if k == key(part[1])]
                if len(parents) == 1 and episode and episode.text in buttons:
                    parent, child = parents[0], buttons[episode.text]
                    confidence = min((t.confidence for t in (parent, child) if t.confidence is not None), default=None)
                    self.playlist_titles[entry.name] = replace(child, text=f"{parent.text} - {child.text}",
                                                               confidence=confidence)

    def reconcile(self, playlists, properties, issues, transport):
        """Reject stale menu assignments using the current inventory, without another probe."""
        keys = set(self.tracks) | {(name, slot) for name, slots in self.descriptions.items() for slot in slots}
        if not keys:
            return
        languages = {clip: dict(p.languages) for clip, p in properties.items() if p.languages}
        invalid = {(issue.playlist, issue.details.get("playItem"), issue.details["slot"])
                   for issue in issues if not issue.warning and "slot" in issue.details}

        def usable(name, slot, index, track):
            if (name, index, slot) in invalid or (name, None, slot) in invalid:
                return False
            expected = normalize_track_language(track.stream.language)
            for clip in track.sources:
                media = transport.get(clip, {}).get(track.pid)
                if clip in transport and (not media or media.coding != track.stream.coding):
                    return False
                for source, language in (("CLPI", languages.get(clip, {}).get(track.pid)),
                                         ("PMT", media.language if media else "")):
                    if not language or expected == "und" or normalize_track_language(language) in ("und", expected):
                        continue
                    detail = f"PI {index + 1} · {slot} · {clip} · 0x{track.pid:04X} · {expected} → {language}"
                    self.conflicts.append((name, f"STN → {source}", "Track mismatch", detail))
                    return False
            return True

        for name, slot in sorted(keys):
            label = self.tracks.get((name, slot))
            total = supported = 0
            for i, item in enumerate(playlists[name].items):
                track = next((t for t in item.tracks if t.slot == slot and t.subpath is None), None)
                if not track or not track.sources:
                    continue
                duration = max(1, item.end - item.start)
                total += duration
                if usable(name, slot, i, track) and (not label or _compatible(label.text, track.stream)):
                    supported += duration
            if supported * 2 <= total:
                if label and label.confidence is None and total:
                    self.conflicts.append((name, "BD-J", "Track mismatch", f"{slot} · {label.text}"))
                self.tracks.pop((name, slot), None)
            # A menu can reuse an audio description template for commentary.
            # A verified caption for the slot supersedes that template hint.
            if supported * 2 <= total or label and label.accepted(92) and commentary(label.text):
                self.descriptions.get(name, set()).discard(slot)


def _streams(reader, typed, index):
    def string():
        length = reader.number(2)
        if length > 512:
            raise ValueError("Invalid project string")
        return reader.take(length).decode("utf-8")

    if reader.number(6 if typed else 4) != index:
        raise ValueError("Invalid project item")
    begin, end = struct.unpack(">ff", reader.take(8))
    if not math.isfinite(end - begin):
        raise ValueError("Invalid project window")
    reader.take(8 if typed else 4)
    video_count = reader.number(4)
    if video_count > 255:
        raise ValueError("Invalid project track count")
    for _ in range(video_count):
        string()
        reader.take(18 if typed else 16)
        string()
        if typed:
            string()
    for prefix in ("A", "PG"):
        count = reader.number(4)
        if count > 255:
            raise ValueError("Invalid project track count")
        for _ in range(count):
            label = string()
            number = reader.number(6 if typed else 4)
            if prefix == "PG":
                if typed:
                    string()
                    string()
                string()
            language = string()
            if typed:
                string()
            if 0 < number <= 255:
                yield f"{prefix}{number}", label, language
    reader.take(8)


def _binary_tracks(data, position, typed, count, items):
    reader = Reader(data, position)
    labels = defaultdict(Counter)
    mismatch = ""
    # A project can describe a whole feature as one item even when the disc
    # has several seamless clips. Never synthesize PlayItems from its times.
    actual = {}
    if count != len(items):
        for item in items:
            for track in item.tracks:
                if track.slot.startswith(("A", "PG")):
                    actual.setdefault(track.slot, track.stream.language)
    for index in range(count):
        if count == len(items):
            actual = {t.slot: t.stream.language for t in items[index].tracks if t.slot.startswith(("A", "PG"))}
        try:
            tracks = list(_streams(reader, typed, index))
        except (ValueError, struct.error):
            # A damaged later item cannot invalidate an earlier button binding.
            reader = None
            break
        if not mismatch:
            expected = {slot: lang for slot, _, lang in tracks}
            changes = [f"{slot} {expected.get(slot) or '—'} → {actual.get(slot) or '—'}"
                       for slot in dict.fromkeys((*expected, *actual))
                       if slot not in expected or slot not in actual or
                       normalize_track_language(expected[slot]) != normalize_track_language(actual[slot])]
            if changes:
                counts = []
                for prefix in ("A", "PG"):
                    before = sum(s.startswith(prefix) for s in expected)
                    after = sum(s.startswith(prefix) for s in actual)
                    if before != after:
                        counts.append(f"{prefix} × {before} → {after}")
                mismatch = f"PI {index + 1} · " + ", ".join(counts + changes)
        # The original identifiers still bind Java buttons after reauthoring.
        # They never replace the language, codec or PID from the actual playlist.
        duration = items[index].end - items[index].start if count == len(items) else 1
        for slot, label, lang in tracks:
            if slot in actual:
                labels[slot][label, lang] += duration
    bindings = {}
    for slot, values in labels.items():
        # A later PlayItem can repeat the same slot as a generic stream number.
        named = {(label, lang) for label, lang in values if not label.casefold().startswith(("audio stream ", "pg stream "))}
        if len(named) == 1:
            bindings[slot] = next(iter(named))
        elif not named:
            # A closing pad can number the same stream differently from the program.
            label, duration = values.most_common(1)[0]
            if duration * 2 > sum(values.values()):
                bindings[slot] = label
    return reader, mismatch, bindings


def _entry_times(chapter):
    # Filtering a verified blank end changes the visible list, never the authored marks.
    marks = chapter.timeline.marks
    return [*marks, end[0]] if (end := getattr(chapter, "blank_end", None)) else marks


def _chapter_match(reader, position, typed, chapter):
    """Compare the authored entry points on the playlist clock, ignoring link points."""
    try:
        origin = struct.unpack_from(">f", reader.data, position + (6 if typed else 4))[0]
        points = project_marks(reader.data, reader.pos + 4, len(reader.data), origin)
    except (ValueError, struct.error):
        return False
    if not points:
        return False
    times = [stamp for kind, stamp in points if kind == 1]
    timeline = chapter.timeline
    marks = _entry_times(chapter)
    # The end stop can move by a few frames after the last scene.
    if marks and 0 <= timeline.duration - marks[-1] <= 180000:
        marks = marks[:-1]
    if times and abs(times[-1] - timeline.duration / 90000) <= 2:
        times.pop()
    return bool(marks) and len(marks) == len(times) and all(
        abs(stamp - tick / 90000) <= .1 for tick, stamp in zip(marks, times))


def _binary_role(title, playlist, chapter):
    key = " ".join(re.findall(r"[^\W_]+", title.casefold()))
    if key.removeprefix("tmpl ").replace(" ", "").startswith(("mainmenu", "topmenu")):
        return "Top menu" if menu_background(playlist) else ""
    tag = feature_tag(title)
    if tag == "":
        return "Main feature"
    if tag is not None or feature_tag(key.removeprefix("mc ")) is not None:
        return "Alternate feature version" if tag != "Narrative" else ""
    if key.startswith("seg ") and playlist.duration <= 90 * 45000:
        tokens = set(key.split())
        if "slate" in tokens or ("card" in tokens and not tokens.intersection(("dub", "dubbing", "copyright"))):
            return "Bonus title card"
        if "copyright" in tokens:
            return "Copyright notice"
        if "black" in tokens:
            return "Black screen"
        if "warn" in tokens:
            return "Playback notice"
    if re.match(r"sf (?:gallery\d*|gal inst) ", key):
        return "Image gallery"
    if key.startswith(("seg menuselectorpage", "seg ultraplaypage", "seg resume ", "menuselectorpage",
                       "ultraplaypage", "resumepage", "tmpl splash", "tmpl loop")):
        return "Interactive menu"
    if "screensaver" in key.replace(" ", "") and len({item.clip for item in playlist.items}) == 1:
        return "Interactive menu"
    role = label_role(key)
    notice = role == "Playback notice" or "disclaimer" in key or "warning" in key
    if playlist.duration > 90 * 45000:
        # Localized notices can be separate PlayItems or short chapters in one silent reel.
        if not notice or any(not t.slot.startswith(("V", "MVC", "DV"))
                             for item in playlist.items for t in item.tracks):
            return ""
        if any(item.end - item.start > 90 * 45000 for item in playlist.items):
            if not chapter:
                return ""
            stops = [0, *_entry_times(chapter), chapter.timeline.duration]
            if any(end - start > 90 * 90000 for start, end in zip(stops, stops[1:])):
                return ""
    # A SEG can expose the same localized credits without the trailing pad.
    if key.removeprefix("seg ").startswith(("dub ", "dubbing card", "dub credit")):
        return "Dub credits"
    # Some project labels put the language code before the role.
    language, _, purpose = key.partition(" ")
    if (label_role(purpose) == "Dub credits" and timed_cards(playlist)
            and (code := normalize_track_language(language)) != "und" and pycountry.languages.get(alpha_3=code)):
        return "Dub credits"
    if re.search(r"\blogo\b", key) and "black for logo" not in key:
        return "Distributor logo"
    if re.match(r"(?:int )?(?:fbi|ipr|private use|interpol warning)\b", key):
        return "Copyright notice"
    if notice or key.startswith("ml audio comm"):
        return "Playback notice"
    if key.removeprefix("seg ").startswith(("studio", "audio comm", "dutch age cert", "german fsk", "mpaa")):
        return "Playback notice"
    return role if not key.startswith("seg ") else ""


def _binary(project, source, data, playlists, chapters, check):
    features = set()
    layout = {}
    shifted = {}
    for name, title, seconds, count, typed, position in project_records(data):
        if check:
            check()
        playlist = playlists.get(name)
        role = _binary_role(title, playlist, chapters.get(name)) if playlist else ""
        reason = ""
        tag = feature_tag(title)
        reader = None
        if not playlist or not playlist.items:
            reason = "Missing playlist"
        elif not count:
            if tag is None and not menu_background(playlist):
                reason = "Unverified reference"
        else:
            items = playlist.items
            # Some authoring programs add one more copy of the final menu loop.
            if count < len(items) and "Repeated clips" in playlist.features:
                if count == len(items) - 1 and items[-1] == items[-2]:
                    items = items[:-1]
                elif (role in ("Playback notice", "Copyright notice") and count == 1
                      and all(_window(item) == _window(items[0]) for item in items)):
                    # The project can store a single warning while the disc loops it.
                    items = items[:1]
            if count != len(items) and not (count == 1 and tag is not None):
                reason = "Clip mismatch"
                # A gallery can be one authored reel split into contiguous
                # PlayItems at the page boundaries. Verify the whole clock.
                if (role == "Image gallery" and count == 1 and name in chapters
                        and abs(playlist.duration / 45000 - seconds) <= .1
                        and all((a.clip, a.stc, a.end) == (b.clip, b.stc, b.start)
                                for a, b in zip(items, items[1:]))):
                    clock, mismatch, _ = _binary_tracks(data, position, typed, count, items)
                    if clock and not mismatch and _chapter_match(clock, position, typed, chapters[name]):
                        reason = ""
                # A reauthored menu may shorten or extend only the repeated tail.
                # The count difference must account for the full duration difference.
                if role == "Top menu" and count and all(_window(i) == _window(items[-1]) for i in items[count:]):
                    loop = items[-1].end - items[-1].start
                    if abs(seconds - (playlist.duration + (count - len(items)) * loop) / 45000) <= .1:
                        reason = ""
            elif abs(seconds - sum(p.end - p.start for p in items) / 45000) > .1:
                reason = "Duration mismatch"
            if reason:
                project.conflicts.append((name, source, reason, title))
                if reason == "Duration mismatch" and count == len(items):
                    shifted[name] = (len(project.resources), playlist.duration / 45000 - seconds)
            if tag is not None:
                reader, conflict, labels = _binary_tracks(data, position, typed, count, items)
                if conflict:
                    project.conflicts.append((name, source, "Track mismatch", conflict))
                if labels and tag != "Narrative":
                    layout[name] = labels
        # A shorter re-encode of a named studio card still has the same
        # purpose. The authored timing discrepancy stays in the report.
        if (reason == "Duration mismatch" and seconds <= 90 and playlist.duration <= 90 * 45000
                and role in ("Distributor logo", "Copyright notice", "Playback notice")):
            reason = ""
        # A localized dub reel can be reauthored with a different number
        # of cards. Require the silent card structure as well as the role.
        if reason in ("Clip mismatch", "Duration mismatch") and role == "Dub credits" and timed_cards(playlist):
            reason = ""
        if reason:
            role = ""
        if tag is not None and (not reason or not playlists):
            project.branches.append((name, tag))
        if tag is not None and tag != "Narrative":
            # A reauthored feature can change its MPLS number and PlayItem count.
            # Only rebind menu artwork and labels if one playlist matches the
            # duration, every scene and the stream languages. Keep the jump
            # and its original diagnostic independent of the artwork.
            target = name
            if reason and count:
                candidates = [n for n, p in playlists.items() if n != name and n in chapters
                              and abs(p.duration / 45000 - seconds) <= .1 and len(scene_starts(chapters[n])) > 3]
                if len(candidates) == 1:
                    candidate, = candidates
                    clock, mismatch, labels = _binary_tracks(data, position, typed, count, playlists[candidate].items)
                    if clock and not mismatch and _chapter_match(clock, position, typed, chapters[candidate]):
                        target = candidate
                        layout.pop(name, None)
                        if labels:
                            layout.setdefault(target, labels)
            if target in chapters and target in playlists:
                features.add(target)
                if target == name and reader and not _chapter_match(reader, position, typed, chapters[name]):
                    project.conflicts.append((name, source, "Chapter mismatch", title))
        project.resources.append(ResourceTitle(name, title, source, role, reason, ""))
        if len(project.resources) >= 4096:
            break
    # A replaced feature can change both the main playlist and its source
    # segment by the same amount. Preserve the discrepancies in the report.
    segments = {}
    for name, (index, delta) in shifted.items():
        entry = project.resources[index]
        if (len(playlists[name].items) == 1 and entry.text[:3].casefold() == "seg"
                and feature_tag(entry.text[3:]) == ""):
            segments[playback_key(playlists[name].items[0])] = index, delta
    for name in features.intersection(shifted):
        index, delta = shifted[name]
        entry = project.resources[index]
        if feature_tag(entry.text) != "":
            continue
        main = max(playlists[name].items, key=lambda item: item.end - item.start)
        match = segments.get(playback_key(main))
        if match and abs(match[1] - delta) <= .1:
            project.resources[index] = replace(entry, role="Main feature", reason="")
            project.resources[match[0]] = replace(project.resources[match[0]], role="Main feature segment", reason="")
            project.branches.append((name, ""))
    return features, layout


def _qct(raw):
    """Read the layouts used by the OnQ button, title and warning tables."""
    magic, version, rows, columns, types, offsets, start, width = struct.unpack_from(">4s6IH", raw)
    schema = {
        3: (b"\x16\x12\x16", (0, 2, 4), 6),
        4: (b"\x16\x16\x12\x16", (0, 2, 4, 6), 8),
        6: (b"\x16\x16\x11\x11\x11\x16", (0, 2, 4, 5, 6, 7), 9),
    }.get(columns)
    if not schema or magic != b"QCTF" or version != 1 or start + rows * width > len(raw) or rows > 4096:
        return {}
    if (raw[types:types + columns], struct.unpack_from(f">{columns}H", raw, offsets), width) != schema:
        return {}

    def string(pos):
        return raw[pos:raw.index(b"\0", pos, pos + 1024)].decode("utf-8").strip()

    result = {}
    for i in range(rows):
        pos = start + i * width
        key, label = struct.unpack_from(">HH", raw, pos)
        text = string(label) if columns != 3 else ""
        remap = struct.unpack_from(">h", raw, pos + 4)[0] if columns == 4 else -1
        result[string(key)] = (text, remap)
    return result


def _buttons(table):
    buttons = {}
    for key, (text, remap) in table.items():
        if match := re.fullmatch(r"button[\W_]*(\d{1,5})", key, re.I):
            index = int(match[1]) if remap == -1 else remap
            if 0 <= index < 4096:
                # A missing entry must leave a hole, not renumber later controls.
                value = text.split("/", 1)[0].strip()
                buttons[index] = value if buttons.get(index, value) == value else ""
    return [buttons.get(i, "") for i in range(max(buttons, default=-1) + 1)]


def _onq_tracks(project, features, playlists, tables):
    """Use button ordinals only on a verified branch, then follow its physical PIDs."""
    def button_language(text):
        code = _language(text)
        if not code and text and (lang := pycountry.languages.get(name=text.split()[0])):
            code = lang.alpha_3
        return code

    tracks = {}
    for prefix, stem in (("A", "tblAudio"), ("PG", "tblSubtitles")):
        variants = {path: tuple(buttons) for path, table in tables.items()
                    if path.startswith(stem + "_") and (buttons := _buttons(table))}
        if not variants:
            continue
        default = variants.get(stem + "_res.qct")
        layouts = set(variants.values())
        for name, record in features.items():
            languages = [v for v in record.get("aud" if prefix == "A" else "sub", "").split(",") if v]
            flags = record.get("forced_sub", "").split(",")
            buttons = default
            if not buttons:
                # Editions can have separate setup menus. The extra tracks
                # after the language buttons can be commentary controls.
                matches = [row for row in layouts if len(row) <= len(languages)
                           and all(label and button_language(label) == normalize_track_language(lang)
                                   for label, lang in zip(row, languages))]
                if len(matches) != 1:
                    continue
                buttons = matches[0]
            # A forced tail need not be present in the menu. When the ordinal
            # mapping is incomplete, only unique languages can identify a slot.
            indexed = not default or len(languages) == len(buttons) or (
                prefix == "PG" and len(flags) == len(languages) > len(buttons)
                and all(v.isdecimal() and v.strip("0") for v in flags[len(buttons):]))
            actual = {t.slot: t.stream for item in playlists[name].items for t in item.tracks
                      if t.slot.startswith(prefix) and t.subpath is None}
            for n, text in enumerate(buttons, 1):
                if not text:
                    continue
                slot = f"{prefix}{n}"
                language = button_language(text)
                if not indexed:
                    matches = [s for s, stream in actual.items() if normalize_track_language(stream.language) == language]
                    if len(matches) != 1:
                        continue
                    slot = matches[0]
                if slot not in actual or not _compatible(text, actual[slot]):
                    continue
                if language and normalize_track_language(actual[slot].language) not in (language, "und"):
                    continue
                if prefix == "A" and "audio descriptive" in text.casefold():
                    project.descriptions[name].add(slot)
                else:
                    tracks[name, slot] = TrackName(text, "BD-J menu")

    def identity(playlist, slot):
        items = []
        for item in playlist.items:
            track = next((t for t in item.tracks if t.slot == slot and t.subpath is None), None)
            if track:
                items.append((track.sources, item.stc, item.angle_stcs, item.start, item.end, track.pid, track.stream))
        return tuple(items)

    verified = defaultdict(set)
    for (name, slot), label in tracks.items():
        key = identity(playlists[name], slot)
        if key:
            verified[key].add(label)
    for name in features:
        playlist = playlists[name]
        for slot in dict.fromkeys(t.slot for item in playlist.items for t in item.tracks):
            labels = verified.get(identity(playlist, slot))
            if labels and len(labels) == 1:
                project.add_track(name, slot, next(iter(labels)))


def _menu_dictionary(raw, preferred):
    """Read localized button text, including quoted cells that span multiple lines."""
    rows = csv.reader(StringIO(raw.decode("utf-8-sig", "replace")), delimiter="\t")
    try:
        header = next(rows, [])
        languages = [normalize_track_language(v.strip()) for v in header[1:]]
        if not languages:
            return {}
        column = 1 + min(range(len(languages)), key=lambda i: (languages[i] != preferred, languages[i] != "eng"))
        labels = {}
        for row in rows:
            if len(row) <= column:
                continue
            text = " ".join(row[column].split())
            # A second line can reference a custom font glyph rather than Unicode.
            first, separator, local = text.partition("/")
            if separator and not any(c.isalpha() for c in local):
                text = first.rstrip()
            labels[row[0].strip()] = text
        return labels
    except csv.Error:
        return {}


def _stream_tracks(project, playlist, streams, template, labels):
    """Follow button IDs to stream numbers in STN order, independently of PID order."""
    def values(node, path):
        text = node.findtext(path) or ""
        return [v.strip() for v in text.split(",")] if text.strip() else []

    def captions(page):
        return [labels.get(key.rstrip("*"), "") for key in values(template, page + "/button-text")]

    actions = values(template, "special_features/button")
    commentary = {key.casefold().replace("_", ""): text for key, text in
                  zip(actions, captions("special_features")) if key.casefold().startswith("commentary")}
    actual = {t.slot: t.stream for item in playlist.items for t in item.tracks if t.subpath is None}
    for kind, prefix in (("audio", "A"), ("subtitle", "PG")):
        tokens = values(streams, f"feature/{kind}-streams")
        numbers = values(streams, f"feature/{kind}-stream-numbers")
        buttons = iter(captions(kind))
        comments = values(streams, f"buttons/commentary-{kind}-streams")
        off = int(bool(tokens) and tokens[0].casefold() == "off")
        for i, token in enumerate(tokens):
            code = normalize_track_language(token[:3])
            role = token[3:].casefold()
            if token in comments and role.startswith("comm"):
                index = role.removeprefix("comm")
                title = commentary.get("commentary" + index, "")
                if kind == "subtitle":
                    names = captions("commentary_subtitle_" + index)
                    pos = comments.index(token)
                    language = names[pos] if pos < len(names) else ""
                    title = " ".join(filter(None, (language, title)))
            else:
                title = next(buttons, "")
            if not title or token.casefold() == "off":
                continue
            if numbers:
                if i >= len(numbers) or not numbers[i].isdecimal():
                    continue
                slot = prefix + numbers[i].lstrip("0")
            else:
                slot = prefix + str(i + 1 - off)
            stream = actual.get(slot)
            if stream and normalize_track_language(stream.language) == code and _compatible(title, stream):
                project.add_track(playlist.name, slot, TrackName(title, "BD-J menu"))


def _notice_copies(bdmv, playlists, entries, check):
    """A regional table can reference only one of several copies of the same warning."""
    groups = defaultdict(list)
    for name, playlist in playlists.items():
        if name in entries and entries[name][2] != "Playback notice":
            continue
        if (playlist.subpaths or len(playlist.clips) != 1
                or any(t.slot != "V1" for item in playlist.items for t in item.tracks)):
            continue
        path = bdmv / "STREAM" / (playlist.items[0].clip + ".m2ts")
        try:
            size = disc_files.getsize(path)
        except OSError:
            continue
        if 0 < size <= 2 * 1024 * 1024:
            windows = tuple((it.stc, it.start, it.end) for it in playlist.items)
            groups[size, windows].append((name, path))
    for group in groups.values():
        if not any(n in entries for n, _ in group) or all(n in entries for n, _ in group):
            continue
        # Same timing alone is common across different translations and title cards.
        copies = defaultdict(list)
        for name, path in group:
            if check:
                check()
            try:
                copies[sha256(disc_files.read_bytes(path)).digest()].append(name)
            except OSError:
                continue
        for names in copies.values():
            original = next((entries[n] for n in names if n in entries), None)
            if original:
                if (scan := current_scan.get()) and any(n not in entries for n in names):
                    scan.navigation_files.update(playlists[n].items[0].clip + ".m2ts" for n in names)
                for name in names:
                    entries.setdefault(name, original)


def _stream_menus(project, bdmv, files, documents, playlists, preferred, check):
    """Match stream definitions, menu templates and warning lists within a single project."""
    groups = defaultdict(dict)
    for path, node in documents.items():
        if node.tag in ("streams", "template", "warnings"):
            groups[path.rpartition("/")[0]][node.tag] = path, node
    roles = {"feature": "Main feature", "menu": "Top menu", "start": "First play",
             "menu-first-play": "Interactive menu", "testpattern": "Test patterns",
             "region": "Playback notice", "parental": "Playback notice"}
    for directory, group in groups.items():
        if "streams" not in group:
            continue
        source, streams = group["streams"]
        table = streams.find("playlist")
        if table is None:
            continue
        entries = {}
        for key, role in roles.items():
            for value in (table.findtext(key) or "").split(","):
                if value.strip().isdecimal():
                    entries.setdefault(value.strip().zfill(5), (key, source, role))
        for node in table.findall("dub-credits/*"):
            if node.text and node.text.strip().isdecimal():
                entries.setdefault(node.text.strip().zfill(5), (node.tag, source, "Dub credits"))
        if "warnings" in group:
            path, warnings = group["warnings"]
            for node in warnings:
                if node.tag.startswith("play-") or not node.text:
                    continue
                for value in node.text.split(","):
                    if value.strip().isdecimal():
                        entries.setdefault(value.strip().zfill(5), (node.tag, path, "Playback notice"))
            _notice_copies(bdmv, playlists, entries, check)
        for name, (key, path, role) in entries.items():
            if name not in playlists:
                continue
            project.resources.append(ResourceTitle(name, key, path, role, caption=""))
            if role == "Main feature" and "template" in group:
                labels = _menu_dictionary(files.get(directory + "/dictionary.txt", b""), preferred)
                _stream_tracks(project, playlists[name], streams, group["template"][1], labels)


def _script_gallery(document, playlists):
    """Match the script page table to a unique sequence of video stills."""
    if document.tag != "ScriptData" or len(document) < 2:
        return
    spans = set()
    for index, row in enumerate(document):
        if row.tag != "Script":
            return
        try:
            number, first, count = (int(row.attrib[key]) for key in ("Index", "HeadPi", "PiCount"))
        except (KeyError, ValueError):
            return
        if number != index or first < 0 or count <= 0:
            return
        spans.add((first, first + count))
    # Several script sections can share the same page. Distinct ranges
    # must cover the entire reel after an optional introduction.
    ordered = sorted(spans)
    start, stop = ordered[0][0], ordered[-1][1]
    if start > 1 or len(ordered) < 2 or any(a[1] != b[0] for a, b in zip(ordered, ordered[1:])):
        return
    matches = []
    for name, playlist in playlists.items():
        if len(playlist.items) != stop:
            continue
        pages = playlist.items[start:]
        if (len({item.clip for item in pages}) == len(pages)
                and all(item.still and len(item.tracks) == 1 and item.tracks[0].slot == "V1" for item in pages)):
            matches.append(name)
    if len(matches) == 1:
        return matches[0]


def _subtitled_credits(playlist, attrs):
    """Check a short silent reel carrying one localized credit roll as graphics."""
    duration = attrs.get("duration_ms", "")
    if (len(playlist.items) != 1 or not 0 < playlist.duration <= 90 * 45000
            or not duration.isdecimal() or len(duration) > 5 or not 0 < int(duration) <= 90000
            or attrs.get("aud") or attrs.get("angles", "1") != "1"):
        return False
    item, = playlist.items
    language = normalize_track_language(attrs.get("sub", ""))
    return (not item.angles and not item.still and language != "und"
            and [t.slot for t in item.tracks] == ["V1", "PG1"]
            and normalize_track_language(item.tracks[1].stream.language) == language)


def _xml_metadata(project, files, playlists, chapters, tables, documents):
    records = playlist_resources(files, playlists, documents)
    roots = {r.source.split("/")[0].removesuffix(".jar") for r, _ in records
             if r.source.lower().endswith("/playlists.xml")}
    tables = tables.get(roots.pop(), {}) if len(roots) == 1 else {}
    features = {}
    numbered = defaultdict(set)
    scene_tables = defaultdict(dict)
    # The same descriptor can be copied to every language directory.
    # playlist_resources reads identical files once. Keep their VFS bindings.
    directories = defaultdict(set)
    for path, document in documents.items():
        if path.lower().endswith("/playlists.xml"):
            directories[files[path]].add(path.partition("/")[0].removesuffix(".jar"))
        if gallery := _script_gallery(document, playlists):
            project.resources.append(ResourceTitle(gallery, "", path, "Script gallery", caption=""))
    movies = defaultdict(set)
    moments = _buttons(tables.get("tblMoments_res.qct", {}))
    buttons = _buttons(tables.get("tblMain_res.qct", {}))
    warnings = {key.replace("_", " ").casefold() for key in tables.get("playlist_warns_res.qct", {})}
    for entry, attrs in records:
        name, text = entry.name, entry.text
        if entry.reason in ("Duration mismatch", "Clip mismatch", "Angle mismatch", "Track mismatch"):
            detail = text
            if entry.reason == "Duration mismatch":
                time = attrs.get("duration") or attrs.get("duration_ms", "") + " ms"
                detail += f" · {time} → {playlists[name].duration / 45000:.3f} s"
            project.conflicts.append((name, entry.source, entry.reason, detail))
            # A localized credit reel can be shortened. Retain the timing
            # conflict, and recover only the role when the subtitle agrees.
            if (entry.reason == "Duration mismatch" and entry.role == "Dub credits"
                    and _subtitled_credits(playlists[name], attrs)):
                entry = replace(entry, reason="", caption="")
        count = attrs.get("chapters", "")
        parts = re.findall(r"[a-z]+|\d+", text.casefold())
        if (name in chapters and (attrs.get("key") or entry.source.lower().endswith("/disc.xml"))
                and count.isdecimal() and len(count) <= 5):
            marks = _entry_times(chapters[name])
            actual = len(marks)
            if actual != int(count):
                # A published scene count can exclude the terminal stop.
                # This tolerance alone does not establish a feature binding.
                if not (actual > 1 and int(count) == actual - 1
                        and 0 < chapters[name].timeline.duration - marks[-1] <= 2 * PTS_HZ):
                    project.conflicts.append((name, entry.source, "Chapter mismatch", f"{text} · {count} → {actual}"))
            elif (entry.reason in ("", "Unverified reference") and actual > 1
                  and len(parts) == 2 and parts[0] == "feature" and parts[1].isdecimal()):
                # A multi-film disc can bind its individual features by
                # chapter count without publishing clip IDs or durations.
                movies[int(parts[1])].add(name)
                entry = replace(entry, role="Main feature", reason="", caption="")
        if entry.reason in ("", "Track mismatch") and entry.source.lower().endswith("/playlists.xml"):
            playlist = playlists[name]
            chapter = chapters.get(name)
            if (not entry.reason and len(parts) == 2 and parts[0] == "dub"
                    and (code := normalize_track_language(parts[1])) != "und" and pycountry.languages.get(alpha_3=code)
                    and timed_cards(playlist)):
                entry = replace(entry, role="Dub credits")
            if entry.role in ("Interactive menu", "Dub credits", "Distributor logo", "Playback notice"):
                entry = replace(entry, caption="")
            # OnQ numbers individual features in playback order. A suffix such
            # as BLO identifies an alternative presentation of the same episode.
            # Some tools append a cut identifier directly to "Feature".
            # Confirm a full program from its chapter table, not the suffix.
            edition = (parts and parts[0].startswith("feature") and not parts[0].startswith("featurette")
                       and "," in count)
            tag = feature_tag(text)
            if parts[:1] == ["feature"] or edition or tag is not None:
                if parts == ["feature"] or (len(parts) == 2 and parts[1].isdecimal()):
                    number = int(parts[1]) if len(parts) == 2 else 1
                    if not entry.reason:
                        numbered[number].add(name)
                    entry = replace(entry, caption="")
                elif tag != "":
                    entry = replace(entry, role="Alternate feature version", caption="")
                if len(playlist.items) > 1 or "," in count or entry.role != "Alternate feature version":
                    features[name] = attrs
                flags = attrs.get("forced_sub", "").split(",")
                if len(flags) == len(attrs.get("sub", "").split(",")):
                    for i, value in enumerate(flags, 1):
                        if value.isdecimal() and len(value) <= 5 and int(value):
                            project.subtitle_hints.append((name, f"PG{i}", value))
                # OnQ chapter times are absolute milliseconds on the source clock.
                if chapter and (times := attrs.get("chapters")):
                    values = times.split(",")
                    if all(v.isdecimal() and len(v) <= 12 for v in values):
                        marks = _entry_times(chapter)
                        if len(marks) != len(values) or any(
                                abs(tick / 90 - (int(stamp) - int(values[0]))) > 2
                                for tick, stamp in zip(marks, values)):
                            project.conflicts.append((name, entry.source, "Chapter mismatch", text))
                        else:
                            starts = scene_starts(chapter)
                            for directory in directories[files[entry.source]]:
                                scene_tables[directory][name] = starts
            elif len(parts) >= 3 and parts[0] == "mt" and parts[1].isdecimal():
                index = int(parts[1])
                if (0 < index < len(moments) and moments[0].casefold() == "play all"
                        and re.sub(r"\W", "", moments[index].casefold()).startswith(parts[2])):
                    entry = replace(entry, caption=moments[index])
            elif match := re.fullmatch(r"AV(\d{1,3})_(\w+)", text):
                index = int(match[1])
                if (0 < index < len(buttons) and buttons[0].casefold() == "play"
                        and buttons[index].casefold().startswith(match[2].casefold())):
                    entry = replace(entry, caption=buttons[index])
            elif playlist.duration <= 90 * 45000:
                if text.casefold() in warnings and re.match(r"[CD]\d ", text):
                    entry = replace(entry, role="Playback notice", caption="")
                elif re.search(r"(?:^|_)Promo$", text, re.I):
                    entry = replace(entry, role="Promotional video", caption="")
                elif re.search(r"\bLogo\b", text):
                    entry = replace(entry, role="Distributor logo", caption="")
                elif text == "PreFeature_Card":
                    entry = replace(entry, role="Playback notice", caption="")
        project.resources.append(entry)
    if len(movies) > 1 and all(len(names) == 1 for names in movies.values()):
        project.movies = tuple(next(iter(movies[k])) for k in sorted(movies))
    if features:
        if len(numbered) > 1 and all(len(names) == 1 for names in numbered.values()):
            numbers = tuple(sorted(numbered))
            order = tuple(next(iter(numbered[i])) for i in numbers)
            if len(set(order)) == len(order):
                project.episodes = order
                project.episode_numbers = numbers
        _onq_tracks(project, features, playlists, tables)
        project.credits.extend(text for key, (text, _) in tables.get("tblCastCrew_res.qct", {}).items()
                               if key.startswith("BUTTON_") and text)
    extras = _buttons(tables.get("tblSpecFeat_res.qct", {}))
    if extras:
        labels = list(extras)
        for table in tables.values():
            title = table.get("TITLE", ("",))[0]
            if title and title in extras and (children := _buttons(table)):
                labels.extend(f"{title} - {child}" for child in children if child)
        project.match_bonus_buttons([TrackName(" ".join(t.split()), "BD-J menu") for t in labels if t], extras)
    return scene_tables


def _states(project, files, playlists):
    """Bind state-machine destinations and localized track roles to current STN slots."""
    for source, raw in files.items():
        if not source.lower().endswith("/states.prop"):
            continue
        states = properties(raw)
        for field, value in states.items():
            state, _, key = field.partition(".")
            if key == "class":
                project.bonus_states.setdefault(state, set()).add(value.rsplit(".", 1)[-1].lower())
                continue
            if not key.startswith(("playlistids", "streamids")) and key != "warningcards":
                continue
            kind = states.get(state + ".class", "").split(".")[-1].lower()
            if key == "warningcards" or kind == "aftermoviestate":
                role = "Playback notice"
            elif kind == "blankstate":
                role = "Black screen"
            elif kind == "mainmoviestate":
                role = "Main feature"
            elif kind == "episodestate" and key == "playlistids":
                project.episode_states.setdefault(state, set()).add(value.zfill(5))
                continue
            elif "dubcredit" in kind:
                role = "Dub credits"
            elif states.get(state + ".showmenuonstart") == "true":
                role = "Top menu" if states.get(state + ".titlenumber") == "0" else "Interactive menu"
            elif "warning" in state or "checkingstate" in kind or state.endswith(("fsk", "visa", "mpaa")):
                role = "Playback notice"
            else:
                continue
            for number in value.split(","):
                number = number.strip()
                if not number.isdecimal():
                    continue
                name = number.zfill(5)
                if name in playlists:
                    project.resources.append(ResourceTitle(name, state, source, role, caption=""))

        table = files.get(source.rpartition("/")[0] + "/language_streams.txt", b"")
        for line in table.decode("utf-8", "replace").splitlines():
            fields = [v.strip().lower() for v in line.split(",")]
            if len(fields) < 4 or not fields[0].isdigit() or not fields[2].isdigit():
                continue
            name = fields[0].zfill(5)
            category, _, purpose = fields[1].partition("_")
            if category not in ("audio", "subtitle") or name not in playlists:
                continue
            slot = ("A" if category == "audio" else "PG") + fields[2]
            code = normalize_track_language(fields[3])
            stream = next((t.stream for item in playlists[name].items for t in item.tracks if t.slot == slot), None)
            if not stream or normalize_track_language(stream.language) != code:
                # Re-authored discs may have replaced a descriptive or commentary track.
                continue
            if category == "audio" and fields[4:5] == ["eda"]:
                project.descriptions[name].add(slot)
            if purpose in ("commentary", "narrative") and (language := pycountry.languages.get(alpha_3=code)):
                project.add_track(name, slot, TrackName(f"{language.name} {purpose.title()}", "BD-J menu"))


def _window(item):
    return item.clip, item.stc, item.start, item.end, item.angles, item.angle_stcs


def _feature_properties(files, playlists, preferred):
    """Distinguish a default feature from edits for specific menu languages."""
    groups = set()
    for path, data in files.items():
        if not path.lower().endswith(".properties"):
            continue
        fields = properties(data)
        branches = {}
        for key, value in fields.items():
            parts = key.split(".")
            if (len(parts) not in (2, 3) or parts[0] != "feature" or not parts[1].isdecimal()
                    or not value.isdecimal() or len(value) > 5):
                continue
            tag = parts[2] if len(parts) == 3 else ""
            if tag and (len(tag) != 3 or not pycountry.languages.get(alpha_3=tag)):
                continue
            name = value.zfill(5)
            playlist = playlists.get(name)
            clock = fields.get(key + ".duration", "")
            if not playlist or not re.fullmatch(r"[0-9]{2}(?::[0-9]{2}){3}", clock):
                continue
            rates = {item.video_format[1] if item.video_format else None for item in playlist.items}
            rate = VIDEO_FRAME_RATES.get(rates.pop()) if len(rates) == 1 else None
            h, m, s, f = map(int, clock.split(":"))
            if not rate or m >= 60 or s >= 60 or f >= round(rate):
                continue
            # Non-drop timecode counts nominal frames, including at 23.976 fps.
            frames = ((h * 60 + m) * 60 + s) * round(rate) + f
            if round(playlist.duration / 45000 * rate) == frames:
                branches.setdefault(parts[1], {})[tag] = name
        if len(branches) != 1:
            continue
        choices, = branches.values()
        if "" not in choices or len(choices) < 2:
            continue
        # Identical picture windows can have a more complete stream table
        # under another ID. Leave that choice to normal playlist ranking.
        if len({tuple(map(_window, playlists[n].items)) for n in choices.values()}) > 1:
            groups.add(tuple(sorted(choices.items())))
    if len(groups) == 1:
        choices = dict(groups.pop())
        return [(choices.get(preferred, choices[""]), ""), *((n, tag) for tag, n in choices.items() if tag)]
    return []


def scene_key(playlist, chapter):
    """Only share scene artwork across the same video windows and chapter starts."""
    if playlist.duration < 600 * 45000:
        return None
    starts = scene_starts(chapter)
    if len(starts) < 3:
        return None
    windows = tuple((_window(i), next((t.pid for t in i.tracks if t.slot == "V1"), None))
                    for i in playlist.items)
    if windows and all(pid is not None for _, pid in windows):
        return windows, starts
    return None


def _shared_scenes(project, playlists, chapters):
    """Carry only scene pictures across copies with the same video and chapter boundaries."""
    if not project.scenes:
        return
    groups = defaultdict(list)
    for name, playlist in playlists.items():
        if name in chapters and (key := scene_key(playlist, chapters[name])):
            groups[key].append(name)
    for names in groups.values():
        pictures = [project.scenes[n] for n in names if n in project.scenes]
        if pictures and all(p == pictures[0] for p in pictures):
            for name in names:
                if name not in project.scenes:
                    project.scenes[name] = pictures[0].copy()


def _assembled_feature(project, playlists, chapters):
    """Distinguish a feature's source reel from the editions that add its seamless ending."""
    roles = {entry.name: entry.role for entry in project.resources
             if not entry.reason and entry.name in playlists and entry.name in chapters}
    masters = [name for name, role in roles.items() if role == "Main feature"]
    if len(masters) != 1 or len(playlists[masters[0]].items) != 1:
        return
    master = masters[0]
    source = _window(playlists[master].items[0])
    singles = {_window(playlists[name].items[0]) for name in roles if len(playlists[name].items) == 1}
    editions = []
    parts = set()
    for name, role in roles.items():
        if role != "Alternate feature version":
            continue
        items = playlists[name].items
        if len(items) < 2 or _window(items[-2]) != source or items[-1].connection not in (5, 6):
            continue
        windows = {_window(item) for item in items}
        if (len(windows) != len(items) or not windows <= singles
                or playlists[master].duration < .75 * playlists[name].duration):
            continue
        editions.append(name)
        parts.update(windows)
    # Require independent presentations with the same chapter clock. An
    # isolated playlist appending an extra must not displace the feature.
    if len(editions) < 2:
        return
    scenes = scene_starts(chapters[editions[0]])
    if (len(scenes) < 3 or any(playlists[n].duration != playlists[editions[0]].duration
                               or scene_starts(chapters[n]) != scenes for n in editions[1:])):
        return
    original = scene_starts(chapters[master])
    if len(original) > 1 and original != scenes:
        return
    feature = min(editions, key=lambda n: ("DV" not in playlists[n].features, n))
    for index, entry in enumerate(project.resources):
        if entry.reason or entry.name not in roles:
            continue
        if entry.name == feature:
            project.resources[index] = replace(entry, role="Main feature", caption="")
        elif entry.name == master or not entry.role and not entry.caption:
            items = playlists[entry.name].items
            if len(items) == 1 and _window(items[0]) in parts:
                project.resources[index] = replace(entry, role="Main feature segment", caption="")


def _segments(project, playlists):
    """Verify segment references against feature and menu PlayItems."""
    features, positions, menus, parts = set(), set(), set(), set()
    for entry in project.resources:
        if entry.reason or entry.name not in playlists:
            continue
        for number, item in enumerate(playlists[entry.name].items, 1):
            if entry.role in ("Main feature", "Alternate feature version"):
                features.add(_window(item))
                if len(playlists[entry.name].items) > 1:
                    parts.add(_window(item))
                positions.add((number, item.clip, item.stc, item.angles, item.angle_stcs, item.end - item.start))
            elif entry.role == "Top menu":
                menus.add(_window(item))
    if menus:
        # Other entrances can prepend a different intro to the same authored loop.
        known = {e.name for e in project.resources if not e.reason}
        for name, playlist in playlists.items():
            if name not in known and menu_background(playlist) and _window(playlist.items[-1]) in menus:
                menus.add(_window(playlist.items[0]))
                project.resources.append(ResourceTitle(name, "", "", "Interactive menu", caption=""))
        for name, playlist in playlists.items():
            if name not in known and len(playlist.items) == 1 and _window(playlist.items[0]) in menus:
                project.resources.append(ResourceTitle(name, "", "", "Interactive menu", caption=""))
    # Some projects give every source segment a production ID instead of a
    # SEG label. Require the entire set of feature windows, including branches.
    singles = {_window(p.items[0]) for entry in project.resources
               if not entry.reason and not entry.role and entry.caption == ""
               and (p := playlists.get(entry.name)) and len(p.items) == 1}
    complete = len(features) > 1 and features <= singles
    for index, entry in enumerate(project.resources):
        if entry.reason or entry.name not in playlists:
            continue
        items = playlists[entry.name].items
        if (len(items) == 1 and _window(items[0]) in parts and (
                entry.role == "Alternate feature version" or entry.text.casefold().startswith("seg"))):
            project.resources[index] = replace(entry, role="Main feature segment", caption="")
            continue
        if entry.role:
            continue
        if entry.text in ("SEG Intro", "SEG Loop") and items and all(_window(it) in menus for it in items):
            project.resources[index] = replace(entry, role="Interactive menu")
        elif complete and entry.caption == "" and len(items) == 1 and _window(items[0]) in features:
            project.resources[index] = replace(entry, role="Main feature segment", caption="")
        elif len(items) == 1 and entry.text[:3].casefold() == "seg":
            item = items[0]
            suffix = entry.text[3:].lstrip(" _")
            match = re.match(r"(?:Feature|FPL)_([0-9]{1,5})(?:_|$)", suffix, re.I)
            if not match and feature_tag(suffix) is None:
                continue
            if _window(item) not in features:
                # Only a numbered PlayItem can confirm a segment with a changed clock origin.
                if not match:
                    continue
                identity = int(match[1]), item.clip, item.stc, item.angles, item.angle_stcs
                if not any((*identity, item.end - item.start + d) in positions for d in (0, -1, 1)):
                    continue
            project.resources[index] = replace(entry, role="Main feature segment", caption="")


def _compilations(project, playlists, chapters, bonus_programs):
    """Match authored bonus programs even when there is no readable button page."""
    programs = {entry.name for entry in project.resources
                if entry.text and not entry.reason and not entry.role and entry.name in playlists}
    singles = defaultdict(list)
    for name in programs | bonus_programs:
        items = playlists[name].items
        if len(items) == 1:
            singles[_window(items[0])].append(name)
    if len(singles) < 2:
        return
    groups = []
    for name, playlist in playlists.items():
        items = playlist.items
        if len(items) < 2 or name not in chapters or name in project.bonus_kinds:
            continue
        if name not in programs and not bonus_programs:
            continue
        # A logo, slates and a feature can also have separate source playlists.
        matches = [singles.get(_window(item), ()) for item in items]
        if not all(len(options) == 1 for options in matches):
            continue
        parts = tuple(options[0] for options in matches)
        # Compiled menus sometimes list only the individual extras. Every
        # part of an unlisted play-all must have an explicit bonus role.
        explicit = all(part in bonus_programs for part in parts)
        if name not in programs and not explicit:
            continue
        timeline = chapters[name].timeline
        marks = set(timeline.marks)
        if any(item.start not in marks for item in timeline.items):
            # A skip point can fall just before or after a join. Require one
            # scene per independently identified extra and the same end stop.
            starts = scene_starts(chapters[name])
            if (not explicit or len(starts) != len(parts) or starts[0] != 0
                    or any(abs(item.start - mark) > 2 * PTS_HZ for item, mark in zip(timeline.items, starts))
                    or not all(p in chapters and scene_starts(chapters[p]) == (0,) for p in parts)):
                continue
            last = chapters[parts[-1]].timeline
            if (len(timeline.marks) != len(parts) + 1 or len(last.marks) != 2
                    or timeline.duration - timeline.marks[-1] != last.duration - last.marks[-1]):
                continue
        groups.append((name, *parts))
    kinds = compilation_parts(groups, playlists)
    for name, kind in kinds.items():
        project.bonus_kinds.setdefault(name, kind)
    for name, *parts in groups:
        if kinds.get(name) != "compilation":
            continue
        timeline = chapters[name].timeline
        numbers = {tick: i for i, tick in enumerate(timeline.marks, 1)}
        for item, part in zip(timeline.items, parts):
            if part in project.playlist_titles and item.start in numbers:
                project.scene_titles.setdefault((name, numbers[item.start]), project.playlist_titles[part])


def read_project(bdmv, objects, playlists, chapters, ocr, check, preferred="", resource_suffix=""):
    from .bdj_artwork import mapped_scenes, packed_episode_titles, project_artwork

    project = MenuProject()
    folder = bdmv / "JAR"
    files = dict(project_files(folder, objects, check, resource_suffix))
    tables = defaultdict(dict)
    bindings = {}
    preferred = normalize_track_language(preferred) if preferred else "eng"
    for path, data in files.items():
        if not path.lower().endswith(".qct") or len(data) > 65535:
            continue
        directory, *parts, table = path.split("/")
        language = normalize_track_language(parts[-1]) if parts else "und"
        rank = (language != preferred, language != "eng", language != "common")
        key = directory.removesuffix(".jar")
        if table not in tables[key] or rank < tables[key][table][0]:
            try:
                if values := _qct(data):
                    tables[key][table] = rank, values
            except (ValueError, struct.error):
                continue
    _states(project, files, playlists)
    documents = dict(project_documents(files))
    _stream_menus(project, bdmv, files, documents, playlists, preferred, check)
    localized = {k: {name: rows for name, (_, rows) in t.items()} for k, t in tables.items()}
    scene_tables = _xml_metadata(project, files, playlists, chapters, localized, documents)
    for source, data in files.items():
        if source.lower().endswith("/bluray_project.bin"):
            features, layout = _binary(project, source, data, playlists, chapters, check)
            # Shared chapter tiles must have stable playlist order across scans.
            bindings[source.split("/")[0].removesuffix(".jar")] = sorted(features), layout
            for name, labels in layout.items():
                actual = defaultdict(Counter)
                for item in playlists[name].items:
                    for track in item.tracks:
                        if track.slot in labels:
                            actual[track.slot][normalize_track_language(track.stream.language)] += item.end - item.start
                for slot, (value, language) in labels.items():
                    code = normalize_track_language(language)
                    fields = re.findall(r"[a-z0-9]+", value.casefold())
                    if not fields or normalize_track_language(fields[0]) != code:
                        continue
                    role = "".join(fields[1:])
                    if not actual[slot]:
                        continue
                    spoken, duration = actual[slot].most_common(1)[0]
                    if duration * 2 <= sum(actual[slot].values()):
                        continue
                    if spoken != code:
                        # A translated commentary keeps its menu function. The
                        # replacement language comes from the actual playback slot.
                        if role != "scom" or spoken == "und":
                            continue
                        code = spoken
                    if slot.startswith("A") and role in ("ades", "audiodescription", "descriptiveaudio"):
                        project.descriptions[name].add(slot)
                    elif slot.startswith("PG"):
                        suffix = {"sdh": "SDH", "dub": "Dub", "scom": "Commentary",
                                  "txtfor": "Forced", "fortxt": "Forced", "forced": "Forced"}.get(role)
                        lang = pycountry.languages.get(alpha_3=code)
                        if suffix and lang:
                            project.add_track(name, slot, TrackName(f"{lang.name} {suffix}", "BD-J menu"))
    programs = project_artwork(project, folder, files, bindings, playlists, chapters, ocr, check, preferred,
                               documents, scene_tables)
    if not project.branches and not project.episodes and not project.movies:
        project.branches.extend(_feature_properties(files, playlists, preferred))
    mapped_scenes(project, folder, files, objects, playlists, chapters, check)
    packed_episode_titles(project, folder, objects, chapters, ocr, check)
    _shared_scenes(project, playlists, chapters)
    _assembled_feature(project, playlists, chapters)
    _segments(project, playlists)
    _compilations(project, playlists, chapters, programs or set())
    return project
