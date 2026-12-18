import ctypes
import hashlib
import os
import shutil
import subprocess  # noqa: S404
import threading

import pytest

from ethstaker_deposit.key_handling.key_derivation import pq_gpu
from ethstaker_deposit.key_handling.key_derivation.pq_gpu import (
    KERNEL_DIR,
    NODE_BUFFER_SIZE,
    GpuError,
    _cross_check,
    _strip,
    gpu_keys_seconds,
    kernel_key,
    xmss_param,
)
from ethstaker_deposit.key_handling.key_derivation.pq_tree import derive_xmss_seed, leanxmss_available
from ethstaker_deposit.utils.file_handling import resource_path

# The account seed of ERC-8517 test case 0, and the pubkey of its full key since leanVM 0.25.0: P | root
ACCOUNT_SEED = bytes.fromhex('78897286a417216b2c8fed7023496767bff03e25ce194c3c8123ab1a93feaed1')
FULL_PUBKEY = 'a981d7cfc5f9ca875237a6beb0db78ecc00eb892783b39ff49d3bd750b317fb11a4c1b5d14cf2666'
XMSS_SEED = derive_xmss_seed(ACCOUNT_SEED)
needs_lean_pq = pytest.mark.skipif(not leanxmss_available(), reason='py-lean-pq is not available on this platform')


def test_kernel_sources_are_those_the_fatbin_was_built_from() -> None:
    # A CUDA device runs the committed fatbin, an OpenCL device the sources: they must be the same kernel
    folder = resource_path(KERNEL_DIR)
    digest = hashlib.sha256()
    for name in ('platform.h', 'vrf.h', 'xmss.h', 'vrf.cu'):
        with open(os.path.join(folder, name), 'rb') as f:
            digest.update(f.read())
    with open(os.path.join(folder, 'fatbin', 'SOURCE.sha256'), encoding='ascii') as f:
        assert digest.hexdigest() == f.read().strip()


def test_xmss_param_of_the_full_key() -> None:
    assert xmss_param(XMSS_SEED, 0, 2**32 - 1).hex() == FULL_PUBKEY[:40]


@needs_lean_pq
@pytest.mark.parametrize('first, last', [(0, 15), (1024, 2047), (2**32 - 1024, 2**32 - 1)])
def test_xmss_param_is_leanvms_for_any_range(first: int, last: int) -> None:
    from py_lean_pq import XmssSecretKey
    assert bytes(XmssSecretKey.from_seed_pruned(XMSS_SEED, first, last).public_key)[:20] == \
        xmss_param(XMSS_SEED, first, last)


HOST_HARNESS = r'''
#define PQVRF_HOST
#include "platform.h"
#include "vrf.h"
#include "xmss.h"

/* Nodes first to first + count - 1 of level 10, as a device's nodes() gives them: 3 lanes each */
#ifdef _WIN32
__declspec(dllexport)
#endif
void host_nodes(const u64 *key_in, u32 first, u32 count, u64 *out) {
    static u64 level[3 * 1024];
    u64 key[7];
    for (int n = 0; n < 7; n++) key[n] = key_in[n];
    for (u32 j = 0; j < count; j++) {
        u32 leaf = (first + j) << 10;
        for (u32 i = 0; i < 1024; i++) xmss_leaf(key, leaf + i, &level[3 * i]);
        for (u32 z = 1; z <= 10; z++)
            for (u32 i = 0; i < (1024u >> z); i++)
                xmss_node(key, z, (leaf >> z) + i, &level[6 * i], &level[6 * i + 3], &level[3 * i]);
        for (int k = 0; k < 3; k++) out[3 * j + k] = level[k];
    }
}
'''


class HostDevice:
    '''
    The kernel's own C, compiled for this CPU: a device without a GPU.
    '''
    name = 'host'

    def __init__(self, library: ctypes.CDLL):
        self._nodes = library.host_nodes

    def nodes(self, key: bytes, first: int, count: int) -> bytes:
        out = ctypes.create_string_buffer(count * NODE_BUFFER_SIZE)
        self._nodes(key, ctypes.c_uint32(first), ctypes.c_uint32(count), out)
        return out.raw


@pytest.fixture(scope='module')
def host_device(tmp_path_factory: pytest.TempPathFactory) -> HostDevice:
    compiler = os.environ.get('CC') or shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
    if compiler is None:
        pytest.skip('no C compiler')
    folder = tmp_path_factory.mktemp('host_kernel')
    (folder / 'host.c').write_text(HOST_HARNESS, encoding='utf-8')
    library = folder / 'host_kernel.so'
    # clang for Windows (MSVC target) refuses -fPIC; Windows DLLs need no such flag
    pic = [] if os.name == 'nt' else ['-fPIC']
    command = [compiler, '-O2', '-shared', *pic, '-I', resource_path(KERNEL_DIR), '-o', str(library),
               str(folder / 'host.c')]
    subprocess.run(command, check=True)  # noqa: S603
    try:
        return HostDevice(ctypes.CDLL(str(library)))
    except OSError as error:
        # e.g. an x64 compiler next to an arm64 Python on Windows on Arm
        pytest.skip(f'the C compiler built a library this Python cannot load: {error}')


