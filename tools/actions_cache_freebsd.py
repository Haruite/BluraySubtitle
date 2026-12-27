"""Prepare the verified FreeBSD cache after the build VM syncs its files back."""

import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.actions_cache import (
    fingerprint, prune_component_archives, remove_cache_paths, report_cache_sizes, retain_cache_paths,
)


def main() -> None:
    cache = Path("build/freebsd-cache")
    status = int((cache.parent / "freebsd-build-status").read_text())
    period = os.environ["FREEBSD_CACHE_PERIOD"]
    prefix = f"freebsd-x64-v1-{os.environ['FREEBSD_RELEASE']}-{period}"
    generation = f"{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}"
    runtime = cache / "runtime"
    components = cache / "components"

    compacted = remove_cache_paths(cache / path for path in (
        "packages", "pip/http", "pip/selfcheck", "cargo/registry/cache", "cargo/registry/index",
        "cargo/git/db", "go-mod/cache/download", "zig-cache/p", "ccache/tmp",
    ))
    ccache_files = cache.parent / "freebsd-ccache-paths"
    if ccache_files.is_file():
        ccache = cache / "ccache"
        retained = (ccache / os.fsdecode(name) for name in ccache_files.read_bytes().split(b"\0") if name)
        if retain_cache_paths(ccache, retained):
            compacted = True
    if status:
        # Reuse checked-out sources and pip downloads while a component is still being built.
        retain_cache_paths(cache / "downloads", (cache / "downloads/git",))
        if (cache.parent / "freebsd-runtime-invalid").is_file():
            remove_cache_paths((runtime,))
        key = f"{prefix}-failed-{generation}"
    else:
        if remove_cache_paths((cache / "downloads", cache / "pip/http-v2")):
            compacted = True
        staged = cache / "runtime-next"
        if staged.is_dir():
            remove_cache_paths((runtime,))
            staged.rename(runtime)
        manifest = (runtime / "runtime.json").read_bytes()
        if prune_component_archives(components, json.loads(manifest)["components"]):
            compacted = True
        stamp = runtime / "cache-generation"
        if compacted:
            stamp.write_text(f"{generation}\n", encoding="utf-8")
        archives = fingerprint((("components", components, "*.tar.sha256"),))
        digest = hashlib.sha256(manifest + stamp.read_bytes() + archives.encode("ascii")).hexdigest()
        key = f"{prefix}-{digest}"

    report_cache_sizes(cache, ("runtime", "components", "ccache", "downloads/git", "pip", "go-build", "zig-cache"))
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"key={key}\nexit-code={status}", file=output)


if __name__ == "__main__":
    main()
