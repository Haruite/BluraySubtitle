"""Choose initial main playlists from navigation and distinct source intervals."""

import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from itertools import groupby
from pathlib import Path

from src.core import DEFAULT_APPROX_EPISODE_DURATION_SECONDS
from .chapter import Chapter, PTS_HZ, interleaved_programs, scene_starts, source_coverage, source_ranges
from .episodes import structural_starts
from .menu_text import menu_vocabulary
from .metadata import work_label
from .navigation import Navigation


@dataclass(frozen=True)
class PlaylistCandidate:
    path: str
    duration: float
    intervals: dict[tuple[str, int], list[tuple[int, int]]]
    unique_ticks: int
    score: float
    windows: tuple = field(default=(), repr=False)

    @property
    def name(self) -> str:
        return Path(self.path).stem

    @classmethod
    def from_chapter(cls, path: str, chapter: Chapter, playlist_size: int, stream_size: int):
        items = source_ranges(chapter)
        intervals, ticks = source_coverage(items)
        # Repeating the same PlayItem inflates both the mark table and the STN
        # byte count. Different windows in a shared clip still contribute.
        fraction = len(set(items)) / len(items) if items else 0
        marks = sum(map(len, chapter.mark_info.values())) * fraction
        score = ticks / 45000 * (1 + marks / 5) * playlist_size * fraction * stream_size
        return cls(path, chapter.get_total_time(), intervals, ticks, score, tuple(items) if fraction == 1 else ())

    def overlap(self, other) -> float:
        """Fraction of the shorter distinct timeline shared by both playlists."""
        shared = sum(
            max(0, min(end, stop) - max(start, begin))
            for clip, spans in self.intervals.items()
            for start, end in spans
            for begin, stop in other.intervals.get(clip, ())
        )
        return shared / min(self.unique_ticks, other.unique_ticks)

    def interleaved_cut(self, other):
        """Recognize long replacement scenes separated by identical PlayItems."""
        if len(self.windows) != len(other.windows) or not self.windows:
            return False
        shared = [left == right for left, right in zip(self.windows, other.windows)]
        # Several distinct anchors in the same positions distinguish a
        # branched edit from two programs sharing an opening and credits.
        return ((shared[0] or shared[-1]) and sum(shared) >= 3 and not all(shared)
                and all(a or b for a, b in zip(shared, shared[1:])))


def _short_edit(left: PlaylistCandidate, right: PlaylistCandidate, branches, languages, segments) -> bool:
    if languages.get(left.name) != languages.get(right.name) or not left.interleaved_cut(right):
        return False
    declared = left.name in branches and right.name in branches
    if abs(left.duration - right.duration) <= 1:
        # A cut can replace scenes at the same clock positions. Require
        # separately authored source segments for both sides of each edit.
        if not declared or left.windows[0] != right.windows[0] or left.windows[-1] != right.windows[-1]:
            return False
        edits = [(a, b) for a, b in zip(left.windows, right.windows) if a != b]
        return len(edits) >= 2 and all(a in segments and b in segments and a[1:] == b[1:] for a, b in edits)
    if declared:
        return True
    # A cut can add only a few seconds. Require separate edits between shared
    # anchors, all extending the same version. Localized inserts commonly
    # share the same clock, or differ only in the length of the credits.
    if left.windows[0] != right.windows[0]:
        return False
    differences = [(end - start) - (stop - begin)
                   for (_, start, end), (_, begin, stop) in zip(left.windows, right.windows)]
    # Credits can be encoded separately for both cuts. A nearly equal tail
    # can corroborate an edit but cannot count as a replaced interior scene.
    if left.windows[-1] != right.windows[-1] and abs(differences[-1]) > 45000:
        return False
    return (sum(abs(delta) > 45000 for delta in differences[1:-1]) >= 2
            and (min(differences) >= 0 or max(differences) <= 0))


@dataclass(frozen=True)
class PlaylistRanking:
    candidates: tuple[PlaylistCandidate, ...] = ()
    menu_targets: frozenset[str] = frozenset()
    initial: str = ""
    primary: str = ""
    localized: str = ""
    menu_minimum: float = 0


def _complete_cut(primary, ranked, issues, chapters):
    """Resolve competing clip orders only when one cut covers the repeated missing end mark."""
    endings = Counter()
    invalid = set()
    for issue in issues:
        fields = issue.details
        if "markPts" not in fields or issue.playlist not in chapters:
            continue
        invalid.add(issue.playlist)
        chapter = chapters[issue.playlist]
        if (fields["playItem"] == len(chapter.in_out_time) - 1
                and fields["mark"] == len(chapter.raw_marks) - 1 and chapter.raw_marks[-1][0] == 1
                and fields["markPts"] > fields["playlistOut"]):
            key = fields["clip"], chapter.stc_ids[-1], fields["markPts"]
            endings[key] += 1
    if not any(count > 1 for count in endings.values()):
        return primary
    matches = []
    for candidate in ranked:
        if (candidate.name in invalid
                or not .9 * candidate.unique_ticks <= primary.unique_ticks < candidate.unique_ticks):
            continue
        chapter = chapters.get(candidate.name)
        if not chapter or not chapter.raw_marks or not chapter.in_out_time:
            continue
        kind, index, stamp = chapter.raw_marks[-1]
        clip, _, end = chapter.in_out_time[-1]
        if (kind == 1 and index == len(chapter.in_out_time) - 1 and 0 < end - stamp <= 2 * 45000
                and endings[clip, chapter.stc_ids[-1], stamp * 2] > 1 and candidate.overlap(primary) >= .9):
            matches.append(candidate)
    return matches[0] if len(matches) == 1 else primary


def _scene_index(navigation, name, chapter, program=None):
    """Match scene previews and HDMV jumps to visible chapters, ignoring a terminal stop."""
    starts = scene_starts(chapter)
    if len(starts) < 3:
        return False
    indexed = {t.start for t in navigation.chapter_titles if t.playlist == name and t.preview}
    for action in navigation.info.buttons:
        play = action.play
        if (play and play.playlist == name and play.mark is not None
                and 0 <= play.mark < len(chapter.mark_chapters)):
            index = chapter.mark_chapters[play.mark]
            if index is not None:
                indexed.add(index + 1)
    if indexed.issuperset(range(1, len(starts) + 1)):
        return True
    # A richer presentation may append unindexed notices. Require the complete
    # source program and all its scene jumps, allowing one tick on the MPLS clock.
    if program is None:
        return False
    original = scene_starts(program)
    count = len(original)
    return (3 <= count < len(starts) and starts[count] == program.timeline.duration
            and indexed.issuperset(range(1, count + 1))
            and source_ranges(chapter)[:len(program.in_out_time)] == source_ranges(program)
            and all(abs(a - b) <= 2 for a, b in zip(starts, original)))


