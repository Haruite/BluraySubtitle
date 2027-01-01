"""Content-based defaults. Explicit choices remain in the GUI and captured request."""
from dataclasses import replace
from itertools import chain
from pathlib import Path
import re
from unicodedata import normalize

from src.core.disc_options import AUDIO_FORMATS, SUBTITLE_FORMATS, DiscSelection
from src.core.media_language import normalize_track_language
from .chapter import PTS_HZ, scene_starts
from .menu_text import content_label, menu_vocabulary
from .project_resources import menu_background
from .mpls import selectable_track
from .track_names import commentary, slot_id


def _button_groups(buttons, playlists, extras):
    """Propose play-all groups for verification against the actual media."""
    pages = {}
    links = set()
    following = []
    for action in buttons:
        page = action.playlist, action.source_item, action.page
        play = action.play
        if play and action.following:
            following.append((page, play.playlist, action.following))
        if play and play.mark is None and play.item is None:
            pages.setdefault(page, []).append((action.button, play.playlist))
        elif not play and action.target_page is not None and action.target_page != action.page:
            links.add((page, (action.playlist, action.source_item, action.target_page)))
    for entries in pages.values():
        yield None, [name for _, name in entries]
        # A mixed page can offer unrelated extras beside a play-all. The
        # presentation order of buttons need not match their authored IDs.
        by_id = dict(entries)
        if not extras or any(by_id[number] != name for number, name in entries):
            continue
        for button, name in by_id.items():
            if name not in extras or name not in playlists:
                continue
            count = len(playlists[name].items)
            if not 2 <= count < len(by_id):
                continue
            parts = [by_id.get(button + i) for i in range(1, count + 1)]
            if not all(n in extras and n in playlists and len(playlists[n].items) == 1 for n in parts):
                continue
            timeline = extras[name].timeline
            if {item.start for item in timeline.items}.issubset(timeline.marks):
                yield None, [name, *parts]
    # An extras list can continue on a second page. Require navigation in
    # both directions and verify the full program against both button rows.
    for a, b in links:
        if a in pages and b in pages and (b, a) in links:
            yield None, [name for _, name in chain(pages[a], pages[b])]
    # An unlisted reel reached after the feature must reproduce the other
    # buttons on that page, in order, with their original tracks.
    for page, feature, reel in following:
        yield reel, (reel, *(name for _, name in pages.get(page, ()) if name != feature))


def compilation_parts(groups, playlists, buttons=(), edge_cards=None, *, extras=None):
    """Match a menu play-all to its ordered buttons, including songs split within a clip."""
    # A pop-up IG track can be absent on the play-all tail.
    def media(item):
        return replace(item, tracks=tuple(t for t in item.tracks if not t.slot.startswith("IG")))

    matches = {}
    listed = ((None, group) for group in groups)
    for reel, group in chain(listed, _button_groups(buttons, playlists, extras)):
        if len(group) < 3 or len(set(group)) != len(group) or not all(n in playlists for n in group):
            continue
        whole = reel or max(group, key=lambda name: playlists[name].duration)
        parts = [name for name in group if name != whole]
        if any(not playlists[n].items or playlists[n].subpaths != playlists[whole].subpaths for n in group):
            continue
        # Individual entries may each end on the same short silent video
        # while Play All includes it only once. Compare the programs without it.
        items = playlists[whole].items
        tail = items[-1]
        card = (edge_cards or {}).get(tail.clip)
        shared_tail = (0 < tail.end - tail.start <= 2 * 45000 and not tail.still and not tail.angles
                       and items.count(tail) == 1
                       and (not any(t.slot.startswith("A") for t in tail.tracks)
                            or card and card.label == "Black screen")
                       and all(len(playlists[n].items) > 1 and media(playlists[n].items[-1]) == media(tail)
                               for n in parts))
        queue = iter(item for name in parts for item in (
            playlists[name].items[:-1] if shared_tail else playlists[name].items))
        piece = next(queue)
        for index, item in enumerate(items[:-1] if shared_tail else items):
            # A verified closing card may occur only on the compilation.
            if (piece is None and index == len(items) - 1 and card and card.omit and not item.angles and not item.still
                    and not any(t.slot.startswith(("PG", "SPG")) for t in item.tracks)):
                continue
            position = item.start
            while piece and piece.clip == item.clip and piece.stc == item.stc and piece.tracks == item.tracks:
                # Authoring can omit a couple of frames between adjacent song buttons.
                if (piece.angles or item.angles or piece.still or item.still or piece.end <= piece.start
                        or piece.start < position or piece.start - position > (0 if position == item.start else 4500)):
                    break
                position = piece.end
                piece = next(queue, None)
                if position >= item.end:
                    break
            if position != item.end:
                break
        else:
            if piece is None:
                matches[whole] = 'compilation'
                if not reel:
                    for name in parts:
                        matches.setdefault(name, 'part')
    return matches


