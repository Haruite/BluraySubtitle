"""Behavior of user-installed language files and fallbacks."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.core.app_config import app_config_from_mapping, load_app_config, save_app_config
from src.core.i18n import Catalogs, LANGUAGE_DIRECTORY, catalogs, mpv_catalogs, read_catalog, translate_text


class LanguageFileTests(unittest.TestCase):
    def test_line_alignment_preserves_blank_lines_whitespace_and_format_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            english = r"File {index:02d}\n{path}" + "\nOpen\n{count} left\n" + r"Result:\s" + "\n"
            custom = r"{path}\n(file {index:02d})" + "\n\n{total} left\n" + r"Output:\s" + "\n"
            (directory / "English.txt").write_text(english, encoding="utf-8")
            (directory / "Sample.txt").write_text(custom, encoding="utf-8-sig")
            (directory / "Short.txt").write_text("\nView\n", encoding="utf-8")
            catalog = Catalogs(directory)
            self.assertEqual(catalog.translate("Open", "Short"), "View")
            self.assertEqual(catalog.translate("{count} left", "Short"), "{count} left")
            template = catalog.translate("File {index:02d}\n{path}", "Sample")
            self.assertEqual(template.format(path="/Open/movie", index=3), "/Open/movie\n(file 03)")
            self.assertEqual(catalog.translate("Open", "Sample"), "Open")
            self.assertEqual(catalog.translate("{count} left", "Sample").format(count=2), "2 left")
            self.assertEqual(catalog.translate("Result: ", "Sample"), "Output: ")

    def test_deleted_rows_and_different_length_overrides_survive_editing(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            personal = source / "languages"
            personal.mkdir()
            (source / "English.txt").write_text("Open\n\n\nSave {path}\nClose\n", encoding="utf-8")
            (source / "Sample.txt").write_text("View\n\n\nStore {path}\nExit\n", encoding="utf-8")
            (personal / "English.txt").write_text("Show\n", encoding="utf-8")
            (personal / "Sample.txt").write_text("See\nStale {field}\n", encoding="utf-8")
            longer = personal / "Long.txt"
            longer.write_text("Browse\nOld\nOld\nWrite {path}\nQuit\nFuture\n\nLater\n", encoding="utf-8")
            catalog = Catalogs(source, personal)
            self.assertFalse(catalog.errors)
            self.assertEqual(catalog.line_numbers, {"Open": 0, "Save {path}": 3, "Close": 4})
            self.assertEqual(catalog.translate("Open", "en"), "Show")
            self.assertEqual(catalog.translate("Open", "Sample"), "See")
            self.assertEqual(catalog.translate("Save {path}", "Sample"), "Store {path}")
            self.assertEqual(catalog.translate("Old", "en"), "Old")
            self.assertEqual(catalog.translate("Close", "Long"), "Quit")
            catalog.save({"Sample": ["See", "", "", "Keep {path}", "Exit"],
                          "Long": ["Browse", "", "", "Write {path}", "Exit"]})
            self.assertEqual(read_catalog(longer)[4:], ["Quit", "Future", "", "Later"])
            self.assertEqual(read_catalog(personal / "Sample.txt"), ["See", "Stale {field}"])
            self.assertEqual(read_catalog(personal / "edits/Long.txt")[4:], ["Exit", "Future", "", "Later"])
            self.assertEqual(read_catalog(personal / "edits/Sample.txt"), ["See", "", "", "Keep {path}", "Exit"])
            self.assertEqual(read_catalog(personal / "English.txt"), ["Show"])
            reloaded = Catalogs(source, personal)
            self.assertEqual(reloaded.translate("Save {path}", "Sample"), "Keep {path}")
            self.assertEqual(reloaded.translate("Close", "Long"), "Exit")

    def test_display_overrides_keep_the_original_english_index_and_only_write_changed_files(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            personal = source / "config/languages"
            english = source / "English.txt"
            english.write_text("Open\nSave {path}\n", encoding="utf-8")
            (source / "Sample.txt").write_text("View\nStore {path}\n", encoding="utf-8")
            catalog = Catalogs(source, personal)
            catalog.save(catalog.texts)
            self.assertFalse(personal.exists())
            catalog.save({"Sample": ["", r"Keep \n" + "\n{path} "]})
            self.assertFalse((personal / "edits" / english.name).exists())
            catalog.save({"en": ["Show", "Save {path}"]})
            self.assertEqual(english.read_text(encoding="utf-8"), "Open\nSave {path}\n")
            loaded = Catalogs(source, personal)
            self.assertEqual(loaded.translate("Open", "en"), "Show")
            self.assertEqual(loaded.translate("Open", "Sample"), "Show")
            self.assertEqual(loaded.translate("Save {path}", "Sample"), r"Keep \n" + "\n{path} ")
            loaded.save({"en": loaded.originals["en"]})
            self.assertFalse((personal / "edits" / english.name).exists())
            self.assertEqual(loaded.translate("Open", "Sample"), "Open")

    def test_invalid_or_concurrently_edited_language_does_not_overwrite_any_file(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            personal = source / "config/languages"
            personal.mkdir(parents=True)
            (source / "English.txt").write_text("Open {path}\n", encoding="utf-8")
            custom = personal / "Sample.txt"
            custom.write_text("Show {path}\n", encoding="utf-8")
            catalog = Catalogs(source, personal)
            with self.assertRaises(ValueError):
                catalog.save({"en": ["View {path}"], "Sample": ["View {file}"]})
            self.assertFalse((personal / "edits/English.txt").exists())
            custom.write_text("Display {path}\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                catalog.save({"en": ["View {path}"], "Sample": ["View {path}"]})
            self.assertFalse((personal / "edits/English.txt").exists())
            self.assertEqual(custom.read_text(encoding="utf-8"), "Display {path}\n")

    def test_invalid_player_edit_cannot_publish_the_other_group(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            personal = source / "user"
            (source / "mpv").mkdir()
            (source / "English.txt").write_text("Open\n", encoding="utf-8")
            (source / "mpv/English.txt").write_text("Chapter %s\n", encoding="utf-8")
            ui = Catalogs(source, personal)
            player = Catalogs(source / "mpv", personal / "mpv", player=True)
            with patch("src.core.i18n.mpv_catalogs", return_value=player):
                for invalid in ("Chapter", "Chapter %d", "Chapter %s\nQuit", "Chapter %s\tstop"):
                    with self.assertRaises(ValueError):
                        ui.save({"en": ["View"]}, player_edits={"en": [invalid]})
                self.assertFalse(personal.exists())
                ui.save({"en": ["View"]}, player_edits={"en": ["Part %s"]})
            self.assertEqual(read_catalog(personal / "edits/English.txt"), ["View"])
            self.assertEqual(read_catalog(personal / "edits/mpv/English.txt"), ["Part %s"])

    def test_player_only_overrides_can_be_restored_after_reloading_a_custom_language(self):
        with (tempfile.TemporaryDirectory() as folder,
              patch("src.core.app_config.application_support_directory", return_value=Path(folder)),
              patch("src.core.app_config.app_config_path", return_value=Path(folder) / "config.json")):
            source = Path(folder) / LANGUAGE_DIRECTORY
            (source / "mpv").mkdir(parents=True)
            (source / "English.txt").write_text("Open", encoding="utf-8")
            (source / "Sample.txt").write_text("View", encoding="utf-8")
            (source / "mpv/English.txt").write_text("Chapter %s", encoding="utf-8")
            for loader in (catalogs, mpv_catalogs):
                loader.cache_clear()
                self.addCleanup(loader.cache_clear)
            mpv_catalogs().save({"Sample": ["Section %s"]})
            mpv_catalogs.cache_clear()
            player = mpv_catalogs()
            self.assertEqual(player.translate("Chapter %s", "Sample"), "Section %s")
            player.save({"Sample": player.originals["Sample"]})
            self.assertFalse((Path(folder) / "languages/edits/mpv/Sample.txt").exists())
            self.assertEqual(player.translate("Chapter %s", "Sample"), "Chapter %s")

    def test_new_language_is_exclusive_and_corrections_can_be_removed_separately(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)
            personal = source / "languages"
            (source / "mpv").mkdir()
            (source / "English.txt").write_text("Open\n\nFile {name}\n", encoding="utf-8")
            (source / "mpv/English.txt").write_text("Chapter %s\n", encoding="utf-8")
            ui = Catalogs(source, personal)
            player = Catalogs(source / "mpv", personal / "mpv", player=True)
            new = {"ui": {"Sample": ["View", "", "Document {name}"]}, "mpv": {"Sample": ["Part %s"]}}
            edits = {"Sample": ["Browse", "", "Document {name}"]}
            competing = personal / "mpv/Sample.txt"
            competing.parent.mkdir(parents=True)
            competing.write_bytes(b"External %s")
            with patch("src.core.i18n.mpv_catalogs", return_value=player):
                with self.assertRaises(ValueError):
                    ui.save(edits, player_edits=new["mpv"], additions=new)
                self.assertEqual(competing.read_bytes(), b"External %s")
                self.assertFalse((personal / "Sample.txt").exists())
                competing.unlink()
                ui.save(edits, player_edits=new["mpv"], additions=new)
            self.assertEqual(read_catalog(personal / "Sample.txt"), new["ui"]["Sample"])
            self.assertEqual(read_catalog(competing), ["Part %s"])
            loaded = Catalogs(source, personal)
            self.assertEqual(loaded.translate("Open", "Sample"), "Browse")
            loaded.save({"Sample": loaded.baselines["Sample"]})
            self.assertFalse((personal / "edits/Sample.txt").exists())
            self.assertEqual(loaded.translate("Open", "Sample"), "View")

    def test_saved_language_can_be_removed_without_losing_other_preferences(self):
        with (tempfile.TemporaryDirectory() as folder,
              patch("src.core.app_config.application_support_directory", return_value=Path(folder)),
              patch("src.core.app_config.app_config_path", return_value=Path(folder) / "config.json")):
            directory = Path(folder) / LANGUAGE_DIRECTORY
            directory.mkdir(parents=True)
            (directory / "English.txt").write_text("Open", encoding="utf-8")
            language = directory / "Sample.txt"
            language.write_text("View", encoding="utf-8")
            catalogs.cache_clear()
            self.addCleanup(catalogs.cache_clear)
            path = Path(folder) / "config.json"
            config = app_config_from_mapping({"ui": {"language": "Sample", "theme": "dark"}})
            save_app_config(config, path)
            self.assertEqual(translate_text("Open", load_app_config(path).ui.language), "View")
            self.assertEqual(translate_text("/Open/movie", "Sample"), "/Open/movie")
            language.unlink()
            catalogs.cache_clear()
            ui = load_app_config(path).ui
            self.assertEqual((ui.language, ui.theme), ("en", "dark"))