def _uninterrupted_cut(primary, ranked, navigation, chapters):
    """Match a first-play program split by short inserts in an alternate edition."""
    # A broadcast cut can interleave bumpers both inside and between
    # episodes. Require full menu coverage of the clean cut, identical
    # presentation quality and the same ordered source clocks.
    if navigation.first_play and not _scene_index(navigation, primary.name, chapters[primary.name]):
        clean = next((c for c in ranked if c.name == navigation.first_play[-1]), None)
        if (clean and clean.name in chapters and clean.windows and len(primary.windows) >= len(clean.windows) + 2
                and navigation.info.quality.get(clean.name) == navigation.info.quality.get(primary.name)
                and _scene_index(navigation, clean.name, chapters[clean.name])):
            clips = {clip for clip, _, _ in clean.windows}
            joined = []
            inserts = 0
            for clip, start, end in primary.windows:
                if clip not in clips and 0 < end - start <= 30 * 45000:
                    inserts += 1
                elif joined and joined[-1][0] == clip and joined[-1][2] == start:
                    joined[-1] = clip, joined[-1][1], end
                else:
                    joined.append((clip, start, end))
            # The clean edition can keep a brief hold at the end of each
            # episode in place of the transition to the inserted clip.
            if (inserts >= 2 and len(joined) == len(clean.windows)
                    and sum(end - start >= 600 * 45000 for _, start, end in joined) >= 2
                    and all(a[:2] == b[:2] and 0 <= b[2] - a[2] <= 2 * 45000
                            for a, b in zip(joined, clean.windows))):
                return clean
    segments = primary.windows[::2]
    inserts = primary.windows[1::2]
    if (len(inserts) < 2 or len(segments) != len(inserts) + 1
            or any(end - start > 180 * 45000 for _, start, end in inserts)
            or any(end - start < 600 * 45000 for _, start, end in segments)
            or any(a[0] != b[0] or a[2] != b[1] for a, b in zip(segments, segments[1:]))
            or any(clip == segments[0][0] for clip, _, _ in inserts)):
        return primary
    siblings = {name for group in navigation.groups if primary.name in group for name in group}
    if not any(c.name in siblings and c.windows == inserts for c in ranked):
        return primary
    matches = []
    for c in ranked:
        if (c.name not in navigation.first_play or c.name not in chapters
                or (c.name,) not in navigation.groups or not c.windows
                or len(c.windows) > 2 or len(c.windows) == 2 and c.windows[1][2] - c.windows[1][1] > 30 * 45000
                or navigation.info.quality.get(c.name) != navigation.info.quality.get(primary.name)):
            continue
        # Removing the inserts must join the entire source. Some editions
        # add the same short hold at every chapter boundary and at the end.
        clip, start, end = c.windows[0]
        offset = end - segments[-1][2]
        if (clip, start) != segments[0][:2] or not 0 <= offset <= 2 * 45000:
            continue
        marks = chapters[c.name].mark_info.get(0, ())
        if all(point + offset in marks for _, point, _ in segments[1:]):
            matches.append(c)
    return matches[0] if len(matches) == 1 else primary


def _single_pass(primary, ranked, navigation, chapters):
    """Match the first-play cut when another menu edition repeats entire episodes."""
    if primary.name in navigation.first_play or primary.name not in chapters:
        return primary
    if primary.windows:
        return _uninterrupted_cut(primary, ranked, navigation, chapters)
    extended = chapters[primary.name]
    if extended.angle_count != 1:
        return primary
    # Compare authored marks on the source clock, not the playback time
    # shifted by the repeat. A changed cut or chapter table is a different edit.
    def parts(chapter):
        return [(item, tuple(chapter.mark_info.get(i, ()))) for i, item in enumerate(source_ranges(chapter))]

    ordered = []
    for part in parts(extended):
        if ordered and part == ordered[-1] and part[0][2] - part[0][1] >= 600 * 45000 and len(part[1]) >= 3:
            continue
        ordered.append(part)
    if len(ordered) == len(extended.in_out_time):
        return primary
    quality = navigation.info.quality
    for candidate in ranked:
        if (candidate.windows and candidate.name in navigation.first_play and candidate.name in chapters
                and candidate.unique_ticks == primary.unique_ticks and chapters[candidate.name].angle_count == 1
                and quality.get(candidate.name) == quality.get(primary.name)
                and parts(chapters[candidate.name]) == ordered):
            return candidate
    return primary


def _interrupted_program(extended, program):
    """Match an uninterrupted sequence split by repeated inserts on another audio presentation."""
    parts = program.windows
    if parts and parts[-1][2] - parts[-1][1] <= 30 * 45000:
        parts = parts[:-1]
    if len(parts) < 2 or any(end - start < 600 * 45000 for _, start, end in parts):
        return False
    # Removing the inserts must reproduce each complete source interval
    # in order, without dropping, replacing or repeating a single frame.
    index = cuts = 0
    position = parts[0][1]
    for clip, start, end in extended.windows:
        if index == len(parts):
            return False
        source, first, last = parts[index]
        if clip != source:
            if clip in program.intervals or position == first:
                return False
            cuts += 1
            continue
        if start != position or not start < end <= last:
            return False
        position = end
        if end == last:
            if cuts < 2:
                return False
            index += 1
            cuts = 0
            if index < len(parts):
                position = parts[index][1]
    return index == len(parts)


def _menu_edition(primary, ranked, navigation):
    """Distinguish a menu's playback target from an overlapping alternate cut."""
    if not navigation.menu or primary.duration < 600 or navigation.groups or navigation.sequences:
        return ""
    quality = navigation.info.quality
    current = quality.get(primary.name)
    if not current:
        return ""
    choices = {}
    for action in navigation.info.buttons:
        play = action.play
        if (play and action.playlist == navigation.menu and play.item is None and play.mark is None
                and (not action.slot or action.slot.startswith("A"))):
            choices.setdefault(play.playlist, set()).add(action.slot)
    matches = []
    for c in ranked:
        if (c.name == primary.name or c.name not in choices or not (other := quality.get(c.name))
                or other < current or abs(primary.duration - c.duration) > primary.duration * .01
                or c.overlap(primary) < .9):
            continue
        # A switch can substitute a credited opening at identical times.
        # Only one edition has an actual Play command in the initial state.
        if (len(choices) == 1 and len(c.windows) == 1 and len(primary.windows) == 2
                and c.duration == primary.duration and primary.windows[1][0] == c.windows[0][0]
                and primary.windows[1][2] == c.windows[0][2] and primary.windows[0][2] == primary.windows[1][1]):
            matches.append(c.name)
        # Multiple explicit audio choices on a longer cut corroborate its
        # richer stream table, even when the shorter cut has more marks.
        elif (primary.name in choices and c.duration > primary.duration and other.surround and not current.surround
              and other.audio_tracks > current.audio_tracks and len(choices[c.name] - {""}) >= 2):
            matches.append(c.name)
    return matches[0] if len(matches) == 1 else ""


