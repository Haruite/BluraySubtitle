"""Associate printed track labels with the owning playlist's logical STN slots."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
import os
from pathlib import Path
import re
import struct
from unicodedata import normalize

from src.core.media_language import normalize_track_language
from src.core.media_naming import technical_fields
from .hdmv import PSR
from .menu_ocr import caption_preview, numbered_preview, track_button_page
from .menu_text import (
    _button_strip, _read_strip, button_lines, button_preview, chapter_button_text, menu_vocabulary, recheck_caption,
    switch_caption, text_rows,
)
from .structures import STNTable


def slot_id(row):
    """Never use a displayed PID or a combined editor row number as identity."""
    from .disc import STN_GROUPS
    bucket = row.get("_mpls_bucket")
    if bucket not in STNTable.stream_names:
        return ""
    group = STN_GROUPS[STNTable.stream_names.index(bucket)]
    return f"{group}{int(row['_mpls_slot_index']) + 1}"


def playlist_key(path):
    return os.path.normcase(os.path.abspath(path))


@dataclass(frozen=True)
class TrackName:
    text: str
    evidence: str
    confidence: float | None = None
    preview: str = field(default="", repr=False)
    uncertain: bool = False
    episodes: tuple[int, ...] = ()
    options: tuple["TrackName", ...] = field(default=(), repr=False)

    def accepted(self, threshold):
        return not self.uncertain and (self.confidence is None or self.confidence >= threshold)


@dataclass(frozen=True)
class OutputTrackName:
    """Only accepted text and applicable playlist intervals cross the worker boundary."""
    text: str
    windows: tuple[tuple[int, int], ...] = ()
    manual: bool = False
    role: str = ""
    details: dict = field(default_factory=dict, compare=False, repr=False)

    def for_range(self, start, end):
        if self.windows and not any(begin < end and start < after for begin, after in self.windows):
            return ""
        return self.text


def accepted_track_name(label, role, titles, chapter, threshold, formats):
    """Keep verified menu text separate from role names supplied by the application."""
    purpose = role.label if role else ""
    trusted = label and label.accepted(threshold)
    if trusted and (label.evidence == "Commentary playlist button" or commentary(label.text)):
        purpose = "Audio commentary"
    role_text = formats.label(purpose) if purpose in ("Audio description", "Audio commentary") else ""
    if not trusted:
        return OutputTrackName("", role=role_text) if role_text else None
    windows = ()
    if label.episodes:
        matches = [t for t in titles if t.start and t.episode in label.episodes and t.can_name(threshold)]
        if Counter(t.episode for t in matches) != Counter(label.episodes):
            return None
        windows = tuple(chapter.timeline.chapter_range(t.start, t.end) for t in matches)
    text = label.text
    if label.evidence == "Audio description playlist" and not label.preview:
        text = formats.label("Audio description")
        role_text = text
    return OutputTrackName(text, windows, role=role_text)


def capture_parameters(names, path, streams):
    """Retain only stream facts that the muxer's freshly resolved STN slots do not contain."""
    for stream in streams:
        details = {key: stream[key] for key in ("pix_fmt", "bits_per_raw_sample", "bits_per_sample", "width",
                   "height", "color_transfer", "side_data_list", "avg_frame_rate", "r_frame_rate", "profile",
                   "channels", "sample_rate", "channel_layout") if stream.get(key)}
        if not details:
            continue
        slots = names.setdefault(playlist_key(path), {})
        key = slot_id(stream) or str(stream["index"])
        slots[key] = replace(slots.get(key, OutputTrackName("")), details=details)


def formatted_track_name(row, path, language, name, formats, *, window=None, parameters=None):
    """Use the provider slot and effective output language in both preview and mux planning."""
    if name and name.manual:
        return name.text
    kind = row.get("codec_type") or row.get("type")
    if kind == "subtitles":
        kind = "subtitle"
    if kind not in ("video", "audio", "subtitle") or row.get("_mpls_bucket") == "DVStreamEntries":
        return ""
    title = role = ""
    if name:
        title = name.for_range(*window) if window else name.text
        if title or not name.windows:
            role = name.role
    logical = slot_id(row)
    index = int(row.get("_mpls_slot_index", 0) if logical else row.get("index") or 0) + 1
    source = Path(path)
    pid = row.get("pid")
    fields = formats.media.track(kind, parameters or technical_fields(row))
    return formats.track_name(kind, title=title, role=role, slot=logical, index=index,
                              language=language or "und", **fields,
                              pid=f"{int(pid):04x}" if pid is not None else "",
                              mpls=source.stem if source.suffix.lower() == ".mpls" else "")


