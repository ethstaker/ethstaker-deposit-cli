import asyncio
import os

import pytest

from tests.test_integration.helpers import build_shell_command
from tests.test_integration.interactive import InteractiveProcess


def test_build_shell_command_does_not_quote_command() -> None:
    # The leading executable invocation must never be quoted, even when it
    # contains a space (Windows: 'bash deposit.sh').
    assert build_shell_command('bash deposit.sh', '--language', 'english') == \
        'bash deposit.sh --language english'


def test_build_shell_command_quotes_values_with_spaces() -> None:
    assert build_shell_command('./deposit.sh', '--mnemonic', 'aban aban aban') == \
        './deposit.sh --mnemonic "aban aban aban"'


def test_build_shell_command_leaves_simple_args_alone() -> None:
    assert build_shell_command('./deposit.sh', '--chain', 'mainnet', '--num_validators', '1') == \
        './deposit.sh --chain mainnet --num_validators 1'


def test_build_shell_command_empty() -> None:
    assert build_shell_command() == ''


@pytest.mark.skipif(os.name != 'posix', reason='Only POSIX has process groups to kill')
@pytest.mark.asyncio
async def test_exit_timeout_with_a_child_that_keeps_stdout_open() -> None:
    # Like a worker process of the CLI: before Python 3.14, asyncio waits until it closes stdout too
    async def run() -> None:
        async with InteractiveProcess('sleep 30 & exec sleep 30', exit_timeout=0.5) as process:
            await process.wait()

    with pytest.raises(AssertionError, match='did not exit within'):
        await asyncio.wait_for(run(), 10)
