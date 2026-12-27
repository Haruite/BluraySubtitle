"""Exercise dependency discovery and upgrades of the editable player configuration."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.core.i18n import Catalogs, MPV_LANGUAGE_DIRECTORY
from src.core.mpv_plugins import PRESETS, RIFE_FILES, available_presets, plugin_filename
from src.runtime.mpv_menu import mpv_language_options, prepare_mpv_config
from tools.mpv.install import playback_files


class MpvPresetTests(unittest.TestCase):
    def test_player_overrides_extend_uosc_without_rewriting_menu_commands(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "player"
            native = config / "scripts/uosc/intl"
            native.mkdir(parents=True)
            (native / "fr.json").write_text(json.dumps({"Chapter %s": "Part %s", "Chapters": "Parts"}))
            menu = config / "menu.en.conf"
            original = "&Stop\tstop\thidden=pause\nCustom\tshow-text 'Mine'\n"
            menu.write_text(original, encoding="utf-8")
            personal = root / "languages/mpv"
            personal.mkdir(parents=True)
            (personal / "French.txt").write_text("", encoding="utf-8")
            player = Catalogs(Path(__file__).resolve().parents[1] / MPV_LANGUAGE_DIRECTORY, personal, player=True)
            draft = player.texts["French"].copy()
            draft[player.line_numbers["&Stop"]] = "End"
            draft[player.line_numbers["Chapter %s"]] = "Section %s"
            draft[player.line_numbers["Saved as default settings"]] = "Defaults saved"
            english = player.texts["en"].copy()
            english[player.line_numbers["Chapters"]] = "My chapters"
            player.save({"French": draft, "en": english})
            with patch("src.runtime.mpv_menu.mpv_catalogs", return_value=player):
                options, temporary = mpv_language_options("French", config)
            with temporary:
                args = dict(item.removeprefix("--script-opts-append=").split("=", 1) for item in options)
                path, locale = args["uosc-languages"].rsplit(",", 1)
                self.assertEqual(locale, "fr")
                self.assertEqual(json.loads(Path(path).read_bytes()), {"Chapter %s": "Section %s"})
                self.assertEqual(args["bluray_defaults-saved"], "Defaults saved")
                self.assertEqual(Path(args["select-menu_conf_path"]).read_text(encoding="utf-8"),
                                 original.replace("&Stop", "End (&S)"))
            self.assertEqual(menu.read_text(encoding="utf-8"), original)
            self.assertFalse(Path(path).exists())

    def test_missing_model_and_menu_upgrade_preserve_player_customizations(self):
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            plugins = runtime / "plugins"
            config = runtime / "user"
            assets = runtime / "mpv-defaults"
            for _, files in PRESETS.values():
                for filename in files:
                    path = plugins / plugin_filename(filename)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"installed")
            for target, content in playback_files(assets, plugins, "Profiles\t$profiles\n").items():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)

            model = plugins / RIFE_FILES[1]
            model.unlink()
            self.assertNotIn("rife", available_presets(plugins))
            prepare_mpv_config(runtime, config, plugins)
            menus = [config / f"menu.{language}.conf" for language in ("zh", "en")]
            command = "script-message-to bluray_vs toggle rife"
            for menu in menus:
                original = menu.read_text(encoding="utf-8")
                self.assertNotIn(command, original)
                menu.write_text(original + "Mine\tpause\n", encoding="utf-8")
            helper = config / "bluray-vs/filters.py"
            helper.write_text("# custom", encoding="utf-8")
            model.write_bytes(b"model")
            for _ in range(2):
                prepare_mpv_config(runtime, config, plugins)
            for menu in menus:
                updated = menu.read_text(encoding="utf-8")
                self.assertEqual(updated.count(command), 1)
                self.assertTrue(updated.endswith("Mine\tpause\n"))
            self.assertEqual(helper.read_text(encoding="utf-8"), "# custom")
