"""Interpret authored BD-J project playlists and track tables without executing a JAR."""

from collections import defaultdict
from dataclasses import dataclass, field, replace
import math
import re
import struct

import pycountry

from src.core.media_language import normalize_track_language
from .control_data import Reader
from .project_resources import ResourceTitle, _binary_menu, menu_background, playlist_resources, project_files, project_marks
from .track_names import TrackName, _compatible


@dataclass
class MenuProject:
    resources: list[ResourceTitle] = field(default_factory=list)
    tracks: dict[tuple[str, str], TrackName] = field(default_factory=dict)
    descriptions: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    scenes: dict[str, dict[int, str]] = field(default_factory=dict, repr=False)
    conflicts: list[tuple[str, str, str, str]] = field(default_factory=list)
    credits: list[str] = field(default_factory=list)
    subtitle_hints: list[tuple[str, str, str]] = field(default_factory=list)
    branches: list[tuple[str, str]] = field(default_factory=list)
    rejected: set[tuple[str, str]] = field(default_factory=set)

    def add_track(self, name, slot, label):
        previous = self.tracks.get((name, slot))
        if previous and previous.text != label.text:
            label = replace(previous, uncertain=True)
        self.tracks[name, slot] = label

    def reconcile(self, playlists, properties, issues, transport):
        """Reject stale menu assignments using the current inventory, without another probe."""
        keys = set(self.tracks) | {(name, slot) for name, slots in self.descriptions.items() for slot in slots}
        if not keys:
            return
        languages = {clip: dict(p.languages) for clip, p in properties.items() if p.languages}
        invalid = {(issue.playlist, issue.details["slot"]) for issue in issues if "slot" in issue.details}
        conflicts = {name for name, _, reason, _ in self.conflicts if reason == "Track mismatch"}
        for name, slot in sorted(keys):
            label = self.tracks.get((name, slot))
            if name in conflicts or (name, slot) in invalid:
                self.rejected.add((name, slot))
                continue
            for i, item in enumerate(playlists[name].items):
                track = next((t for t in item.tracks if t.slot == slot and t.subpath is None), None)
                if not track or not track.sources:
                    self.rejected.add((name, slot))
                    break
                if label and not _compatible(label.text, track.stream):
                    if label.confidence is None:
                        self.conflicts.append((name, "BD-J", "Track mismatch", f"PI {i + 1} · {slot} · {label.text}"))
                    self.rejected.add((name, slot))
                    break
                for clip in track.sources:
                    media = transport.get(clip, {}).get(track.pid)
                    if clip in transport and (not media or media.coding != track.stream.coding):
                        # Already reported by PMT/CLPI validation.
                        self.rejected.add((name, slot))
                        break
                    expected = normalize_track_language(track.stream.language)
                    for source, language in (("CLPI", languages.get(clip, {}).get(track.pid)),
                                             ("PMT", media.language if media else "")):
                        if not language or expected == "und" or normalize_track_language(language) in ("und", expected):
                            continue
                        detail = f"PI {i + 1} · {slot} · {clip} · 0x{track.pid:04X} · {expected} → {language}"
                        self.conflicts.append((name, f"STN → {source}", "Track mismatch", detail))
                        self.rejected.add((name, slot))
                        break
                    if (name, slot) in self.rejected:
                        break
                if (name, slot) in self.rejected:
                    break
        for name, slot in self.rejected:
            self.tracks.pop((name, slot), None)
            self.descriptions.get(name, set()).discard(slot)


def _project_records(data):
    # Older projects omit the reserved word and the explicit 2D/3D string.
    for match in re.finditer(rb"\x00([\x01-\x7f])(?=[ -~])", data):
        start = match.end()
        end = start + match[1][0]
        title = data[start:end]
        if end + 26 > len(data) or not re.fullmatch(rb"[ -~]+", title):
            continue
        typed = data[end + 6:end + 10] in (b"\x00\x022D", b"\x00\x023D")
        pos = end + (10 if typed else 4)
        number = int.from_bytes(data[end:end + (6 if typed else 4)], "big")
        rate, seconds, count, first = struct.unpack_from(">ffII", data, pos)
        if number > 99999 or not 1 <= rate <= 120 or not 0 < seconds < math.inf or not 1 <= count <= 65535 or first:
            continue
        yield f"{number:05d}", title.decode("ascii"), seconds, count, typed, pos + 12


