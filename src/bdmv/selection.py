"""Choose initial main playlists from navigation and distinct source intervals."""

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from src.core import DEFAULT_APPROX_EPISODE_DURATION_SECONDS
from .chapter import Chapter, PTS_HZ, scene_starts, source_coverage, source_ranges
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
        return (shared[0] and sum(shared) >= 3 and not all(shared)
                and all(a or b for a, b in zip(shared, shared[1:])))


@dataclass(frozen=True)
class PlaylistRanking:
    candidates: tuple[PlaylistCandidate, ...] = ()
    menu_targets: frozenset[str] = frozenset()
    initial: str = ""
    primary: str = ""
    localized: str = ""
    menu_minimum: float = 0


def rank_playlists(candidates, navigation: Navigation, chapters=None) -> PlaylistRanking:
    """Retain the exact decisions used by both series and movie selection."""
    ranked = tuple(sorted((c for c in candidates if c.score > 0), key=lambda c: (-c.score, c.path)))
    if not ranked:
        return PlaylistRanking()
    # A complete episode index outweighs even a much longer bonus event.
    index = navigation.episode_index
    if index and any(c.name == index for c in ranked):
        return PlaylistRanking(ranked, frozenset({index}), index, index)
    # An extras page must not override a feature or a complete series playlist.
    menu_minimum = max(c.unique_ticks for c in ranked) * .75
    buttons = {name for group in navigation.sequences + navigation.groups for name in group}
    # A known chapter target can fall below the threshold on a disc with a long
    # bonus event. In that case fall back to scoring, not another menu's bonus button.
    if navigation.feature:
        buttons = {navigation.feature}
    elif navigation.info.project.movies:
        buttons = set(navigation.info.project.movies)
    primary = next((c for c in ranked if c.name in buttons and c.unique_ticks >= menu_minimum), ranked[0])
    # Tiny authoring differences in duration and table padding do not make a reduced
    # STN better. Normally compare cuts sharing almost all of the same video.
    initial = primary.name
    preferred = ""
    quality = navigation.info.quality
    if primary.name in quality:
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
        if primary.name in pip and primary.name not in buttons and chapters and primary.name in chapters:
            scenes = scene_starts(chapters[primary.name])
        related = [c for c in ranked if c.name in quality and abs(c.duration - primary.duration) <= 1.0
                   and abs(c.unique_ticks - primary.unique_ticks) <= 45000
                   and (c.overlap(primary) >= (.75 if c.name == preferred else .9)
                        or len(scenes) >= 3 and c.name not in pip and c.name in chapters
                        and scene_starts(chapters[c.name]) == scenes)]
        commentary = {name for name, label in navigation.menu_labels if label == "Audio commentary"}
        if related:
            primary = max(related, key=lambda c: (
                c.name == preferred, c.name == navigation.feature,
                c.name != navigation.audio_description and c.name not in commentary and c.name != navigation.alternate,
                c.name not in pip or c.name in buttons, quality[c.name], c.name in buttons,
                "PG UO" not in navigation.info.presentations.get(c.name, ()), c.score))
    return PlaylistRanking(ranked, frozenset(buttons), initial, primary.name, preferred, menu_minimum)


def select_main_playlists(candidates: list[PlaylistCandidate], navigation: Navigation, movie_mode: bool,
                          episode_seconds: float, check_canceled=None) -> list[str]:
    ranking = rank_playlists(candidates, navigation)
    return _select(ranking, navigation, movie_mode, episode_seconds, check_canceled)


