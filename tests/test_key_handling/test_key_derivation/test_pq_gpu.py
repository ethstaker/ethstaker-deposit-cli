import functools
import hashlib
import os
import subprocess  # noqa: S404
import sys
from types import SimpleNamespace

import pytest

from ethstaker_deposit.key_handling.key_derivation import pq_gpu, pq_tree
from ethstaker_deposit.key_handling.key_derivation.pq_tree import (
    LEANXMSS_NODE_SIZE,
    leanxmss_key,
    tree_cache_from_library,
    vrf_root,
)

ACCOUNT_SEED = bytes.fromhex('78897286a417216b2c8fed7023496767bff03e25ce194c3c8123ab1a93feaed1')  # ERC-8517 case 0
LIBRARY_CACHE = bytes.fromhex('00000000ffffffff') + bytes(LEANXMSS_NODE_SIZE)


class LibraryError(Exception):
    pass


class FakeKeygen:
    '''
    Stands in for GpuKeygen, as a machine that runs the tests may have no GPU.
    '''
    adapter_name = 'Fast GPU'

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def xmss_keygen(self, *args, on_progress):
        self.calls.append((*args, on_progress))
        return b'\x01' * 40, LIBRARY_CACHE

    def vrf_keygen(self, *args, on_progress):
        self.calls.append((*args, on_progress))
        return b'\x02' * 40, b'cache'


@pytest.fixture
def library(monkeypatch):
    '''
    Stands in for eth-xmss-vrf-gpu.
    '''
    module = SimpleNamespace(EthXmssVrfGpuError=LibraryError, GpuKeygen=FakeKeygen)
    monkeypatch.setitem(sys.modules, 'eth_xmss_vrf_gpu', module)
    pq_gpu._gpu.cache_clear()
    yield module
    pq_gpu._gpu.cache_clear()


def test_gpu_builds_full_keys_only(library) -> None:
    def on_progress(done, total):
        pass

    assert leanxmss_key(ACCOUNT_SEED, on_progress=on_progress, use_gpu=True) == (
        b'\x01' * 40, tree_cache_from_library(LIBRARY_CACHE))
    assert vrf_root(ACCOUNT_SEED, on_progress=on_progress, use_gpu=True) == b'\x02' * 40
    calls = [(pq_tree.derive_xmss_seed(ACCOUNT_SEED), 32, on_progress),
             (pq_tree.derive_vrf_seed(ACCOUNT_SEED), 0, 2**32 - 1, on_progress)]
    assert pq_gpu._gpu().calls == calls  # one GpuKeygen for both
    # Pruned ones on the CPU
    assert leanxmss_key(ACCOUNT_SEED, 2**16, use_gpu=True) == leanxmss_key(ACCOUNT_SEED, 2**16)
    assert vrf_root(ACCOUNT_SEED, 2**16, use_gpu=True) == vrf_root(ACCOUNT_SEED, 2**16)
    assert pq_gpu._gpu().calls == calls


def test_library_errors_are_gpu_errors(monkeypatch, library) -> None:
    def fail(*args, **kwargs):
        raise LibraryError('device lost')

    monkeypatch.setattr(FakeKeygen, 'xmss_keygen', fail)
    with pytest.raises(pq_gpu.GpuError, match='device lost'):
        leanxmss_key(ACCOUNT_SEED, use_gpu=True)
    pq_gpu._gpu.cache_clear()
    library.GpuKeygen = fail
    with pytest.raises(pq_gpu.GpuError, match='device lost'):
        pq_gpu.gpu_name()
    monkeypatch.setitem(sys.modules, 'eth_xmss_vrf_gpu', None)  # not installed
    with pytest.raises(pq_gpu.GpuError, match='eth_xmss_vrf_gpu'):
        pq_gpu.gpu_name()


def test_driver_noise_is_hidden_only_while_the_gpu_opens(library, capfd) -> None:
    def noisy() -> FakeKeygen:
        os.write(2, b'driver noise')
        return FakeKeygen()

    library.GpuKeygen = noisy
    assert pq_gpu.gpu_name() == 'Fast GPU'
    os.write(2, b'an error')
    assert capfd.readouterr().err == 'an error'


@pytest.mark.parametrize('timer, sizes, scale', [
    (pq_gpu.leanxmss_key_gpu_seconds, [10, 22], 2**10),
    (pq_gpu.vrf_root_gpu_seconds, [2**20 - 1, 2**28 - 1], 2**4),
])
def test_speed_test_is_scaled_to_a_full_key(monkeypatch, library, timer, sizes, scale) -> None:
    clock = iter([100.0, 102.0])
    monkeypatch.setattr(pq_gpu, 'time', SimpleNamespace(perf_counter=lambda: next(clock)))
    assert timer() == 2 * scale
    assert [call[-2] for call in pq_gpu._gpu().calls] == sizes


def _compare_with_cpu() -> None:
    import eth_xmss_vrf
    import eth_xmss_vrf_gpu

    # The software GPU of Windows crashes eth-xmss-vrf-gpu
    eth_xmss_vrf_gpu.GpuKeygen = functools.partial(  # type: ignore[assignment,misc]
        eth_xmss_vrf_gpu.GpuKeygen, allow_software=sys.platform != 'win32')
    try:
        print(pq_gpu.gpu_name())
    except pq_gpu.GpuError as e:
        sys.exit(f'No GPU: {e}')
    for b in (10, 12):
        key = eth_xmss_vrf.XmssSecretKey.from_seed(ACCOUNT_SEED, b)
        assert pq_gpu.xmss_keygen(ACCOUNT_SEED, b) == (bytes(key.public_key), key.cache_to_bytes())
    last = 2**20 - 1  # up to 2**18 leaves, the CPU builds it
    vrf_key = eth_xmss_vrf.VrfSecretKey.from_seed(ACCOUNT_SEED, 0, last)
    assert pq_gpu.vrf_keygen(ACCOUNT_SEED, last) == bytes(vrf_key.public_key)


def test_small_keys_and_vrf_tree_equal_those_of_the_cpu() -> None:
    # In its own process: a driver can crash, and its threads would make this one unsafe to fork
    result = subprocess.run(  # noqa: S603
        [sys.executable, '-c', f'from {__name__} import _compare_with_cpu; _compare_with_cpu()'],
        capture_output=True, text=True, timeout=300)
    if 'No GPU: ' in result.stderr and (sys.platform == 'win32' or not os.environ.get('CI')):
        pytest.skip(result.stderr)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(not os.environ.get('LEANXMSS_GPU_TEST'),
                    reason='needs a GPU and takes minutes: set LEANXMSS_GPU_TEST=1')
def test_full_key_and_vrf_tree_on_the_gpu() -> None:
    # The vectors of test_pq_tree.py's test_leanxmss_key_full, which the CPU builds in hours
    pubkey, cache = leanxmss_key(ACCOUNT_SEED, use_gpu=True)
    assert pubkey.hex() == 'a981d7cfc5f9ca875237a6beb0db78ecc00eb892783b39ff49d3bd750b317fb11a4c1b5d14cf2666'
    assert cache is not None
    assert hashlib.sha256(cache).hexdigest() == '20c760fc9f47220fde99f69c4422012639df049ca4e3a3e67f90efd0a1b3dfa2'
    # Built by py-lean-pq 0.25.0 with CUDA and with OpenCL
    assert vrf_root(ACCOUNT_SEED, use_gpu=True).hex() == (
        'e22c4092384937850e5376b7976d1455e58a0cd8d7c11f6cdd175c6576fc4149cb2332a32d9582eb')
