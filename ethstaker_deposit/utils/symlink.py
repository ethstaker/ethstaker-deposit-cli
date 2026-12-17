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


def warn_if_output_directory_symlink(output_directory: str) -> None:
    """Warn before writing through a symlink in the output path, or into a directory others can change."""
    absolute_path = os.path.abspath(output_directory)
    drive, path = os.path.splitdrive(absolute_path)
    current_path = drive + os.sep if drive else os.sep

    for component in path.strip(os.sep).split(os.sep):
        current_path = os.path.join(current_path, component)
        if os.path.islink(current_path):
            # Where the files really go, following every symlink in the path, not just this one
            _warn('warning', path=current_path, target=os.path.realpath(absolute_path))
            break

    # An existing output directory owned by someone else lets them delete or replace the files
    if hasattr(os, 'getuid') and os.path.isdir(absolute_path):
        stat = os.stat(absolute_path)
        if stat.st_uid != os.getuid() or stat.st_mode & 0o002:
            _warn('warning_foreign_dir', path=os.path.realpath(absolute_path), owner=stat.st_uid)