def _feature_over_extras(primary, ranked, navigation, chapters, menu_minimum):
    """A gallery or play-all can earn a full stream table and mark for every item."""
    info = navigation.info
    current = info.quality[primary.name]
    if (current.audio_tracks == 1 and not current.surround
            and "PID changes" in info.presentations.get(primary.name, ())):
        matches = [c for c in ranked if c.unique_ticks >= menu_minimum and (other := info.quality.get(c.name))
                   and other.surround and other.audio_tracks > current.audio_tracks and other >= current
                   and _interrupted_program(primary, c)]
        if len(matches) == 1:
            return matches[0]
    # A reel of excerpts inherits the film's stream quality and gets a
    # scoring boost from every cut. Check containment on the same clip clock.
    if (chapters and len(primary.windows) >= 3 and len(primary.intervals) == 1
            and primary.unique_ticks < menu_minimum):
        for candidate in ranked:
            other = info.quality.get(candidate.name)
            if (candidate.unique_ticks >= menu_minimum and len(candidate.windows) == 1
                    and other and other >= current and candidate.overlap(primary) == 1
                    and candidate.name in chapters and len(scene_starts(chapters[candidate.name])) >= 3):
                return candidate
    # A reel with one mark and one STN per short clip can outscore a
    # whole program. Look for an independent top-menu route, either with
    # complete scene jumps or with the reel on a separate linked page.
    if (chapters and len(primary.windows) >= 5 and primary.unique_ticks < menu_minimum
            and not navigation.feature and not navigation.sequences and not info.project.movies
            and primary.name not in navigation.first_play and primary.name in chapters
            and all(end - start <= 60 * 45000 for _, start, end in primary.windows)):
        reel = chapters[primary.name].timeline
        if tuple(item.start for item in reel.items) == tuple(reel.marks):
            actions = [a for a in info.buttons if a.playlist == navigation.menu and not a.slot]
            pages = {(a.source_item, a.page) for a in actions if a.play and a.play.playlist == primary.name}
            parents = {(a.source_item, a.page) for a in actions if a.target_page is not None
                       and (a.source_item, a.target_page) in pages}
            direct = {a.play.playlist for a in actions if a.play and a.play.mark in (None, 0)
                      and a.play.item in (None, 0)}
            linked = {a.play.playlist for a in actions if a.play and (a.source_item, a.page) in parents}
            features = [c for c in ranked if c.name in chapters and c.name in direct
                        and c.unique_ticks >= menu_minimum and c.duration >= 600 and not c.overlap(primary)
                        and len(scene_starts(chapters[c.name])) >= 3
                        and (_scene_index(navigation, c.name, chapters[c.name])
                             or len(c.windows) == 1 and c.name in linked and primary.name not in linked)]
            if len(features) == 1:
                return features[0]
    # A long collection of bonus clips can also carry lossless sound.
    # Require the startup target, a dedicated play button and all scene
    # jumps to identify the same higher-quality surround feature.
    if (chapters and not current.surround and len(primary.windows) >= 3
            and not navigation.sequences and not navigation.info.project.movies
            and not navigation.feature and primary.name not in navigation.first_play
            and primary.name in chapters and not _scene_index(navigation, primary.name, chapters[primary.name])):
        features = [c for c in ranked if c.name in chapters and c.name in navigation.first_play
                    and (c.name,) in navigation.groups and c.duration >= 3600
                    and (quality := info.quality.get(c.name)) and quality.lossless and quality.surround
                    and quality > current and _scene_index(navigation, c.name, chapters[c.name])]
        if len(features) == 1:
            return features[0]
    if current.lossless or current.surround:
        return primary
    chapter = chapters.get(primary.name) if chapters else None
    stills = "Still" in info.presentations.get(primary.name, ())
    indexed_items = (chapter and len(chapter.in_out_time) > 1
                     and {i.start for i in chapter.timeline.items}.issubset(chapter.timeline.marks))
    # A subtitled play-all can outrank the film on sheer STN and mark count.
    # Require each complete source interval to be independently playable.
    play_all = (indexed_items and len(primary.windows) >= 3 and primary.unique_ticks < menu_minimum
                and set(primary.windows) <= {c.windows[0] for c in ranked if len(c.windows) == 1})
    # A gallery can outrank both the film and a long making-of compilation.
    # Prefer a complete scene index over the first audible fallback.
    if chapters and primary.unique_ticks < menu_minimum:
        for candidate in ranked:
            other = info.quality.get(candidate.name)
            if (candidate.unique_ticks < menu_minimum or not other or not other.lossless
                    or not other.surround or other.height < 720 or candidate.name not in chapters
                    or "Still" in info.presentations.get(candidate.name, ())):
                continue
            if _scene_index(navigation, candidate.name, chapters[candidate.name]):
                return candidate
    for candidate in ranked:
        other = info.quality.get(candidate.name)
        if not other or not other.video or not other.audio or "Still" in info.presentations.get(candidate.name, ()):
            continue
        longer = candidate.unique_ticks >= menu_minimum and candidate.unique_ticks > primary.unique_ticks
        if longer and (not current.audio or stills):
            return candidate
        if (not other.lossless or other.height < 720
                or candidate.unique_ticks < max(30 * 60 * 45000, primary.unique_ticks / 2)):
            continue
        # Multiple long loops can inflate even a score weighted by the
        # distinct item count. Compare the actual source coverage instead.
        if (longer and not primary.windows and candidate.windows and other.surround
                and primary.unique_ticks * 8 <= primary.duration * 45000
                and primary.unique_ticks < menu_minimum and other > current):
            return candidate
        if 0 < current.height < 720:
            return candidate
        if (play_all and other.surround and other.height >= current.height and other.codec >= current.codec
                and candidate.unique_ticks >= max(menu_minimum, 2 * primary.unique_ticks)
                and candidate.name in chapters and len(scene_starts(chapters[candidate.name])) >= 3
                and not candidate.overlap(primary)):
            return candidate
        stronger_mix = (indexed_items and not current.subtitles and other.surround and other.subtitles
                        and longer and primary.unique_ticks < menu_minimum)
        if other.codec > current.codec and (candidate.unique_ticks >= 2 * primary.unique_ticks or stronger_mix):
            return candidate
    return primary


def _linked_program(navigation, ranked, chapters, target):
    """Match a Play shortcut to chapter marks on a page it opens."""
    pages = {}
    for action in navigation.info.buttons:
        if action.playlist == navigation.menu and not action.slot:
            pages.setdefault((action.source_item, action.page), []).append(action)
    confirmed = set()
    if navigation.random_menus:
        # Randomized versions of the same top menu can each expose one
        # complete chapter index plus a separate jump to the beginning.
        for program in ranked:
            if program.name not in chapters or program.duration < 600:
                continue
            count = len(scene_starts(chapters[program.name]))
            if count < 4:
                continue
            for menu in navigation.random_menus:
                marks = [a.play.mark for a in navigation.info.buttons if a.playlist == menu and not a.slot
                         and a.play and a.play.playlist == program.name]
                if marks.count(0) < 2 or not set(range(count)) <= set(marks):
                    break
            else:
                confirmed.add(program.name)
    for (item, _), controls in pages.items():
        linked = [a.play for b in controls if b.target_page is not None
                  for a in pages.get((item, b.target_page), ()) if a.play]
        if not linked:
            continue
        direct = {a.play.playlist for a in controls if a.play and a.play.item in (None, 0)
                  and a.play.mark in (None, 0) and (a.play.audio is None or (
                      # Explicitly selecting the only available audio slot
                      # is equivalent to leaving the default track in place.
                      a.play.audio == 1 and (quality := navigation.info.quality.get(a.play.playlist))
                      and quality.audio_tracks == 1))}
        if target.name in direct:
            continue
        for program in ranked:
            if program.name not in direct or program.name not in chapters:
                continue
            marks = {p.mark for p in linked if p.playlist == program.name and p.mark is not None}
            if 0 not in marks or len(marks) < 3:
                continue
            # A character index can give the same film a much denser mark
            # table. A longer extra on a sibling page needs a complete scene
            # index on the program before it can be displaced.
            if (program.windows and program.windows == target.windows
                    or program.duration >= 600 and any(p.playlist == target.name for p in linked)
                    and _scene_index(navigation, program.name, chapters[program.name])):
                confirmed.add(program.name)
    return confirmed.pop() if len(confirmed) == 1 else ""


def _slide_clips(info):
    """CLPI application types for timed and browsable main-path slide shows."""
    return {n for n, clip in info.clip_properties.items() if clip and clip.application in (2, 3)}