def commentary(text):
    pattern = menu_vocabulary().get("track_commentary")
    return bool(pattern and re.search(pattern, normalize("NFKC", text), re.I))


def episode_commentary_switch(pages, vm, top, initial, pairs, playlists):
    """Follow both states of a commentary switch through the same episode buttons."""
    episodes = {name: regular.episode for name, regular, _ in pairs}
    panels = {}
    for page in pages:
        headings = [line for line in page.get("lines", ()) if line.score >= .92 and commentary(line.text)]
        if len(headings) != 1:
            continue
        buttons = [b for g in page["bogs"] for b in g["buttons"] if b["commands"] and b.get("size")]
        jumps = [b for b in buttons if b.get("destination")]
        if len(jumps) == len(episodes) and {b["destination"][0] for b in jumps} == episodes.keys():
            panels[page["id"]] = page, headings[0], buttons, jumps
    states = {}
    for page, heading, buttons, _ in panels.values():
        for button in buttons:
            other = panels.get(button.get("page_link"))
            if not other or other[0] is page:
                continue
            target, label, _, jumps = other
            if normalize("NFKC", label.text) != normalize("NFKC", heading.text):
                continue
            # The inactive state can be faint. Read the same rectangle in both states.
            words = {line.text.strip().upper() for panel in (page, target)
                     for line in button_lines(button, panel["lines"]) if line.score >= .92}
            if words not in ({"ON"}, {"OFF"}):
                continue
            state = words.pop()
            if state in states:
                return ()
            switch = vm.trace(button["commands"], title=0, initial=initial, page=page["id"],
                              button=button["id"], stop=top)
            if switch.uncertain or switch.plays or switch.registers.get(PSR + 11) != target["id"]:
                return ()
            slots = set()
            for jump in jumps:
                route = vm.trace(jump["commands"], title=0, initial=switch.registers,
                                 page=target["id"], button=jump["id"], stop=top)
                name = jump["destination"][0]
                if route.uncertain or len(route.plays) != 1 or route.plays[0].playlist != name:
                    return ()
                slot = f"A{route.plays[0].audio}"
                if not any(t.slot == slot and t.subpath is None for t in playlists[name].items[0].tracks):
                    return ()
                slots.add(slot)
            if len(slots) != 1:
                return ()
            states[state] = (page["id"], target["id"]), slots.pop(), label
    if "ON" not in states or "OFF" not in states:
        return ()
    link, slot, heading = states["ON"]
    back, original, _ = states["OFF"]
    if link != back[::-1] or slot == original:
        return ()
    label = TrackName(heading.text, "Commentary switch", round(heading.score * 100, 2), caption_preview([heading]))
    # The play-all list also carries the audio dramas. Scope the name to the matched episodes.
    main = pairs[0][1].playlist
    return (tuple((name, slot, label) for name in episodes)
            + ((main, slot, replace(label, episodes=tuple(episodes.values()))),))


def _language(text):
    # Prefer a specific Asian language to an incidental word such as "English" in a bilingual label.
    for lang, pattern in menu_vocabulary().get("track_languages", {}).items():
        if re.search(pattern, text, re.I):
            return lang
    return ""


