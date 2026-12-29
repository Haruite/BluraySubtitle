"""Focused contracts for persistent application settings."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from src.core.app_config import (
    GpuEncodePreferences,
    PathPreferences,
    UiPreferences,
    UserEncodePreset,
    app_config_from_mapping,
    default_app_config,
    load_app_config,
    read_ui_scale_percent,
    save_app_config,
)
from src.core.encode_presets import UserGpuEncodePreset
from src.core.tool_paths import TOOL_PATH_NAMES, require_tool_path, resolve_tool_paths, using_tool_paths


class AppConfigTests(unittest.TestCase):
    def test_video_container_defaults_to_mkv_and_round_trips_other_containers(self):
        self.assertEqual(app_config_from_mapping({}).remux.video_container, 'mkv')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'config.json'
            for kind in ('mp4', 'editions'):
                save_app_config(app_config_from_mapping({'remux': {'video_container': kind}}), path)
                self.assertEqual(load_app_config(path).remux.video_container, kind)
        with self.assertRaises(ValueError):
            app_config_from_mapping({'remux': {'video_container': 'unknown'}})

    def test_aac_migrates_an_explicit_fdk_bitrate_and_keeps_the_selected_encoder(self) -> None:
        config = app_config_from_mapping({"audio": {"fdkaac_bitrate_kbps": 224}})
        self.assertEqual(config.audio.aac_bitrate_kbps, 224)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            settings = replace(config.audio, aac_encoder="ffmpeg", aac_bitrate_kbps=0)
            save_app_config(replace(config, audio=settings), path)
            self.assertEqual(load_app_config(path).audio, settings)
        with self.assertRaises(ValueError):
            app_config_from_mapping({"audio": {"aac_encoder": "missing"}})

    def test_ui_scale_is_read_before_tool_migration(self) -> None:
        self.assertEqual(app_config_from_mapping({}).ui.scale_percent, 0)
        with tempfile.TemporaryDirectory() as temporary_directory:
            target = Path(temporary_directory) / "config.json"
            original = b'{"ui": {"scale_percent": 150}}'
            target.write_bytes(original)
            self.assertEqual(read_ui_scale_percent(target), 150)
            self.assertEqual(target.read_bytes(), original)

        with self.assertRaisesRegex(ValueError, "Unsupported UI scale"):
            app_config_from_mapping({"ui": {"scale_percent": 60}})

    def test_gpu_encoding_requires_explicit_opt_in(self) -> None:
        self.assertFalse(app_config_from_mapping({"encode": {"cpu_enabled": False}}).encode.gpu_enabled)
        self.assertTrue(app_config_from_mapping({"encode": {"gpu_enabled": True}}).encode.gpu_enabled)

    def test_custom_gpu_presets_round_trip_by_device_and_mode(self) -> None:
        legacy = app_config_from_mapping({"encode": {"gpu_devices": [{
            "device": "nvenc:0", "enabled": True, "parameters": "-cq 20",
        }]}}).encode.gpu_devices[0]
        self.assertEqual(legacy, GpuEncodePreferences("nvenc:0", True, parameters="-cq 20"))

        devices = (
            replace(legacy, preset="Film", parameters=None, chroma_format="yuv444", custom_presets=(
                UserGpuEncodePreset("hevc", "Film", "-cq 18", "10"),
                UserGpuEncodePreset("hevc", "Film", "-cq 21", "8"),
                UserGpuEncodePreset("av1", "Film", "-cq 24", "10"),
            )),
            GpuEncodePreferences("qsv:1", preset="Film", custom_presets=(
                UserGpuEncodePreset("hevc", "Film", "-global_quality 19", "10"),
            )),
        )
        config = default_app_config()
        config = replace(config, encode=replace(config.encode, gpu_devices=devices, chroma_format="yuv422"))
        with tempfile.TemporaryDirectory() as temporary_directory:
            target = Path(temporary_directory) / "config.json"
            save_app_config(config, target)
            self.assertEqual(load_app_config(target).encode, config.encode)

    def test_missing_config_is_created_from_packaged_template(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            target = root / "config.json"
            template = root / "config.default.json"
            expected = replace(
                default_app_config(),
                ui=UiPreferences(language="zh", theme="dark", font_size=12, scale_percent=125, opacity=88),
                paths=PathPreferences(remux_output="R:/Remux", encode_output="E:/Encode"),
            )
            save_app_config(expected, template)

            loaded = load_app_config(target, template)

            self.assertEqual(loaded, expected)
            self.assertEqual(load_app_config(target, template), expected)
            raw = target.read_bytes()
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))

    def test_invalid_existing_config_is_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            target = Path(temporary_directory) / "config.json"
            target.write_bytes(b"{broken")

            with self.assertRaisesRegex(ValueError, "Invalid JSON"):
                load_app_config(target)

            self.assertEqual(target.read_bytes(), b"{broken")

    def test_legacy_tool_paths_are_imported_once_and_resolve_relative_to_config(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            target = root / "config.json"
            legacy = root / "settings.py"
            target.write_text(json.dumps({"ui": {"language": "zh"}}), encoding="utf-8")
            legacy.write_text(
                "FFMPEG_PATH = 'my tools/ffmpeg'\n"
                "PLUGIN_PATH = _bundled_path('plugins', os.path.expanduser('~/test-plugins'))\n"
                "raise RuntimeError('Must only read paths')\n",
                encoding="utf-8",
            )
            observed = []
            config = load_app_config(target, settings_path=legacy, on_tools_initialized=observed.append)
            self.assertEqual(observed, [config])
            self.assertEqual(config.ui.language, "zh")
            self.assertEqual(set(config.tools), set(TOOL_PATH_NAMES))
            self.assertEqual(config.tools["FFMPEG_PATH"], "my tools/ffmpeg")
            self.assertEqual(Path(config.tools["PLUGIN_PATH"]), Path.home() / "test-plugins")

            legacy.unlink()
            self.assertEqual(load_app_config(target, settings_path=legacy), config)
            path = root / "my tools" / "ffmpeg"
            path.parent.mkdir()
            path.touch(mode=0o755)
            with using_tool_paths(resolve_tool_paths(config.tools, target.parent)):
                self.assertEqual(require_tool_path("FFMPEG_PATH"), str(path))
                path.unlink()
                with self.assertRaisesRegex(FileNotFoundError, "my tools"):
                    require_tool_path("FFMPEG_PATH")

    def test_packaged_preview_player_preserves_explicit_paths_and_external_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            runtime = root / "runtime"
            (runtime / "bin").mkdir(parents=True)
            settings = dict.fromkeys(TOOL_PATH_NAMES, str(root))
            settings.update(MPV_PATH="", MPV_CONFIG_PATH="")
            with patch("src.core.tool_paths.bundle_directory", return_value=runtime), patch.dict(
                os.environ, {"BLURAY_SUBTITLE_CONFIG_DIR": str(root)}
            ):
                for platform, relative in (("win32", "mpv.exe"), ("darwin", "bin/mpv")):
                    player = runtime / relative
                    player.touch(mode=0o755)
                    with patch("src.core.tool_paths.sys.platform", platform):
                        paths = resolve_tool_paths(settings, root)
                        self.assertEqual(Path(paths["MPV_PATH"]), player)
                        self.assertEqual(Path(paths["MPV_CONFIG_PATH"]), root / "mpv")
                        custom = resolve_tool_paths(dict(settings, MPV_PATH="custom", MPV_CONFIG_PATH="prefs"), root)
                        self.assertEqual(Path(custom["MPV_PATH"]), root / "custom")
                        self.assertEqual(Path(custom["MPV_CONFIG_PATH"]), root / "prefs")
                (runtime / "mpv.exe").unlink()
                with patch("src.core.tool_paths.sys.platform", "win32"), patch(
                    "src.core.tool_paths._find_associated_windows_mpv", return_value=str(root / "external.exe")
                ):
                    self.assertEqual(resolve_tool_paths(settings, root)["MPV_PATH"], str(root / "external.exe"))

    def test_source_discovers_tools_on_path_and_respects_explicit_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            first = root / "incomplete tools"
            suite = root / "complete tools"
            first.mkdir()
            suite.mkdir()
            suffix = ".exe" if os.name == "nt" else ""
            (first / f"mkvmerge{suffix}").touch(mode=0o755)
            for name in ("ffmpeg", "mkvmerge", "mkvinfo", "mkvpropedit", "mkvextract"):
                (suite / f"{name}{suffix}").touch(mode=0o755)

            config = load_app_config(root / "config.json")
            self.assertEqual(config.tools["FFMPEG_PATH"], "")
            with patch.dict(os.environ, {"PATH": os.pathsep.join(map(str, (first, suite)))}):
                resolved = resolve_tool_paths(config.tools, root)
                self.assertEqual(Path(resolved["FFMPEG_PATH"]), suite / f"ffmpeg{suffix}")
                self.assertEqual(resolved["MKVTOOLNIX_PATH"], str(suite))
                self.assertEqual(resolved["MKV_MERGE_PATH"], str(suite / f"mkvmerge{suffix}"))

                explicit = {"FFMPEG_PATH": "unavailable/ffmpeg", "MKVTOOLNIX_PATH": first.name}
                resolved = resolve_tool_paths(explicit, root)
                self.assertEqual(resolved["FFMPEG_PATH"], str(root / "unavailable/ffmpeg"))
                self.assertEqual(resolved["MKV_MERGE_PATH"], str(first / f"mkvmerge{suffix}"))

    def test_ui_save_keeps_tool_paths_edited_in_the_config_file(self) -> None:
        previous = default_app_config()
        edited = replace(previous, tools={**previous.tools, "X265_PATH": "bin/other-x265"})
        saved = replace(previous, ui=replace(previous.ui, font_size=13))
        with tempfile.TemporaryDirectory() as temporary_directory:
            target = Path(temporary_directory) / "config.json"
            save_app_config(edited, target)
            save_app_config(saved, target, preserve_tools=True)
            loaded = load_app_config(target)
        self.assertEqual(loaded.tools, edited.tools)
        self.assertEqual(loaded.ui.font_size, 13)

    def test_migrates_mkvtoolnix_paths_to_one_directory(self) -> None:
        legacy = {
            "MKV_MERGE_PATH": "media/mkvmerge",
            "MKV_INFO_PATH": "old/mkvinfo",
            "MKV_PROP_EDIT_PATH": "old/mkvpropedit",
            "MKV_EXTRACT_PATH": "old/mkvextract",
        }
        with tempfile.TemporaryDirectory() as temporary_directory:
            target = Path(temporary_directory) / "config.json"
            for explicit in ({}, {"MKVTOOLNIX_PATH": "custom"}):
                with self.subTest(explicit=explicit):
                    raw = {"tools": legacy | explicit, "ui": {"language": "zh"}}
                    target.write_text(json.dumps(raw), encoding="utf-8")
                    config = load_app_config(target)
                    directory = explicit.get("MKVTOOLNIX_PATH", "media")
                    self.assertEqual(config.tools["MKVTOOLNIX_PATH"], directory)
                    self.assertEqual(config.ui.language, "zh")
                    saved_tools = json.loads(target.read_text(encoding="utf-8"))["tools"]
                    self.assertFalse(legacy.keys() & saved_tools.keys())
                    resolved = resolve_tool_paths(config.tools, target.parent, discover=False)
                    for name, old_path in legacy.items():
                        filename = Path(old_path).name + (".exe" if os.name == "nt" else "")
                        self.assertEqual(resolved[name], str(target.parent / directory / filename))

    def test_legacy_edited_parameters_migrate_to_a_user_preset(self) -> None:
        config = app_config_from_mapping({
            "schema_version": 1,
            "encode": {
                "encoder": "x265",
                "preset": "Balanced",
                "preset_parameters": "--preset slow --crf 17",
            },
        })

        self.assertEqual(config.encode.preset, "Balanced Custom")
        self.assertEqual(config.encode.custom_presets, (
            UserEncodePreset(
                encoder="x265",
                name="Balanced Custom",
                parameters="--preset slow --crf 17",
            ),
        ))

    def test_saved_config_contains_only_user_defined_encode_presets(self) -> None:
        config = replace(
            default_app_config(),
            encode=replace(
                default_app_config().encode,
                preset="Cinema",
                custom_presets=(UserEncodePreset(
                    encoder="x265",
                    name="Cinema",
                    parameters="--preset slow --crf 17",
                ),),
            ),
        )
        with tempfile.TemporaryDirectory() as temporary_directory:
            target = Path(temporary_directory) / "config.json"

            save_app_config(config, target)
            raw = json.loads(target.read_text(encoding="utf-8"))

        self.assertNotIn("preset_parameters", raw["encode"])
        self.assertEqual(raw["encode"]["custom_presets"], [{
            "encoder": "x265",
            "name": "Cinema",
            "parameters": "--preset slow --crf 17",
        }])


if __name__ == "__main__":
    unittest.main()
