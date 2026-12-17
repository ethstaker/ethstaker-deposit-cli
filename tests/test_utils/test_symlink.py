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

    output = capsys.readouterr().err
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
        assert capsys.readouterr().err == ''

    output = capsys.readouterr().err
    assert 'WARNING: The output files were written through a symbolic link' in output
    assert str(target) in output


def test_symlink_warning_silent_without_symlink_non_interactive(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(config, 'non_interactive', True)

    with click.Context(click.Command('cli')):
        warn_if_output_directory_symlink(str(tmp_path / 'output'))

    assert capsys.readouterr().err == ''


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

    output = capsys.readouterr().err
    assert f'Output files will be written to: {final_target.resolve()}' in output


@pytest.mark.skipif(not hasattr(os, 'getuid'), reason='No POSIX ownership')
@pytest.mark.parametrize('mode, other_owner, warns', [
    (0o755, False, False),
    (0o775, False, False),  # group-writable is normal with umask 0002
    (0o777, False, True),
    (0o755, True, True),
])
def test_warning_for_existing_directory_others_can_change(tmp_path, monkeypatch, capsys,
                                                          mode, other_owner, warns) -> None:
    output = tmp_path / 'output'
    output.mkdir()
    output.chmod(mode)
    if other_owner:
        uid = os.getuid()
        monkeypatch.setattr(os, 'getuid', lambda: uid + 1)
    confirmed = []
    monkeypatch.setattr(click, 'confirm', lambda *args, **kwargs: confirmed.append(True) or True)
    monkeypatch.setattr(config, 'non_interactive', False)

    warn_if_output_directory_symlink(str(output))

    assert ('owned by another user or writable by everyone' in capsys.readouterr().err) == warns
    assert bool(confirmed) == warns