def audio_choice_heading(page, pair, program, ocr):
    """Use a shared heading only when both language choices match their actual audio slots."""
    if not ocr or not ocr.enabled or not page.get("source"):
        return
    left, right = sorted(pair, key=lambda b: b["x"])
    x, y = left["x"], left["y"]
    w, h = left["size"]
    end = right["x"] + right["size"][0]
    if abs(x + w - right["x"]) > 4 or abs(h - right["size"][1]) > 4:
        return
    streams = {t.slot: normalize_track_language(t.stream.language) for t in program.items[0].tracks}
    labels = [l for l in page.get("lines", ()) if l.score >= .92 and x - 4 <= l.left and l.right <= end + 4
              and -4 <= y - l.bottom <= h and any(c.isalpha() for c in l.text)]
    if len(labels) != 1 or any(b["commands"] and button_lines(b, labels) for g in page["bogs"] for b in g["buttons"]):
        return
    languages = set()
    for b in pair:
        line = _read_strip(ocr, [_button_strip(b, page["source"])])
        if not line or line.score < .92 or not (language := _language(line.text)):
            return
        if streams.get(f'A{b["play_audio"]}') != language:
            return
        languages.add(language)
    if len(languages) == 2:
        heading, = labels
        return heading.text, "", heading.score, caption_preview(labels)


def _set_stream(button):
    """Prefer immediate assignments, then a verified register-based stream choice."""
    targets = set()
    hidden = False
    for op, arg, _ in struct.iter_unpack(">III", button["commands"]):
        if op not in (0x51800001, 0x51c00001):
            continue
        if arg & 0x80000000 and (n := (arg >> 16) & 0xfff):
            targets.add(f"A{n}")
        if arg & 0xc000 == 0xc000 and (n := arg & 0xfff):
            targets.add(f"PG{n}")
        if arg & 0xc000 == 0x8000:
            hidden = True
    slot = button.get("slot", "")
    has_audio = any(t.startswith("A") for t in targets)
    if slot.startswith("A") and (len(targets) != 1 or not has_audio):
        return slot
    # The off state can restore a forced-only track. Its caption names
    # the subtitle being turned off, not the restored one.
    if hidden and not has_audio:
        return ""
    return next(iter(targets)) if len(targets) == 1 else slot if not targets else ""


def _subtitle_switches(pages):
    """Resolve subtitle buttons that reapply the page's current audio stream."""
    choices = defaultdict(list)
    for page in pages:
        for group in page["bogs"]:
            for b in group["buttons"]:
                if not b.get("size") or b.get("destination"):
                    continue
                operands = [arg for op, arg, _ in struct.iter_unpack(">III", b["commands"])
                            if op in (0x51800001, 0x51c00001) and arg & 0x80008000 == 0x80008000]
                if len(operands) != 1:
                    continue
                arg, = operands
                key = (page.get("ig_clip"), page.get("ig_language"), b["id"], b["x"], b["y"], b["size"])
                choices[key].append((b, page["id"], (arg >> 16) & 0xfff, arg & 0x4fff))
    switches = {}
    for states in choices.values():
        # The same control on parallel pages changes only the audio operand.
        # Its fixed subtitle operand names PG when on, and no track when off.
        if len({page for _, page, _, _ in states}) < 2 or len({a for _, _, a, _ in states}) < 2:
            continue
        subtitles = {pg for _, _, _, pg in states}
        if len(subtitles) == 1:
            pg, = subtitles
            slot = f"PG{pg & 0xfff}" if pg & 0x4000 and pg & 0xfff else ""
            switches.update((id(b), slot) for b, _, _, _ in states)
    return switches


def _audio_row_labels(page):
    """Split a shared language caption only at verified audio buttons."""
    rows = defaultdict(list)
    for group in page["bogs"]:
        for button in group["buttons"]:
            if button.get("audio_row"):
                rows[button["y"], button["size"][1]].append(button)
    labels = defaultdict(list)
    for (y, height), buttons in rows.items():
        buttons.sort(key=lambda b: b["x"])
        for line in page.get("lines", ()):
            if line.score < .92 or not y <= (line.top + line.bottom) / 2 < y + height:
                continue
            cells = [b for b in buttons if min(line.right, b["x"] + b["size"][0]) - max(line.left, b["x"]) > height / 3]
            # A wide leading button can extend under the row heading.
            if cells == [buttons[0]] and line.right < buttons[0]["x"] + buttons[0]["size"][0] - height:
                continue
            words = [word.strip() for word in line.text.split("/") if word.strip()]
            if len(cells) != len(words) or any(not word.isalpha() for word in words):
                continue
            for b, word in zip(cells, words):
                strip = replace(line, left=max(line.left, b["x"]), right=min(line.right, b["x"] + b["size"][0]))
                labels[id(b)].append(TrackName(word, "Menu stream command", round(line.score * 100, 2),
                                               caption_preview([strip])))
    return {key: v[0] for key, v in labels.items() if len(v) == 1}