def _separate_extras(primary, ranked, navigation, chapters):
    """Recognize a combined menu option that interleaves two independently selectable programs."""
    # A Play All button may append all the extras. Prefer the
    # individual episodes if a complete numbered menu reproduces the
    # prefix exactly and the rest consists solely of separate shorts.
    if not navigation.feature and not navigation.sequences and len(primary.windows) >= 5:
        by_name = {c.name: c for c in ranked}
        for row in navigation.groups:
            names = tuple(n for n in row if n != primary.name)
            if not 3 <= len(names) <= len(primary.windows) - 2 or not all(n in by_name for n in names):
                continue
            items = [by_name[n] for n in names]
            if (not all(c.windows == (w,) for c, w in zip(items, primary.windows))
                    or min(c.duration for c in items) < 180 or max(c.duration for c in items) >= 600
                    or max(c.duration for c in items) > min(c.duration for c in items) * 1.1):
                continue
            tails = {c.windows[0] for c in ranked if len(c.windows) == 1 and c.duration < 120
                     and any(c.name in g and not set(names).intersection(g) for g in navigation.groups)}
            if not set(primary.windows[len(names):]) <= tails:
                continue
            captions = {t.playlist: t.text for t in navigation.menu_titles if not t.start and t.usable}
            labels = [re.fullmatch(r"([^\W\d_]+[:. ]+)(\d{1,4})\s*(\D.+)", captions.get(n, "")) for n in names]
            if (all(labels) and len({(m[1], int(m[2]) - i) for i, m in enumerate(labels)}) == 1
                    and len({m[3] for m in labels}) == len(names)):
                return items[0]
    group = navigation.episode_sequence(primary.name)
    if len(group) < 3 or len(primary.windows) < 4 or primary.name == navigation.feature:
        return primary
    parts = interleaved_programs(primary.windows, group, chapters)
    if not parts:
        return primary
    long, _ = parts
    matches = [c for c in ranked if c.name in group and c.windows == long and c.name in chapters
               and len(structural_starts(chapters[c.name].timeline)) == len(long)]
    return matches[0] if len(matches) == 1 else primary


def _programs_over_loops(ranked, chapters, quality):
    """Distinguish a reel of looping backgrounds from a complete series."""
    first = ranked[0]
    if first.windows or first.name not in chapters or not (current := quality.get(first.name)) or current.surround:
        return ranked
    items = source_ranges(chapters[first.name])
    loops = {item for item, run in groupby(items) if 0 < item[2] - item[1] <= 60 * 45000
             and sum(1 for _ in run) >= 3}
    if len(loops) < 2 or first.duration >= 60 * len(items):
        return ranked
    # Independent episode encodes can also have regional copies with
    # fewer tracks. Count each source only once when verifying the set.
    programs = [c for c in ranked if c.name in chapters and (other := quality.get(c.name))
                and other.surround and other.audio_tracks >= 2 and other.height >= current.height
                and len(scene_starts(chapters[c.name])) >= 3 and not c.overlap(first)]
    if not programs:
        return ranked
    best = programs[0]
    if best.unique_ticks > first.unique_ticks and len(structural_starts(chapters[best.name].timeline)) >= 3:
        return tuple(c for c in ranked if c.windows or c in programs)
    if len(best.windows) != 1 or not 600 <= best.duration <= 3600:
        return ranked
    episodes = [c for c in programs if len(c.windows) == 1 and abs(c.duration - best.duration) <= best.duration * .1]
    sources = {c.windows[0][0] for c in episodes}
    if (len(sources) >= 3 and len(sources) * min(c.unique_ticks for c in episodes) > first.unique_ticks
            and all(c.unique_ticks <= best.unique_ticks * 1.2 or not c.windows for c in ranked)):
        return tuple(episodes)
    return ranked


def _chaptered_series(group, navigation, ranked, chapters):
    """Confirm a Play All sequence against the episode grid and separate chaptered programs."""
    if len(group) < 3 or group not in navigation.groups:
        return False
    members = [c for c in ranked if c.name in group and len(c.windows) == 1 and c.name in chapters
               and len(scene_starts(chapters[c.name])) >= 3]
    return (len({c.windows[0][0] for c in members}) == len(group)
            and min(c.duration for c in members) >= 600
            and max(c.duration for c in members) <= 1.25 * min(c.duration for c in members))