def separate_programs(main, groups, chapters, tracks):
    """Prefer the independently playable program when the menu also offers a mixed-rate play-all."""
    if len(main) != 1:
        return None
    whole = Path(main[0]).stem
    audio = [s for s in tracks.get(main[0], ()) if s['codec_type'] == 'audio']
    if len(audio) != 1 or audio[0].get('_mpls_incompatible_fields') != ('SampleRate',):
        return None
    items = chapters[whole].in_out_time
    if len(items) < 2:
        return None
    # Require a shared menu, matching first source and a separate exact suffix.
    # The first program may have an independent ending or a short publisher card.
    matches = set()
    for group in groups:
        if whole not in group:
            continue
        candidates = [name for name in group if name != whole and name in chapters
                      and any(s['codec_type'] == 'audio' and s.get('_mpls_append_compatible')
                              for s in tracks.get(chapters[name].file_path, ()))]
        for last in candidates:
            suffix = chapters[last].in_out_time
            if not suffix or len(suffix) >= len(items) or items[-len(suffix):] != suffix:
                continue
            prefix = items[:-len(suffix)]
            for first in candidates:
                other = chapters[first].in_out_time
                if first == last or not other or other[0][:2] != prefix[0][:2]:
                    continue
                seconds = sum(stop - start for _, start, stop in prefix) / 45000
                if (seconds > 60 and chapters[last].get_total_time() > 60
                        and abs(chapters[first].get_total_time() - seconds) <= 30
                        and min(prefix[0][2], other[0][2]) - prefix[0][1] >= seconds * 45000 * .9):
                    matches.add((first, last))
    if len(matches) == 1:
        first, last = matches.pop()
        return whole, first, last
    return None


def _picture_versions(name, info, chapters):
    """Match independently encoded SDR and HDR choices on the same UHD menu page."""
    flags = info.presentations.get(name, ())
    if "UHD" not in flags or name not in chapters or name not in info.quality:
        return
    pages = {}
    for button in info.buttons:
        play = button.play
        if play and play.mark is None and play.item is None:
            page = button.playlist, button.source_item, button.page
            pages.setdefault(page, set()).add(play.playlist)
    hdr = {"HDR10", "HDR10+", "DV"}
    base = chapters[name]
    scenes = scene_starts(base)
    if len(scenes) < 3 or len(base.timeline.items) != 1:
        return
    for choices in pages.values():
        if name not in choices or len(choices) != 2:
            continue
        other, = choices - {name}
        picture = info.presentations.get(other, ())
        if ("UHD" not in picture or hdr.isdisjoint(flags) == hdr.isdisjoint(picture)
                or info.quality.get(other) != info.quality[name] or other not in chapters):
            continue
        alternate = chapters[other]
        if (len(alternate.timeline.items) == 1 and scene_starts(alternate) == scenes
                and abs(alternate.timeline.duration - base.timeline.duration) <= PTS_HZ):
            yield other


