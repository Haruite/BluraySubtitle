"""Exercise dependency discovery and upgrades of the editable player configuration."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.core.mpv_plugins import PRESETS, RIFE_FILES, available_presets, plugin_filename
from src.runtime.mpv_menu import prepare_mpv_config
from tools.mpv.install import playback_files


class MpvPresetTests(unittest.TestCase):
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