def rank_playlists(candidates, navigation: Navigation, chapters=None) -> PlaylistRanking:
    """Retain the exact decisions used by both series and movie selection."""
    ranked = tuple(sorted((c for c in candidates if c.score > 0), key=lambda c: (-c.score, c.path)))
    if not ranked:
        return PlaylistRanking()
    # A complete episode index outweighs even a much longer bonus event.
    index = navigation.episode_index
    if index and any(c.name == index for c in ranked):
        return PlaylistRanking(ranked, frozenset({index}), index, index)
    # Timed and browsable slide shows can last hours and carry sound.
    # Use distinct source ranges so repeating a short slide cannot
    # outweigh a film. Never discard an explicit playback choice.
    slides = _slide_clips(navigation.info)
    if slides and not navigation.feature and not navigation.info.project.movies and not navigation.sequences:
        def motion(candidate):
            # One picture can accompany a full audio program.
            if not chapters or candidate.name not in chapters or len(chapters[candidate.name].timeline.marks) < 2:
                return True
            ticks = sum(end - start for (clip, _), spans in candidate.intervals.items()
                        if clip in slides for start, end in spans)
            return ticks * 2 <= candidate.unique_ticks

        programs = tuple(c for c in ranked if motion(c))
        if programs:
            ranked = programs
    if (chapters and not navigation.feature and not navigation.groups and not navigation.sequences
            and not navigation.info.project.movies and not navigation.info.project.episodes):
        ranked = _programs_over_loops(ranked, chapters, navigation.info.quality)
    # An extras page must not override a feature or a complete series playlist.
    menu_minimum = max(c.unique_ticks for c in ranked) * .75
    buttons = {name for group in navigation.sequences + navigation.groups for name in group}
    # A known chapter target can fall below the threshold on a disc with a long
    # bonus event. In that case fall back to scoring, not another menu's bonus button.
    if navigation.feature:
        name = navigation.feature
        buttons = {name}
        # A Play All for bonus material can outlast the entire feature.
        # Require the startup program, chapter controls and numbered
        # episodes to agree independently before lifting the duration floor.
        if chapters and name in chapters and name in navigation.first_play and (name,) in navigation.groups:
            clock = chapters[name].timeline
            titles = sorted((t for t in navigation.menu_titles if t.playlist == name and t.start),
                            key=lambda t: t.start)
            if (len(titles) >= 3 and all(t.episode and t.text and t.usable for t in titles)
                    and all(b.episode == a.episode + 1 and a.end == b.start for a, b in zip(titles, titles[1:]))
                    and titles[-1].end == len(clock.marks) + 1
                    and tuple(t.start for t in titles) == structural_starts(clock)
                    and _scene_index(navigation, name, chapters[name])):
                menu_minimum = 0
    elif navigation.info.project.movies:
        buttons = set(navigation.info.project.movies)
    elif chapters and not navigation.sequences:
        # Parallel audio editions can have different chapter numbering.
        # A shared episode index establishes the program, leaving the
        # normal score and track preferences to choose its presentation.
        indexes = {}
        for title in navigation.menu_titles:
            if title.start and title.episode and title.usable and title.playlist in buttons:
                indexes.setdefault(title.playlist, set()).add((title.episode, title.text))
        if len(indexes) == 2 and indexes.keys() <= chapters.keys():
            a, b = indexes
            if (len(indexes[a]) >= 2 and indexes[a] == indexes[b]
                    and source_ranges(chapters[a]) == source_ranges(chapters[b])):
                buttons = set(indexes)
    # A season finale can be shorter than a documentary on the same disc.
    # Only an authored episode sequence can bypass the menu duration floor.
    episodes = navigation.info.project.episodes
    verified = episodes if episodes in navigation.sequences else ()
    target = next((c for c in ranked if c.name in buttons
                   and (c.unique_ticks >= menu_minimum or c.name in verified)), None)
    # A long documentary can be the only qualifying group button. The
    # chapter grid may jump straight to marks, bypassing the group entirely.
    linked = ""
    if (target and chapters and not navigation.feature and not navigation.sequences
            and not navigation.info.project.movies and target.name in chapters
            and (current := navigation.info.quality.get(target.name))
            and not _scene_index(navigation, target.name, chapters[target.name])):
        indexed = [c for c in ranked if c.unique_ticks >= target.unique_ticks and c.name in chapters
                   and (quality := navigation.info.quality.get(c.name)) and quality > current
                   and quality.lossless and quality.surround and quality.height >= 720
                   and _scene_index(navigation, c.name, chapters[c.name], chapters[target.name])]
        linked = _linked_program(navigation, ranked, chapters, target)
        if linked:
            target = next(c for c in ranked if c.name == linked)
            buttons.add(linked)
        elif len(indexed) == 1:
            target, = indexed
            buttons.add(target.name)
    # A long event can be the only qualifying group button. Some top
    # menus play the series with a jump to mark zero outside that group.
    if (target and chapters and target.name not in navigation.first_play and not navigation.feature
            and not navigation.info.project.movies
            and target.name in chapters and not structural_starts(chapters[target.name].timeline)):
        direct = {a.play.playlist for a in navigation.info.buttons if a.playlist == navigation.menu
                  and not a.slot and a.play and a.play.mark == 0 and a.play.item in (None, 0)}
        programs = []
        for candidate in ranked:
            name = candidate.name
            startup = name in navigation.first_play and name in buttons and (name,) in navigation.groups
            if (not startup and name not in direct) or name not in chapters or candidate.overlap(target):
                continue
            clock = chapters[name].timeline
            starts = structural_starts(clock)
            entries = sorted((t for t in navigation.menu_titles if t.playlist == name and t.start),
                             key=lambda t: t.start)
            if (len(starts) < 3 or tuple(t.start for t in entries) != starts
                    or not all(t.episode and t.text for t in entries)
                    or not all(b.episode == a.episode + 1 for a, b in zip(entries, entries[1:]))):
                continue
            # Without startup evidence, require the numbered ranges to cover
            # the full chapter grid and the disc to expose each scene.
            if startup or (not navigation.sequences and entries[-1].end == len(clock.marks) + 1
                           and all(a.end == b.start for a, b in zip(entries, entries[1:]))
                           and _scene_index(navigation, name, chapters[name])
                           and not _scene_index(navigation, target.name, chapters[target.name])):
                programs.append(candidate)
        if len(programs) == 1:
            target, = programs
            buttons.add(target.name)
    primary = target or ranked[0]
    initial = primary.name
    # A long extra on the same menu can outscore the startup program.
    # Require an independent shortcut to every episode, matching the
    # complete source interval after any brief lead-in.
    if (chapters and navigation.sequences and not navigation.feature and not navigation.info.project.movies
            and primary.name not in navigation.first_play):
        for program in ranked:
            if (program.name not in navigation.first_play or program.name not in chapters
                    or len(program.windows) < 2 or not any(s[0] == program.name for s in navigation.sequences if s)
                    or primary.overlap(program) or min(b - a for _, a, b in program.windows) < 600 * 45000
                    or len(structural_starts(chapters[program.name].timeline)) != len(program.windows)):
                continue
            group = next((g for g in navigation.groups if program.name in g and primary.name in g), ())
            shortcuts = {c.windows[-1] for c in ranked if c.name in group and c.windows
                         and sum(b - a for _, a, b in c.windows[:-1]) <= 2 * 45000}
            if set(program.windows) <= shortcuts:
                primary = program
                break
    # A compilation of opening or ending credits can outscore a single
    # episode. Only prefer a uniquely corroborated series on another route.
    if (target and chapters and not navigation.feature and not navigation.info.project.movies
            and dict(navigation.menu_labels).get(target.name) in ("Clean opening", "Clean ending")):
        series = {group for group in navigation.sequences if target.name not in group
                  and _chaptered_series(group, navigation, ranked, chapters)}
        if len(series) == 1:
            group, = series
            primary = next(c for c in ranked if c.name in group)
    if chapters and not navigation.feature and not navigation.sequences and not navigation.info.project.movies:
        primary = _single_pass(primary, ranked, navigation, chapters)
    if chapters and not navigation.episode_index and not navigation.info.project.movies:
        primary = _separate_extras(primary, ranked, navigation, chapters)
    if not target and chapters and navigation.info.validation:
        primary = _complete_cut(primary, ranked, navigation.info.validation, chapters)
    preferred = ""
    quality = navigation.info.quality
    if primary.name in quality:
        if not target:
            linked = _menu_edition(primary, ranked, navigation)
            if linked:
                primary = next(c for c in ranked if c.name == linked)
            else:
                primary = _feature_over_extras(primary, ranked, navigation, chapters, menu_minimum)
        # Tiny differences in duration and table padding do not make a reduced STN better.
        language = navigation.info.preferences.menu
        localized = {name for name, lang in navigation.picture_languages if language and lang == language}
        if len(localized) > 1:
            localized &= {c.name for c in ranked if abs(c.duration - primary.duration) <= 1.0}
        # Localized picture branches can replace the entire credits sequence.
        preferred = next(iter(localized)) if len(localized) == 1 and navigation.feature == primary.name else ""
        # A PiP commentary can use a separately encoded copy of the film.
        # Compare scene clocks only for this case, keeping explicit menu choices.
        pip = {name for name, flags in navigation.info.presentations.items() if "PiP" in flags}
        scenes = ()
        if primary.name in pip and not target and chapters and primary.name in chapters:
            scenes = scene_starts(chapters[primary.name])
        related = [c for c in ranked if c.name in quality and abs(c.duration - primary.duration) <= 1.0
                   and abs(c.unique_ticks - primary.unique_ticks) <= 45000
                   and (c.overlap(primary) >= (.75 if c.name == preferred else .9)
                        or len(scenes) >= 3 and c.name not in pip and c.name in chapters
                        and scene_starts(chapters[c.name]) == scenes)]
        commentary = {name for name, label in navigation.menu_labels if label == "Audio commentary"}
        if related:
            primary = max(related, key=lambda c: (
                c.name == preferred, c.name == navigation.feature, c.name == linked,
                c.name != navigation.audio_description and c.name not in commentary and c.name != navigation.alternate,
                bool(chapters and c.name in chapters and len(scene_starts(chapters[c.name])) > 1),
                c.name not in pip or c.name in buttons, quality[c.name], c.name in buttons,
                "PG UO" not in navigation.info.presentations.get(c.name, ()), c.score))
    return PlaylistRanking(ranked, frozenset(buttons), initial, primary.name, preferred, menu_minimum)


def select_main_playlists(candidates: list[PlaylistCandidate], navigation: Navigation, movie_mode: bool,
                          episode_seconds: float, check_canceled=None) -> list[str]:
    ranking = rank_playlists(candidates, navigation)
    return _select(ranking, navigation, movie_mode, episode_seconds, check_canceled)


def _menu_movies(navigation, ranked):
    """Follow a film chooser through separate interactive menus to independent features."""
    if len(navigation.sequences) < 2 or not navigation.groups:
        return ()
    films = {c.name for c in ranked if c.unique_ticks >= 3600 * 45000}
    if len(films) < 2:
        return ()
    paths = {}
    for sequence in navigation.sequences:
        if not sequence:
            continue
        menus = navigation.menu_playlists.intersection(sequence)
        features = films.intersection(sequence)
        if len(menus) == len(features) == 1:
            menu, film = menus.pop(), features.pop()
            if sequence.index(menu) < sequence.index(film):
                paths.setdefault(sequence[0], set()).add((menu, film))
    for group in navigation.groups:
        if len(group) != len(films) or any(len(paths.get(name, ())) != 1 for name in group):
            continue
        routes = [next(iter(paths[name])) for name in group]
        if len({menu for menu, _ in routes}) == len(group) and {film for _, film in routes} == films:
            return tuple(film for _, film in routes)
    return ()


