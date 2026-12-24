"""Validate output directories and publish files without exposing partial copies."""

import os
import shutil
import tempfile
from threading import Event

from src.core.i18n import translate_text
from src.exports.utils import force_remove_file
from src.runtime import TaskCancelled
from src.runtime.encode_results import EncodeTaskFailure


def validate_output_directory(folder: str) -> None:
    """Allow a new destination under an existing parent without creating it during preflight."""
    if not folder:
        raise ValueError(translate_text('Output folder is not selected'))
    if os.path.lexists(folder):
        if not os.path.isdir(folder):
            raise NotADirectoryError(translate_text('Invalid output folder: {path}').format(path=folder))
    elif not os.path.isdir(os.path.dirname(os.path.abspath(folder))):
        raise FileNotFoundError(translate_text('Output folder does not exist'))


def copy_path_atomically(
        source_path: str, destination_path: str, *, preserve_failure_artifacts: bool = False,
        cancel_event: Event | None = None,
) -> None:
    destination_folder = os.path.dirname(destination_path)
    os.makedirs(destination_folder, exist_ok=True)
    partial_prefix = f'.{os.path.basename(destination_path)}.partial-'
    source_is_directory = os.path.isdir(source_path)
    if source_is_directory:
        temporary_path = tempfile.mkdtemp(
            prefix=partial_prefix,
            dir=destination_folder,
        )
    else:
        file_descriptor, temporary_path = tempfile.mkstemp(
            prefix=partial_prefix,
            dir=destination_folder,
        )
        os.close(file_descriptor)
    keep_partial = False
    try:
        if source_is_directory:
            shutil.copytree(source_path, temporary_path, dirs_exist_ok=True)
        elif cancel_event is None:
            shutil.copy2(source_path, temporary_path)
        else:
            # Companion files can be as large as a feature film.
            with open(source_path, 'rb') as source, open(temporary_path, 'wb') as output:
                while chunk := source.read(4 * 1024 * 1024):
                    if cancel_event.is_set():
                        raise TaskCancelled()
                    output.write(chunk)
            shutil.copystat(source_path, temporary_path)
            if cancel_event.is_set():
                raise TaskCancelled()
        if os.path.lexists(destination_path):
            raise FileExistsError(
                translate_text('Output file already exists: {path}').format(
                    path=destination_path
                )
            )
        os.replace(temporary_path, destination_path)
    except FileExistsError:
        raise
    except OSError as error:
        if preserve_failure_artifacts:
            keep_partial = (
                any(files for _root, _directories, files in os.walk(temporary_path))
                if source_is_directory else os.path.getsize(temporary_path) > 0
            )
            if keep_partial:
                raise EncodeTaskFailure(
                    'Copying source', str(error), (temporary_path,),
                ) from error
        raise
    finally:
        if not keep_partial:
            if os.path.isdir(temporary_path):
                shutil.rmtree(temporary_path, ignore_errors=True)
            elif os.path.isfile(temporary_path):
                force_remove_file(temporary_path)
