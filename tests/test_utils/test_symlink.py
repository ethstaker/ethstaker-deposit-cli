import os

import click
import pytest

from ethstaker_deposit.utils import config
from ethstaker_deposit.utils.symlink import create_output_directory, warn_if_output_directory_symlink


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


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
@pytest.mark.skipif(os.name == 'nt', reason="Windows applies '..' before following links")
def test_symlink_warning_sees_link_before_dotdot(tmp_path, monkeypatch, capsys) -> None:
    # 'link/..' goes up from where the link points, not back to tmp_path
    elsewhere = tmp_path / 'elsewhere'
    (elsewhere / 'deep').mkdir(parents=True)
    (tmp_path / 'home').mkdir()
    link = tmp_path / 'home' / 'link'
    link.symlink_to(elsewhere / 'deep', target_is_directory=True)
    monkeypatch.setattr(click, 'confirm', lambda *args, **kwargs: True)
    monkeypatch.setattr(config, 'non_interactive', False)

    warn_if_output_directory_symlink(os.path.join(str(link), '..', 'generated'))

    output = capsys.readouterr().err
    assert 'WARNING: Output directory contains a symbolic link' in output
    assert f'Output files will be written to: {(elsewhere / "generated").resolve()}' in output


@pytest.mark.skipif(os.name != 'nt', reason="Only Windows applies '..' before following links")
def test_windows_dotdot_after_link_does_not_go_through_it(tmp_path, monkeypatch, capsys) -> None:
    # On Windows 'link/..' is dropped as text, so the files go to home/generated, not through the link
    elsewhere = tmp_path / 'elsewhere'
    (elsewhere / 'deep').mkdir(parents=True)
    (tmp_path / 'home').mkdir()
    link = tmp_path / 'home' / 'link'
    link.symlink_to(elsewhere / 'deep', target_is_directory=True)
    monkeypatch.setattr(click, 'confirm', lambda *args, **kwargs: pytest.fail('confirm should not be called'))
    monkeypatch.setattr(config, 'non_interactive', False)

    folder = os.path.join(str(link), '..', 'generated')
    warn_if_output_directory_symlink(folder)

    assert capsys.readouterr().err == ''
    assert os.path.realpath(folder) == str((tmp_path / 'home' / 'generated').resolve())


@pytest.mark.skipif(not hasattr(os, 'getuid'), reason='No POSIX ownership')
@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
def test_foreign_dir_warning_checks_real_destination(tmp_path, monkeypatch, capsys) -> None:
    # The directory behind 'link/..' is the one written to, so it is the one whose ownership counts
    elsewhere = tmp_path / 'elsewhere'
    (elsewhere / 'deep').mkdir(parents=True)
    (elsewhere / 'generated').mkdir()
    (elsewhere / 'generated').chmod(0o777)
    (tmp_path / 'home').mkdir()
    (tmp_path / 'home' / 'generated').mkdir()
    link = tmp_path / 'home' / 'link'
    link.symlink_to(elsewhere / 'deep', target_is_directory=True)
    monkeypatch.setattr(click, 'confirm', lambda *args, **kwargs: True)
    monkeypatch.setattr(config, 'non_interactive', False)

    warn_if_output_directory_symlink(os.path.join(str(link), '..', 'generated'))

    assert 'owned by another user or writable by everyone' in capsys.readouterr().err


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


@pytest.mark.skipif(not hasattr(os, 'getuid'), reason='No POSIX ownership')
@pytest.mark.parametrize('mode, warns', [
    (0o755, False),
    (0o777, True),
    (0o1777, False),  # sticky, like /tmp: others cannot rename what is ours
])
def test_warning_for_parent_others_can_change(tmp_path, monkeypatch, capsys, mode, warns) -> None:
    # The output directory is created after the check, so its parent is what others could rename it out of
    parent = tmp_path / 'shared'
    parent.mkdir()
    parent.chmod(mode)
    monkeypatch.setattr(click, 'confirm', lambda *args, **kwargs: True)
    monkeypatch.setattr(config, 'non_interactive', False)

    warn_if_output_directory_symlink(str(parent / 'generated'))

    output = capsys.readouterr().err
    assert ('owned by another user or writable by everyone' in output) == warns
    if warns:
        assert str(parent.resolve()) in output


def test_create_output_directory_creates_and_stays_silent(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(click, 'confirm', lambda *args, **kwargs: pytest.fail('unexpected prompt'))
    monkeypatch.setattr(config, 'non_interactive', False)

    create_output_directory(str(tmp_path / 'generated'))

    assert (tmp_path / 'generated').is_dir()
    assert capsys.readouterr().err == ''


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
def test_create_output_directory_checks_what_was_planted_before_mkdir(tmp_path, monkeypatch, capsys) -> None:
    # Someone else creates the leaf as a symlink just before ours: mkdir fails and the check must see it
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    folder = tmp_path / 'generated'
    real_mkdir = os.mkdir

    def planted_mkdir(path, *args, **kwargs):
        folder.symlink_to(elsewhere, target_is_directory=True)
        real_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(os, 'mkdir', planted_mkdir)
    monkeypatch.setattr(click, 'confirm', lambda *args, **kwargs: True)
    monkeypatch.setattr(config, 'non_interactive', False)

    create_output_directory(str(folder))

    assert 'WARNING: Output directory contains a symbolic link' in capsys.readouterr().err
