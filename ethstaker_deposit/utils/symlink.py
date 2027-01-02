import os

import click

from ethstaker_deposit.utils import config
from ethstaker_deposit.utils.intl import load_text


TEXT_FILE_PATH = __file__.replace('.py', '.json')


def _warn(key: str, **fields: object) -> None:
    """Ask before continuing, or in non-interactive mode warn after all other output of the run."""
    if config.non_interactive:
        warning = load_text(
            [key + '_non_interactive'],
            file_path=TEXT_FILE_PATH,
            func='warn_if_output_directory_symlink',
        ).format(**fields)
        click.get_current_context().find_root().call_on_close(lambda: click.echo(warning, err=True))
        return
    click.echo(load_text(
        [key],
        file_path=TEXT_FILE_PATH,
        func='warn_if_output_directory_symlink',
    ).format(**fields), err=True)
    if not click.confirm(load_text(
            ['prompt'],
            file_path=TEXT_FILE_PATH,
            func='warn_if_output_directory_symlink',
    ), default=False):
        raise click.Abort()


def warn_if_output_directory_symlink(output_directory: str, destination: str | None = None) -> None:
    """
    Warn before writing through a symlink in the output path, or into a directory others can change.
    `destination` is where the files really go, if not to what `output_directory` resolves to.
    """
    # Walk the path as the OS resolves it: Windows applies '..' as text before following links, while POSIX follows
    # 'link' and then goes up from where it points
    if os.name == 'nt':
        absolute_path = os.path.abspath(output_directory)
    else:
        absolute_path = os.path.join(os.getcwd(), output_directory)
    destination = os.path.realpath(output_directory if destination is None else destination)
    drive, path = os.path.splitdrive(absolute_path)
    current_path = drive + os.sep if drive else os.sep

    for component in path.strip(os.sep).split(os.sep):
        current_path = os.path.join(current_path, component)
        if os.path.islink(current_path):
            # Where the files really go, following every symlink in the path, not just this one
            _warn('warning', path=current_path, target=destination)
            break

    # Whoever can change any existing directory on the way to the files can rename it away and delete or replace
    # them, including the parents of an output directory not created yet. The sticky bit stops others renaming
    if hasattr(os, 'getuid'):
        parts = destination.split(os.sep)
        for i in range(1, len(parts) + 1):
            path = os.sep.join(parts[:i]) or os.sep
            if not os.path.isdir(path):
                break
            stat = os.stat(path)
            if stat.st_uid not in (os.getuid(), 0) or stat.st_mode & 0o1002 == 0o002:
                _warn('warning_foreign_dir', path=path, owner=stat.st_uid)
                break


def create_output_directory(output_directory: str) -> None:
    """Create the output directory if needed, then check it, so nothing can be planted there after the check."""
    try:
        os.mkdir(output_directory)
    except FileExistsError:
        pass
    warn_if_output_directory_symlink(output_directory)
