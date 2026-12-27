import concurrent.futures
import ctypes
import hashlib
import os
import shutil
import struct
import subprocess  # noqa: S404
import threading

import pytest

from ethstaker_deposit.key_handling.key_derivation import pq_gpu
from ethstaker_deposit.key_handling.key_derivation.pq_gpu import (
    KERNEL_DIR,
    NODE_BUFFER_SIZE,
    VRF_LAYER_NODES,
    VRF_NODE_LEVEL,
    VRF_NODE_SIZE,
    CudaDevice,
    GpuError,
    MetalDevice,
    OpenClDevice,
    _cross_check,
    _library_vrf_node,
    _metal_deinterleave,
    _metal_interleave,
    _signed_node,
    _strip,
    _throwaway_key,
    _vrf_cross_check,
    close_devices,
    gpu_keys_seconds,
    kernel_key,
    vrf_pre,
    xmss_param,
)
from ethstaker_deposit.key_handling.key_derivation.pq_tree import (
    derive_vrf_seed,
    derive_xmss_seed,
    leanxmss_available,
)
from ethstaker_deposit.utils.file_handling import resource_path

# The account seed of ERC-8517 test case 0, and the pubkey of its full key since leanVM 0.25.0: P | root
ACCOUNT_SEED = bytes.fromhex('78897286a417216b2c8fed7023496767bff03e25ce194c3c8123ab1a93feaed1')
FULL_PUBKEY = 'a981d7cfc5f9ca875237a6beb0db78ecc00eb892783b39ff49d3bd750b317fb11a4c1b5d14cf2666'
# Full 2^32 VRF root of ERC-8517 case 0 under py-lean-pq 0.25.0 (matched across CUDA and OpenCL and validated via
# VrfKey.from_cache_bytes plus per-job VrfKey.from_seed_pruned cross-checks)
FULL_VRF_ROOT = 'e22c4092384937850e5376b7976d1455e58a0cd8d7c11f6cdd175c6576fc4149cb2332a32d9582eb'
XMSS_SEED = derive_xmss_seed(ACCOUNT_SEED)
VRF_SEED = derive_vrf_seed(ACCOUNT_SEED)
needs_library = pytest.mark.skipif(not leanxmss_available(), reason='eth-xmss-vrf is not available on this platform')


def _open_gpu() -> pq_gpu.Device:
    # Whichever GPU this machine has: CUDA, Metal or OpenCL
    try:
        device = pq_gpu.open_devices(1, print)[0]
    except GpuError as e:
        pytest.skip(str(e))
    if 'Paravirtual' in device.name:
        device.close()
        pytest.skip(f'{device.name} is virtual, as on GitHub macOS runners, and can hang on a job')
    return device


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
    assert xmss_param(XMSS_SEED).hex() == FULL_PUBKEY[:40]


@needs_library
@pytest.mark.parametrize('b', [0, 4, 10])
def test_xmss_param_is_the_librarys_for_any_pruning(b: int) -> None:
    from eth_xmss_vrf import XmssSecretKey
    assert bytes(XmssSecretKey.from_seed(XMSS_SEED, b).public_key)[:20] == xmss_param(XMSS_SEED, b)


@needs_library
def test_signed_node_is_the_node_in_the_librarys_tree_cache() -> None:
    from eth_xmss_vrf import XmssSecretKey
    key, message = XmssSecretKey.from_seed(XMSS_SEED, 12), bytes(range(40))
    nodes = bytes(key.cache_to_bytes())[8:]
    for leaf in (0, 1023, 1024 + 341, 2048 + 682, 4095):
        first = leaf // 1024 * 20
        assert _signed_node(bytes(key.public_key), message, bytes(key.sign(message, leaf))) == nodes[first:first + 20]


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