def movie_programs(main, navigation, chapters, tracks):
    separated = separate_programs(main, navigation.groups, chapters, tracks)
    labels = dict(navigation.menu_labels)
    if separated:
        combined, first, second = separated
        labels[combined] = 'Combined program'
        labels.setdefault(second, 'Separate program')
        main = [chapters[first].file_path]
    elif len(main) == 1:
        for name in _picture_versions(Path(main[0]).stem, navigation.info, chapters):
            labels.setdefault(name, 'Alternate feature version')
    return main, replace(navigation, menu_labels=tuple(labels.items()))


def series_programs(main, navigation, chapters, playlists, tracks):
    """Prefer authored individual programs when a play-all cannot be cut at its joins."""
    names = tuple(Path(path).stem for path in main)
    if len(names) == 1 and names[0] in playlists:
        name, = names
        combined = playlists[name]
        timeline = chapters[name].timeline
        # A chapter may start inside the next episode. Never move that mark
        # or use it to cut a piece off one episode and append it to another.
        marks = set(timeline.marks)
        if not combined.pip and any(item.start not in marks for item in timeline.items[1:]):
            # Use real chapter destinations even if the menu lettering is unreadable.
            targets = {a.play.playlist for a in navigation.info.buttons if a.play and a.play.mark}
            links = {}
            for target in targets:
                part = playlists.get(target)
                if (target in chapters and part and len(part.items) == 1 and not part.pip
                        and part.hdr == combined.hdr and part.subpaths == combined.subpaths):
                    links.setdefault(replace(part.items[0], connection=0), []).append(target)
            choices = [links.get(replace(item, connection=0), ()) for item in combined.items]
            order = tuple(c[0] for c in choices if len(c) == 1)
            if len(set(order)) == len(choices):
                labels = dict(navigation.menu_labels)
                labels[name] = 'Combined program'
                return [chapters[n].file_path for n in order], replace(
                    navigation, sequences=navigation.sequences + (order,), menu_labels=tuple(labels.items()))
    if len(names) < 2 or names not in navigation.sequences or len(set(names)) != len(names):
        return main, navigation
    for path in main:
        audio = [s for s in tracks.get(path, ()) if s['codec_type'] == 'audio']
        if not audio or not all('StreamCodingType' in s.get('_mpls_incompatible_fields', ()) for s in audio):
            return main, navigation

    def key(name, index):
        part = playlists[name].items[index]
        # A pop-up menu may belong only to the combined playlist.
        streams = tuple(t for t in part.tracks if not t.slot.startswith('IG'))
        return replace(part, tracks=streams), tuple(chapters[name].mark_info.get(index, ())), playlists[name].hdr

    independent = {}
    for name, pl in playlists.items():
        if len(pl.items) != 1 or name not in chapters or pl.subpaths or pl.pip:
            continue
        audio = [s for s in tracks.get(chapters[name].file_path, ()) if s['codec_type'] == 'audio']
        if audio and all(s.get('_mpls_append_compatible') for s in audio):
            independent.setdefault(key(name, 0), []).append(name)

    labels = dict(navigation.menu_labels)
    episodes = []
    tails = []
    for name in names:
        pl = playlists.get(name)
        if (not pl or name not in chapters or len(pl.items) != 2 or pl.pip or any(kind != 3 for kind, _ in pl.subpaths)
                or any(item.angles or item.still for item in pl.items)):
            return main, navigation
        first, last = pl.items
        if first.end - first.start < 600 * 45000 or not 0 < last.end - last.start <= 120 * 45000:
            return main, navigation
        head, tail = (independent.get(key(name, index), ()) for index in (0, 1))
        if len(head) != 1 or len(tail) != 1 or head[0] in episodes or tail[0] in tails:
            return main, navigation
        episodes.append(head[0])
        tails.append(tail[0])
        labels[name] = 'Combined program'
        labels.setdefault(tail[0], 'Separate program')
    # Keep the actual menu chain for inspection and its exact order for the replacement programs.
    links = dict(zip(names, episodes))
    named = {t.playlist for t in navigation.menu_titles}
    titles = tuple(replace(t, playlist=links[t.playlist]) for t in navigation.menu_titles
                   if t.playlist in links and not t.start and links[t.playlist] not in named)
    return [chapters[n].file_path for n in episodes], replace(
        navigation, menu_labels=tuple(labels.items()), menu_titles=navigation.menu_titles + titles,
        sequences=navigation.sequences + (tuple(episodes),))


