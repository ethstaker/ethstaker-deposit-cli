import os

import pytest

from ethstaker_deposit.utils.file_handling import sensitive_opener


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
def test_sensitive_opener_refuses_dangling_symlink_even_where_o_excl_follows_it(tmp_path, monkeypatch) -> None:
    # Act like Windows, where O_EXCL follows the link and creates its target
    def windows_open(path, flags, mode):
        return os.open(os.path.realpath(path), flags & ~os.O_EXCL, mode)

    elsewhere = tmp_path / 'elsewhere.txt'
    (tmp_path / 'mnemonic.txt').symlink_to(elsewhere)
    monkeypatch.setattr(os, 'open', windows_open)

    with pytest.raises(FileExistsError):
        open(tmp_path / 'mnemonic.txt', 'w', encoding='utf-8', opener=sensitive_opener)

    assert not elsewhere.exists()