@needs_lean_pq
@pytest.mark.parametrize('index', [0, 5, 2**22 - 1])
def test_kernel_hashes_leanvms_nodes(host_device: HostDevice, index: int) -> None:
    from py_lean_pq import XmssSecretKey
    low, high = index << 10, ((index + 1) << 10) - 1
    pruned = XmssSecretKey.from_seed_pruned(XMSS_SEED, low, high)
    node = _strip(host_device.nodes(kernel_key(xmss_param(XMSS_SEED, low, high), XMSS_SEED), index, 1))
    assert node == bytes(pruned.cache_to_bytes())[8:]


class CorruptingDevice(HostDevice):
    '''
    Flips a bit of node `bad` of every job of more than one node, as a faulty device would.
    '''
    def __init__(self, device: HostDevice, bad: int):
        self._nodes, self.bad = device._nodes, bad

    def nodes(self, key: bytes, first: int, count: int) -> bytes:
        lanes = bytearray(super().nodes(key, first, count))
        if count > 1:
            lanes[self.bad * NODE_BUFFER_SIZE] ^= 1
        return bytes(lanes)


@needs_lean_pq
def test_cross_check_passes_a_right_job(host_device: HostDevice) -> None:
    key = kernel_key(xmss_param(XMSS_SEED, 0, 2**32 - 1), XMSS_SEED)
    _cross_check(host_device, XMSS_SEED, key, 40, _strip(host_device.nodes(key, 40, 4)))


@needs_lean_pq
@pytest.mark.parametrize('bad', [0, 3])
def test_cross_check_refuses_a_wrong_first_or_last_node(host_device: HostDevice, bad: int) -> None:
    key = kernel_key(xmss_param(XMSS_SEED, 0, 2**32 - 1), XMSS_SEED)
    device = CorruptingDevice(host_device, bad)
    with pytest.raises(GpuError, match='differently alone than in a job'):
        _cross_check(device, XMSS_SEED, key, 40, _strip(device.nodes(key, 40, 4)))


@needs_lean_pq
def test_cross_check_refuses_a_kernel_that_is_not_leanvms(host_device: HostDevice, monkeypatch) -> None:
    # A wrong public parameter for the pruned range stands in for a kernel that hashes otherwise than leanVM
    key = kernel_key(xmss_param(XMSS_SEED, 0, 2**32 - 1), XMSS_SEED)
    nodes = _strip(host_device.nodes(key, 40, 4))
    monkeypatch.setattr(pq_gpu, 'kernel_key', lambda param, seed: kernel_key(bytes(20), seed))
    with pytest.raises(GpuError, match='hash node 40 of level 10 of the key pruned'):
        _cross_check(host_device, XMSS_SEED, key, 40, nodes)


@needs_lean_pq
def test_gpu_hashes_leanvms_nodes() -> None:
    # Whichever GPU this machine has: CUDA, Metal or OpenCL
    try:
        device = pq_gpu.open_devices(1, print)[0]
    except GpuError as e:
        pytest.skip(str(e))
    try:
        key = kernel_key(xmss_param(XMSS_SEED, 0, 2**32 - 1), XMSS_SEED)
        nodes = _strip(device.nodes(key, 40, 4))
        _cross_check(device, XMSS_SEED, key, 40, nodes)
        assert _strip(device.nodes(key, 42, 1)) == nodes[40:60]
        assert pq_gpu.leanxmss_key_gpu_seconds(device) > 0
        # Another thread can use the device
        thread = threading.Thread(target=lambda: _cross_check(device, XMSS_SEED, key, 40, nodes))
        thread.start()
        thread.join()
    finally:
        device.close()


@pytest.mark.parametrize('key_seconds, num_keys, seconds', [
    ([600], 3, 1800),
    ([600, 600], 3, 1200),
    ([300, 600], 3, 600),  # the fast GPU builds two keys while the slow one builds one
    ([300, 600, 600], 1, 300),
])
def test_gpu_keys_seconds(key_seconds: list[float], num_keys: int, seconds: float) -> None:
    assert gpu_keys_seconds(key_seconds, num_keys) == seconds


def test_gpu_lock_waits_for_another_process(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(pq_gpu.tempfile, 'gettempdir', lambda: str(tmp_path))
    held = pq_gpu._lock('cuda:0', print)
    waited, acquired = [], []
    thread = threading.Thread(target=lambda: acquired.append(pq_gpu._lock('cuda:0', waited.append)))
    thread.start()
    thread.join(timeout=2)
    assert thread.is_alive() and waited == ['cuda:0'] and acquired == []
    os.close(held)
    thread.join(timeout=10)
    assert acquired
    os.close(acquired[0])
    # Another GPU has its own lock
    os.close(pq_gpu._lock('cuda:1', waited.append))
    assert waited == ['cuda:0']


@pytest.mark.skipif(not os.environ.get('LEANXMSS_GPU_TEST'),
                    reason='needs a GPU and takes minutes: set LEANXMSS_GPU_TEST=1')
def test_leanxmss_key_gpu_full() -> None:
    # The vectors of test_pq_tree.py's test_leanxmss_key_full, which leanVM builds on the CPU in hours
    device = pq_gpu.open_devices(1, print)[0]
    try:
        pubkey, cache = pq_gpu.leanxmss_key_gpu(ACCOUNT_SEED, device)
    finally:
        device.close()
    assert pubkey.hex() == FULL_PUBKEY
    assert hashlib.sha256(cache).hexdigest() == '20c760fc9f47220fde99f69c4422012639df049ca4e3a3e67f90efd0a1b3dfa2'