def _commentary_rows(pages, ocr):
    """Confirm a shared commentary label across the two states of a stream switch."""
    pairs = defaultdict(list)
    for page in pages:
        for group in page["bogs"]:
            for b in group["buttons"]:
                if not b.get("size") or (slot := _set_stream(b)) not in ("A1", "A2"):
                    continue
                boxes = button_lines(b, page.get("lines", ()))
                if len(boxes) == 1 and commentary(boxes[0].text):
                    pairs[page.get("ig_clip"), page.get("menu_item"), b["x"], b["size"]].append((b, slot, boxes[0]))
    labels = {}
    for rows in pairs.values():
        if ({s for _, s, _ in rows} != {"A1", "A2"} or len({b["y"] for b, _, _ in rows}) != 2
                or len({(b["y"], slot) for b, slot, _ in rows}) != 2):
            continue
        captions = {}
        for button, slot, line in rows:
            if line.text and line.text[0].isalpha() and (reading := switch_caption(line, ocr)):
                title, state = reading
                if commentary(title.text) and state == ("ON" if slot == "A2" else "OFF"):
                    captions[slot] = title
        if len(captions) == 2 and captions["A1"].text == captions["A2"].text:
            title = captions["A2"]
            for button, slot, _ in rows:
                labels[id(button)] = title if slot == "A2" else None
    return labels


