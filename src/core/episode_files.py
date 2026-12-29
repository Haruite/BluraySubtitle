"""Recognize episode numbers and subtitle editions without using release or codec numbers."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path
from unicodedata import normalize


def natural_key(path):
    parts = re.split(r'([0-9]+(?:[.][0-9]{1,2}(?![0-9]))?)', str(path).casefold())
    return tuple((float(part) if '.' in part else int(part)) if i % 2 else part for i, part in enumerate(parts))


# Explicit episode labels take precedence over bracketed numbers and release metadata.
_NUMBER = r'(\d{1,4}(?:[.]\d{1,2})?)(?:v\d+)?(?!\d|[.]\d{1,2}(?!\d)|[pi]\b|[xX]\d)'
_LABELS = tuple(re.compile(prefix + _NUMBER, re.I) for prefix in (
    r'(?<![a-z0-9])(?:s\d{1,3})?(?:ep?(?:isode)?|karte|agenda)[ ._#-]*',
    r'\u7b2c\s*(?=\d{1,4}(?:[.]\d{1,2})?\s*[\u96c6\u8a71\u8bdd\u56de])',
    r'#\s*',
    r'(?<!\d)\d{1,2}x(?=\d{2}\b)',
))
_BRACKET = re.compile(r'[\[(\u3010]\s*' + _NUMBER + r'(?=\s*(?:[\])\u3011(]|end\b|fin\b))', re.I)
_LOOSE = re.compile(r'(?:^|[ _-]|(?<!\d)[.]|(?<=[^\x00-\x7f]))' + _NUMBER + r'(?=$|[ ._\-[(]|\u4fee\u6b63)', re.I)
_EXTRAS = re.compile(
    r'(?<![a-z])(?:sps?|specials?|extras?|bonus|trailers?|teasers?|previews?|pvs?|cms?|menu|'
    r'(?:nc|creditless[ _-]?)?(?:op|ed)|oad|ova|making[ -]?of|behind the scenes?|interviews?|'
    r'promos?|no credit ver)(?![a-z])|'
    r'\u7279\u5178|\u4e88\u544a|\u30ce\u30f3\u30af\u30ec\u30b8\u30c3\u30c8|\u6620\u50cf\u7279\u5178',
    re.I,
)
_LANGUAGE = re.compile(
    r'(?<![a-z])(?:jpsc|jptc|scjp|tcjp|ch[st]|zh(?:[-_]?(?:hans|hant|cn|tw|hk|sg))?|sc|tc|gb(?:k|2312)?|big5|'
    r'chi|zho|cmn|en[g]?|jp[n]?|ja|kor?|rus?|fr[ae]?|es|spa|de[u]?|ita?|pt(?:-br)?|'
    r'forced|signs|sdh|v\d+)(?![a-z])', re.I,
)


def episode_id(text: str) -> int | str | None:
    """Keep fractional menu ordinals distinct from integer episodes, including the one after a recap."""
    if not re.fullmatch(r'\d{1,4}(?:[.]\d{1,2})?', text):
        return None
    whole, dot, fraction = text.partition('.')
    if dot:
        return f"{int(whole)}.{fraction.rstrip('0') or '0'}"
    return int(whole)


def episode_number(path: str, *, explicit_only: bool = False) -> int | str | None:
    stem = normalize('NFKC', Path(path).stem)
    stem = re.sub(r'[\[(][a-f0-9]{8}[\])]', '', stem, flags=re.I)
    stem = re.split(r'\s+\((?:U?HD|BD|HEVC|AVC|DVD)\b', stem, flags=re.I)[0]
    for pattern in _LABELS:
        if match := pattern.search(stem):
            return episode_id(match[1])
    # Do not treat a season, a resolution, or a year as an episode.
    for pattern in (_BRACKET, _LOOSE):
        for match in pattern.finditer(stem):
            # Keep bare ordinals such as 02.chs, but ignore numbers at either
            # end of a film title. They do not identify a particular cut.
            if explicit_only and pattern is _LOOSE:
                tail = stem[match.end():].split('.')
                if match.start(1) or any(part and not _LANGUAGE.search(part) for part in tail):
                    continue
            number = int(match[1].partition(".")[0])
            if number in (480, 576, 720, 1080, 1440, 1920, 2160, 3840) or 1900 <= number <= 2099:
                continue
            if re.search(r'(?:season|vol(?:ume)?|disc|disk|bd|part)[ ._-]*$', stem[:match.start(1)], re.I):
                continue
            return episode_id(match[1])
    if explicit_only:
        return None
    compact = re.search(r'([a-z]+)(\d{2,3})(?:v\d+)?(?:[.][a-z&_-]+)?$', stem, re.I)
    if compact and compact[1].lower() not in ('vol', 's', 'bd', 'disc', 'disk', 'part', 'x', 'h', 'flac'):
        return int(compact[2])
    return None


def bonus_file(path: str) -> bool:
    name = normalize('NFKC', path.replace('\\', '/'))
    # Ignore technical tags, including audio commentary on a main feature.
    stem = re.split(r'\s+\((?:U?HD|BD|HEVC|AVC|DVD)\b', Path(name).stem, flags=re.I)[0]
    stem = re.sub(r'[\[(][a-f0-9]{8}[\])]', '', stem, flags=re.I)
    return bool(_EXTRAS.search(stem) or any(_EXTRAS.fullmatch(part) for part in Path(name).parts[:-1]))


def subtitle_suffix(path: str) -> str:
    """Prefer a release's filename suffix, then its nearest language folder."""
    file = Path(path.replace('\\', '/'))
    stem = file.stem
    parts = stem.split('.')
    suffix = []
    for i in range(len(parts) - 1, 0, -1):
        part = parts[i]
        if not re.fullmatch(r'[\w&+-]+', part) or part.isdigit():
            break
        if _LANGUAGE.search(part) or suffix and parts[i - 1].endswith((']', ')')):
            suffix.insert(0, part)
        else:
            break
    if suffix:
        return '.' + '.'.join(suffix)
    for value in (stem, *reversed(file.parts[:-1])):
        field = normalize('NFKC', value)
        if match := re.search(r'\[(chs|cht|sc|tc|big5|gb|zh[-_](?:hans|hant|cn|tw))\]', field, re.I):
            return '.' + match[1]
        if re.search(r'\u4e2d\u65e5[\u53cc\u96d9][\u8bed\u8a9e]', field):
            return '.zh&jpn'
        if match := re.search(r'(?:^|[\s._\[\-(])((?:chs|cht|sc|tc|zh[-_]\w+|gb|big5|jpn|eng|jp|en|ja)'
                              r'(?:[&+_-](?:jp[n]?|en[g]?|ja))?)[\]) ]*$', field, re.I):
            return '.' + match[1]
        if re.search(r'[\u7b80\u7c21](?:[\u4f53\u9ad4\u4e2d\u65e5]|$)', field):
            return '.chs'
        if re.search(r'\u7e41(?:[\u4f53\u9ad4\u4e2d\u65e5]|$)', field):
            return '.cht'
    return ''


