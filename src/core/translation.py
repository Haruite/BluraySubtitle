"""Convert Chinese variants with OpenCC and translate other language pairs with LibreTranslate."""

from dataclasses import dataclass
from functools import cache
from http.client import HTTPException
import json
import os
from pathlib import Path, PurePosixPath
import re
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile

from src.core.i18n import CHINESE_FILES, translate_text
from src.core.translation_download import TranslationCancelled, check_cancel, download
from src.core.translation_engine import load_engine


# Argos supplies the language models. OpenCC handles regional terminology.
LANGUAGES = tuple("ar az bg bn ca cs da de el en eo es et eu fa fi fr ga gl he hi hu id it ja ko ky lt lv "
                  "ms nb nl pb pl pt ro ru sk sl sq sv sw th tl tr uk ur vi".split()) + tuple(CHINESE_FILES)
FROM_SIMPLIFIED = {"zt": "s2t", "zh-tw": "s2twp", "zh-hk": "s2hkp"}
TO_SIMPLIFIED = {"zt": "t2s", "zh-tw": "tw2sp", "zh-hk": "hk2sp"}
INDEX = ("https://raw.githubusercontent.com/argosopentech/argospm-index/main/index.json",
         "https://cdn.jsdelivr.net/gh/argosopentech/argospm-index@main/index.json")
MODEL_ROOT = "https://argos-net.com/v1/"
PROTECTED = re.compile(r"([\n\r\t]+|https?://[^\s{}]+|</?[a-zA-Z][^<>\n]*>|--[\w-]+)")
FIELD = re.compile(r"(\{[^{}]*\}%?|%s|%)")
MARKER = re.compile(r"987\d\d")
SHORTCUT = re.compile(r"&([A-Za-z0-9])")


@dataclass(frozen=True)
class TranslationRequest:
    directory: Path
    source: str
    target: str
    groups: dict[str, list[str]]
    english: dict[str, list[str]]
    native: dict[str, str]

    @property
    def chinese_conversion(self) -> bool:
        return self.source in CHINESE_FILES and self.target in CHINESE_FILES

    def route(self) -> list[tuple[str, str]]:
        """Return just the model downloads, with no Argos steps for Chinese conversions."""
        if self.source not in LANGUAGES or self.target not in LANGUAGES or self.source == self.target:
            raise ValueError(translate_text("Choose two different supported languages."))
        if self.chinese_conversion:
            return []
        # Argos has one Traditional Chinese input. For regional outputs, apply the OpenCC
        # vocabulary to Simplified Chinese after machine translation.
        source = "zt" if self.source in ("zh-tw", "zh-hk") else self.source
        target = "zh" if self.target in ("zh-tw", "zh-hk") else self.target
        if "en" in (source, target):
            return [(source, target)]
        if {self.source, self.target} == {"pt", "es"}:
            direct = [(self.source, self.target)]
            if any(key and not text.strip() and not (group == "mpv" and key in self.native)
                   for group, lines in self.groups.items()
                   for key, text in zip(self.english[group], lines, strict=True)):
                direct.append(("en", self.target))
            return direct
        return [(source, "en"), ("en", target)]


@cache
def _model_index():
    for url in INDEX:
        try:
            with urlopen(url, timeout=10) as response:
                index = json.loads(response.read(1024 * 1024))
            if isinstance(index, list):
                return index
            raise ValueError(url)
        except (OSError, HTTPException, ValueError) as error:
            last_error = error
    raise OSError(translate_text("Could not load the LibreTranslate model list. {error}").format(error=last_error))


def _install(archive, target, source, destination, cancelled):
    """Copy just the tokenizer and inference files under a verified package root."""
    with ZipFile(archive) as package:
        entries = [name for name in package.namelist() if name.endswith("/metadata.json") and name.count("/") == 1]
        if len(entries) != 1:
            raise ValueError(translate_text("The LibreTranslate model is incomplete."))
        metadata = entries[0]
        prefix = metadata.removesuffix("metadata.json")
        info = json.loads(package.read(metadata))
        if (info.get("from_code"), info.get("to_code")) != (source, destination):
            raise ValueError(translate_text("The downloaded model has the wrong language pair."))
        for item in package.infolist():
            if not item.filename.startswith(prefix) or item.is_dir():
                continue
            relative = item.filename[len(prefix):]
            if relative not in ("metadata.json", "sentencepiece.model", "bpe.model") and not (
                    re.fullmatch(r"model/[\w.-]+", relative) and PurePosixPath(relative).suffix in (".bin", ".json", ".txt")):
                continue
            path = target / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with package.open(item) as data, path.open("xb") as output:
                while chunk := data.read(256 * 1024):
                    check_cancel(cancelled)
                    output.write(chunk)
    if not (target / "model/model.bin").is_file() or not any(
            (target / file).is_file() for file in ("sentencepiece.model", "bpe.model")):
        raise ValueError(translate_text("The LibreTranslate model is incomplete."))