def annotate_tracks(rows, roles, names, content):
    """Keep the menu evidence separate from language tags and editable output names."""
    for row in rows:
        slot = slot_id(row)
        if label := names.get(slot):
            row['_menu_name'] = label
        if role := roles.get(slot):
            row['_audio_role'] = role.label
        elif content == 'Audio commentary' and slot.startswith('A'):
            row['_audio_role'] = content


def _purpose(row, threshold):
    role = row.get('_audio_role')
    if role in ('Audio commentary', 'Likely audio commentary'):
        return 'commentary'
    if role == 'Audio description':
        return 'description'
    if row.get('_mpls_bucket', '').startswith('Secondary'):
        return 'secondary'
    label = row.get('_menu_name')
    text = normalize('NFKC', label.text) if label and label.accepted(threshold) else ''
    if text and commentary(text):
        return 'commentary'
    patterns = menu_vocabulary()
    for key in (('description',) if row['codec_type'] == 'audio' else ('forced', 'sdh')):
        if text and re.search(patterns.get('role_' + key, r'(?!)'), text, re.I):
            return key
    return 'main'


def _number(value):
    # Optional FFprobe statistics can be absent or reported as N/A.
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _audio_specs(row):
    first = next((occ for occ in row.get('_mpls_occurrences', ()) if occ), {})
    channels = _number(row.get('channels')) or {1: 1, 3: 2, 6: 6, 12: 6}.get(first.get('AudioFormat'), 0)
    layout = 'unknown' if not channels else 'mono' if channels == 1 else 'stereo' if channels == 2 else 'surround'
    rate = _number(row.get('sample_rate')) or {1: 48000, 4: 96000, 5: 192000}.get(first.get('SampleRate'), 0)
    return layout, channels, rate


def audio_parameters(rows, streams, clip):
    """Associate measurements by physical PID, keeping the AC-3 core away from its TrueHD parent."""
    for row in rows:
        if row['codec_type'] != 'audio':
            continue
        pid = next((pid for name, pid in row.get('_mpls_m2ts_pid_pairs', ()) if name == clip), row.get('pid'))
        expected = row['codec_name']
        if expected in ('dts_hd', 'dts_hd_ma'):
            expected = 'dts'
        source = streams.get((pid, expected))
        if source:
            for key in ('channels', 'sample_rate', 'bits_per_raw_sample', 'profile', 'bit_rate'):
                if source.get(key):
                    row[key] = source[key]


def available_track_ids(streams) -> dict[str, list[str]]:
    """Keep EL IDs for extraction while identifying which videos require an encoder."""
    result = {'video': [], 'audio': [], 'subtitle': []}
    for stream in streams or ():
        if not selectable_track(stream):
            continue
        key = str(stream.get('index', '')).strip()
        kind = str(stream.get('codec_type') or '')
        if kind == 'subtitles':
            kind = 'subtitle'
        if key and kind in ('video', 'audio', 'subtitle'):
            result[kind].append(key)
            if stream.get('_mpls_bucket') == 'DVStreamEntries' or 'dv_base_pid' in stream:
                result.setdefault('enhancement', []).append(key)
    return result


