import os
import subprocess  # noqa: S404
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from multiprocessing.pool import ThreadPool
from unittest.mock import Mock

import pytest

from ethstaker_deposit import credentials as credentials_module
from tests.shared_helpers import clean_folder


TEST_LEANXMSS_LEAVES = 2**16  # ERC-8570 supports no pruned key of 2^15 leaves or fewer


@pytest.fixture(autouse=True)
def devnet_leanxmss_leaves(monkeypatch) -> None:
    '''
    Build pruned leanXMSS keys in every CLI run, also in worker processes and subprocesses:
    a full key takes hours.
    '''
    monkeypatch.setenv('DEVNET_LEANXMSS_LEAVES', str(TEST_LEANXMSS_LEAVES))


@pytest.fixture(autouse=True)
def before_bls_deposit_stop(monkeypatch) -> None:
    '''
    Fix today's date, so that the tests do not start failing on the BLS deposit stop date.
    '''
    monkeypatch.setattr('ethstaker_deposit.utils.bls_deposit_stop._today', lambda: date(2027, 1, 1))


@pytest.fixture(scope='session')
def deposit_cli_installed() -> None:
    '''
    Install the CLI dependencies once per test session, instead of every
    subprocess-based test running `deposit.sh install` itself.
    '''
    run_script_cmd = 'bash deposit.sh' if os.name == 'nt' else './deposit.sh'
    result = subprocess.run(  # noqa: S602
        run_script_cmd + ' install',
        shell=True,
        capture_output=True,
    )
    assert result.returncode == 0, (
        f'{run_script_cmd} install failed with code {result.returncode}\n'
        f'--- stdout ---\n{result.stdout.decode(errors="replace")[-4000:]}\n'
        f'--- stderr ---\n{result.stderr.decode(errors="replace")[-2000:]}'
    )


@pytest.fixture
def cli_output_folder(tmp_path) -> str:
    '''
    A fresh, existing output folder for CLI integration tests.

    Cleaned up with the project's Windows-safe rmtree so read-only keystore
    files are removed on every platform.
    '''
    folder = tmp_path / 'output'
    folder.mkdir()
    yield str(folder)
    clean_folder(str(tmp_path), str(folder), ignore_primary=True)


class _InlineProcess:
    def __init__(self, target, args, daemon):
        self.start = lambda: target(*args)

    def kill(self) -> None:
        pass


@pytest.fixture
def gpu_test_inline(monkeypatch) -> None:
    '''
    Runs the GPU speed test in this process, as its own would not see a test's patches.
    '''
    monkeypatch.setattr('ethstaker_deposit.cli.generate_keys.Process', _InlineProcess)
    # Else this process would ignore Ctrl-C from then on
    monkeypatch.setattr('ethstaker_deposit.cli.generate_keys.signal', Mock())


@pytest.fixture
def threads(monkeypatch) -> Iterator[None]:
    '''
    Threads stand in for the worker processes, which would not see a test's patches. Unlike those, they outlive their
    pool: waits for them, or they would go on without the patches, for minutes, and change the next tests' progress.
    '''
    monkeypatch.setattr(credentials_module, '_keys_built', None)  # restores it: _init_key_worker sets it here
    pools: list[ThreadPool] = []

    def pool(*args) -> ThreadPool:
        pools.append(ThreadPool(*args))
        return pools[-1]

    monkeypatch.setattr(credentials_module.multiprocessing, 'Pool', pool)
    monkeypatch.setattr(credentials_module.concurrent.futures, 'ProcessPoolExecutor', ThreadPoolExecutor)
    monkeypatch.setattr(credentials_module.signal, 'signal', lambda *args: None)  # main thread only
    monkeypatch.setattr(credentials_module, 'lower_priority', lambda: None)
    yield
    for used in pools:
        used.join()
