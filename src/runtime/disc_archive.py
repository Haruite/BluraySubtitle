"""Pack the navigation data of the checked volumes in one Blu-ray task."""

from dataclasses import dataclass
import os
from pathlib import Path
from time import localtime
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from src.core import disc_files
from src.core.i18n import translate_text
from src.core.tool_paths import require_tool_path
from src.runtime import TaskCancelled
from src.runtime.output_files import validate_output_directory


@dataclass(frozen=True)
class ArchiveDisc:
    root: Path
    playlists: frozenset[str]
    menu_files: frozenset[str]


@dataclass(frozen=True)
class DiscArchive:
    base: Path
    discs: tuple[ArchiveDisc, ...]
    output: Path


def plan_disc_archive(source: Path, discs: tuple[ArchiveDisc, ...], output: Path) -> DiscArchive:
    if not discs:
        raise ValueError(translate_text("Check at least one disc to archive."))
    validate_output_directory(str(output.parent))
    if os.path.lexists(output):
        raise FileExistsError(translate_text("Output file already exists: {path}").format(path=output))
    # A collection can itself be named BDMV. Move up only for a direct BDMV selection.
    base = source.parent if source == discs[0].root / "BDMV" else source
    destination = output.resolve()
    seen = set()
    for disc in discs:
        root = disc.root
        if not root.is_relative_to(base) or not disc.playlists:
            raise ValueError(translate_text("Source changed. Reload the folder: {path}").format(path=root))
        if root in seen:
            raise ValueError(translate_text("Duplicate output path: {path}").format(path=root.relative_to(base)))
        seen.add(root)
        if disc_files.is_image(root):
            require_tool_path("LIBUDFREAD_PATH")
        else:
            if not (root / "BDMV").is_dir():
                raise FileNotFoundError(translate_text("Folder does not exist:\n{normalized}").format(
                    normalized=root / "BDMV"))
            if any(destination.is_relative_to((root / name).resolve()) for name in ("BDMV", "CERTIFICATE")):
                raise ValueError(translate_text("Choose an output folder outside the source disc."))
    return DiscArchive(base, discs, output)


def _members(disc: ArchiveDisc, base: Path, cancel):
    bdmv = disc.root / "BDMV"
    required = set(disc.menu_files)
    playlists = set()
    with disc_files.session(disc.root) as image:
        for path, directory in disc_files.structure_entries(bdmv, image, cancel):
            name = path.relative_to(base).as_posix()
            if "\\" in name or ".." in path.parts:
                raise ValueError(translate_text("Invalid archive member: {name}").format(name=name))
            filename = path.name.lower()
            if directory:
                name += "/"
            elif filename.endswith(".m2ts"):
                if path.parent != bdmv / "STREAM" or filename not in disc.menu_files:
                    continue
                required.discard(filename)
            elif filename.endswith(".ssif"):
                # Interleaved 3D files contain the movie again, including on UDF images.
                continue
            elif filename.endswith(".mpls") and path.parent in (bdmv / "PLAYLIST", bdmv / "BACKUP/PLAYLIST"):
                playlists.add(filename)
            if image:
                member = ZipInfo(name, localtime()[:6])
                if not directory:
                    member.file_size = disc_files.getsize(path)
            else:
                member = ZipInfo.from_file(path, name, strict_timestamps=False)
            if not directory:
                member.compress_type = ZIP_DEFLATED
            yield path, member
    if playlists != disc.playlists:
        raise ValueError(translate_text("Source changed. Reload the folder: {path}").format(path=disc.root))
    if required:
        raise FileNotFoundError(translate_text("Missing interactive menu file") + "\n" +
                                "\n".join(str(bdmv / "STREAM" / name) for name in sorted(required)))


def write_disc_archive(request: DiscArchive, cancel_event, progress):
    def cancel():
        if cancel_event.is_set():
            raise TaskCancelled()

    # Finish the file plan before creating the ZIP. Only open selected streams for their sizes.
    volumes = [(disc.root, list(_members(disc, request.base, cancel))) for disc in request.discs]
    total = sum(member.file_size for _, entries in volumes for _, member in entries)
    done = reported = 0
    cancel()
    request.output.parent.mkdir(exist_ok=True)
    target = request.output.open("xb")
    identity = os.fstat(target.fileno())
    complete = False
    try:
        with target, ZipFile(target, "w") as archive:
            for root, entries in volumes:
                with disc_files.session(root):
                    for path, member in entries:
                        cancel()
                        if member.is_dir():
                            archive.writestr(member.filename, b"")
                            continue
                        # Supply the size before opening the writer so even large in-mux menus use ZIP64.
                        size = member.file_size
                        with disc_files.open_binary(path) as source, archive.open(member, "w") as stream:
                            written = 0
                            while chunk := source.read(1024 * 1024):
                                cancel()
                                stream.write(chunk)
                                written += len(chunk)
                                done += len(chunk)
                                value = done * 1000 // max(total, 1)
                                if value > reported:
                                    progress(value)
                                    reported = value
                            if written != size:
                                raise OSError(translate_text("Source changed. Reload the folder: {path}").format(path=path))
        cancel()
        complete = True
    finally:
        if not complete and os.path.lexists(request.output) and os.path.samestat(identity, request.output.lstat()):
            request.output.unlink(missing_ok=True)