def select_tracks(rows, options: DiscSelection, threshold):
    """Filter before comparing specs. Return the original provider/slot IDs in source order."""
    allowed = {'audio': set(options.audio_languages), 'subtitle': set(options.subtitle_languages)}
    candidates = []
    for row in rows:
        kind = row.get('codec_type')
        if kind == 'subtitles':
            kind = 'subtitle'
        if kind not in allowed or not selectable_track(row) or row.get('_sp_excluded'):
            continue
        if not getattr(options, kind + '_enabled'):
            continue
        tags = row.get('tags') or {}
        lang = normalize_track_language(row.get('language') or row.get('lang') or tags.get('language'))
        role = _purpose(row, threshold)
        candidates.append((row, kind, lang, role))
    if options.primary_audio_language:
        # MPLS rows may be sorted by PID, which need not follow the authored stream order.
        primary = min((item for item in candidates if item[1] == 'audio' and item[3] == 'main'),
                      key=lambda item: (bool(item[0].get('_whole_main_alternate_track')),
                                        item[0].get('_mpls_slot_index', 0)), default=None)
        if primary:
            allowed['audio'].add(primary[2])
    selected = {'audio': [], 'subtitle': []}
    winners = {}
    for row, kind, lang, role in candidates:
        if not getattr(options, 'all_' + kind + '_languages') and lang not in allowed[kind]:
            continue
        if role not in getattr(options, kind + '_roles'):
            continue
        codec = row.get('codec_name', '')
        if codec == 'lpcm':
            codec = 'pcm_bluray'
        if codec == 'dts':
            profile = row.get('profile') or ''
            if 'DTS-HD MA' in profile:
                codec = 'dts_hd_ma'
            elif 'DTS-HD H' in profile:
                codec = 'dts_hd'
        formats = AUDIO_FORMATS if kind == 'audio' else SUBTITLE_FORMATS
        if codec not in formats:
            codec = 'other'
        if codec not in getattr(options, kind + '_formats'):
            continue
        if kind == 'audio':
            layout, channels, rate = _audio_specs(row)
            if layout not in options.audio_layouts:
                continue
            lossless = codec in ('pcm_bluray', 'dts_hd_ma', 'truehd')
            immersive = any(tag in (row.get('profile') or '') for tag in ('Atmos', 'DTS:X'))
            rank = (role == 'main', lossless, immersive, channels, _number(row.get('bits_per_raw_sample')),
                    rate, _number(row.get('bit_rate')), -tuple(AUDIO_FORMATS).index(codec))
        else:
            rank = (role == 'main', role == 'sdh', codec == 'pgs')
        value = str(row['index'])
        if getattr(options, 'best_' + kind):
            key = kind, lang
            if key in winners and winners[key][0] >= rank:
                continue
            winners[key] = rank, value
        else:
            selected[kind].append(value)
    if winners:
        for row, kind, lang, _ in candidates:
            winner = winners.get((kind, lang))
            if winner and winner[1] == str(row['index']):
                selected[kind].append(winner[1])
    return selected['audio'], selected['subtitle']


def covered_tracks(main, extra, options, attached):
    """A PID can change between clips or be reused for another track in a different clip."""
    relations = {pair for row in main for pair in row.get('_mpls_m2ts_pid_pairs', ())}
    seen = {(row['codec_type'], normalize_track_language(row.get('language'))) for row in main}
    redundant_language = False
    for row in extra:
        pairs = row.get('_mpls_m2ts_pid_pairs')
        if not pairs:
            return ''
        if relations.issuperset(pairs):
            continue
        kind = row['codec_type']
        if (attached and getattr(options, 'best_' + kind, False)
                and (kind, normalize_track_language(row.get('language'))) in seen):
            redundant_language = True
            continue
        return ''
    if redundant_language:
        return 'The main output already includes this language.'
    return 'Its timeline and selected tracks are already covered by a main output.'


_BONUS_LABELS = {
    'Clean opening': 'opening', 'Clean ending': 'ending', 'Recap': 'recap',
    'Promotional video': 'trailer', 'Music video': 'music', 'Script gallery': 'gallery', 'Image gallery': 'gallery',
    'Interactive menu': 'interactive', 'OVA': 'episode', 'Audio commentary': 'commentary',
    'Alternate menu version': 'variant', 'Separate program': 'program',
    'Copyright notice': 'notice', 'Playback notice': 'notice', 'Distributor logo': 'notice',
    'Dub credits': 'credits', 'Test patterns': 'test', 'Black screen': 'black', 'First play': 'startup',
    'Bonus title card': 'part', 'Bonus source clip': 'part',
    'Main feature segment': 'feature_segment', 'Alternate feature version': 'feature_version',
    'Interviews and behind the scenes': 'featurette'
}


