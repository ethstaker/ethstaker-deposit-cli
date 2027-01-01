import errno
import os
import sys
import tempfile
from collections.abc import Generator
from contextlib import contextmanager, suppress
from typing import IO, Any

from ethstaker_deposit.exceptions import ValidationError


def resource_path(relative_path: str) -> str:
    """
    Get the absolute path to a resource in a manner friendly to PyInstaller.
    PyInstaller creates a temp folder and stores path in _MEIPASS which this function swaps
    into a resource path so it is available both when building binaries and running natively.
    """
    try:
        base_path: str = getattr(sys, '_MEIPASS')
    except Exception:
        # The directory that contains the ethstaker_deposit package, not the working directory
        base_path = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(base_path, relative_path)


@contextmanager
def open_sensitive(path: str, mode: str = 'w') -> Generator[IO[Any]]:
    """
    Create the sensitive file at `path` to write to it. Deletes it if the write fails, as on a full disk, so that no
    truncated file stays under its final name.
    """
    f = open(path, mode, encoding=None if 'b' in mode else 'utf-8', opener=sensitive_opener)
    try:
        with f:
            yield f
    except BaseException:
        with suppress(OSError):
            os.chmod(path, 0o600)  # Windows does not delete a read-only file
            os.remove(path)
        raise


def sensitive_opener(path: str | bytes | os.PathLike[Any], flags: int) -> int:
    """
    Opener to be used with the open built-in function to correctly assign permissions to sensitive
    files when created and written to for the first time.
    """
    # On Windows O_EXCL follows a dangling symlink and creates its target, so refuse any existing entry first
    if os.path.lexists(path):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), path)
    return os.open(path, flags | os.O_EXCL, 0o400)


def require_writable(folder: str) -> None:
    """
    Raises if no file can be created in `folder`.
    """
    try:
        with tempfile.TemporaryFile(dir=folder):
            pass
    except OSError as e:
        raise ValidationError(f'Cannot write to {folder}: {e.strerror}') from e


def object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """
    An `object_pairs_hook` for json.load, which would silently keep only the last of duplicate keys.
    """
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f'duplicate key {key!r}')
        value[key] = item
    return value
