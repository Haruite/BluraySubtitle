"""Regression tests for downloading encode dependencies and publishing corresponding source."""

import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from src.core import github_asset, vs_scripts
from tools.package_sources import fdk_version
from tools import build_source_archive


class OptionalComponentsTests(unittest.TestCase):
    def test_only_verified_patched_scripts_replace_an_installation(self):
        def digest(text):
            return hashlib.sha256(text.encode()).hexdigest()

        upstream = "core = vs.get_core()"
        installed = "core = vs.core"
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            source = "format_id = core.get_format(csp)"
            result = "format_id = core.get_video_format(csp)"
            entries = {"nnedi3_resample": ("owner/project/commit/script.py", digest(source), digest(result))}
            script = directory / "nnedi3_resample.py"
            script.write_text("previous", encoding="utf-8")
            with patch.object(vs_scripts, "SCRIPTS", entries):
                with patch.object(vs_scripts, "_download", return_value=b"unexpected"):
                    with self.assertRaises(ValueError):
                        vs_scripts.install_script("nnedi3_resample", directory)
                self.assertEqual(script.read_text(), "previous")
                # A previously working mirror may return an error page with HTTP 200.
                preferred = {"raw.githubusercontent.com": 1}
                with patch.object(vs_scripts, "_download", side_effect=[b"unexpected", source.encode()]):
                    vs_scripts.install_script("nnedi3_resample", directory, preferred=preferred)
                self.assertEqual(preferred["raw.githubusercontent.com"], 0)
                self.assertEqual(vs_scripts.missing_scripts(directory), [])
                self.assertEqual(script.read_text(), result)
        self.assertEqual(vs_scripts._patch("MCDenoise", upstream), installed)

    def test_release_fallback_only_saves_the_verified_asset(self):
        published = b"PK\x03\x04payload"
        corrupted = b"PK\x03\x04changed"
        download = "https://github.com/nu774/qaac/releases/download/v1/qaac_1.zip"
        api = "https://api.github.com/repos/nu774/qaac/releases/assets/1"

        def fetch(request, timeout):
            if request.full_url == api and request.get_header("Accept") == "application/octet-stream":
                return io.BytesIO(published)
            return io.BytesIO(corrupted)

        with tempfile.TemporaryDirectory() as folder, patch.object(github_asset, "urlopen", fetch):
            target = Path(folder) / "qaac.zip"
            with self.assertRaises(OSError):
                github_asset.download_asset(download, api, "0" * 64, len(published), target)
            self.assertFalse(target.exists())
            github_asset.download_asset(download, api, hashlib.sha256(published).hexdigest(), len(published), target)
            self.assertEqual(target.read_bytes(), published)

    def test_script_import_with_future_directive_and_isolated_python(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder) / ".bluraysubtitle/VapourSynthScripts"
            directory.mkdir(parents=True)
            (directory / "helper.py").write_text("value = 7", encoding="utf-8")
            script = vs_scripts.with_script_path(
                '"""Script."""\nfrom __future__ import annotations\nfrom helper import value\nassert value == 7\n'
            )
            self.assertEqual(vs_scripts.with_script_path(script), script)
            subprocess.run([sys.executable, "-I", "-c", script], check=True,
                           env=dict(os.environ, HOME=folder, USERPROFILE=folder))

    def test_encoder_record_must_match_actual_executable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "fdkaac.exe"
            path.write_bytes(b"encoder")
            checksum = hashlib.sha256(path.read_bytes()).hexdigest().upper()
            path.with_name("fdkaac.exe.build.txt").write_text(f"3.0.0\ncache-key\n{checksum}\n")
            self.assertEqual(fdk_version(path), "3.0.0")
            path.write_bytes(b"other build")
            with self.assertRaises(ValueError):
                fdk_version(path)

    def test_rebuild_downloads_only_missing_or_changed_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "sources.tar.xz"
            old_url = "https://example.com/lib-1.tar.gz"
            new_url = "https://example.com/lib-2.tar.gz"
            shared = "https://example.com/shared.tar.gz"
            old = {"win": {"lib": old_url, "shared": shared}}
            current = {"win": {"lib": new_url}, "linux": {"shared": shared}}
            packages = {url: gzip.compress(url.encode()) for url in (old_url, new_url, shared)}
            calls = []

            def fetch(url, **kwargs):
                calls.append(url)
                return io.BytesIO(packages[url])

            def project_archive(command, **kwargs):
                Path(command[command.index("-o") + 1]).write_bytes(command[-1].encode())

            with patch.object(build_source_archive, "urlopen", fetch), patch.object(
                    build_source_archive, "sources", side_effect=lambda item: item), patch.object(
                    build_source_archive.subprocess, "run", project_archive):
                build_source_archive.assemble(old, "abc", output)
                published = output.read_bytes()
                digest = hashlib.sha256(published).hexdigest()
                previous = {"commit": "abc", "sha256": digest}
                url = f"{build_source_archive.SITE}/{build_source_archive.ARCHIVE}?sha256={digest}"
                packages[url] = published
                calls.clear()
                build_source_archive.assemble(current, "def", output, previous)
                self.assertEqual(calls, [url, new_url])
                with tarfile.open(output) as archive:
                    index = json.load(archive.extractfile("manifest.json"))
                    self.assertEqual(index["packages"], current)
                    self.assertEqual(archive.extractfile("BluraySubtitle.tar.gz").read(), b"def")
                    self.assertEqual(set(index["sources"]), {shared, new_url})
                    for key, entry in index["sources"].items():
                        self.assertEqual(archive.extractfile(entry["file"]).read(), packages[key])

                # A valid archive served for the wrong digest must not supply any files.
                packages[url] = published + b"changed"
                calls.clear()
                build_source_archive.assemble(current, "ghi", output, previous)
                self.assertEqual(calls[0], url)
                self.assertCountEqual(calls[1:], [new_url, shared])

    def test_archive_deduplicates_identical_payloads_without_losing_provenance(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "sources.tar.xz"
            payload = b"same upstream bytes"

            def fetch(url, work):
                source = work / (url + ".tar.gz")
                source.write_bytes(payload)
                return source, f"https://example.com/{url}.tar.gz", hashlib.sha256(payload).hexdigest()

            def project_archive(command, **kwargs):
                Path(command[command.index("-o") + 1]).write_bytes(b"build scripts")

            entries = {"win": {"one": "first"}, "linux": {"two": "second"}}
            with patch.object(build_source_archive, "download", fetch), patch.object(
                    build_source_archive, "sources", side_effect=lambda item: item), patch.object(
                    build_source_archive.subprocess, "run", project_archive):
                build_source_archive.assemble(entries, "abc", output)
            with tarfile.open(output) as archive:
                index = json.load(archive.extractfile("manifest.json"))
                self.assertEqual(index["components"], entries)
                self.assertEqual(len([name for name in archive.getnames() if name.startswith("upstream/")]), 1)
                self.assertEqual(index["sources"]["first"]["file"], index["sources"]["second"]["file"])