def _streams(reader, typed, index, item):
    def string():
        length = reader.number(2)
        if length > 512:
            raise ValueError("Invalid project string")
        return reader.take(length).decode("utf-8")

    if reader.number(6 if typed else 4) != index:
        raise ValueError("Invalid project item")
    begin, end = struct.unpack(">ff", reader.take(8))
    if not math.isfinite(end - begin) or abs(end - begin - (item.end - item.start) / 45000) > .1:
        raise ValueError("Invalid project window")
    reader.take(8 if typed else 4)
    if reader.number(4) != 1:
        raise ValueError("Unsupported video table")
    string()
    reader.take(18 if typed else 16)
    string()
    if typed:
        string()
    for prefix in ("A", "PG"):
        count = reader.number(4)
        if count > 255:
            raise ValueError("Invalid project track count")
        for number in range(1, count + 1):
            label = string()
            if reader.number(6 if typed else 4) != number:
                raise ValueError("Invalid project track number")
            if prefix == "PG":
                if typed:
                    string()
                    string()
                string()
            language = string()
            if typed:
                string()
            yield f"{prefix}{number}", label, language
    reader.take(8)


def _binary_tracks(data, position, typed, playlist):
    reader = Reader(data, position)
    labels = defaultdict(set)
    mismatch = ""
    for index, item in enumerate(playlist.items):
        actual = {t.slot: t.stream.language for t in item.tracks if t.slot.startswith(("A", "PG"))}
        tracks = list(_streams(reader, typed, index, item))
        expected = {slot: lang for slot, _, lang in tracks}
        if not mismatch:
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
        for slot, label, _ in tracks:
            if not re.fullmatch(r"(?:PG|Audio) Stream \d+", label):
                labels[slot].add(label)
    # Generic stream numbers in another PlayItem are not alternative names.
    return reader, mismatch, {s: next(iter(v)) for s, v in labels.items() if len(v) == 1}


def _entry_times(chapter):
    # Filtering a verified blank end changes the visible list, never the authored marks.
    marks = chapter.timeline.marks
    return [*marks, end[0]] if (end := getattr(chapter, "blank_end", None)) else marks


def _chapter_match(reader, position, typed, chapter):
    """Compare the authored entry points on the playlist clock, ignoring link points."""
    origin = struct.unpack_from(">f", reader.data, position + (6 if typed else 4))[0]
    points = project_marks(reader.data, reader.pos + 4, len(reader.data), origin)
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


def _binary_role(title, playlist):
    key = re.sub(r"[_ -]+", " ", title).strip().casefold()
    if key == "tmpl main menu":
        return "Top menu" if menu_background(playlist) else ""
    if key == "fpl mainfeature":
        return "Main feature"
    if re.fullmatch(r"(?:mc )?fpl mainfeature(?: [a-z]{3})?", key):
        return "Alternate feature version"
    if key == "parental warning" and playlist.duration <= 90 * 45000:
        return "Playback notice"
    if key.startswith(("sf gallery ", "sf gal inst ")):
        return "Image gallery"
    if key.startswith(("seg menuselectorpage", "seg ultraplaypage", "seg resume ", "menuselectorpage",
                       "ultraplaypage", "resumepage", "tmpl splash", "tmpl loop")):
        return "Interactive menu"
    if playlist.duration > 90 * 45000:
        return ""
    if re.fullmatch(r"dub [a-z]{3}", key):
        return "Dub credits"
    if re.search(r"\blogo\b", key) and "black for logo" not in key:
        return "Distributor logo"
    if re.match(r"(?:seg )?(?:studio|audio comm|hdr disclaimer|3d warning|dutch age cert|german fsk|mpaa)\b", key):
        return "Playback notice"
    if re.match(r"(?:int )?(?:fbi|ipr|private use|interpol warning|vam disclaimer)\b", key):
        return "Copyright notice"
    return ""


