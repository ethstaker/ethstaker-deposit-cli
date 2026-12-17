import os

import click

from ethstaker_deposit.utils import config
from ethstaker_deposit.utils.intl import load_text


TEXT_FILE_PATH = __file__.replace('.py', '.json')


def warn_if_output_directory_symlink(output_directory: str) -> None:
    """Warn before writing through a symlink in the output path."""
    absolute_path = os.path.abspath(output_directory)
    drive, path = os.path.splitdrive(absolute_path)
    current_path = drive + os.sep if drive else os.sep

    for component in path.strip(os.sep).split(os.sep):
        current_path = os.path.join(current_path, component)
        if os.path.islink(current_path):
            # Where the files really go, following every symlink in the path, not just this one
            target = os.path.realpath(absolute_path)
            if config.non_interactive:
                warning = load_text(
                    ['warning_non_interactive'],
                    file_path=TEXT_FILE_PATH,
                    func='warn_if_output_directory_symlink',
                ).format(path=current_path, target=target)
                # No one can confirm, so repeat the warning after all other output of the run
                click.get_current_context().find_root().call_on_close(lambda: click.echo(warning))
                return
            click.echo(load_text(
                ['warning'],
                file_path=TEXT_FILE_PATH,
                func='warn_if_output_directory_symlink',
            ).format(path=current_path, target=target))
            if not click.confirm(load_text(
                    ['prompt'],
                    file_path=TEXT_FILE_PATH,
                    func='warn_if_output_directory_symlink',
            ), default=False):
                raise click.Abort()
            return
