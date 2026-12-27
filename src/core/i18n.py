"""Translate complete English messages using the language files shipped with the app."""

from functools import cache
import os
from pathlib import Path
import re
from string import Formatter
import sys
from typing import Optional
import warnings

from . import settings as _core_settings
from .atomic_text import write_text_atomic


LANGUAGE_DIRECTORY = Path("resource/languages")
MPV_LANGUAGE_DIRECTORY = LANGUAGE_DIRECTORY / "mpv"
ENGLISH_FILE = "English.txt"
CHINESE_FILE = "简体中文.txt"
CHINESE_FILES = {
    "zh": CHINESE_FILE,
    "zt": "繁體中文.txt",
    "zh-tw": "繁體中文（台灣）.txt",
    "zh-hk": "繁體中文（香港）.txt",
}
_ESCAPES = {"n": "\n", "s": " ", "\\": "\\"}


def read_catalog(path: Path) -> list[str]:
    # A blank line still owns its position. Only remove the physical line ending.
    with path.open(encoding="utf-8-sig") as stream:
        return [re.sub(r"\\([ns\\])", lambda match: _ESCAPES[match[1]], line.removesuffix("\n"))
                for line in stream]


def _fields(text):
    # Named fields can move in a translation, but their formatting must survive.
    return sorted((name, spec, conversion or "") for _, name, spec, conversion in Formatter().parse(text)
                  if name is not None)


