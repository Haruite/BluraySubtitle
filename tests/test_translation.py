"""Critical boundaries for offline translation and language data installation."""

from hashlib import sha256
from importlib.util import find_spec
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from src.core import disc_translation, romaji, translation, translation_download, translation_engine
from src.core.i18n import LANGUAGE_DIRECTORY, MPV_LANGUAGE_DIRECTORY, Catalogs


class TranslationTests(unittest.TestCase):
    def test_disc_text_routes_japanese_before_translation_and_keeps_fields_separate(self):
        title = "\u9032\u6483\u306e\u5de8\u4eba"
        caption = "\u65e5\u672c\u8a9e"
        settings = disc_translation.DiscTranslation(
            enabled=True, target="en", romaji=True, tracks=False, readings=title + "=Shingeki no Kyojin")
        batch = disc_translation.DiscTextBatch(settings, Path("."))
        batch.add(1, "titles", title + " BD 01")
        batch.add(1, "chapters", caption, "ja")
        batch.add(1, "tracks", caption, "ja")
        batch.add(2, "disc", caption, "ja")
        batch.add(2, "titles", "Opening", "en")
        converter = SimpleNamespace(romaji=lambda text, **kw: {caption: "Nihongo"}[text])
        with patch.object(disc_translation, "romanizer", return_value=converter), \
                patch.object(translation, "_model", side_effect=AssertionError("unexpected model")):
            result = batch.translate(lambda *_: None, lambda: False)
        self.assertEqual(result[1], {("titles", title + " BD 01"): "Shingeki no Kyojin BD 01",
                                     ("chapters", caption): "Nihongo"})
        self.assertEqual(result[2], {("disc", caption): "Nihongo"})

    def test_incomplete_dictionary_is_not_published(self):
        metadata = {"urls": [{"packagetype": "sdist", "yanked": False,
                              "url": "https://files.pythonhosted.org/unidic.tar.gz",
                              "digests": {"sha256": "0" * 64}}]}
        with TemporaryDirectory() as folder, \
                patch.object(romaji, "urlopen", return_value=BytesIO(json.dumps(metadata).encode())), \
                patch.object(romaji, "download", side_effect=lambda url, path, *_: path.write_bytes(b"incomplete")):
            models = Path(folder)
            with self.assertRaises(ValueError):
                romaji._install(models, lambda *_: None, lambda: False)
            self.assertEqual(list(models.iterdir()), [])

    def test_bad_digest_or_failed_engine_import_cannot_publish_a_cache(self):
        with TemporaryDirectory() as temporary:
            models = Path(temporary) / "languages/models"
            root = translation_engine.engine_directory(models)
            archive = Path(temporary) / "component.zip"
            with ZipFile(archive, "w") as data:
                data.writestr("sentencepiece/data.bin", b"verified")
            native = {"component": "core", "local": str(archive), "sha256": sha256(archive.read_bytes()).hexdigest()}
            component = "core"
            # Exercise the same installer and receipt used by packaged native extensions.
            with patch.object(translation_engine, "_search_path", side_effect=ImportError("bad extension")):
                with self.assertRaises(ImportError):
                    translation_engine._activate(root, component, native, lambda *_: None, lambda: False)
            self.assertFalse(translation_engine.engine_installed(models))
            with patch.object(translation_engine, "_wheel", side_effect=AssertionError):
                native["sha256"] = "0" * 64
                with self.assertRaises(ValueError):
                    translation_engine._install(root, component, native, lambda *_: None, lambda: False)
            self.assertFalse(models.exists())

    def test_incomplete_transfer_resumes_and_wrong_pair_is_rejected(self):
        with TemporaryDirectory() as folder:
            archive = Path(folder) / "model.zip"
            data = BytesIO()
            with ZipFile(data, "w") as package:
                package.writestr("pair/metadata.json", '{"from_code":"fr","to_code":"en"}')
                package.writestr("pair/model/model.bin", b"model")
            raw = data.getvalue()
            first, second = BytesIO(raw[:12]), BytesIO(raw[12:])
            first.status, second.status = 200, 206
            first.headers = {"Content-Length": str(len(raw))}
            second.headers = {"Content-Length": str(len(raw) - 12), "Content-Range": f"bytes 12-{len(raw)-1}/{len(raw)}"}
            with patch.object(translation_download, "urlopen", side_effect=[first, second]) as fetch:
                translation_download.download("https://example.com/model", archive, lambda *_: None, lambda: False)
                self.assertEqual(fetch.call_args.args[0].get_header("Range"), "bytes=12-")
            self.assertEqual(archive.read_bytes(), raw)
            with self.assertRaises(ValueError):
                translation._install(archive, Path(folder) / "pair", "en", "fr", lambda: False)
            self.assertFalse((Path(folder) / "pair").exists())

    @unittest.skipUnless(find_spec("opencc"), "Requires OpenCC")
    def test_chinese_variants_preserve_fields_and_never_request_translation_models(self):
        with TemporaryDirectory() as folder, patch.object(translation, "_model", side_effect=AssertionError):
            models = Path(folder) / "models"
            # Use actual interface and player files, including reserved lines and keyboard shortcuts.
            root = Path(__file__).resolve().parents[1]
            ui = Catalogs(root / LANGUAGE_DIRECTORY)
            player = Catalogs(root / MPV_LANGUAGE_DIRECTORY, player=True)
            groups = {"ui": ui.texts["zh"], "mpv": player.texts["zh"]}
            english = {"ui": ui.originals["en"], "mpv": player.originals["en"]}
            converted = {}
            for target in ("zt", "zh-tw", "zh-hk"):
                request = translation.TranslationRequest(models, "zh", target, groups, english, {})
                result = translation.translate_groups(request, lambda *_: None, lambda: False)
                self.assertEqual(len(result["ui"]), len(english["ui"]))
                self.assertEqual(len(result["mpv"]), len(english["mpv"]))
                for group, catalog in (("ui", ui), ("mpv", player)):
                    for row, text in enumerate(result[group]):
                        self.assertEqual(bool(text), bool(groups[group][row]))
                        self.assertTrue(catalog.valid(row, text, target))
                converted[target] = result
            self.assertNotEqual(converted["zh-tw"], converted["zh-hk"])
            self.assertNotEqual(converted["zt"], converted["zh-hk"])
            self.assertFalse(models.exists())

    def test_pivot_preserves_fields_accelerators_and_blank_rows(self):
        class Model:
            def __init__(self, mapping):
                self.mapping = mapping

            def translate_batch(self, batch, **kwargs):
                return [SimpleNamespace(hypotheses=[self.mapping.get(text, text)]) for text in batch]

        # One model loses a field. The fragment retry must restore its exact format.
        first = Model({"Uno 98700": "One", "Uno": "One", "Dos": "Two", "Cap 98700": "Chapter 98700"})
        second = Model({"One 98700": "Un 98700", "Two": "Deux", "Chapter 98700": "Chapitre 98700"})
        tokenizer = SimpleNamespace(encode=str, decode=str)
        request = translation.TranslationRequest(
            Path("."), "es", "fr", {"ui": ["Uno {n:02d}", "", "Dos"], "mpv": ["&Dos", "Cap %s"]},
            {"ui": ["One {n:02d}", "", "Two"], "mpv": ["&Two", "Chapter %s"]}, {},
        )
        with patch.object(translation, "_model", side_effect=[(first, tokenizer, ""), (second, tokenizer, "")]):
            result = translation.translate_groups(request, lambda *_: None, lambda: False)
            self.assertEqual(result, {"ui": ["Un {n:02d}", "", "Deux"], "mpv": ["Deux (&D)", "Chapitre %s"]})
            with self.assertRaises(translation.TranslationCancelled):
                translation.translate_groups(request, lambda *_: None, lambda: True)
