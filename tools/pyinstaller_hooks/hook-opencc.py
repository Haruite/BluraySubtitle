"""Keep the native OpenCC module and the profiles it reads relative to its package."""

from PyInstaller.utils.hooks import collect_data_files, collect_delvewheel_libs_directory, copy_metadata

datas = collect_data_files("opencc", includes=["clib/share/opencc/*.ocd2", "clib/share/opencc/*.json"])
datas += copy_metadata("opencc")
datas, binaries = collect_delvewheel_libs_directory("opencc", datas=datas)
