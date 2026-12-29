import os
from pathlib import Path

import pytest

from ethstaker_deposit.utils.export_data import delete_unless_verified, export_deposit_data_json


@pytest.mark.parametrize('error', [ValueError, KeyboardInterrupt, SystemExit])
def test_delete_unless_verified_deletes_on_any_error(tmp_path: Path, capsys, error: type[BaseException]) -> None:
    # Written as the commands do: read-only, which Windows refuses to delete
    paths = [export_deposit_data_json(str(tmp_path), timestamp, []) for timestamp in (1, 2)]
    with pytest.raises(error):
        with delete_unless_verified(None, *paths):
            raise error
    assert list(tmp_path.iterdir()) == []
    messages = capsys.readouterr().err
    assert all(f'Deleted, because its verification did not succeed: {path}' in messages for path in paths)


def test_delete_unless_verified_keeps_a_verified_file(tmp_path: Path) -> None:
    path = export_deposit_data_json(str(tmp_path), 1, [])
    with delete_unless_verified(path):
        pass
    assert os.path.exists(path)


def test_delete_unless_verified_warns_if_it_cannot_delete(tmp_path: Path, monkeypatch, capsys) -> None:
    def refuse(path: str) -> None:
        raise PermissionError

    path = export_deposit_data_json(str(tmp_path), 1, [])
    monkeypatch.setattr(os, 'remove', refuse)
    with pytest.raises(ValueError):  # the verification's error, not PermissionError
        with delete_unless_verified(path):
            raise ValueError
    messages = capsys.readouterr().err
    assert f'Do not use it, delete it yourself: {path}' in messages
    assert 'Deleted' not in messages