def _title_category(titles, threshold):
    """A distinctive label can classify a clip without approving its OCR filename."""
    patterns = menu_vocabulary().get('bonus_categories', {})
    fallback = ''
    for title in titles:
        if not title.heading:
            continue
        trusted = title.can_name(threshold)
        if not trusted and (title.confidence_percent or 0) < 80:
            continue
        text = normalize('NFKC', title.heading)
        label = content_label([text])
        if label in _BONUS_LABELS and (trusted or label in (
                'Clean opening', 'Clean ending', 'Promotional video', 'Recap', 'Music video')):
            return _BONUS_LABELS[label]
        if trusted and commentary(text):
            return 'commentary'
        for key, pattern in patterns.items():
            if (trusted or key in ('opening', 'ending', 'trailer', 'featurette')) and re.search(pattern, text, re.I):
                return key
        if trusted:
            fallback = 'episode' if title.episode else fallback or 'named'
    return fallback


def short_first_play(name, seconds, first_play):
    """Include a nominal minute of material played at 24000/1001 or 30000/1001 fps."""
    return name in first_play and 0 < seconds <= 60 * 1001 / 1000


def bonus_category(note, content, special, kind, *, variant, segment, startup, threshold):
    """Use authored navigation before OCR. A duration alone does not prove a clip is an OP or ED."""
    if variant:
        return 'variant'
    if segment:
        return 'segment'
    if kind == 'igs_menu':
        return 'igs'
    if content and content.omit:
        return {'Black screen': 'black', 'First play': 'startup', 'Test patterns': 'test'}.get(content.label, 'notice')
    if note:
        if note.menu:
            # Do not export hours of repeated background video for a BD-J menu by default.
            if note.playlist and menu_background(note.playlist):
                return 'loop'
            # A still canvas with its own timed IG/audio subpaths is an interactive menu.
            if (note.playlist and all(item.still for item in note.playlist.items)
                    and any(kind == 2 for kind, _ in note.playlist.subpaths)):
                return 'interactive'
            return 'menu'
        if note.content == 'Combined program' or note.group_kind == 'compilation':
            return 'compilation'
        if note.audio_description:
            return 'description'
        if any(r.label in ('Likely audio commentary', 'Audio commentary') for r in note.audio_roles.values()):
            return 'commentary'
        if special == 'multi_frame' and note.content == 'Interactive menu' and note.paged_stills:
            return 'gallery'
        if note.content in _BONUS_LABELS:
            return _BONUS_LABELS[note.content]
    # A button with only a preview is not a title for a looping background.
    if note and not any(t.heading for t in note.titles) and len(note.chapter.in_out_time) > 1:
        # A soundtrack can loop along with the background. Require a sustained
        # repetition of the same source ranges before excluding an audible clip.
        cycle = note.chapter.loop_clip_count()
        if cycle and len(note.chapter.in_out_time) >= 8 * cycle:
            return 'loop'
        if not cycle and note.playlist and "Repeated clips" in note.playlist.features:
            # Looping backgrounds can be followed by held menu images and a short black tail.
            windows = note.chapter.in_out_time
            if len(windows) >= 8 and note.chapter.get_total_time_no_repeat() * 8 <= note.chapter.get_total_time():
                return 'loop'
        if cycle == 1 and note.playlist and note.playlist.items and not any(
                t.slot.startswith('A') for t in note.playlist.items[0].tracks):
            return 'loop'
    if special:
        return 'gallery' if special == 'multi_frame' else 'still'
    if kind in ('audio_only', 'audio_with_subtitle', 'subtitle_only'):
        return 'subtitle' if kind == 'subtitle_only' else 'audio'
    if note:
        category = _title_category(note.titles, threshold)
        if category and category != 'named':
            return category
        if note.group_kind or category:
            return note.group_kind or category
    return 'startup' if startup else 'unknown'