/* Nodes first to first + count - 1 of VRF level 14 (16 subtrees of height 10 reduced 4 levels), 5 lanes each */
#ifdef _WIN32
__declspec(dllexport)
#endif
void host_vrf_nodes(const u64 *pre_in, u32 first, u32 count, u64 *out) {
    u64 pre[7];
    u64 level[5 * 16];
    for (int n = 0; n < 7; n++) pre[n] = pre_in[n];
    for (u32 j = 0; j < count; j++) {
        u32 base = (first + j) << 4;
        for (u32 i = 0; i < 16; i++) subtree_root(pre, base + i, 10, &level[5 * i]);
        for (u32 z = 1; z <= 4; z++)
            for (u32 i = 0; i < (16u >> z); i++)
                pair(&level[10 * i], &level[10 * i + 5], &level[5 * i]);
        for (int k = 0; k < 5; k++) out[5 * j + k] = level[k];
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
        self._vrf_nodes = library.host_vrf_nodes

    def nodes(self, key: bytes, first: int, count: int) -> bytes:
        out = ctypes.create_string_buffer(count * NODE_BUFFER_SIZE)
        self._nodes(key, ctypes.c_uint32(first), ctypes.c_uint32(count), out)
        return out.raw

    def vrf_nodes(self, pre: bytes, first: int, count: int) -> bytes:
        out = ctypes.create_string_buffer(count * VRF_NODE_SIZE)
        self._vrf_nodes(pre, ctypes.c_uint32(first), ctypes.c_uint32(count), out)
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


@needs_library
def test_kernel_hashes_the_librarys_cached_nodes(host_device: HostDevice) -> None:
    from eth_xmss_vrf import XmssSecretKey
    nodes = bytes(XmssSecretKey.from_seed(XMSS_SEED, 12).cache_to_bytes())[8:]
    assert _strip(host_device.nodes(kernel_key(xmss_param(XMSS_SEED, 12), XMSS_SEED), 0, 4)) == nodes


@needs_library
@pytest.mark.parametrize('index', [0, 5, 2**21, 2**22 - 1])
def test_kernel_hashes_the_librarys_nodes(host_device: HostDevice, index: int) -> None:
    throwaway = _throwaway_key()
    assert _strip(host_device.nodes(throwaway.kernel_key, index, 1)) == throwaway.node(index)


@needs_library
def test_throwaway_key_signs_each_leaf_once(monkeypatch) -> None:
    throwaway, signed = _throwaway_key(), []

    class Key:
        def sign(self, message: bytes, leaf: int) -> bytes:
            signed.append(leaf)
            return key.sign(message, leaf)

    key = throwaway._key
    monkeypatch.setattr(throwaway, '_key', Key())
    assert throwaway.node(77) == throwaway.node(77)
    assert signed == [77 << 10]


class CorruptingDevice(HostDevice):
    '''
    Flips a bit of node `bad` of every job of more than one node, as a faulty device would.
    '''
    def __init__(self, device: HostDevice, bad: int):
        self._nodes, self._vrf_nodes, self.bad = device._nodes, device._vrf_nodes, bad

    def nodes(self, key: bytes, first: int, count: int) -> bytes:
        lanes = bytearray(super().nodes(key, first, count))
        if count > 1:
            lanes[self.bad * NODE_BUFFER_SIZE] ^= 1
        return bytes(lanes)

    def vrf_nodes(self, pre: bytes, first: int, count: int) -> bytes:
        nodes = bytearray(super().vrf_nodes(pre, first, count))
        if count > 1:
            nodes[self.bad * VRF_NODE_SIZE] ^= 1
        return bytes(nodes)


@needs_library
def test_cross_check_passes_a_right_job(host_device: HostDevice) -> None:
    key = kernel_key(xmss_param(XMSS_SEED), XMSS_SEED)
    _cross_check(host_device, key, 40, _strip(host_device.nodes(key, 40, 4)))


@needs_library
@pytest.mark.parametrize('bad', [0, 3])
def test_cross_check_refuses_a_wrong_first_or_last_node(host_device: HostDevice, bad: int) -> None:
    key = kernel_key(xmss_param(XMSS_SEED), XMSS_SEED)
    device = CorruptingDevice(host_device, bad)
    with pytest.raises(GpuError, match='differently alone than in a job'):
        _cross_check(device, key, 40, _strip(device.nodes(key, 40, 4)))


@needs_library
def test_cross_check_refuses_a_kernel_that_is_not_the_librarys(host_device: HostDevice, monkeypatch) -> None:
    # A wrong public parameter for the throwaway key stands in for a kernel that hashes otherwise than eth-xmss-vrf
    key = kernel_key(xmss_param(XMSS_SEED), XMSS_SEED)
    nodes = _strip(host_device.nodes(key, 40, 4))
    monkeypatch.setattr(_throwaway_key(), 'kernel_key', bytes(56))
    with pytest.raises(GpuError, match='hash node 40 of level 10 of a throwaway key'):
        _cross_check(host_device, key, 40, nodes)


@needs_library
def test_gpu_hashes_the_librarys_nodes() -> None:
    device = _open_gpu()
    try:
        key = kernel_key(xmss_param(XMSS_SEED), XMSS_SEED)
        nodes = _strip(device.nodes(key, 40, 4))
        _cross_check(device, key, 40, nodes)
        assert _strip(device.nodes(key, 42, 1)) == nodes[40:60]
        assert pq_gpu.leanxmss_key_gpu_seconds(device) > 0
        # Another thread can use the device
        thread = threading.Thread(target=lambda: _cross_check(device, key, 40, nodes))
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
    # The vectors of test_pq_tree.py's test_leanxmss_key_full, which eth-xmss-vrf builds on the CPU in hours
    device = pq_gpu.open_devices(1, print)[0]
    try:
        pubkey, cache = pq_gpu.leanxmss_key_gpu(ACCOUNT_SEED, device)
    finally:
        device.close()
    assert pubkey.hex() == FULL_PUBKEY
    assert hashlib.sha256(cache).hexdigest() == '20c760fc9f47220fde99f69c4422012639df049ca4e3a3e67f90efd0a1b3dfa2'


def test_vrf_pre_layout_and_validation() -> None:
    pre = vrf_pre(VRF_SEED)
    assert len(pre) == 56
    assert pre[:10] == b'VRF_SECRET'
    assert pre[10:42] == VRF_SEED
    assert pre[42:50] == bytes(8)
    assert pre[50:] == b'\x1f' + bytes(5)
    with pytest.raises(ValueError):
        vrf_pre(bytes(31))


def test_metal_interleave_matches_vrf_metal_constants_and_roundtrips() -> None:
    # Constants hardcoded in gpu_kernel/metal/vrf.metal
    assert struct.unpack('<II', _metal_interleave(b'VRF_LEAF')) == (0xA9BAFACE, 0x10023111)
    assert struct.unpack('<II', _metal_interleave((0x1F).to_bytes(8, 'little'))) == (0x7, 0x3)
    assert struct.unpack('<II', _metal_interleave((1 << 63).to_bytes(8, 'little'))) == (0, 0x80000000)
    sample = vrf_pre(VRF_SEED) + bytes(range(VRF_NODE_SIZE))
    assert _metal_deinterleave(_metal_interleave(sample)) == sample


@needs_library
@pytest.mark.parametrize('index', [0, 5, 2**(32 - VRF_NODE_LEVEL) - 1])
def test_vrf_kernel_hashes_the_librarys_nodes(host_device: HostDevice, index: int) -> None:
    node = host_device.vrf_nodes(vrf_pre(VRF_SEED), index, 1)
    assert node == _library_vrf_node(VRF_SEED, index)


@needs_library
def test_vrf_cross_check_passes_a_right_job(host_device: HostDevice) -> None:
    pre = vrf_pre(VRF_SEED)
    _vrf_cross_check(host_device, VRF_SEED, pre, 40, host_device.vrf_nodes(pre, 40, 4))


@needs_library
@pytest.mark.parametrize('bad', [0, 3])
def test_vrf_cross_check_refuses_a_wrong_first_or_last_node(host_device: HostDevice, bad: int) -> None:
    pre = vrf_pre(VRF_SEED)
    device = CorruptingDevice(host_device, bad)
    with pytest.raises(GpuError, match='differently alone than in a job'):
        _vrf_cross_check(device, VRF_SEED, pre, 40, device.vrf_nodes(pre, 40, 4))


@needs_library
def test_vrf_cross_check_refuses_a_kernel_that_is_not_the_librarys(host_device: HostDevice) -> None:
    # A wrong seed in `pre` stands in for a kernel that hashes otherwise than eth-xmss-vrf
    wrong_pre = vrf_pre(bytes(32))
    nodes = host_device.vrf_nodes(wrong_pre, 40, 4)
    with pytest.raises(GpuError, match='and eth-xmss-vrf hash VRF node 40'):
        _vrf_cross_check(host_device, VRF_SEED, wrong_pre, 40, nodes)


@needs_library
def test_vrf_cross_check_refuses_corrupted_interior_part(host_device: HostDevice, monkeypatch) -> None:
    # A 6-node job split into 3 parts of 2 nodes: corrupting all of interior part [2, 4) must be caught
    monkeypatch.setattr(pq_gpu, 'VRF_PART_NODES', 2)
    pre = vrf_pre(VRF_SEED)
    nodes = bytearray(host_device.vrf_nodes(pre, 40, 6))
    for i in (2, 3):
        nodes[i * VRF_NODE_SIZE] ^= 1
    with pytest.raises(GpuError, match='differently alone than in a job'):
        _vrf_cross_check(host_device, VRF_SEED, pre, 40, bytes(nodes), 6)


class FlakyDevice:
    # Flips one bit of node `bad` in its `bad_pass`-th whole job only, as a random fault does
    def __init__(self, device: HostDevice, bad: int | None = None, bad_pass: int = 0):
        self.device, self.name, self.bad, self.bad_pass = device, device.name, bad, bad_pass
        self.jobs: list[bytes] = []

    def vrf_nodes(self, pre: bytes, first: int, count: int) -> bytes:
        nodes = bytearray(self.device.vrf_nodes(pre, first, count))
        if count == pq_gpu.VRF_JOB_NODES:
            if self.bad is not None and len(self.jobs) == self.bad_pass:
                nodes[(self.bad + 1) * VRF_NODE_SIZE - 1] ^= 1
            self.jobs.append(bytes(nodes))
        return bytes(nodes)


def _unsampled_vrf_node(nodes: bytes) -> int:
    # A node of a job of one part that _vrf_cross_check does not sample
    count = len(nodes) // VRF_NODE_SIZE
    middle = count // 2 * VRF_NODE_SIZE
    sampled = {0, count - 1, int.from_bytes(nodes[middle:middle + 8], 'little') % count}
    return next(i for i in range(count) if i not in sampled)


@needs_library
@pytest.mark.parametrize('bad_pass', [0, 1])
def test_vrf_root_gpu_refuses_a_random_fault_in_an_unsampled_node(host_device: HostDevice, monkeypatch,
                                                                  bad_pass: int) -> None:
    monkeypatch.setattr(pq_gpu, 'VRF_JOB_NODES', 6)
    pre = vrf_pre(VRF_SEED)
    device = FlakyDevice(host_device, _unsampled_vrf_node(host_device.vrf_nodes(pre, 0, 6)), bad_pass)
    with pytest.raises(GpuError, match='VRF job of nodes 0 on differently the second time'):
        pq_gpu.vrf_root_gpu(ACCOUNT_SEED, device)  # type: ignore[arg-type]
    assert len(device.jobs) == 2
    # The samples alone let the faulty job through
    _vrf_cross_check(host_device, VRF_SEED, pre, 0, device.jobs[bad_pass], 6)


@needs_library
def test_vrf_root_gpu_seconds_times_both_passes(host_device: HostDevice, monkeypatch) -> None:
    monkeypatch.setattr(pq_gpu, 'VRF_JOB_NODES', 4)
    device = FlakyDevice(host_device)
    assert pq_gpu.vrf_root_gpu_seconds(device) > 0  # type: ignore[arg-type]
    assert len(device.jobs) == 2 and device.jobs[0] == device.jobs[1]


def test_vrf_cross_check_refuses_wrong_length() -> None:
    class Dummy:
        name = 'dummy'

    with pytest.raises(GpuError, match='not a positive multiple'):
        _vrf_cross_check(Dummy(), VRF_SEED, vrf_pre(VRF_SEED), 0, b'\x00' * 39)  # type: ignore[arg-type]
    with pytest.raises(GpuError, match='for a job of 4'):
        _vrf_cross_check(Dummy(), VRF_SEED, vrf_pre(VRF_SEED), 0, bytes(2 * VRF_NODE_SIZE), 4)  # type: ignore[arg-type]


@pytest.mark.parametrize('cls', [CudaDevice, OpenClDevice, MetalDevice])
@pytest.mark.parametrize('pre, first, count', [
    (bytes(55), 0, 1),
    (bytes(57), 0, 1),
    ('a' * 56, 0, 1),
    (bytes(56), -1, 1),
    (bytes(56), 0, 0),
    (bytes(56), VRF_LAYER_NODES, 1),
    (bytes(56), VRF_LAYER_NODES - 1, 2),
])
def test_vrf_nodes_validates_args_before_native_calls(cls, pre, first: int, count: int) -> None:
    device = object.__new__(cls)
    with pytest.raises(ValueError):
        device.vrf_nodes(pre, first, count)


def _fake_metal_device(*, nil_cmd_on: int | None = None, nil_encoder: bool = False,
                       status: int = MetalDevice.COMMAND_BUFFER_STATUS_COMPLETED) -> tuple[MetalDevice, dict]:
    device = object.__new__(MetalDevice)
    device.name = 'metal:0 (Fake)'
    device._device = 'dev'
    device._queue = 'queue'
    device._key = ctypes.create_string_buffer(56)
    device._nodes = None
    device._size = 0
    device._leaves = 'leaves'
    device._reduce = 'reduce'
    device._vrf_subtree = 'vrf_subtree'
    device._vrf_reduce = 'vrf_reduce'
    state: dict = {'encodes': [], 'cmd_calls': 0, 'released': [], 'popped': 0, 'buffers': []}

    class FakeObjc:
        def objc_autoreleasePoolPush(self):
            return 'pool'

        def objc_autoreleasePoolPop(self, pool):
            assert pool == 'pool'
            state['popped'] += 1

    device._objc = FakeObjc()

    def fake_buffer(size: int):
        buf = ctypes.create_string_buffer(size)
        state['buffers'].append(buf)
        return buf

    def fake_send(receiver, selector, *args, argtypes=None, restype=None):
        if selector == 'contents':
            return ctypes.addressof(receiver)
        if selector == 'commandBuffer':
            state['cmd_calls'] += 1
            return 0 if state['cmd_calls'] == nil_cmd_on else f'cmd-{state["cmd_calls"]}'
        if selector == 'computeCommandEncoder':
            return 0 if nil_encoder else 'enc'
        if selector == 'maxTotalThreadsPerThreadgroup':
            return 256
        if selector in ('setComputePipelineState:', 'setBuffer:offset:atIndex:', 'setBytes:length:atIndex:',
                        'dispatchThreads:threadsPerThreadgroup:', 'endEncoding', 'commit', 'waitUntilCompleted'):
            return None
        if selector == 'error':
            return 0
        if selector == 'status':
            return status
        if selector == 'release':
            state['released'].append(receiver)
            return None
        raise AssertionError(f'unexpected selector {selector}')

    def fake_encode(commands, pipeline, threads, buffers, values):
        state['encodes'].append((commands, pipeline, threads, [(b is device._key, off) for b, off in buffers], values))
        return MetalDevice._encode(device, commands, pipeline, threads, buffers, values)

    device._buffer = fake_buffer  # type: ignore[method-assign]
    device._send = fake_send  # type: ignore[method-assign]
    device._encode = fake_encode  # type: ignore[method-assign]
    return device, state


def test_metal_nodes_runs_each_part_in_its_own_command_buffer(monkeypatch) -> None:
    monkeypatch.setattr(pq_gpu, 'PART_LEAVES', 512)
    device, state = _fake_metal_device()
    device.nodes(bytes(56), 3, 1)
    assert [(c, p, t, v) for c, p, t, _, v in state['encodes'][:3]] == [
        ('cmd-1', 'leaves', 512, [0, 3 << 10]),
        ('cmd-2', 'leaves', 512, [512, 3 << 10]),
        ('cmd-3', 'reduce', 512, [1, 3 << 9]),
    ]
    assert state['cmd_calls'] == 3  # every reduce step is in the last


def test_metal_vrf_nodes_encodes_and_deinterleaves(monkeypatch) -> None:
    monkeypatch.setattr(pq_gpu, 'VRF_PART_SUBTREES', 8)
    device, state = _fake_metal_device()
    pre = vrf_pre(VRF_SEED)
    # Run once to allocate buffer, then populate the output slot with interleaved expected bytes and run again
    device.vrf_nodes(pre, 3, 1)
    assert device._key.raw == _metal_interleave(pre)
    # 16 subtrees split across 2 parts of 8, then 4 reduce steps
    assert [(p, t, v) for _, p, t, _, v in state['encodes']] == [
        ('vrf_subtree', 8, [0, 3 << 4]),
        ('vrf_subtree', 8, [8, 3 << 4]),
        ('vrf_reduce', 8, []),
        ('vrf_reduce', 4, []),
        ('vrf_reduce', 2, []),
        ('vrf_reduce', 1, []),
    ]
    assert state['popped'] == 1
    expected = bytes(range(VRF_NODE_SIZE))
    out_offset = pq_gpu._vrf_layout(1)[-1] * VRF_NODE_SIZE
    interleaved = _metal_interleave(expected)
    device._nodes[out_offset:out_offset + VRF_NODE_SIZE] = interleaved
    assert device.vrf_nodes(pre, 3, 1) == expected


@pytest.mark.parametrize('kwargs, match', [
    ({'nil_cmd_on': 2}, 'could not create a command buffer'),
    ({'nil_encoder': True}, 'could not create a compute command encoder'),
    ({'status': 5}, 'did not complete'),
])
def test_metal_vrf_nodes_rejects_nil_or_incomplete_dispatch(monkeypatch, kwargs: dict, match: str) -> None:
    monkeypatch.setattr(pq_gpu, 'VRF_PART_SUBTREES', 8)
    device, state = _fake_metal_device(**kwargs)
    with pytest.raises(GpuError, match=match):
        device.vrf_nodes(vrf_pre(VRF_SEED), 0, 1)
    assert state['popped'] == 1


def test_open_devices_closes_earlier_devices_on_interrupt(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(pq_gpu.tempfile, 'gettempdir', lambda: str(tmp_path))
    created: list = []

    class FakeBackend(pq_gpu._Locked):
        KIND = 'fake'

        @staticmethod
        def count() -> int:
            return 2

        def __init__(self, index: int):
            self.index, self.closed = index, False
            if index == 1:
                raise KeyboardInterrupt
            created.append(self)

        def close(self) -> None:
            self.closed = True
            self.release_lock()

    monkeypatch.setattr(pq_gpu, 'CudaDevice', FakeBackend)
    monkeypatch.setattr(pq_gpu, 'MetalDevice', FakeBackend)  # tried first on a Mac, CUDA elsewhere
    with pytest.raises(KeyboardInterrupt):
        pq_gpu.open_devices(2, lambda name: None)
    assert len(created) == 1 and created[0].closed and created[0].lock_fd is None


def test_close_devices_closes_all_when_first_raises() -> None:
    closed: list[str] = []

    class Dev:
        def __init__(self, name: str, fail: bool = False):
            self.name, self.fail = name, fail

        def close(self) -> None:
            closed.append(self.name)
            if self.fail:
                raise RuntimeError(f'{self.name} failed')

    with pytest.raises(RuntimeError, match='d0 failed'):
        close_devices([Dev('d0', fail=True), Dev('d1')])
    assert closed == ['d0', 'd1']


@needs_library
def test_gpu_hashes_the_librarys_vrf_nodes() -> None:
    device = _open_gpu()
    try:
        pre = vrf_pre(VRF_SEED)
        nodes = device.vrf_nodes(pre, 40, 4)
        _vrf_cross_check(device, VRF_SEED, pre, 40, nodes, 4)
        assert device.vrf_nodes(pre, 42, 1) == nodes[2 * VRF_NODE_SIZE:3 * VRF_NODE_SIZE]
        assert pq_gpu.vrf_root_gpu_seconds(device) > 0
        # Another thread can use the device
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            pool.submit(_vrf_cross_check, device, VRF_SEED, pre, 40, nodes, 4).result()
    finally:
        device.close()


@pytest.mark.skipif(not os.environ.get('LEANXMSS_GPU_TEST'),
                    reason='needs a GPU: set LEANXMSS_GPU_TEST=1')
def test_vrf_root_gpu_full() -> None:
    device = pq_gpu.open_devices(1, print)[0]
    try:
        root = pq_gpu.vrf_root_gpu(ACCOUNT_SEED, device)
    finally:
        device.close()
    assert root.hex() == FULL_VRF_ROOT
