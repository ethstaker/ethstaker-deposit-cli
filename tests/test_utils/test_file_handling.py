import errno
import os

import pytest

from ethstaker_deposit.utils import file_handling
from ethstaker_deposit.utils.file_handling import open_sensitive, sensitive_opener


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


@pytest.mark.parametrize('mode, content', [('w', 'half'), ('wb', b'half')])
def test_open_sensitive_deletes_a_file_it_could_not_write(tmp_path, mode: str, content: str | bytes) -> None:
    path = tmp_path / 'keystore.json'
    with pytest.raises(OSError, match='No space left'):
        with open_sensitive(str(path), mode) as f:
            f.write(content)
            raise OSError(errno.ENOSPC, 'No space left on device')
    assert not path.exists()


def test_open_sensitive_keeps_an_existing_file(tmp_path) -> None:
    path = tmp_path / 'keystore.json'
    with open_sensitive(str(path)) as f:
        f.write('good')
    with pytest.raises(FileExistsError), open_sensitive(str(path)):
        pass
    assert path.read_text() == 'good'


@pytest.mark.skipif(not os.path.exists('/dev/full'), reason='No /dev/full')
def test_open_sensitive_deletes_a_file_whose_last_write_fails(tmp_path, monkeypatch) -> None:
    # The content is buffered, so a full disk only shows when the file is closed
    path = tmp_path / 'keystore.json'

    def full_disk(path, flags):
        os.dup2(os.open('/dev/full', os.O_WRONLY), fd := sensitive_opener(path, flags))
        return fd

    monkeypatch.setattr(file_handling, 'sensitive_opener', full_disk)
    with pytest.raises(OSError, match='No space left'), open_sensitive(str(path)) as f:
        f.write('good')
    assert not path.exists()