def _encode_line(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("\n", "\\n")
    body = escaped.rstrip(" ")
    return body + "\\s" * (len(escaped) - len(body))


class Catalogs:
    def __init__(self, directory: Path, user_directory: Path | None = None, *, player: bool = False):
        self.player = player
        if user_directory is not None and user_directory.resolve() == directory.resolve():
            user_directory = None
        self.language_directory = user_directory
        self.user_directory = None
        if user_directory is not None:
            self.user_directory = user_directory.parent / "edits/mpv" if player else user_directory / "edits"
            if self.user_directory.resolve() in (directory.resolve(), user_directory.resolve()):
                self.user_directory = None
        self.baselines = {}
        self._import_files: dict[str, list[str]] = {}
        self.languages = {"en": Path(ENGLISH_FILE).stem}
        self.errors = []
        self.line_numbers = {}
        self.originals = {"en": []}
        self.texts = {}
        self.messages = {"en": []}
        self._user_files: dict[str, list[str]] = {}
        self._translated_rows = {}
        self._invalid = {}
        try:
            english = read_catalog(directory / ENGLISH_FILE)
            if not english:
                raise ValueError("Empty language file")
            for row, text in enumerate(english):
                if not text.strip():
                    english[row] = ""
                    continue
                if text in self.line_numbers:
                    raise ValueError(f"Duplicate source on line {row + 1}")
                self.line_numbers[text] = row
            self._signatures = [_fields(text) for text in english]
        except (OSError, ValueError) as exc:
            self.errors.append(f"{ENGLISH_FILE}: {exc}")
            self.line_numbers.clear()
            return

        # The shipped English source is the lookup index even when its display text changes.
        self.originals["en"] = english
        self.texts["en"] = english
        self.baselines["en"] = english
        # Installed translations and imported files are read-only. Only the last layer is editable.
        for folder in (directory, self.language_directory, self.user_directory):
            if folder is None:
                continue
            for path in sorted(folder.glob("*.txt"), key=lambda p: (p.name != CHINESE_FILE, p.stem.casefold())):
                if path == directory / ENGLISH_FILE:
                    continue
                code = {ENGLISH_FILE: "en", CHINESE_FILE: "zh"}.get(path.name, path.stem)
                if path.stem in ("en", "zh"):
                    self.errors.append(f"{path.name}: reserved language name")
                    continue
                try:
                    lines = read_catalog(path)
                except (OSError, ValueError) as exc:
                    self.errors.append(f"{path}: {exc}")
                    continue
                texts = self._aligned(lines, self.baselines.get(code))
                if folder == directory:
                    self.originals[code] = self.baselines[code] = texts
                elif folder == self.language_directory:
                    self._import_files[code] = lines
                    self.baselines[code] = texts
                else:
                    # Keep the actual file for conflict checks, rollback and newer trailing entries.
                    self._user_files[code] = lines
                self.languages[code] = path.stem
                self.texts[code] = texts
                invalid = {row for row in self.line_numbers.values() if not self.valid(row, texts[row], code)}
                self._invalid[code] = invalid
                for row in sorted(invalid):
                    self.errors.append(f"{path}:{row + 1}: missing text or invalid format fields")
        self._refresh()

    def _aligned(self, lines: list[str], defaults: list[str] | None) -> list[str]:
        # Missing trailing lines inherit the installed language. Explicit blanks still use English.
        english = self.originals["en"]
        texts = lines[:len(english)]
        if len(texts) < len(english):
            texts.extend(defaults[len(texts):] if defaults is not None else [""] * (len(english) - len(texts)))
        for row, source in enumerate(english):
            if not source:
                texts[row] = ""
        return texts

    def valid(self, row: int, text: str, code: str) -> bool:
        if not text.strip():
            return code != "en"
        if self.player:
            # Tabs and line breaks delimit menu commands. uosc and the project scripts use Lua string.format.
            if any(char in text for char in "\0\t\r\n\v\f\x85\u2028\u2029"):
                return False
            if re.findall(r"%(?:.|$)", text) != re.findall(r"%(?:.|$)", self.originals["en"][row]):
                return False
        if "{" not in text and "}" not in text:
            return not self._signatures[row]
        try:
            return _fields(text) == self._signatures[row]
        except ValueError:
            return False

    def _refresh(self):
        # Blank translations follow the edited English text. Never use an override as a source key.
        messages = {}
        for code, texts in self.texts.items():
            fallback = self.originals["en"] if code == "en" else messages["en"]
            invalid = self._invalid.get(code, ())
            messages[code] = [text if text.strip() and row not in invalid else fallback[row]
                              for row, text in enumerate(texts)]
        self.messages = messages
        reverse = {}
        for texts in messages.values():
            for row, text in enumerate(texts):
                if text and text not in self.line_numbers:
                    reverse.setdefault(text, row)
        self._translated_rows = reverse

    def translate(self, text: str, language: str) -> str:
        row = self.line_numbers.get(text)
        if row is None:
            row = self._translated_rows.get(text)
        if row is None:
            return text
        return self.messages.get(language, self.messages["en"])[row]

    def check_addition(self, name: str) -> None:
        if not self.language_directory or not self.user_directory:
            raise ValueError(translate_text("The language folder must be separate from the built-in files."))
        if (not name.strip() or name.casefold() in (".", "..", "en", "zh") or any(c in name for c in '/\\:\0')
                or any(name.casefold() == existing.casefold() for existing in self.languages.values())
                or any((folder / (name + ".txt")).exists() for folder in (self.language_directory, self.user_directory))):
            raise ValueError(translate_text("Cannot add {language}. Choose a new language.").format(language=name))

    def _changes(self, edits: dict[str, list[str]], additions: dict[str, list[str]]):
        size = len(self.originals["en"])
        for code, lines in edits.items():
            adding = code in additions
            if not adding and lines == self.texts[code]:
                continue
            if self.user_directory is None:
                raise ValueError(translate_text("The language folder must be separate from the built-in files."))
            if adding:
                self.check_addition(code)
            name = code if adding else self.languages[code]
            texts = self._aligned(lines, self.texts.get(code))
            for row in self.line_numbers.values():
                if not self.valid(row, texts[row], code) or (adding and not self.valid(row, additions[code][row], code)):
                    if self.player:
                        raise ValueError(translate_text(
                            "Invalid mpv text in {language} on line {line}. Use a single line and keep the formatting placeholders."
                        ).format(language=name, line=row + 1))
                    raise ValueError(translate_text(
                        "{language}, line {line}: keep the original placeholders and do not leave English blank."
                    ).format(language=name, line=row + 1))
            source = self.language_directory / (name + ".txt")
            path = self.user_directory / source.name
            if source.resolve() == path.resolve() or path.is_symlink():
                raise ValueError(translate_text("The language folder must be separate from the built-in files."))
            previous = self._user_files.get(code)
            imported = self._import_files.get(code)
            for file, original in ((source, imported), (path, previous)):
                if (read_catalog(file) if file.exists() else None) != original:
                    raise ValueError(translate_text("The language file changed on disk. Restart before editing {path}.").format(
                        path=file))
            if adding:
                yield code, source, additions[code], True
            baseline = additions[code] if adding else self.baselines.get(code)
            # Keep extra rows from a newer release unless the original already owns the same tail.
            extra = lines[size:] or (previous or imported or [])[size:]
            if texts == baseline and extra == (imported or [])[size:]:
                if previous is not None:
                    yield code, path, None, False
                continue
            yield code, path, texts + extra, False

    def save(self, edits: dict[str, list[str]], *, player_edits: dict[str, list[str]] | None = None,
             additions: dict[str, dict[str, list[str]]] | None = None) -> None:
        """Validate both groups before writing, then publish their changes together."""
        groups = {self: edits}
        if player_edits is not None:
            groups[mpv_catalogs()] = player_edits
        pending = []
        for group, draft in groups.items():
            new = (additions or {}).get("mpv" if group.player else "ui", {})
            pending.extend((group, *change) for change in group._changes(draft, new))
        written = []
        try:
            for group, code, path, texts, new in pending:
                _write_language(path, texts, create=new)
                written.append((path, group._user_files.get(code)))
        except OSError:
            for path, previous in reversed(written):
                _write_language(path, previous)
            raise

        for group, code, _, texts, new in pending:
            group._invalid.pop(code, None)
            if new:
                group.languages[code] = code
                group._import_files[code] = group.baselines[code] = group.texts[code] = texts
            elif texts is None:
                group._user_files.pop(code, None)
                group.texts[code] = group.baselines[code]
            else:
                group._user_files[code] = texts
                group.texts[code] = texts[:len(group.originals["en"])]
        for group in {change[0] for change in pending}:
            group._refresh()


def _write_language(path: Path, texts: list[str] | None, *, create=False):
    if texts is None:
        path.unlink(missing_ok=True)
        return
    content = "".join(_encode_line(text) + "\n" for text in texts)
    if not create:
        write_text_atomic(path, content)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open("x", encoding="utf-8", newline="\r\n")
    try:
        with stream:
            stream.write(content)
    except OSError:
        path.unlink(missing_ok=True)
        raise


@cache
def catalogs() -> Catalogs:
    # app_config uses translate_text while parsing user preferences.
    from .app_config import app_config_path, application_support_directory

    loaded = Catalogs(application_support_directory() / LANGUAGE_DIRECTORY, app_config_path().parent / "languages")
    for error in loaded.errors:
        warnings.warn(error, stacklevel=2)
    return loaded


@cache
def mpv_catalogs() -> Catalogs:
    from .app_config import app_config_path, application_support_directory

    loaded = Catalogs(application_support_directory() / MPV_LANGUAGE_DIRECTORY,
                      app_config_path().parent / "languages/mpv", player=True)
    # A new interface language can be translated in the editor before its player file exists.
    for code, name in catalogs().languages.items():
        if code not in loaded.originals:
            # Restoring a user-only player translation should recover the native text even after a restart.
            loaded.originals[code] = [""] * len(loaded.originals["en"])
        loaded.baselines.setdefault(code, loaded.originals[code])
        if code not in loaded.languages:
            loaded.languages[code] = name
            loaded.texts[code] = loaded.originals[code]
            loaded.messages[code] = loaded.messages["en"]
    for error in loaded.errors:
        warnings.warn(error, stacklevel=2)
    return loaded


def _terminal_err_stream():
    """Prefer the interpreter's original stderr so tracebacks stay copyable when launched from a TTY."""
    s = getattr(sys, '__stderr__', None) or sys.stderr
    return s


def translate_text(text: str, language: Optional[str] = None) -> str:
    if not isinstance(text, str):
        return text
    # Translate templates before inserting file paths, titles or other user data.
    return catalogs().translate(text, language or _core_settings.CURRENT_UI_LANGUAGE)


def sp_debug_log(message: str) -> None:
    """
    Lightweight SP debug logger.
    Enable with SP_DEBUG=1/true/yes/on in environment.
    """
    try:
        enabled = str(os.environ.get('SP_DEBUG', '')).strip().lower() in ('1', 'true', 'yes', 'on')
        if not enabled:
            return
        print(f'[SP-DEBUG] {message}', file=_terminal_err_stream(), flush=True)
    except Exception:
        pass
