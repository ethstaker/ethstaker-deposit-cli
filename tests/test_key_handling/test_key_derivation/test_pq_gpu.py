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
    VRF_NODE_SIZE,
    leanxmss_key,
    tree_cache_from_library,
    vrf_tree,
)

ACCOUNT_SEED = bytes.fromhex('ee1d40066f53bd0d20a88ab57c1280de92664310e9d761cbbdaeca74a4f423ee')  # ERC-8517 case 0
LIBRARY_CACHE = bytes.fromhex('00000000ffffffff') + bytes(LEANXMSS_NODE_SIZE)
LIBRARY_VRF_CACHE = bytes.fromhex('00000000ffffffff') + bytes(VRF_NODE_SIZE)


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
        return b'\x02' * 40, LIBRARY_VRF_CACHE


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
        b'\x01' * 40, tree_cache_from_library(LIBRARY_CACHE, LEANXMSS_NODE_SIZE))
    assert vrf_tree(ACCOUNT_SEED, on_progress=on_progress, use_gpu=True) == (
        b'\x02' * 40, tree_cache_from_library(LIBRARY_VRF_CACHE, VRF_NODE_SIZE))
    calls = [(pq_tree.derive_xmss_seed(ACCOUNT_SEED), 32, on_progress),
             (pq_tree.derive_vrf_seed(ACCOUNT_SEED), 0, 2**32 - 1, on_progress)]
    assert pq_gpu._gpu().calls == calls  # one GpuKeygen for both
    # Pruned ones on the CPU
    assert leanxmss_key(ACCOUNT_SEED, 2**16, use_gpu=True) == leanxmss_key(ACCOUNT_SEED, 2**16)
    assert vrf_tree(ACCOUNT_SEED, 2**16, use_gpu=True) == vrf_tree(ACCOUNT_SEED, 2**16)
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


@pytest.mark.parametrize('sizes, clock, seconds', [
    # 1.5 seconds of each leanXMSS key are its check on the CPU
    ([13, 22, 22, 24, 24], [0, 2, 0, 2, 0, 3.5, 0, 3.5], 0.5 * 2**10),
    ([13, 22, 22, 24, 24], [0, 4, 0, 2, 0, 3.5, 0, 9], 0.5 * 2**10),  # a pause in one of the two does not count
    ([13, 22, 22, 24, 24], [0, 3, 0, 3, 0, 2, 0, 2], 2 * 2**8),  # never negative
    ([13, 22], [100, 160], 60 * 2**10),  # a slow GPU
])
def test_speed_test_is_scaled_to_a_full_key(monkeypatch, library, sizes, clock, seconds) -> None:
    ticks = iter(clock)
    monkeypatch.setattr(pq_gpu, 'time', SimpleNamespace(perf_counter=lambda: next(ticks)))
    assert pq_gpu.leanxmss_key_gpu_seconds() == seconds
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
    for b in (13, 14):  # the CPU builds smaller ones
        key = eth_xmss_vrf.XmssSecretKey.from_seed(ACCOUNT_SEED, b)
        assert pq_gpu.xmss_keygen(ACCOUNT_SEED, b) == (bytes(key.public_key), key.cache_to_bytes())
    last = 2**20 - 1  # up to 2**18 leaves, the CPU builds it
    vrf_key = eth_xmss_vrf.VrfSecretKey.from_seed(ACCOUNT_SEED, 0, last)
    assert pq_gpu.vrf_keygen(ACCOUNT_SEED, last) == (
        bytes(vrf_key.public_key), vrf_key.cache_to_bytes())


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
    builder_seed = bytes.fromhex('470b58a1f4c83393bb23a1624580572e97498ee71db90638020242ba5e32dfb8')
    pubkey, cache = leanxmss_key(builder_seed, use_gpu=True)
    assert pubkey.hex() == 'ab64f6242ab6f940b5aef800a76804a47858437b985486d0f4e0a1d95a0e2042faa5c5693cd3702c'
    assert cache is not None
    assert hashlib.sha256(cache).hexdigest() == '447556c98e19b4688da1828dee7175131cb2bba8b0e275d33b438f7c37d22ace'
    # The vrf_root of ERC-8519's validator keystores, and its VRF cache
    root, vrf_cache = vrf_tree(ACCOUNT_SEED, use_gpu=True)
    assert root.hex() == '52ab4f181f3a989d155dbe786814ad2be2f74e5321ce908cc2ab1c5df996f3f2dc01c333f8dffd3f'
    assert vrf_cache is not None
    assert hashlib.sha256(vrf_cache).hexdigest() == '240ee01a47cc696cee78fb03c58b9dbb009cfb6a282137fcfe490da69896eb9f'