def _binary(project, source, data, playlists, chapters, check):
    validated = {}
    layout = {}
    for name, title, seconds, count, typed, position in _project_records(data):
        if check:
            check()
        playlist = playlists.get(name)
        reason = ""
        if not playlist or not playlist.items:
            reason = "Missing playlist"
        else:
            items = playlist.items
            # Some authoring programs add one more copy of the final menu loop.
            if (count == len(items) - 1 and title in ("TMPL Main Menu", "SEG Loop") and
                    menu_background(playlist) and items[-1] == items[-2]):
                items = items[:-1]
            if count != len(items):
                reason = "Clip mismatch"
            elif abs(seconds - sum(p.end - p.start for p in items) / 45000) > .1:
                reason = "Duration mismatch"
            else:
                try:
                    reader, conflict, labels = _binary_tracks(data, position, typed, replace(playlist, items=items))
                except (ValueError, struct.error):
                    reason = "Unverified reference"
                else:
                    if conflict:
                        project.conflicts.append((name, source, "Track mismatch", conflict))
                    elif labels and re.fullmatch(r"FPL_MainFeature(?:_[a-z]{3})?", title):
                        layout[name] = labels
        role = "" if reason else _binary_role(title, playlist)
        if reason in ("Clip mismatch", "Duration mismatch"):
            project.conflicts.append((name, source, reason, title))
        if match := re.fullmatch(r"FPL_MainFeature(?:_([a-z]{3}|Narrative))?", title):
            if not reason or not playlists:
                project.branches.append((name, match[1] or ""))
        if not reason and re.fullmatch(r"FPL_MainFeature(?:_[a-z]{3})?", title):
            try:
                if name in chapters and _chapter_match(reader, position, typed, chapters[name]):
                    validated[name] = title
                elif name in chapters:
                    project.conflicts.append((name, source, "Chapter mismatch", title))
            except (ValueError, struct.error):
                pass
        project.resources.append(ResourceTitle(name, title, source, role, reason, ""))
        if len(project.resources) >= 4096:
            break
    if not any(r.source == source for r in project.resources):
        project.resources.extend(_binary_menu(source, data, playlists))
    return validated, layout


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
        if match := re.fullmatch(r"BUTTON_(\d{1,5})", key):
            index = int(match[1]) if remap == -1 else remap
            if index in buttons or not text:
                return []
            # A slash can introduce a second language drawn in a proprietary font.
            text = text.split("/", 1)[0].strip()
            if not text:
                return []
            buttons[index] = text
    return [buttons[i] for i in range(len(buttons))] if set(buttons) == set(range(len(buttons))) else []


def _onq_tracks(project, features, playlists, tables):
    """Use button ordinals only on a verified branch, then follow its physical PIDs."""
    tracks = {}
    for prefix, table in (("A", "tblAudio_res.qct"), ("PG", "tblSubtitles_res.qct")):
        buttons = _buttons(tables.get(table, {}))
        if not buttons:
            continue
        for name, record in features.items():
            langs = record.get("aud" if prefix == "A" else "sub", "").split(",")
            if len(langs) != len(buttons):
                # An extra forced subtitle can follow the entire visible menu.
                flags = record.get("forced_sub", "").split(",")
                if not (prefix == "PG" and len(flags) == len(langs) > len(buttons)
                        and all(v.isdecimal() and len(v) <= 5 and int(v) for v in flags[len(buttons):])):
                    continue
            mapped = {}
            for n, text in enumerate(buttons, 1):
                language = pycountry.languages.get(name=text.split()[0])
                if not language or language.alpha_3 != normalize_track_language(langs[n - 1]):
                    break
                slot = f"{prefix}{n}"
                if text.endswith(" Audio Descriptive Service"):
                    mapped[slot] = None
                else:
                    mapped[slot] = TrackName(text, "BD-J menu")
            else:
                for slot, label in mapped.items():
                    if label is None:
                        project.descriptions[name].add(slot)
                    else:
                        tracks[name, slot] = label

    def identity(playlist, slot):
        items = []
        for item in playlist.items:
            track = next((t for t in item.tracks if t.slot == slot and t.subpath is None), None)
            if not track:
                return None
            items.append((track.sources, item.stc, item.angle_stcs, item.start, item.end, track.pid, track.stream))
        return tuple(items)

    verified = defaultdict(set)
    for (name, slot), label in tracks.items():
        key = identity(playlists[name], slot)
        if key:
            verified[key].add(label)
    for name in features:
        playlist = playlists[name]
        for track in playlist.items[0].tracks:
            labels = verified.get(identity(playlist, track.slot))
            if labels and len(labels) == 1:
                project.add_track(name, track.slot, next(iter(labels)))


