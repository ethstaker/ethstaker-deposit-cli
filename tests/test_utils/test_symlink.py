import os

import click
import pytest

from ethstaker_deposit.utils import config
from ethstaker_deposit.utils.symlink import warn_if_output_directory_symlink


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
def test_symlink_warning_allows_intentionally_created_link(tmp_path, monkeypatch, capsys) -> None:
    target = tmp_path / 'target'
    target.mkdir()
    link = tmp_path / 'output'
    link.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(click, 'confirm', lambda *args, **kwargs: True)
    monkeypatch.setattr(config, 'non_interactive', False)

    warn_if_output_directory_symlink(str(link / 'generated'))

    output = capsys.readouterr().out
    assert 'WARNING: Output directory contains a symbolic link' in output
    assert str(target) in output


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
def test_symlink_warning_aborts_by_default(tmp_path, monkeypatch) -> None:
    target = tmp_path / 'target'
    target.mkdir()
    link = tmp_path / 'output'
    link.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(click, 'confirm', lambda *args, **kwargs: False)
    monkeypatch.setattr(config, 'non_interactive', False)

    with pytest.raises(click.Abort):
        warn_if_output_directory_symlink(str(link / 'generated'))


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
def test_symlink_warning_deferred_to_end_non_interactive(tmp_path, monkeypatch, capsys) -> None:
    target = tmp_path / 'target'
    target.mkdir()
    link = tmp_path / 'output'
    link.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(click, 'confirm', lambda *args, **kwargs: pytest.fail('confirm should not be called'))
    monkeypatch.setattr(config, 'non_interactive', True)

    with click.Context(click.Command('cli')):
        warn_if_output_directory_symlink(str(link / 'generated'))
        assert capsys.readouterr().out == ''

    output = capsys.readouterr().out
    assert 'WARNING: The output files were written through a symbolic link' in output
    assert str(target) in output


def test_symlink_warning_silent_without_symlink_non_interactive(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(config, 'non_interactive', True)

    with click.Context(click.Command('cli')):
        warn_if_output_directory_symlink(str(tmp_path / 'output'))

    assert capsys.readouterr().out == ''


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
def test_symlink_warning_shows_final_destination_of_chained_links(tmp_path, monkeypatch, capsys) -> None:
    first_target = tmp_path / 'first_target'
    first_target.mkdir()
    final_target = tmp_path / 'final_target'
    final_target.mkdir()
    link = tmp_path / 'output'
    link.symlink_to(first_target, target_is_directory=True)
    (first_target / 'generated').symlink_to(final_target, target_is_directory=True)
    monkeypatch.setattr(click, 'confirm', lambda *args, **kwargs: True)
    monkeypatch.setattr(config, 'non_interactive', False)

    warn_if_output_directory_symlink(str(link / 'generated'))

    output = capsys.readouterr().out
    assert f'Output files will be written to: {final_target.resolve()}' in output
