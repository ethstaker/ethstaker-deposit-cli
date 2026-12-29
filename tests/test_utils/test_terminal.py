import os
import subprocess  # noqa: S404
import sys

import pytest


@pytest.mark.skipif(sys.platform not in ('linux', 'darwin'), reason='uses clear and reset')
def test_unknown_terminal_is_cleared_without_reset(tmp_path) -> None:
    # `reset` would ask for the terminal type, with a mnemonic still on the screen
    for name, script in (('clear', 'exit 1'), ('reset', f'touch "{tmp_path}/reset_ran"')):
        (tmp_path / name).write_text(f'#!/bin/sh\n{script}\n', encoding='utf-8')
        (tmp_path / name).chmod(0o755)
    env = {**os.environ, 'PATH': f'{tmp_path}{os.pathsep}{os.environ["PATH"]}', 'TERM': 'unknown-terminal'}
    env.pop('PYTEST_CURRENT_TEST')
    subprocess.run([sys.executable, '-c', 'from ethstaker_deposit.utils.terminal import clear_terminal\n'  # noqa: S603
                    'clear_terminal()'], env=env, check=True)
    assert not (tmp_path / 'reset_ran').exists()