def _select(ranking, navigation, movie_mode, episode_seconds, check_canceled, chapters=None):
    ranked = ranking.candidates
    if not ranked:
        return []
    primary = next(c for c in ranked if c.name == ranking.primary)
    selected = [primary]
    if movie_mode:
        movies = navigation.info.project.movies or _menu_movies(navigation, ranked)
        if primary.name in movies:
            by_name = {c.name: c for c in ranked}
            programs = [by_name[name] for name in movies if name in by_name]
            if all(not c.overlap(other) for i, c in enumerate(programs) for other in programs[:i]):
                return [c.path for c in programs]
        # Some alternate cuts have independent encodes instead of shared
        # PlayItems. Only a verified BD-J feature table can establish that link.
        branches = {name for name, tag in navigation.info.project.branches if tag != "Narrative"}
        languages = dict(navigation.picture_languages)
        branches = {n for n in branches if languages.get(n) == languages.get(primary.name)}
        segments = {n for n, label in navigation.menu_labels if label == "Main feature segment"}
        sources = {c.windows[0] for c in ranked if c.name in segments and len(c.windows) == 1}
        for candidate in ranked:
            if check_canceled:
                check_canceled()
            if (candidate.name in segments
                    or min(candidate.duration, primary.duration) < max(candidate.duration, primary.duration) * 0.75):
                continue
            # A cut with fewer audio/subtitle slots can have a much smaller STN.
            # Require chaptered programs with repeated, aligned scene replacements.
            if candidate.score < primary.score * 0.5 and not (
                    chapters and candidate.name in chapters and candidate.interleaved_cut(primary)
                    and "PiP" not in navigation.info.presentations.get(candidate.name, ())
                    and languages.get(candidate.name) == languages.get(primary.name)
                    and len(scene_starts(chapters[candidate.name])) >= 3
                    and sum(a != b for a, b in zip(candidate.windows, primary.windows)) >= 2):
                continue
            if any(abs(candidate.duration - other.duration) < max(60.0, max(candidate.duration, other.duration) * 0.01)
                   and not _short_edit(candidate, other, branches, languages, sources) for other in selected):
                continue
            overlap = candidate.overlap(primary)
            if primary.name in branches and candidate.name in branches:
                selected.append(candidate)
            elif overlap >= 0.75 or overlap >= 0.5 and candidate.interleaved_cut(primary):
                # Shared footage is not evidence for a second cut when the
                # same scenes play in a conflicting order.
                common = set(candidate.windows).intersection(primary.windows)
                if [w for w in candidate.windows if w in common] == [w for w in primary.windows if w in common]:
                    selected.append(candidate)
    else:
        # A complete chapter index rules out runtime guesses. An explicit
        # playback chain or menu group still supplies the other episodes.
        group = navigation.episode_sequence(primary.name)
        numbered = group and group == navigation.info.project.episodes
        if group and group in navigation.sequences and chapters:
            # One playlist can hold the premiere, another the remaining
            # rows. Compare the verified episodes instead of playlist totals.
            indexed = [t for t in navigation.menu_titles if t.playlist in group and t.indexed and t.start]
            if (len(indexed) > len(group) and {t.playlist for t in indexed} == set(group)
                    and all(not t.text and not t.episode for t in indexed)):
                numbered = True
            if _chaptered_series(group, navigation, ranked, chapters):
                numbered = True
            # Short films may have no interior chapter marks. Require the
            # same complete order on the menu and in playback, with a
            # distinct source and an independent shortcut for each film.
            if not numbered and len(group) >= 4 and group in navigation.groups:
                films = [c for c in ranked if c.name in group and len(c.windows) == 1]
                direct = {a.play.playlist for a in navigation.info.buttons if a.play and not a.slot
                          and a.play.item in (None, 0) and a.play.mark in (None, 0)}
                numbered = (set(group) <= direct and len({c.windows[0][0] for c in films}) == len(group)
                            and min(c.duration for c in films) >= 180 and max(c.duration for c in films) < 600
                            and max(c.duration for c in films) <= 1.25 * min(c.duration for c in films))
        # A complete Play All route plus a direct shortcut for each
        # episode through the same exit card also proves the full order.
        if not numbered and len(group) >= 3 and group in navigation.sequences:
            exits = {}
            for action in navigation.info.buttons:
                if action.play and action.following:
                    exits.setdefault(action.following, set()).add(action.play.playlist)
            numbered = any(set(group) <= names for names in exits.values())
        target = episode_seconds or DEFAULT_APPROX_EPISODE_DURATION_SECONDS
        infer = (not group and primary.name != navigation.episode_index
                 and 0.8 * target <= primary.duration <= 1.2 * target)
        if group or infer:
            order = {name: index for index, name in enumerate(group)}
            for candidate in ranked:
                if check_canceled:
                    check_canceled()
                if candidate is primary or (group and candidate.name not in order):
                    continue
                # Numbered BD-J episodes can have a longer premiere or finale.
                if not numbered and abs(candidate.duration - primary.duration) > primary.duration * 0.1:
                    continue
                if any(candidate.overlap(previous) >= 0.5 for previous in selected):
                    continue
                selected.append(candidate)
            selected.sort(key=lambda c: order[c.name] if group else c.path)
            if infer and chapters and len(selected) >= 4:
                selected = _episode_presentation(selected, primary, chapters, navigation.menu_titles)
    return [entry.path for entry in selected]


