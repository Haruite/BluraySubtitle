"""Ratchet checks for the repository's English-source and i18n rules.

The user-visible call detection is intentionally conservative. It covers common Qt
widget constructors, message boxes, text setters, and terminal output calls. The
baseline allows existing debt to decrease while rejecting new text or additional
occurrences. Moving existing code between files does not increase debt.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import sys
import tokenize
from collections import Counter
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.i18n import CHINESE_FILE, CHINESE_FILES, LANGUAGE_DIRECTORY, MPV_LANGUAGE_DIRECTORY, Catalogs
from src.runtime.mpv_menu import SCRIPT_TEXT


# These errors are returned by tsMuxeR and translated at the reporting boundary.
EXTERNAL_MESSAGES = {"Incomplete PAT at end of clip", "Incomplete or changed PMT at end of clip"}
BASELINE_PATH = Path("tools/i18n_audit_baseline.json")
WIDGET_TEXT_CALLS = {"QLabel", "QPushButton", "QCheckBox", "QGroupBox"}
MESSAGE_BOX_CALLS = {"information", "warning", "critical"}
TEXT_SETTER_CALLS = {"setWindowTitle", "setText", "setLabelText"}
OUTPUT_CALLS = {"print", "print_terminal_line"}


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    text: str


def _record_sources(tree: ast.Module, used: set[str]) -> None:
    # A fragment of an interpolated string is never passed to the translator on its own.
    fragments = {part for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in node.values}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node not in fragments:
            used.add(node.value)
            if "_" in node.value:
                # Table headers without an explicit label are derived from their column keys.
                used.add(node.value.replace("_", " "))


def _is_translation_call(node: ast.Call) -> bool:
    function = node.func
    return (
        isinstance(function, ast.Attribute) and function.attr == "t"
    ) or (
        isinstance(function, ast.Name) and function.id in {"translate_text", "t", "tr", "translate"}
    )


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def _literal_fragments(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        return [
            value.value
            for value in node.values
            if isinstance(value, ast.Constant) and isinstance(value.value, str)
        ]
    return []


def _visible_argument_indexes(node: ast.Call) -> list[int]:
    name = _call_name(node)
    if name in WIDGET_TEXT_CALLS or name in TEXT_SETTER_CALLS:
        return [0]
    if name in MESSAGE_BOX_CALLS:
        return [1, 2]
    if name in OUTPUT_CALLS:
        return list(range(len(node.args)))
    return []


def _has_visible_text(text: str) -> bool:
    return bool(text.strip()) and any(character.isalpha() for character in text)


def audit_findings(project_root: Path = PROJECT_ROOT, *, catalog: Catalogs | None = None,
                   used: set[str] | None = None) -> dict[str, Counter[Finding]]:
    """Collect path/text counters for diagnostics and repository-wide debt totals."""
    catalog = catalog or Catalogs(project_root / LANGUAGE_DIRECTORY)
    english_sources = catalog.line_numbers
    findings = {
        "chinese_source_strings": Counter(),
        "unmapped_translation_calls": Counter(),
        "chinese_comments": Counter(),
        "direct_user_visible_strings": Counter(),
    }
    for module_path in sorted((project_root / "src").rglob("*.py")):
        relative_path = module_path.relative_to(project_root).as_posix()
        source_text = module_path.read_text(encoding="utf-8-sig")
        tree = ast.parse(source_text, filename=str(module_path))
        if used is not None:
            _record_sources(tree, used)
        for token in tokenize.generate_tokens(io.StringIO(source_text).readline):
            if token.type == tokenize.COMMENT and any(
                "\u4e00" <= character <= "\u9fff" for character in token.string
            ):
                findings["chinese_comments"][Finding(relative_path, token.string)] += 1
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                # Language names are filenames and always use native spelling.
                and not (relative_path == "src/core/i18n.py" and node.value in CHINESE_FILES.values())
                and any("\u4e00" <= character <= "\u9fff" for character in node.value)
            ):
                findings["chinese_source_strings"][Finding(relative_path, node.value)] += 1
            if not isinstance(node, ast.Call) or not _is_translation_call(node) or not node.args:
                continue
            source = node.args[0]
            if isinstance(source, ast.Constant) and isinstance(source.value, str):
                if source.value not in english_sources:
                    findings["unmapped_translation_calls"][Finding(relative_path, source.value)] += 1
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for argument_index in _visible_argument_indexes(node):
                if argument_index >= len(node.args):
                    continue
                argument = node.args[argument_index]
                if isinstance(argument, ast.Call) and _is_translation_call(argument):
                    continue
                for text in _literal_fragments(argument):
                    if _has_visible_text(text):
                        findings["direct_user_visible_strings"][Finding(relative_path, text)] += 1
    return findings


def write_baseline(project_root: Path = PROJECT_ROOT) -> Path:
    findings = audit_findings(project_root)
    payload = {
        rule: [
            {"path": finding.path, "text": finding.text, "count": count}
            for finding, count in sorted(counter.items())
        ]
        for rule, counter in sorted(findings.items())
    }
    path = project_root / BASELINE_PATH
    content = json.dumps(payload, ensure_ascii=True, indent=2).replace("\n", "\r\n") + "\r\n"
    path.write_bytes(content.encode("utf-8"))
    return path


def _load_baseline(project_root: Path) -> dict[str, Counter[Finding]]:
    path = project_root / BASELINE_PATH
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {
        rule: Counter(
            {
                Finding(entry["path"], entry["text"]): int(entry["count"])
                for entry in entries
            }
        )
        for rule, entries in raw.items()
    }


def audit_errors(project_root: Path = PROJECT_ROOT, *, check_unused: bool = False) -> list[str]:
    catalog = Catalogs(project_root / LANGUAGE_DIRECTORY)
    player = Catalogs(project_root / MPV_LANGUAGE_DIRECTORY, player=True)
    errors = []
    for directory, group in ((LANGUAGE_DIRECTORY, catalog), (MPV_LANGUAGE_DIRECTORY, player)):
        errors.extend(group.errors)
        if not (project_root / directory / CHINESE_FILE).is_file():
            errors.append(f"Missing language file: {directory / CHINESE_FILE}")
        elif "zh" in group.texts:
            for row in group.line_numbers.values():
                if not group.texts["zh"][row].strip():
                    errors.append(f"{directory / CHINESE_FILE}:{row + 1}: missing translation")
    for script, messages in SCRIPT_TEXT.items():
        for message in messages.values():
            if message not in player.line_numbers:
                errors.append(f"{script}: missing mpv message {message!r}")
    used = set(EXTERNAL_MESSAGES) if check_unused else None
    current = audit_findings(project_root, catalog=catalog, used=used)
    if used is not None:
        for folder in ("tools", "resource"):
            for path in (project_root / folder).rglob("*.py"):
                if path.resolve() != Path(__file__).resolve():
                    _record_sources(ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path)), used)
        for text, row in catalog.line_numbers.items():
            if text not in used:
                errors.append(f"English.txt:{row + 1}: possibly unused translation {text!r}")
    baseline = _load_baseline(project_root)
    for rule, current_counter in current.items():
        current_by_text: Counter[str] = Counter()
        baseline_by_text: Counter[str] = Counter()
        for finding, count in current_counter.items():
            current_by_text[finding.text] += count
        for finding, count in baseline.get(rule, Counter()).items():
            baseline_by_text[finding.text] += count
        for finding_text, count in sorted((current_by_text - baseline_by_text).items()):
            paths = sorted(
                finding.path
                for finding in current_counter
                if finding.text == finding_text
            )
            errors.append(
                f"{rule}: {finding_text!r} has {count} new occurrence(s); "
                f"current paths: {', '.join(paths)}"
            )
    return errors


def baseline_metrics(project_root: Path = PROJECT_ROOT) -> dict[str, tuple[int, int]]:
    baseline = _load_baseline(project_root)
    return {
        rule: (sum(counter.values()), len(counter))
        for rule, counter in baseline.items()
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write-baseline",
        action="store_true",
        help="Replace the audit baseline with the current findings.",
    )
    parser.add_argument(
        "--unused",
        action="store_true",
        help="Also flag messages with no source literal, derived table header or known external reference.",
    )
    args = parser.parse_args()
    if args.write_baseline:
        path = write_baseline()
        print(f"Wrote i18n audit baseline: {path}")
        return 0
    errors = audit_errors(check_unused=args.unused)
    if errors:
        print("i18n audit failed:")
        for error in errors:
            print(f"- {error}")
        return 1
    if args.unused:
        print("No potentially unused translations found.")
    metrics = baseline_metrics()
    summary = ", ".join(
        f"{rule}={occurrences} occurrence(s) in {unique} path/text item(s)"
        for rule, (occurrences, unique) in sorted(metrics.items())
    )
    print(f"i18n ratchet passed ({summary}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