def menu_track_buttons(pages, ocr):
    """Read only buttons whose destination is a stream, without changing navigation choices."""
    vocabulary = menu_vocabulary()
    switches = _subtitle_switches(pages)
    inline = _commentary_rows(pages, ocr)
    # A two-state audio switch can display the same heading on both
    # pages. The shared label describes the control, not the two tracks.
    toggles = {}
    for page in pages:
        for group in page["bogs"]:
            for b in group["buttons"]:
                target = b.get("page_link")
                if target is None or target == page["id"] or not b.get("size"):
                    continue
                slot = _set_stream(b)
                if slot not in ("A1", "A2"):
                    continue
                boxes = button_lines(b, page.get("lines", ()))
                if len(boxes) == 1 and not _language(boxes[0].text):
                    key = (page.get("ig_clip"), page.get("menu_item"), b["x"], b["y"], b["size"], boxes[0].text)
                    toggles[page["id"], target, key, slot] = b
    shared = {id(b) for (source, target, key, slot), b in toggles.items()
              if (target, source, key, "A2" if slot == "A1" else "A1") in toggles}
    seen = set()
    for page in pages:
        if not page.get("source"):
            continue
        lines = page.get("lines", ())
        row_labels = _audio_row_labels(page)
        headings = [line for line in lines if commentary(line.text)]
        for group in page["bogs"]:
            choices = []
            slots = defaultdict(set)
            for button in group["buttons"]:
                if not button.get("size"):
                    continue
                slot = switches[id(button)] if id(button) in switches else _set_stream(button)
                if not slot:
                    continue
                rect = button["x"], button["y"], *button["size"]
                slots[rect].add(slot)
                choices.append((button, slot, rect))
            panels = {id(b): track_button_page(b, page, ocr) for b, _, rect in choices if len(slots[rect]) > 1}
            for button, slot, rect in choices:
                key = page.get("menu_item"), page["id"], rect, slot, bytes(button["commands"])
                if key in seen:
                    continue
                seen.add(key)
                # Several states of one choice can add a check mark. Only
                # distinct stream numbers need their own layer at the same position.
                panel = panels.get(id(button), page)
                boxes = button_lines(button, panel.get("lines", ()))
                if button.get("audio_row"):
                    if id(button) in row_labels:
                        yield button, slot, row_labels[id(button)]
                    continue
                if id(button) in inline:
                    if line := inline[id(button)]:
                        yield button, slot, TrackName(line.text, "Commentary switch", round(line.score * 100, 2),
                                                      caption_preview([line]))
                    continue
                if id(button) in shared and len(boxes) == 1:
                    if slot == "A2":
                        line, = boxes
                        height = line.bottom - line.top
                        if not commentary(line.text) and button["y"] + button["size"][1] - line.bottom >= height:
                            # A missing second line can contain the actual
                            # commentary label above the ON/OFF indicators.
                            band = replace(line, top=line.bottom - height // 5, bottom=line.bottom + height * 3 // 5,
                                           left=line.left - height // 8, right=button["x"] + button["size"][0] - height // 5)
                            if line := _read_strip(ocr, [band]):
                                line = recheck_caption(line, ocr)
                        if line and line.score >= .92 and commentary(line.text):
                            yield button, slot, TrackName(line.text, "Commentary switch", round(line.score * 100, 2),
                                                          caption_preview([line]))
                    continue
                # An ON/OFF pair can share a single graphic. The heading, not the switch, is the name.
                if (slot == "A2" and len(headings) == 1 and
                        {b.text.upper() for b in boxes} in ({"ON"}, {"ON", "OFF"}) and
                        any(_set_stream(b) == "A1" for g in page["bogs"] for b in g["buttons"])):
                    heading = headings[0]
                    numbers = [b for b in lines if re.fullmatch(vocabulary.get("episode", ""), b.text, re.I)
                               and b.score >= .92 and b.right <= button["x"] and
                               abs(b.top - button["y"]) <= b.bottom - b.top]
                    episode = re.findall(r"\d+", numbers[0].text) if len(numbers) == 1 else []
                    if len(episode) == 1:
                        text = f"{numbers[0].text} {heading.text}"
                        preview = numbered_preview(None, numbers[0], heading)
                        score = min(numbers[0].score, heading.score)
                    else:
                        text, score, preview = heading.text, heading.score, caption_preview([heading])
                    yield button, slot, TrackName(text, "Commentary switch", round(score * 100, 2),
                                                  preview, episodes=tuple(map(int, episode)))
                    continue
                # A toggle can underline the current format while its command
                # selects the other one. Keep both crops until the owning
                # playlist's stream table identifies the target.
                if (len(slots[rect]) == len(boxes) == 2 and all(s.startswith("A") for s in slots[rect])
                        and all(b.score >= .92 and re.search(vocabulary.get("track_audio_label", r"(?!)"), b.text, re.I)
                                and not commentary(b.text) for b in boxes)):
                    left, right = sorted(boxes, key=lambda b: b.left)
                    if left.right < right.left and left.top <= (right.top + right.bottom) / 2 < left.bottom:
                        options = tuple(TrackName(b.text, "Menu stream command", round(b.score * 100, 2),
                                                  caption_preview([b])) for b in (left, right))
                        yield button, slot, TrackName("", "Menu stream command", preview=caption_preview(boxes),
                                                      uncertain=True, options=options)
                        continue
                result = chapter_button_text(button, panel, ocr)
                text, score, preview = result or ("", 0, "")
                if text and len(boxes) == 1 and text == boxes[0].text:
                    line = recheck_caption(boxes[0], ocr)
                    text, score = line.text, max(score, line.score)
                text = re.sub(r"^(?:[\u25cb\u3007\u25ef\u2022]|[Oo]\s+)\s*", "", " ".join(text.split()))
                # Identical credits on both states of a commentary switch
                # name the commentary, even when the switch restores A1.
                if slot == "A1" and commentary(text) and len(slots[rect]) == 2:
                    for peer, target, area in choices:
                        if area != rect or target == slot or not target.startswith("A"):
                            continue
                        words = button_lines(peer, panels[id(peer)].get("lines", ()))
                        if any(commentary(line.text) for line in words) and all(
                                line.text.strip() in text for line in words):
                            text = ""
                            break
                    if not text:
                        continue
                state = text.split()[-1] if slot == "A1" and commentary(text) else text
                if state and re.fullmatch(vocabulary.get("track_none", ""), state, re.I):
                    continue
                if not text or not (commentary(text) or _language(text) or
                                    re.search(vocabulary.get("track_audio_label", r"(?!)"), text, re.I)):
                    # A verified stream choice still supplies its original caption
                    # when the lettering uses a script the OCR model cannot read.
                    if button.get("playback_slot") and (image := button_preview(button, panel)):
                        yield button, slot, TrackName("", "Menu stream command", preview=image, uncertain=True)
                    continue
                episodes = ()
                if commentary(text):
                    # An isolated final stroke or circled digit can be outside the detector box.
                    rows = list(text_rows(boxes))
                    if rows and len(rows) > 1:
                        first = rows[0]
                        pad = min(first[0].bottom - first[0].top,
                                  button["x"] + button["size"][0] - first[-1].right)
                        line = _read_strip(ocr, first, right_pad=max(0, pad))
                        if line and line.score >= .92 and line.text.startswith(first[0].text):
                            if len(first) == 1 or line.text.endswith(first[-1].text):
                                boxes = [line, *(b for row in rows[1:] for b in row)]
                                text = " ".join(b.text for b in boxes)
                                score = min(b.score for b in boxes)
                                preview = caption_preview(boxes)
                    match = re.search(r"\((#\d+(?:\s*,\s*#\d+)*)\)", normalize("NFKC", text))
                    if match:
                        episodes = tuple(map(int, re.findall(r"\d+", match[1])))
                yield button, slot, TrackName(text, "Menu stream command", round(score * 100, 2), preview,
                                              episodes=episodes)


def _menu_spelling(text, coding):
    """Recover a printed format suffix only when the playback codec supports it."""
    formats = {
        0x81: ("Dolby Digital", "Dolby Audio"),
        0x83: ("Dolby TrueHD", "Dolby Atmos", "Dolby Audio"),
        0x84: ("Dolby Digital Plus", "Dolby Atmos", "Dolby Audio"),
        0x85: ("DTS-HD",),
        0x86: ("DTS-HD Master Audio", "DTS-HD"),
    }
    best = .86
    result = text
    for name in formats.get(coding, ()):
        expected = re.sub("[^a-z]", "", name.lower())
        for word in re.finditer(r"(?:(?<![a-zA-Z0-9])|(?<=\d\.\d))[a-zA-Z]+", text):
            tail = text[word.start():]
            if any(c.isdecimal() for c in tail):
                continue
            letters = re.sub("[^a-z]", "", tail.lower())
            if letters == expected and " " in tail and " " in name:
                return text
            score = SequenceMatcher(None, letters, expected).ratio()
            if score > best:
                best = score
                prefix = text[:word.start()]
                if prefix and (prefix[-1].isdecimal() or not prefix[-1].isascii() and prefix[-1].isalpha()):
                    prefix += " "
                result = prefix + (name.upper() if tail.isupper() else name)
    return result


def _compatible(text, stream):
    """A reauthored menu may still contain the old studio's language or codec labels."""
    text = normalize("NFKC", text)
    lang = _language(text)
    actual = normalize_track_language(stream.language)
    if lang and actual not in ("", "und", lang):
        # A song's language need not be the language of the dialogue.
        # Keep any separate audio language and all technical checks.
        song = menu_vocabulary().get("track_song")
        if stream.coding in (0x90, 0x92) or not song:
            return False
        language = menu_vocabulary()["track_languages"][lang]
        spoken = re.sub(rf"(?:{language})\s*(?:{song})|(?:{song})\s*(?:{language})", " ", text, flags=re.I)
        if _language(spoken) not in ("", actual):
            return False
    if stream.coding in (0x90, 0x92):
        return True
    if re.search(r"\b(?:L?PCM|LINEAR PCM)\b", text, re.I) and stream.coding != 0x80:
        return False
    if re.search(r"\bdts", text, re.I) and stream.coding not in (0x82, 0x85, 0x86):
        return False
    if re.search(r"\batmos\b", text, re.I) and stream.coding not in (0x83, 0x84):
        return False
    if re.search(r"dolby", text, re.I) and stream.coding not in (0x81, 0x83, 0x84):
        return False
    if stream.audio_format == 3 and re.search(r"[57]\.1", text):
        return False
    if stream.audio_format == 6 and "2.0" in text:
        return False
    return True


def _combine(values, language):
    # Multiple states of a button can repeat a caption. Disagreement is a hint only.
    best = max(values, key=lambda v: (not v.uncertain, v.confidence if v.confidence is not None else 100))
    if len({normalize("NFKC", v.text).casefold().replace(" ", "") for v in values}) > 1:
        # Localized menus can spell the same language differently. Require
        # bare names matching the stream. Chinese codes group distinct
        # spoken varieties, and qualifiers can distinguish track roles.
        pattern = menu_vocabulary().get("track_languages", {}).get(language)
        if (not pattern or language == "zho" or any(v.uncertain or not re.fullmatch(
                pattern, normalize("NFKC", v.text).strip(), re.I) for v in values)):
            return replace(best, uncertain=True)
    return best


def playlist_track_names(nav, playlists, mains, roles):
    """Scope global menu buttons to one feature. A separate commentary keeps its own provider."""
    result = defaultdict(dict)
    primary = [playlists[name] for name in mains if name in playlists and playlists[name].items]
    by_playlist = defaultdict(list)
    for target, slot, label in nav.track_buttons:
        if target in playlists:
            by_playlist[target].append((slot, label))
        elif not target and len(primary) == 1:
            by_playlist[primary[0].name].append((slot, label))
    for name, buttons in by_playlist.items():
        main = playlists[name]
        candidates = defaultdict(list)
        slots = defaultdict(Counter)
        for item in main.items:
            duration = max(1, item.end - item.start)
            for track in item.tracks:
                if track.subpath is None:
                    slots[track.slot][track.stream] += duration
        for slot, label in buttons:
            if slot not in slots:
                continue
            # One incorrect language tag in a seamless branch must not change an entire title.
            counts = slots[slot]
            stream, duration = counts.most_common(1)[0]
            if label.options:
                matches = {}
                for key, streams in slots.items():
                    if not key.startswith("A"):
                        continue
                    compatible = [option for option in label.options
                                  if all(_compatible(option.text, s) for s in streams)]
                    if len(compatible) == 1:
                        matches[key] = compatible[0]
                if (slot in matches and len(matches) == len(label.options)
                        and set(matches.values()) == set(label.options)):
                    label = matches[slot]
            if label.preview and label.evidence == "BD-J menu":
                label = replace(label, text=_menu_spelling(label.text, stream.coding))
            if duration * 2 <= sum(counts.values()) or not _compatible(label.text, stream):
                label = replace(label, uncertain=True)
            candidates[slot, stream].append(label)
        for (slot, stream), values in candidates.items():
            result[main.name][slot] = _combine(values, normalize_track_language(stream.language))

    labels = dict(nav.menu_labels)
    for title in nav.menu_titles:
        if title.start or title.playlist not in playlists:
            continue
        name = title.playlist
        if not (commentary(title.heading) or labels.get(name) == "Audio commentary"):
            continue
        audio = {t.slot for item in playlists[name].items for t in item.tracks if t.slot.startswith("A")}
        if not title.heading:
            continue
        if name not in mains and audio == {"A1"}:
            result[name]["A1"] = TrackName(title.heading, "Commentary playlist button", title.confidence_percent,
                                           title.preview, not title.usable and title.confidence_percent is None)
        elif (name in mains and len(audio) > 1 and
              not any(commentary(v.text) for v in result[name].values())):
            # A director commentary shortcut can still select a dubbing track after reauthoring.
            # An unlabelled remaining track is worth reviewing, never an automatic assignment.
            missing = audio - result[name].keys()
            if len(missing) == 1:
                result[name][missing.pop()] = TrackName(title.heading, "Unconfirmed commentary shortcut",
                                                       title.confidence_percent, title.preview, True)

    for name, audio in roles.items():
        for slot, role in audio.items():
            if role.label == "Audio description":
                result[name].setdefault(slot, TrackName("Audio description", "Audio description playlist"))
            elif role.label == "Likely audio commentary":
                title = next((t for t in nav.menu_titles if t.playlist == name and not t.start and t.preview), None)
                result[name].setdefault(slot, TrackName(title.heading if title and title.heading else role.label,
                                                        "Matching episode with alternate audio",
                                                        title.confidence_percent if title else None,
                                                        title.preview if title else "", uncertain=True))
    return dict(result)