def _open_model(path, pair, models, progress, cancelled):
    source, target = pair
    sentencepiece = path / "sentencepiece.model"
    Translator, tokenizers, SentencePieceProcessor = load_engine(
        models, progress, cancelled, bpe=not sentencepiece.is_file())
    metadata = json.loads((path / "metadata.json").read_bytes())
    if (metadata["from_code"], metadata["to_code"]) != (source, target):
        raise ValueError(translate_text("The downloaded model has the wrong language pair."))
    if sentencepiece.is_file():
        tokenizer = tokenizers.SentencePieceTokenizer(sentencepiece)
        # SentencePiece's native Windows file loader fails on non-ASCII configuration paths.
        tokenizer.processor = SentencePieceProcessor(model_proto=tokenizer.model_file.read_bytes())
    else:
        tokenizer = tokenizers.BPETokenizer(path / "bpe.model", source, target)
    tokenizer.encode("Test")
    model = Translator(str(path / "model"), device="cpu", compute_type="auto",
                       intra_threads=min(os.cpu_count() or 1, 4))
    return model, tokenizer, metadata.get("target_prefix", "")


def _model(directory, pair, progress, cancelled):
    source, target = pair
    label = f"{source} → {target}"
    installed = directory / f"{source}_{target}"
    if installed.is_dir():
        return _open_model(installed, pair, directory, progress, cancelled)
    # Resolve the native runtime before downloading a large language model.
    load_engine(directory, progress, cancelled)
    check_cancel(cancelled)
    progress(translate_text("Looking up the model for {pair}…").format(pair=label), 0, 0)
    entry = next((item for item in _model_index()
                  if item.get("from_code") == source and item.get("to_code") == target), None)
    prefix = f"translate-{source}_{target}-"
    link = next((url for url in entry["links"] if url.startswith(MODEL_ROOT + prefix)
                 and re.fullmatch(r"[\w.-]+\.argosmodel", url[len(MODEL_ROOT):])), None) if entry else None
    if not link:
        raise ValueError(translate_text("No LibreTranslate model is available for {pair}.").format(pair=label))

    def downloading(done, total):
        progress(translate_text("Downloading {pair} · {size:.1f} MiB").format(pair=label, size=done / 1048576),
                 done, total)

    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory) as tmp:
        archive = Path(tmp) / "model.zip"
        stage = Path(tmp) / "model"
        downloading(0, 0)
        download(link, archive, downloading, cancelled)
        check_cancel(cancelled)
        progress(translate_text("Checking the model for {pair}…").format(pair=label), 0, 0)
        try:
            _install(archive, stage, source, target, cancelled)
        except BadZipFile as error:
            raise ValueError(translate_text("The LibreTranslate model is incomplete.")) from error
        check_cancel(cancelled)
        engine = _open_model(stage, pair, directory, progress, cancelled)
        check_cancel(cancelled)
        stage.rename(installed)
    return engine


def _parts(text: str, *, menu: bool):
    """Leave line breaks, markup, padding and menu accelerators outside the model."""
    shortcut = SHORTCUT.search(text) if menu else None
    if shortcut:
        text = re.sub(r"\s*\(&[A-Za-z0-9]\)", "", text)
        text = SHORTCUT.sub(r"\1", text)
    for index, part in enumerate(PROTECTED.split(text)):
        if not part:
            continue
        core = part.strip()
        if index % 2 or not any(char.isalpha() for char in FIELD.sub("", core)) or re.fullmatch(r"[A-Z0-9./_+-]+", core):
            yield False, part
            continue
        yield False, part[:len(part) - len(part.lstrip())]
        yield True, core
        yield False, part[len(part.rstrip()):]
    if shortcut:
        yield False, f" (&{shortcut[1].upper()})"