def _episode_presentation(selected, primary, chapters, titles):
    """Keep the primary block only when a whole sequence repeats under other clip IDs."""
    titled = {title.playlist for title in titles}
    # Alternate presentations may be interleaved by episode. A separate
    # making-of or interview can also fall inside the runtime window.
    # Require identical chapter clocks for every pair, in three or more
    # distinct episodes. An explicit playback order never reaches here.
    plain = [c for c in selected if c.name not in titled]
    if primary in plain and len(plain) >= 6 and len(plain) % 2 == 0:
        pattern = menu_vocabulary().get("bonus_categories", {}).get("featurette")
        events = {t.playlist for t in titles if pattern and t.usable and not t.start and re.search(pattern, t.text, re.I)}
        clocks = [(chapters[c.name].timeline.duration, scene_starts(chapters[c.name])) for c in plain]
        if (all(c.name not in titled or c.name in events for c in selected)
                and all(len(marks) >= 3 for _, marks in clocks) and clocks[::2] == clocks[1::2]
                and len(set(clocks)) * 2 == len(clocks)):
            return plain[plain.index(primary) % 2::2]
    if any(c.name in titled for c in selected):
        return selected
    clocks = [(chapters[c.name].timeline.duration, scene_starts(chapters[c.name])) for c in selected]
    period = len(set(clocks))
    if (period < 2 or period == len(clocks) or any(len(marks) < 3 for _, marks in clocks)
            or clocks != clocks[:period] * (len(clocks) // period)):
        return selected
    first = selected.index(primary) // period * period
    return selected[first:first + period]


@dataclass(frozen=True)
class DiscProfile:
    title: str
    kind: str
    series: str
    ranking: PlaylistRanking = field(default_factory=PlaylistRanking, compare=False, repr=False)


def bonus_episode_paths(mains, navigation: Navigation):
    """Only split clearly labelled standalone extras off a mixed episode chain."""
    if len(mains) < 2:
        return frozenset()
    labels = dict(navigation.menu_labels)
    pattern = menu_vocabulary().get("bonus_categories", {}).get("episode")
    extras = set()
    for path in mains:
        name = Path(path).stem
        titles = [t for t in navigation.menu_titles if t.playlist == name and t.usable and t.heading]
        if len({t.start for t in titles if t.start}) > 1:
            continue
        if labels.get(name) == "OVA" or (pattern and titles and all(
                re.search(pattern, unicodedata.normalize("NFKC", t.heading), re.I) for t in titles)):
            extras.add(path)
    return frozenset(extras) if len(extras) < len(mains) else frozenset()


def _volume_text(title: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", title).casefold().split())


def _release_folder(root: str) -> Path:
    folder = Path(root)
    while folder.name.casefold() in ("bdmv", "bdrom", "bd_video"):
        folder = folder.parent
    return folder


_HALF_WIDTH = {code: code - 0xfee0 for code in range(0xff01, 0xff5f)}


def work_title(title: str, root: str = "", *, kind: str = "series") -> str:
    """Keep the original spelling of a work, including season and sequel numbers."""
    label = work_label(title, root)
    if not label:
        return ""
    if _story_arc(label, root):
        label = re.split(r"[/\uff0f]", label, maxsplit=1)[0].strip()
    # Match full-width disc numbers without changing the spelling of the work itself.
    suffix = menu_vocabulary().get("volume_suffix")
    match = re.search(suffix, label.translate(_HALF_WIDTH), re.I) if suffix else None
    base = label
    if match:
        base = label[:match.start()]
        if "-" in base and match[0].lstrip().startswith("- "):
            base += match[0][:match[0].index("-") + 1]
    base = re.sub(r"\s*(?:[-\u2013]\s*)?\(?(?:(?:Blu[ -]?ray\s+)?(?:4K\s*)?"
                  r"(?:Ultra\s*HD|UHD)(?:[ -]*(?:Blu[ -]?ray|BD))?|Blu[ -]?ray(?:\s+BOX)?)\u2122?\)?$",
                  "", base, flags=re.I).strip()
    # A number before an explicit volume can be a season, as in "Show 2 Vol.1".
    if kind == "movie" or (kind != "bonus" and base != label):
        return base

    # A Roman numeral can also be a sequel. Require a release folder with
    # the same work and an independently numbered volume.
    prefix, _, numeral = base.rpartition(" ")
    if prefix and len(numeral) == 1 and 0x2160 <= ord(numeral) <= 0x216b:
        folder = re.sub(r"^(?:\[[^]]+\]\s*)+", "", _volume_text(_release_folder(root).name))
        volume = re.search(r"(?<![a-z])vol(?:ume)?[ ._-]*(\d{1,3})$", folder)
        if (volume and int(volume[1]) == unicodedata.numeric(numeral)
                and folder[:volume.start()].rstrip(" ._-") == _volume_text(prefix)):
            return prefix

    text = _volume_text(base)
    if re.search(r"(?<![a-z])(?:season|part|cour|s)\s*\d+$", text):
        if not re.search(r"\d+(?:st|nd|rd|th) season \d+$", text):
            return base
    number = re.search(r"(?:(?<=[^\W\d_])(\d{1,3})|\s*\((\d{1,3})\)|(?<=\d)-(\d{1,3}))$", text)
    if number:
        folder = _release_folder(root)
        for name in (folder.name, folder.parent.name):
            release = _volume_text(name)
            volume = re.search(r"(?<![a-z])vol(?:ume)?[ ._-]*(\d{1,3})(?!\d|\s*[-~])", release)
            if volume:
                if int(volume[1]) == int(next(g for g in number.groups() if g)) and text not in release[:volume.start()]:
                    return base[:-len(number[0])].strip() or base
                break
        return base
    # A release directory can itself confirm a numbered title above the disc folders.
    short = re.sub(r"\s+\d{1,3}$", "", base)
    if short != base and text == _volume_text(_release_folder(root).parent.name):
        return base
    return short or base


def series_identity(title: str, root: str = "") -> str:
    """Compare works without case or width differences, keeping the displayed spelling separate."""
    return _volume_text(work_title(title, root) or str(root) or title)


def _story_arc(title: str, root: str) -> str:
    """A season may publish each arc as 'arc [volume] / episode subtitle'."""
    text = _volume_text(title)
    arc, _, subtitle = text.partition("/")
    if not arc.strip() or not subtitle.strip():
        return ""
    release = _release_folder(root)
    season = _volume_text(release.parent.name)
    vocabulary = menu_vocabulary()
    pattern = vocabulary.get("season_label")
    if (pattern and re.search(pattern, season)
            and text.replace(" ", "") in _volume_text(release.name).replace(" ", "")
            and not re.search(vocabulary["movie_disc"], text)):
        return f"{season} / {arc.strip()}"
    return ""


def _first_play_feature(name, chapters, navigation):
    """Distinguish a feature edition from a bonus volume with a similar suffix."""
    if (name not in navigation.first_play or name not in chapters
            or not any(seq[0] == name for seq in navigation.sequences if seq)):
        return False
    # Require an independent play button, a scene menu and a single feature.
    direct = {a.play.playlist for a in navigation.info.buttons if a.play and not a.slot
              and a.play.mark in (None, 0) and a.play.item in (None, 0)}
    if name not in direct or len(direct) < 3:
        return False
    scenes = {t.start for t in navigation.chapter_titles if t.playlist == name and t.text and t.usable}
    duration = chapters[name].get_total_time()
    return (duration >= 3600 and len(scenes) >= 6 and len(scenes) * 2 >= len(scene_starts(chapters[name]))
            and all(chapters[n].get_total_time() < 600 for n in direct if n != name and n in chapters))


def is_bonus_disc(title: str, root: str, navigation: Navigation, primary: str, chapters) -> bool:
    if navigation.program == "bonus":
        return True
    # A CD bonus disc can itself be authored as one directly playable feature.
    if navigation.program == "direct" and navigation.feature == Path(primary).stem:
        return False
    folder = _release_folder(root)
    label = _volume_text(folder.stem if folder.suffix.lower() == ".iso" else folder.name)
    vocabulary = menu_vocabulary()
    # A volume can use the menu's category label instead of a disc
    # designation. Require a fully named menu dominated by different
    # bonus categories, with no direct feature or chapter index.
    if not navigation.feature and not navigation.episode_index and any(
            _volume_text(title).endswith(" " + _volume_text(token)) for token in vocabulary.get("controls", ())):
        targets = {a.play.playlist for a in navigation.info.buttons if a.play}
        captions = {t.playlist: t.text for t in navigation.menu_titles if not t.start and t.text}
        if len(targets) >= 4 and targets <= captions.keys() and Path(primary).stem in targets:
            patterns = vocabulary.get("bonus_categories", {})
            matches = [(n, kind) for n in targets for kind in ("featurette", "trailer", "opening", "ending")
                       if kind in patterns and re.search(patterns[kind], captions[n], re.I)]
            if len({n for n, _ in matches}) * 2 > len(targets) and len({kind for _, kind in matches}) >= 2:
                return True
    bonus = vocabulary.get("bonus_disc")
    # A release folder can put the volume designation immediately before its video format.
    volume = re.split(r"[ ._-]+\d{3,4}[ip](?:[ ._-]|$)", label, maxsplit=1)[0]
    return bool(bonus and any(re.search(bonus, text) for text in (_volume_text(title), label, volume))
                and not _first_play_feature(Path(primary).stem, chapters, navigation))


def _archive_disc(main, chapters, navigation):
    """Check for a gallery collection with separate play-all lists of short films."""
    project = navigation.info.project
    if navigation.sequences or project.movies or project.episodes or len(chapters[main].in_out_time) < 3:
        return False
    slides = _slide_clips(navigation.info)
    if len(slides) < 3:
        return False
    sources = {n: source_ranges(chapter) for n, chapter in chapters.items()}
    singles = {items[0] for items in sources.values() if len(items) == 1}
    if not all(item in singles and item[2] - item[1] < 600 * 45000 for item in sources[main]):
        return False
    albums = set()
    for name, items in sources.items():
        # A separate film can span many short clips. Every long program
        # must also exist as individual titles on identical source clocks.
        if not singles.issuperset(items):
            if source_coverage(items)[1] >= 600 * 45000:
                return False
            continue
        if ("Still" in navigation.info.presentations.get(name, ())
                and len({clip for (clip, _), _, _ in items if clip in slides}) >= 3):
            albums.update(items)
    # Allow short documentaries within the gallery, but never a
    # feature-length clip or an independent long program outside it.
    return bool(albums) and all(
        item[0][0] in slides or item[2] - item[1] < (1800 if item in albums else 600) * 45000
        for item in singles)


def _gallery_disc(main, chapters, navigation):
    """Distinguish a menu of still collections from a timed feature with gallery extras."""
    presentations = navigation.info.presentations
    if navigation.program or navigation.feature or navigation.episode_index:
        return False
    if _archive_disc(main, chapters, navigation):
        return True
    # A gallery can have hundreds of marks and outrank every short video.
    # Require separate menu choices and a single frame per marked item.
    choices = {b.play.playlist for b in navigation.info.buttons if b.play and not b.slot}
    galleries = set()
    for name, chapter in chapters.items():
        timeline = chapter.timeline
        if (name in choices and "Still" in presentations.get(name, ()) and len(timeline.items) >= 3
                and tuple(item.start for item in timeline.items) == tuple(timeline.marks)
                and all(0 < item.end - item.start <= PTS_HZ // 20 for item in timeline.items)):
            galleries.add(name)
    if len(galleries) < 3:
        return False
    if main not in galleries and main not in navigation.first_play:
        # A collection of selectable galleries can also offer short video
        # extras. A highly chaptered trailer is not an authored feature.
        project = navigation.info.project
        if (navigation.sequences or project.movies or project.episodes or main not in choices
                or any(t.playlist == main for t in navigation.chapter_titles)):
            return False
        programs = {b.play.playlist for b in navigation.info.buttons if b.play} - galleries
        others = chapters.keys() - galleries - navigation.menu_playlists
        return (3 <= len(programs) < len(galleries) and others <= programs | set(navigation.first_play)
                and all(chapters[n].get_total_time() < 600 for n in others))
    # When all selectable collections are stills, the preferred
    # motion title can be the unselectable first-play introduction.
    if main not in galleries and main in choices:
        return False
    # A brief motion sample may accompany the stills. Do not demote a
    # separate film, even if it is only accessible from First Playback.
    others = chapters.keys() - galleries - navigation.menu_playlists
    return all(chapters[n].get_total_time() <= (60 if n in navigation.first_play else 30) for n in others)


def disc_profile(title: str, root: str, chapters: dict[str, Chapter], navigation: Navigation,
                 series_main: list[str], episode_seconds: float | None) -> DiscProfile:
    """Use positive bonus labels, authored episodes, then the structure of the primary timeline."""
    arc = _story_arc(title, root)
    identity = series_identity(arc or title, root)
    if not series_main or is_bonus_disc(title, root, navigation, series_main[0], chapters):
        return DiscProfile(title, "bonus", identity)
    main = Path(series_main[0]).stem
    if _gallery_disc(main, chapters, navigation):
        return DiscProfile(title, "bonus", identity)
    captions = [t for t in navigation.menu_titles if t.playlist == main]
    titles = [t for t in captions if t.start and (t.heading or t.indexed)]
    if navigation.program == "music" and not any(t.episode for t in titles):
        return DiscProfile(title, "movie", identity)
    # A season's final volume can contain just one episode plus long extras.
    if main in navigation.info.project.episodes and navigation.info.project.episodes in navigation.sequences:
        return DiscProfile(title, "series", identity)
    # A single extended episode can look like a short film. The subtitle
    # after the slash must also appear as the disc's program button.
    single_story = arc and any(t.usable and _volume_text(t.text) == _volume_text(title).partition("/")[2].strip()
                               for t in captions if t.text)
    if single_story or navigation.variant or len({t.start for t in titles}) > 1 or any(t.episode for t in titles):
        return DiscProfile(title, "series", identity)
    if len(series_main) > 1:
        # A menu may list the same demonstration in multiple video formats.
        # A button group alone is not an episode sequence in that case.
        names = [Path(path).stem for path in series_main]
        formats = {navigation.info.presentations[n] & {"3D", "UHD", "HDR10", "HDR10+", "DV"}
                   for n in names if n in navigation.info.presentations}
        first = chapters[main]
        scenes = scene_starts(first)
        if (len(formats) > 1 and len(scenes) >= 3 and not any(main in seq for seq in navigation.sequences)
                and all(scene_starts(chapters[n]) == scenes
                        and abs(chapters[n].timeline.duration - first.timeline.duration) <= PTS_HZ
                        for n in names[1:])):
            return DiscProfile(title, "movie", identity)
        return DiscProfile(title, "series", identity)

    chapter = chapters[main]
    duration = chapter.get_total_time()
    if episode_seconds is None:
        if structural_starts(chapter.timeline):
            return DiscProfile(title, "series", identity)
        episode_seconds = DEFAULT_APPROX_EPISODE_DURATION_SECONDS
    # Multiple equally long PlayItems are common on play-all discs. A feature can also
    # have many branches, so require episode-sized items covering most of the program.
    clips = [(end - start) / 45000 for _, start, end in chapter.in_out_time]
    marks = chapter.timeline.marks
    # A seamless split within a chapter does not divide a film into two episodes.
    split_inside = len(clips) == 2 and len(scene_starts(chapter)) > 1 and chapter.timeline.items[1].start not in marks
    if not split_inside:
        for target in (episode_seconds, 1440, 2700):
            similar = [d for d in clips if .8 * target <= d <= 1.2 * target]
            if len(similar) >= 2 and sum(similar) >= .75 * duration and max(similar) <= min(similar) * 1.15:
                return DiscProfile(title, "series", identity)

    # On a single continuous stream look for recurring title sequences at regular intervals.
    openings = [a / PTS_HZ for a, b in zip(marks, marks[1:]) if 87 <= (b - a) / PTS_HZ <= 93]
    # Two coincidentally spaced scenes cannot explain a much longer program.
    repeated = (len(clips) == 1 and len(openings) * episode_seconds >= duration * .75
                and any(abs(b - a - episode_seconds) < episode_seconds * .12
                        for a, b in zip(openings, openings[1:])))
    vocabulary = menu_vocabulary()
    numbered = re.search(vocabulary.get("episode_disc", r"\bepisode\b"), _volume_text(title))
    film = (navigation.program == "movie" and navigation.first_play[-1:] == (main,)
            or re.search(vocabulary.get("movie_disc", r"\bmovie\b"), _volume_text(title)))
    short = not film and (.75 * episode_seconds <= duration <= 1.15 * episode_seconds or 1200 <= duration <= 1620)
    return DiscProfile(title, "series" if numbered or repeated or short else "movie", identity)


def plan_disc(title_for_playlist: Callable[[str], str], root: str, chapters: dict[str, Chapter],
              navigation: Navigation, candidates: list[PlaylistCandidate], mode: str, episode_seconds: float | None,
              check_canceled: Callable[[], None] | None) -> tuple[DiscProfile, list[str]]:
    target = episode_seconds or DEFAULT_APPROX_EPISODE_DURATION_SECONDS
    ranking = rank_playlists(candidates, navigation, chapters)
    series = _select(ranking, navigation, False, target, check_canceled, chapters)
    # Use the feature's audio language for localized volume metadata, not a studio logo's language.
    primary = series[0] if series else next((c.file_path for c in chapters.values()), "")
    title = title_for_playlist(primary[:-5]) if primary else Path(root).name
    profile = replace(disc_profile(title, root, chapters, navigation, series, episode_seconds), ranking=ranking)
    if profile.kind == "bonus":
        return profile, []
    if mode == "movie" or (mode == "auto" and profile.kind == "movie"):
        return profile, _select(ranking, navigation, True, target, check_canceled, chapters)
    return profile, series