def version_suffixes(paths):
    """Infer an unfamiliar release tag only when sibling files differ solely by that tag."""
    groups = defaultdict(dict)
    for index, path in enumerate(paths):
        file = Path(path)
        base, _, tag = file.stem.rpartition('.')
        if (not base or not re.fullmatch(r'[\w&+-]+', tag) or not any(char.isalpha() for char in tag)
                or re.fullmatch(r'(?:s\d+)?ep?\d+|\d+[pi]|[xh]26[45]', tag, re.I)):
            continue
        groups[file.parent, base, file.suffix.casefold()][index] = '.' + tag
    return {i: suffix for siblings in groups.values() if len(siblings) > 1 for i, suffix in siblings.items()}


def match_files(paths, numbers: list[int | str | None]) -> list[int | None]:
    """Return a destination row per file. Leave ambiguous episode numbers unmatched."""
    labels = [episode_number(path) for path in paths]
    if not any(n is not None for n in labels) or not any(n is not None for n in numbers):
        return [i if i < len(numbers) else None for i in range(len(paths))]
    source_counts = Counter(labels)
    target_counts = Counter(numbers)
    by_number = {number: i for i, number in enumerate(numbers) if target_counts[number] == 1}
    return [by_number.get(n) if n is not None and source_counts[n] == 1 else None for n in labels]