def _infer(engine, inputs, cancelled):
    """Preserve sentence context with numeric markers. Retry pieces only if the model changed a marker."""
    model, tokenizer, prefix = engine
    unique = list(dict.fromkeys(inputs))
    prepared = []
    fields = {}
    for text in unique:
        values = FIELD.findall(text)
        fields[text] = {f"987{i:02}": field for i, field in enumerate(values)}
        markers = iter(fields[text])
        prepared.append(FIELD.sub(lambda _: next(markers), text))
    tokens = [tokenizer.encode(text) for text in prepared]
    results = model.translate_batch(tokens, target_prefix=[[prefix]] * len(tokens) if prefix else None,
                                    replace_unknowns=True, beam_size=2, length_penalty=0.2, no_repeat_ngram_size=4,
                                    max_input_length=0, max_decoding_length=min(768, 32 + max(map(len, tokens)) * 3))
    outputs = {}
    retry = {}
    for text, result in zip(unique, results, strict=True):
        value = tokenizer.decode(result.hypotheses[0]).removeprefix(prefix).strip()
        markers = fields[text]
        if (not value or re.search(r"[{}%\r\n\t\0]|(.{1,12})\1{5,}", value)
                or sorted(MARKER.findall(value)) != sorted(markers)):
            if markers:
                retry[text] = FIELD.split(text)
            else:
                outputs[text] = text
        else:
            outputs[text] = MARKER.sub(lambda m: markers[m[0]], value)

    if retry:
        check_cancel(cancelled)
        pieces = [part.strip() for parts in retry.values() for part in parts[::2] if any(c.isalpha() for c in part)]
        translated = _infer(engine, pieces, cancelled) if pieces else {}
        for text, parts in retry.items():
            for index in range(0, len(parts), 2):
                core = parts[index].strip()
                if core in translated:
                    parts[index] = parts[index].replace(core, translated[core])
            outputs[text] = "".join(parts)
    return outputs


def _convert_chinese(groups, source, target, progress, cancelled):
    """Apply regional terms to complete strings, preserving literal fields and reserved rows."""
    try:
        from opencc import OpenCC
    except (ImportError, OSError) as error:
        raise RuntimeError(translate_text("OpenCC is unavailable. {error}").format(error=error)) from error

    profiles = []
    # Regional vocabularies need their reverse phrase dictionary before changing regions.
    if source in ("zh-tw", "zh-hk") or target == "zh":
        profiles.append(TO_SIMPLIFIED[source])
    if target != "zh":
        profiles.append(FROM_SIMPLIFIED[target])
    converters = [OpenCC(profile) for profile in profiles]
    total = sum(len(lines) for lines in groups.values())
    label = translate_text("Converting Chinese with OpenCC…")
    done = 0
    result = {}
    for group, lines in groups.items():
        output = []
        for text in lines:
            check_cancel(cancelled)
            if done % 64 == 0:
                progress(label, done, total)
            parts = FIELD.split(text)
            for index in range(0, len(parts), 2):
                for converter in converters:
                    parts[index] = converter.convert(parts[index])
            output.append("".join(parts))
            done += 1
        result[group] = output
    progress(label, done, total)
    return result


def translate_groups(request: TranslationRequest, progress, cancelled, *, models=None):
    """Translate each distinct fragment once per direction, then rebuild the aligned drafts."""
    route = request.route()
    check_cancel(cancelled)
    if request.chinese_conversion:
        return _convert_chinese(request.groups, request.source, request.target, progress, cancelled)
    rows = {}
    phrases = {}
    for group, originals in request.english.items():
        for row, key in enumerate(originals):
            if not key or (group == "mpv" and key in request.native):
                continue
            source = request.groups[group][row]
            language = route[0][0]
            if not source.strip():
                source, language = key, "en"
            parts = list(_parts(source, menu=group == "mpv"))
            rows[group, row] = (language, parts)
            for translate, part in parts:
                if translate:
                    phrases[language, part] = part

    for source, target in route:
        check_cancel(cancelled)
        selected = [key for key in phrases if key[0] == source or
                    (source == "en" and (key[0], "en") in route)]
        if not selected:
            continue
        # Sequential gallery OCR can reuse a model for the lifetime of a single export.
        pair = source, target
        engine = models.get(pair) if models is not None else None
        if engine is None:
            engine = _model(request.directory, pair, progress, cancelled)
            if models is not None:
                models[pair] = engine
        label = translate_text("Translating {pair}").format(pair=f"{source} → {target}")
        inputs = list(dict.fromkeys(phrases[key] for key in selected))
        outputs = {}
        for start in range(0, len(inputs), 24):
            check_cancel(cancelled)
            progress(label, start, len(inputs))
            batch = inputs[start:start + 24]
            outputs.update(_infer(engine, batch, cancelled))
        for key in selected:
            phrases[key] = outputs[phrases[key]]
        del engine
        progress(label, len(inputs), len(inputs))
    check_cancel(cancelled)
    result = {group: [""] * len(lines) for group, lines in request.english.items()}
    for (group, row), (language, parts) in rows.items():
        result[group][row] = "".join(phrases[language, part] if translate else part for translate, part in parts)
    if request.target in ("zh-tw", "zh-hk"):
        return _convert_chinese(result, "zh", request.target, progress, cancelled)
    return result