def _xml_metadata(project, files, playlists, chapters, tables):
    records = playlist_resources(files, playlists)
    roots = {r.source.split("/")[0].removesuffix(".jar") for r, _ in records
             if r.source.lower().endswith("/playlists.xml")}
    tables = tables.get(roots.pop(), {}) if len(roots) == 1 else {}
    features = {}
    moments = _buttons(tables.get("tblMoments_res.qct", {}))
    buttons = _buttons(tables.get("tblMain_res.qct", {}))
    warnings = {key.replace("_", " ").casefold() for key in tables.get("playlist_warns_res.qct", {})}
    for entry, attrs in records:
        name, text = entry.name, entry.text
        if entry.reason:
            if entry.reason in ("Duration mismatch", "Clip mismatch", "Angle mismatch", "Track mismatch"):
                detail = text
                if entry.reason == "Duration mismatch":
                    time = attrs.get("duration") or attrs.get("duration_ms", "") + " ms"
                    detail += f" · {time} → {playlists[name].duration / 45000:.3f} s"
                project.conflicts.append((name, entry.source, entry.reason, detail))
            count = attrs.get("chapters", "")
            if (name in chapters and entry.source.lower().endswith("/disc.xml")
                    and count.isdecimal() and len(count) <= 5):
                actual = len(_entry_times(chapters[name]))
                if actual != int(count):
                    project.conflicts.append((name, entry.source, "Chapter mismatch", f"{text} · {count} → {actual}"))
        elif entry.source.lower().endswith("/playlists.xml"):
            playlist = playlists[name]
            chapter = chapters.get(name)
            if re.fullmatch(r"Feature(?:_[A-Z])?", text):
                if text != "Feature":
                    entry = replace(entry, role="Alternate feature version", caption="")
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
            elif (match := re.fullmatch(r"MT_(\d{1,3})_([a-zA-Z0-9]+)_[A-Z]", text)):
                index = int(match[1])
                if (0 < index < len(moments) and moments[0].casefold() == "play all"
                        and match[2].casefold() in moments[index].replace(" ", "").casefold()):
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
    if features:
        _onq_tracks(project, features, playlists, tables)
        project.credits.extend(text for key, (text, _) in tables.get("tblCastCrew_res.qct", {}).items()
                               if key.startswith("BUTTON_") and text)


def _window(item):
    return item.clip, item.stc, item.start, item.end, item.angles, item.angle_stcs


def _segments(project, playlists):
    """Verify SEG references against feature and menu PlayItems, not just a filename."""
    features, positions, menus = set(), set(), set()
    for entry in project.resources:
        if entry.reason or entry.name not in playlists:
            continue
        for number, item in enumerate(playlists[entry.name].items, 1):
            if entry.role in ("Main feature", "Alternate feature version"):
                features.add(_window(item))
                positions.add((number, item.clip, item.stc, item.angles, item.angle_stcs, item.end - item.start))
            elif entry.role == "Top menu":
                menus.add(_window(item))
    for index, entry in enumerate(project.resources):
        if entry.reason or entry.role or entry.name not in playlists:
            continue
        items = playlists[entry.name].items
        if entry.text in ("SEG Intro", "SEG Loop") and items and all(_window(it) in menus for it in items):
            project.resources[index] = replace(entry, role="Interactive menu")
        elif len(items) == 1 and (match := re.match(r"SEG[ _](?:Feature|FPL)_([0-9]{1,5})(?:_|$)", entry.text)):
            # A re-authored feature can use a different clock origin. Do not mark
            # its segment as an identical timeline or hide existing clock errors.
            item = items[0]
            identity = int(match[1]), item.clip, item.stc, item.angles, item.angle_stcs
            if _window(item) in features or any(
                    (*identity, item.end - item.start + delta) in positions for delta in (0, -1, 1)):
                project.resources[index] = replace(entry, role="Main feature segment")


def read_project(bdmv, objects, playlists, chapters, ocr, check):
    from .bdj_artwork import project_artwork

    project = MenuProject()
    folder = bdmv / "JAR"
    files = dict(project_files(folder, objects, check))
    tables = defaultdict(dict)
    for path, data in files.items():
        if (match := re.fullmatch(r"(\d{5})\.jar/(?:eng|common)/([\w]+\.qct)", path)) and len(data) <= 65535:
            try:
                tables[match[1]][match[2]] = _qct(data)
            except (ValueError, struct.error):
                continue
    _xml_metadata(project, files, playlists, chapters, tables)
    for source, data in files.items():
        if source.endswith("/bluray_project.bin"):
            validated, layout = _binary(project, source, data, playlists, chapters, check)
            for name, labels in layout.items():
                for slot, value in labels.items():
                    if match := re.fullmatch(r"([a-z]{3})_(SDH|DUB|TXT_FOR|ADES)_?", value):
                        lang = pycountry.languages.get(alpha_3=match[1])
                        track = next((t for t in playlists[name].items[0].tracks if t.slot == slot), None)
                        if not lang or not track or match[1] != normalize_track_language(track.stream.language):
                            continue
                        if slot.startswith("A") and match[2] == "ADES":
                            project.descriptions[name].add(slot)
                        elif slot.startswith("PG") and match[2] != "ADES":
                            suffix = {"SDH": "SDH", "DUB": "Dub", "TXT_FOR": "Forced"}[match[2]]
                            project.add_track(name, slot, TrackName(f"{lang.name} {suffix}", "BD-J menu"))
            project_artwork(project, folder, files, source, validated, layout, playlists, chapters, ocr, check)
        elif source.endswith("/thumbnails_tm.txt"):
            project_artwork(project, folder, files, source, {}, {}, playlists, chapters, ocr, check)
    _segments(project, playlists)
    return project