def _select(ranking, navigation, movie_mode, episode_seconds, check_canceled):
    ranked = ranking.candidates
    if not ranked:
        return []
    primary = next(c for c in ranked if c.name == ranking.primary)
    selected = [primary]
    if movie_mode:
        movies = navigation.info.project.movies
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
        for candidate in ranked:
            if check_canceled:
                check_canceled()
            if candidate.score < primary.score * 0.5:
                break
            # Localized video branches and alternate STNs can have identical runtimes.
            # Even a short edit can replace several scenes in a declared cut.
            if any(abs(candidate.duration - other.duration) < max(60.0, max(candidate.duration, other.duration) * 0.01)
                   and not (candidate.name in branches and other.name in branches
                            and abs(candidate.duration - other.duration) > 1 and candidate.interleaved_cut(other))
                   for other in selected):
                continue
            if min(candidate.duration, primary.duration) < max(candidate.duration, primary.duration) * 0.75:
                continue
            overlap = candidate.overlap(primary)
            if (overlap >= 0.75 or overlap >= 0.5 and candidate.interleaved_cut(primary)
                    or primary.name in branches and candidate.name in branches):
                selected.append(candidate)
    else:
        # A complete chapter index rules out runtime guesses. An explicit
        # playback chain or menu group still supplies the other episodes.
        group = navigation.episode_sequence(primary.name)
        numbered = group and group == navigation.info.project.episodes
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
    return [entry.path for entry in selected]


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


def is_bonus_disc(title: str, root: str, navigation: Navigation, primary: str) -> bool:
    if navigation.program == "bonus":
        return True
    # A CD bonus disc can itself be authored as one directly playable feature.
    if navigation.program == "direct" and navigation.feature == Path(primary).stem:
        return False
    folder = _release_folder(root)
    label = _volume_text(folder.stem if folder.suffix.lower() == ".iso" else folder.name)
    bonus = menu_vocabulary().get("bonus_disc")
    return bool(bonus and any(re.search(bonus, text) for text in (_volume_text(title), label)))


def disc_profile(title: str, root: str, chapters: dict[str, Chapter], navigation: Navigation,
                 series_main: list[str], episode_seconds: float | None) -> DiscProfile:
    """Use positive bonus labels, authored episodes, then the structure of the primary timeline."""
    arc = _story_arc(title, root)
    identity = series_identity(arc or title, root)
    if not series_main or is_bonus_disc(title, root, navigation, series_main[0]):
        return DiscProfile(title, "bonus", identity)
    main = Path(series_main[0]).stem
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
    for target in (episode_seconds, 1440, 2700):
        similar = [d for d in clips if .8 * target <= d <= 1.2 * target]
        if len(similar) >= 2 and sum(similar) >= .75 * duration and max(similar) <= min(similar) * 1.15:
            return DiscProfile(title, "series", identity)

    # On a single continuous stream look for recurring title sequences at regular intervals.
    marks = chapter.timeline.marks
    openings = [a / PTS_HZ for a, b in zip(marks, marks[1:]) if 87 <= (b - a) / PTS_HZ <= 93]
    repeated = any(abs(b - a - episode_seconds) < episode_seconds * .12
                   for a, b in zip(openings, openings[1:]))
    vocabulary = menu_vocabulary()
    numbered = re.search(vocabulary.get("episode_disc", r"\bepisode\b"), _volume_text(title))
    film = re.search(vocabulary.get("movie_disc", r"\bmovie\b"), _volume_text(title))
    short = not film and (.75 * episode_seconds <= duration <= 1.15 * episode_seconds or 1200 <= duration <= 1620)
    return DiscProfile(title, "series" if numbered or repeated or short else "movie", identity)


def plan_disc(title_for_playlist: Callable[[str], str], root: str, chapters: dict[str, Chapter],
              navigation: Navigation, candidates: list[PlaylistCandidate], mode: str, episode_seconds: float | None,
              check_canceled: Callable[[], None] | None) -> tuple[DiscProfile, list[str]]:
    target = episode_seconds or DEFAULT_APPROX_EPISODE_DURATION_SECONDS
    ranking = rank_playlists(candidates, navigation, chapters)
    series = _select(ranking, navigation, False, target, check_canceled)
    # Use the feature's audio language for localized volume metadata, not a studio logo's language.
    primary = series[0] if series else next((c.file_path for c in chapters.values()), "")
    title = title_for_playlist(primary[:-5]) if primary else Path(root).name
    profile = replace(disc_profile(title, root, chapters, navigation, series, episode_seconds), ranking=ranking)
    if profile.kind == "bonus":
        return profile, []
    if mode == "movie" or (mode == "auto" and profile.kind == "movie"):
        return profile, _select(ranking, navigation, True, target, check_canceled)
    return profile, series
