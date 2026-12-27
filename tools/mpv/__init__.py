"""mpv assets shipped both with the bundled player and for standalone installations."""

SIDECAR_SCRIPTS = ("bluray_chapters.lua", "bluray_subtitles.lua", "bluray_mvc.lua")


# The external player in the compatibility package only needs sidecar loaders.
PLAYER_FILES = {
    **{f"scripts/{name}": name for name in SIDECAR_SCRIPTS},
    "scripts/thumbfast.lua": "thumbfast.lua",
    "scripts/bluray_defaults.lua": "bluray_defaults.lua",
    "scripts/bluray_vs.lua": "bluray_vs.lua",
    "bluray-modules/LICENSE.thumbfast": "LICENSE.thumbfast",
}
