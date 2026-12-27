"""Ship Cutlet's spelling exceptions, native tokenizer and notices without a dictionary."""

from PyInstaller.utils.hooks import collect_data_files, collect_delvewheel_libs_directory, copy_metadata

datas = collect_data_files("cutlet", includes=["exceptions.tsv"])
for project in ("cutlet", "fugashi", "jaconv", "mojimoji"):
    datas += copy_metadata(project)
datas, binaries = collect_delvewheel_libs_directory("fugashi", datas=datas)
hiddenimports = ["fugashi.fugashi", "csv", "shlex"]
