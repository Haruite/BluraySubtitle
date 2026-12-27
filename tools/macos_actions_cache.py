"""Snapshot macOS build inputs and the components selected by the build plan."""

import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.actions_cache import (
    fingerprint, prune_component_archives, remove_cache_paths, report_cache_sizes, write_snapshot_key,
)


def main():
    root = Path(os.environ["BLURAY_SETUP_CACHE_DIR"])
    plan = json.loads(Path(os.environ["BLURAY_MACOS_CACHE_PLAN"]).read_bytes())
    completed = json.loads(os.environ.get("COMPLETED_COMPONENTS") or "{}")
    print(f"Completed native components: {len(completed)}/{len(plan['components'])}", flush=True)
    components = root / "components"
    if os.environ.get("BUILD_OUTCOME") == "failure":
        # Keep restored versions until their replacements have passed package verification.
        if not completed:
            return
    else:
        prune_component_archives(components, plan["components"])
    ccache = root / "ccache"
    remove_cache_paths((ccache / "tmp",))
    report_cache_sizes(root, ("components", "ccache"))

    if digest := fingerprint(tuple(("components", components, pattern) for pattern in ("*.tar.gz", "*.tar.sha256"))):
        checksums = {"components": digest}
        if compiler_cache := fingerprint((("ccache", ccache, "**/*"),)):
            checksums["ccache"] = compiler_cache
        write_snapshot_key(checksums)


if __name__ == "__main__":
    main()
