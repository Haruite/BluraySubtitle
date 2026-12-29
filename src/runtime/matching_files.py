"""Collect files for episode matching. Archive members never become destination paths."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections import defaultdict
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path

from src.bdmv.chapter import PTS_HZ, PlaylistTimeline
from src.core.episode_files import bonus_file, episode_number, natural_key, subtitle_suffix
from src.core.i18n import translate_text
from src.core.tool_paths import bundle_directory, require_tool_path
from src.domain import MKV, Subtitle
from src.domain.subtitles.ass_fonts import FontUse, ass_dialogues
from src.domain.subtitles.subtitle import ASS_EXTENSIONS, SUBTITLE_EXTENSIONS as SUBTITLES
from src.runtime import TaskCancelled

ARCHIVES = ('.zip', '.7z', '.rar')
# Only used to recognize an unsplit MKV, never to gate chapter writing.
WHOLE_PLAYLIST_TOLERANCE = 0.5


@dataclass(frozen=True)
class MatchFile:
    path: str
    source: Path
    member: str
    relative: str
    seconds: float
    number: int | str | None
    suffix: str
    bonus: bool
    fonts: dict[str, FontUse] = field(default_factory=dict, compare=False)
    font_error: str = field(default="", compare=False)

    @property
    def label(self):
        return str(self.source / self.member) if self.member else str(self.source)


def subtitle_info(path, check):
    """Read ASS duration and font references together, including extracted archive members."""
    if not path.lower().endswith(ASS_EXTENSIONS):
        return Subtitle.read_duration(path, check_cancel=check), {}, ""
    try:
        subtitle = Subtitle(path, check_cancel=check)
        _, fonts = ass_dialogues(subtitle.content, check, collect_times=False)
        return subtitle.max_end_time(), fonts, ""
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as error:
        # Preserve duration-only matching for files the style parser cannot inspect.
        return Subtitle.read_duration(path, check_cancel=check), {}, str(error)


def _archive_command(archive, member=None):
    if sys.platform == 'win32':
        tool = require_tool_path('SEVEN_ZIP_PATH')
        if member is None:
            return [tool, 'l', '-ba', '-slt', '-sccUTF-8', '--', str(archive)]
        return [tool, 'e', '-so', '-spd', '--', str(archive), member]
    if sys.platform.startswith('linux') and (bundle := bundle_directory()):
        tool = str(bundle / 'linux/bin/bsdtar')
    else:
        tool = shutil.which('bsdtar') or ('/usr/bin/tar' if sys.platform in ('darwin', 'freebsd') else None)
    if not tool:
        raise FileNotFoundError(translate_text('Install bsdtar to open 7z and RAR files.'))
    if member is None:
        return [tool, '-tf', str(archive)]
    pattern = ''.join('[' + c + ']' if c in '*?[' else c for c in member)
    return [tool, '-xOf', str(archive), '--', pattern]


def _unpack(archive, folder, check):
    # Only read subtitle bytes. Never recreate archive paths, permissions, links, or other payloads.
    work = Path(tempfile.mkdtemp(dir=folder))
    remaining = 4 * 1024**3
    names = set()

    def copy_member(name, stream):
        nonlocal remaining
        member = name.replace('\\', '/')
        if member in names or member.startswith('/') or '..' in member.split('/') or ':' in member:
            raise ValueError(translate_text('Invalid archive member: {name}').format(name=name))
        names.add(member)
        dest = work / (str(len(names)) + Path(member).suffix.lower())
        with dest.open('xb') as output:
            while chunk := stream.read(256 * 1024):
                check()
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError(translate_text('Unpacked subtitles exceed 4 GiB.'))
                output.write(chunk)
        return dest, member

    def wanted(name):
        return (name.lower().endswith(SUBTITLES) and not Path(name).name.startswith('._')
                and '__MACOSX' not in name)

    if archive.suffix.lower() == '.zip':
        with zipfile.ZipFile(archive) as source:
            for info in source.infolist():
                check()
                if info.is_dir() or not wanted(info.filename):
                    continue
                name = info.filename
                if not info.flag_bits & 0x800 and not name.isascii():
                    try:
                        name = name.encode('cp437').decode('gb18030')
                    except UnicodeError:
                        pass
                with source.open(info) as stream:
                    yield copy_member(name, stream)
        return

    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    listing = subprocess.run(_archive_command(archive), capture_output=True, stdin=subprocess.DEVNULL,
                             creationflags=flags, check=True).stdout.decode('utf-8')
    for line in listing.splitlines():
        check()
        if sys.platform == 'win32':
            if not line.startswith('Path = '):
                continue
            line = line[7:]
        if not wanted(line):
            continue
        with subprocess.Popen(_archive_command(archive, line), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, creationflags=flags) as proc:
            try:
                result = copy_member(line, proc.stdout)
                if proc.wait():
                    raise ValueError(translate_text('Could not extract {name}.').format(name=line))
            finally:
                if proc.poll() is None:
                    proc.kill()
        yield result


def scan_files(inputs, chapters, existing, folder, check, progress):
    """Scan a drop as one batch and report unreadable sources without shifting episode labels."""
    found = {}
    errors = []
    accepted = ('.mkv',) if chapters else SUBTITLES + ARCHIVES

    def record(path, root):
        if path.suffix.lower() in accepted and path not in existing:
            found.setdefault(path, path.relative_to(root))

    def failed(error):
        errors.append(str(error))

    for source in inputs:
        check()
        if source.is_dir():
            for root, dirs, files in os.walk(source, onerror=failed):
                check()
                dirs[:] = [d for d in dirs if d.casefold() != '__macosx' and not (chapters and d.casefold() == 'output')]
                for name in files:
                    if not name.startswith('._'):
                        record(Path(root) / name, source)
        else:
            record(source, source.parent)

    rows = []
    for index, source in enumerate(sorted(found, key=natural_key), 1):
        check()
        progress(index, len(found))
        try:
            contents = (_unpack(source, folder, check) if source.suffix.lower() in ARCHIVES
                        else [(source, '')])
            for position, (path, member) in enumerate(contents, 1):
                check()
                if member:
                    progress(position, 0)
                try:
                    if chapters:
                        seconds, fonts, font_error = MKV(str(path)).get_duration(), {}, ""
                    else:
                        seconds, fonts, font_error = subtitle_info(str(path), check)
                    if not isfinite(seconds) or chapters and seconds <= 0:
                        raise ValueError(translate_text('Cannot determine duration: {path}').format(path=member or path))
                    name = member or str(path)
                    suffix = '' if chapters else subtitle_suffix(name)
                    if member and not suffix:
                        suffix = subtitle_suffix(str(source))
                    relative = str(found[source] / member)
                    rows.append(MatchFile(str(path), source, member, relative, seconds, episode_number(name),
                                          suffix, bonus_file(name), fonts, font_error))
                except TaskCancelled:
                    raise
                except Exception as error:
                    errors.append(f'{source / member} · {error}')
        except TaskCancelled:
            raise
        except Exception as error:
            errors.append(f'{source} · {error}')
    return rows, errors


@dataclass(frozen=True)
class Episode:
    playlist: str
    ordinal: int
    number: int | str | None
    disc: int
    first: int
    after: int
    timeline: PlaylistTimeline
    window: tuple[int, int]
    movie: bool
    unnumbered_insert: bool = False

    @property
    def key(self):
        return self.playlist, self.ordinal

    def difference(self, duration):
        left, right = self.window
        return duration - (right - left) / PTS_HZ


def automatic_matches(files, episodes, chapters):
    """Use explicit numbers first. Duration breaks ties and identifies a unique unnumbered cut."""
    numbers = defaultdict(list)
    for episode in episodes:
        if episode.number is not None:
            numbers[episode.number].append(episode)
    movie_subtitles = not chapters and all(ep.movie for ep in episodes)
    matches = []
    for file in files:
        match = None
        if not file.bonus and episodes:
            number = file.number
            if movie_subtitles:
                # Both PLAYLIST/00800.chs.srt and Disc_00800.chs.srt identify
                # the playlist directly. Never redirect a missing cut to another.
                ids = set(re.findall(r"(?:^|[._ -])(?:mpls[._ -]*)?([0-9]{5})(?=$|[._ -])",
                                     Path(file.label).stem, re.I))
                if ids:
                    targets = [ep for ep in episodes if Path(ep.playlist).name in ids]
                    matches.append(targets[0] if len(ids) == len(targets) == 1 else None)
                    continue
                if number is not None:
                    number = episode_number(file.label, explicit_only=True)
            choices = numbers.get(number, [])
            if chapters and episodes[-1].ordinal == -1 and abs(episodes[-1].difference(file.seconds)) <= WHOLE_PLAYLIST_TOLERANCE:
                match = episodes[-1]
            elif len(choices) == 1:
                match = choices[0]
            elif chapters and (choices or file.number is None or all(ep.movie for ep in episodes)):
                close = [ep for ep in choices or episodes if abs(ep.difference(file.seconds)) <= 2]
                if len(close) == 1:
                    match = close[0]
            elif number is None and len(episodes) == 1 and episodes[0].movie:
                match = episodes[0]
            if match and chapters:
                seconds = (match.window[1] - match.window[0]) / PTS_HZ
                # A short talk or trailer can have the same #01 label as a full episode.
                if file.seconds < seconds * 0.65 or file.seconds > seconds * 1.5:
                    match = None
        matches.append(match)
    return matches
