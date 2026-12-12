"""Report failed vs-placebo initialization before a filter can dereference a null context."""

from pathlib import Path


def guard_placebo_context(source: Path) -> None:
    # vs-placebo 2.0.5 registers filters even on machines without a Vulkan device.
    # Each constructor owns its inputs until createVideoFilter succeeds.
    for name, cleanup in (
        ("deband", "vsapi->freeNode(d.node);"),
        ("resample", "vsapi->freeNode(d.node);"),
        ("shader", "free(shader);\n        vsapi->freeNode(d.node);"),
        ("tonemap", "vspl_tonemap_free_nodes(vsapi, &d);"),
    ):
        path = source / "src" / f"{name}.c"
        text = path.read_text(encoding="utf-8")
        init = "d.vf = VSPlaceboInit(log_level);"
        if init not in text or "if (!d.vf)" in text:
            continue
        # Invalid input must return before the initialization error path can free it again.
        text = text.replace("vsapi->freeNode(d.node);\n    }\n\n    " + init,
                            "vsapi->freeNode(d.node);\n        return;\n    }\n\n    " + init)
        guard = f'''{init}
    if (!d.vf) {{
        {cleanup}
        vsapi->mapSetError(out, "vs-placebo: Vulkan initialization failed");
        return;
    }}'''
        path.write_text(text.replace(init, guard, 1), encoding="utf-8")


if __name__ == "__main__":
    guard_placebo_context(Path.cwd())
