"""
Full leanXMSS keys and validator VRF trees hashed on a GPU, with samples of each job cross-checked by eth-xmss-vrf.

The kernel in gpu_kernel/ is ethpandaops/eth2-val-tools' (MIT, see gpu_kernel/LICENSE): CUDA loads its committed
fatbin, Metal and OpenCL compile its sources. For leanXMSS, the device hashes the 2^22 nodes of level 10 of the tree,
the tree cache, in jobs of 4096; for VRF, it hashes the 2^18 nodes of level 14 in jobs of 16384, each
hashed twice. eth-xmss-vrf checks samples of every job, the levels above it and the final root; see leanxmss_key_gpu and
vrf_root_gpu.

Ref: https://github.com/ethpandaops/eth2-val-tools/tree/9886d067da5216740b0d776cab9d8e344360435e/internal/gpu, the
commit gpu_kernel/ is copied from: see gpu_kernel/VENDORED.md.
"""
import ctypes
import ctypes.util
import functools
import gzip
import hashlib
import os
import secrets
import struct
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from typing import Any

from ethstaker_deposit.key_handling.key_derivation.pq_tree import (
    LEANXMSS_NODE_SIZE,
    LEANXMSS_TREE_HEIGHT,
    _FULL_KEY_LEAVES,
    derive_vrf_seed,
    derive_xmss_seed,
    tree_cache_from_library,
)
from ethstaker_deposit.utils.crypto import keccak256
from ethstaker_deposit.utils.file_handling import resource_path

KERNEL_DIR = os.path.join('ethstaker_deposit', 'key_handling', 'key_derivation', 'gpu_kernel')
CACHE_LEVEL = 10
LAYER_NODES = 2**(LEANXMSS_TREE_HEIGHT - CACHE_LEVEL)
JOB_NODES = 2**12  # 2^22 leaves
PART_LEAVES = 2**18  # leaves per launch: short launches stay under a display GPU's watchdog
NODE_LANES = 3  # a node on the device: 20 bytes in 3 little-endian u64 lanes
NODE_BUFFER_SIZE = 8 * NODE_LANES
VRF_NODE_SIZE = 40  # a VRF node: 40 bytes in 5 little-endian u64 lanes, no padding
VRF_SUBTREE_HEIGHT = 10  # PQVRF_BATCH_LOG in vrf.h and SUBH in metal/vrf.metal
VRF_NODE_LEVEL = 14  # level returned by the device: 4 reduce steps above subtree_root
VRF_CACHE_LEVEL = 16  # eth-xmss-vrf's VrfSecretKey cache level for a full tree
VRF_REDUCE_LEVELS = VRF_NODE_LEVEL - VRF_SUBTREE_HEIGHT
VRF_LAYER_NODES = 2**(LEANXMSS_TREE_HEIGHT - VRF_NODE_LEVEL)
VRF_JOB_NODES = 2**14  # 2^28 leaves per job, 16 jobs per full VRF tree
VRF_PART_SUBTREES = 2**15  # height-10 subtrees (2^25 leaves) per launch, for display GPU watchdogs
VRF_PART_NODES = max(1, VRF_PART_SUBTREES >> VRF_REDUCE_LEVELS)  # level-14 nodes covered by one subtree launch
CUDA_BLOCK = 128
OPENCL_LOCAL = 64
ADRS_CHAIN, ADRS_WOTS_PK, ADRS_TREE, ADRS_KEYS = 0, 1, 2, 9
XMSS_CHAINS = 80
XMSS_FRAME = b'\x00\x12leanXMSS:160-v1' + bytes(3)  # 0 | length | the context every message is signed in


class GpuError(Exception):
    pass


def adrs(kind: int, keypair: int = 0, word2: int = 0, word3: int = 0) -> bytes:
    return bytes(9) + bytes([kind]) + b''.join(w.to_bytes(4, 'big') for w in (keypair, word2, word3))


def xmss_param(xmss_seed: bytes, b: int = LEANXMSS_TREE_HEIGHT) -> bytes:
    '''
    The public parameter P of the leanXMSS key of `xmss_seed` over leaves 0 to 2^b - 1: it depends on `b`.
    '''
    prefix = b'leanXMSS' + bytes(8) + (2**b - 1).to_bytes(4, 'big')
    return hashlib.shake_256(prefix + adrs(ADRS_KEYS) + xmss_seed).digest(LEANXMSS_NODE_SIZE)


def kernel_key(param: bytes, xmss_seed: bytes) -> bytes:
    # The kernel's 7 little-endian lanes: P in lanes 0 to 2, the seed in lanes 3 to 6
    return param + bytes(4) + xmss_seed


def vrf_pre(vrf_seed: bytes) -> bytes:
    '''
    The 56-byte pre-padded input block of batch 0 for the VRF kernel: "VRF_SECRET" | vrf_seed | le64(0) | 0x1f as
    7 little-endian u64 lanes.
    '''
    if len(vrf_seed) != 32:
        raise ValueError(f'`len(vrf_seed)` should be 32. Got {len(vrf_seed)}.')
    return b'VRF_SECRET' + vrf_seed + bytes(8) + b'\x1f' + bytes(5)


def _layout(count: int) -> list[int]:
    '''
    Node offsets of the levels 0 to 10 of a job of `count` nodes in one buffer: its leaves first.
    '''
    offsets = [0]
    for level in range(1, CACHE_LEVEL + 1):
        offsets.append(offsets[-1] + (count << (CACHE_LEVEL - level + 1)))
    return offsets


def _vrf_layout(count: int) -> list[int]:
    '''
    Node offsets of levels VRF_SUBTREE_HEIGHT to VRF_NODE_LEVEL of a job of `count` VRF nodes in one buffer.
    '''
    offsets = [0]
    for step in range(1, VRF_REDUCE_LEVELS + 1):
        offsets.append(offsets[-1] + (count << (VRF_REDUCE_LEVELS - step + 1)))
    return offsets


def _validate_vrf_args(pre: bytes, first: int, count: int) -> None:
    '''
    Validate direct calls to a device's vrf_nodes() before touching fixed-size native buffers.
    '''
    if not isinstance(pre, (bytes, bytearray)) or len(pre) != 8 * 7:
        got = len(pre) if isinstance(pre, (bytes, bytearray)) else type(pre)
        raise ValueError(f'`pre` must be 56 bytes, got {got}.')
    if isinstance(first, bool) or not isinstance(first, int) or isinstance(count, bool) or not isinstance(count, int):
        raise ValueError('`first` and `count` must be integers.')
    if count <= 0 or first < 0 or first + count > VRF_LAYER_NODES:
        raise ValueError(f'VRF node range [{first}, {first + count}) is outside [0, {VRF_LAYER_NODES}).')


def _squeeze(x: int) -> int:
    x &= 0x55555555
    x = (x | (x >> 1)) & 0x33333333
    x = (x | (x >> 2)) & 0x0F0F0F0F
    x = (x | (x >> 4)) & 0x00FF00FF
    x = (x | (x >> 8)) & 0x0000FFFF
    return x


_SPREAD16: tuple[int, ...] | None = None


def _spread16() -> tuple[int, ...]:
    global _SPREAD16
    if _SPREAD16 is None:
        byte_spread = tuple(sum(((b >> i) & 1) << (2 * i) for i in range(8)) for b in range(256))
        _SPREAD16 = tuple((byte_spread[x >> 8] << 16) | byte_spread[x & 0xFF] for x in range(65536))
    return _SPREAD16


def _metal_interleave(data: bytes) -> bytes:
    '''
    Split each little-endian u64 lane of `data` into the (even, odd) u32 pair vrf.metal reads.
    '''
    words: list[int] = []
    for (lane,) in struct.iter_unpack('<Q', data):
        lo, hi = lane & 0xFFFFFFFF, lane >> 32
        words.append(_squeeze(lo) | (_squeeze(hi) << 16))
        words.append(_squeeze(lo >> 1) | (_squeeze(hi >> 1) << 16))
    return struct.pack(f'<{len(words)}I', *words)


def _metal_deinterleave(data: bytes) -> bytes:
    '''
    Join each (even, odd) u32 pair written by vrf.metal back into a little-endian u64 lane.
    '''
    sp = _spread16()
    lanes = [
        (sp[e0] | (sp[o0] << 1)) | ((sp[e1] | (sp[o1] << 1)) << 32)
        for e0, e1, o0, o1 in struct.iter_unpack('<HHHH', data)
    ]
    return struct.pack(f'<{len(lanes)}Q', *lanes)


def _library(names: list[str]) -> Any:
    loader = ctypes.WinDLL if sys.platform == 'win32' else ctypes.CDLL  # type: ignore[attr-defined]
    errors = []
    for name in names:
        try:
            return loader(name)
        except OSError as e:
            errors.append(str(e))
    raise GpuError('; '.join(errors))


def _lock(name: str, waiting: Callable[[str], None]) -> int:
    '''
    The descriptor of a lock file of GPU `name`, held until it is closed. Waits for another process that holds it,
    calling `waiting` with `name` first.
    '''
    # shortcut: the lock is per user, so two users of one machine share a GPU; a lock in a shared place if that matters
    user = f'-{os.getuid()}' if hasattr(os, 'getuid') else ''
    path = os.path.join(tempfile.gettempdir(), f'ethstaker-deposit-gpu-{name.replace(":", "-")}{user}.lock')
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        if sys.platform == 'win32':
            import msvcrt
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    waiting(name)
                    waiting = _ignore
                    time.sleep(1)
        else:
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                waiting(name)
                fcntl.flock(fd, fcntl.LOCK_EX)
    except BaseException:
        os.close(fd)
        raise
    return fd  # closing it releases the lock


def _ignore(name: str) -> None:
    pass


class _Locked:
    lock_fd: int | None = None

    def release_lock(self) -> None:
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None


def _cuda_library() -> Any:
    lib = _library(['nvcuda.dll'] if sys.platform == 'win32' else ['libcuda.so.1', 'libcuda.so'])
    lib.cuLaunchKernel.argtypes = [ctypes.c_void_p] + [ctypes.c_uint] * 7 + [ctypes.c_void_p] * 3
    lib.cuMemcpyHtoD_v2.argtypes = [ctypes.c_uint64, ctypes.c_void_p, ctypes.c_size_t]
    lib.cuMemcpyDtoH_v2.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_size_t]
    lib.cuMemAlloc_v2.argtypes = [ctypes.POINTER(ctypes.c_uint64), ctypes.c_size_t]
    lib.cuMemFree_v2.argtypes = [ctypes.c_uint64]
    lib.cuModuleGetFunction.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_char_p]
    lib.cuModuleLoadData.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    lib.cuDevicePrimaryCtxRetain.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_int]
    lib.cuCtxSetCurrent.argtypes = lib.cuModuleUnload.argtypes = [ctypes.c_void_p]
    rc = lib.cuInit(0)
    if rc != 0:
        raise GpuError(f'cuInit: CUDA error {rc}')
    return lib


class CudaDevice(_Locked):
    '''
    An NVIDIA GPU, through the driver API: no CUDA toolkit. Use from one thread at a time.
    '''
    KIND = 'cuda'

    @staticmethod
    def count() -> int:
        count = ctypes.c_int()
        if _cuda_library().cuDeviceGetCount(ctypes.byref(count)) != 0:
            raise GpuError('cuDeviceGetCount failed')
        return count.value

    def __init__(self, ordinal: int = 0):
        self._lib = lib = _cuda_library()
        self._device = ctypes.c_int()
        self._context = ctypes.c_void_p()
        self._module = ctypes.c_void_p()
        self._leaves, self._reduce = ctypes.c_void_p(), ctypes.c_void_p()
        self._vrf_subtree, self._vrf_reduce = ctypes.c_void_p(), ctypes.c_void_p()
        self._key = ctypes.c_uint64()
        self._nodes, self._size = ctypes.c_uint64(), 0
        self._check(lib.cuDeviceGet(ctypes.byref(self._device), ordinal), 'cuDeviceGet')
        name = ctypes.create_string_buffer(256)
        self._check(lib.cuDeviceGetName(name, 256, self._device), 'cuDeviceGetName')
        self.name = f'cuda:{ordinal} ({name.value.decode()})'
        self._check(lib.cuDevicePrimaryCtxRetain(ctypes.byref(self._context), self._device),
                    'cuDevicePrimaryCtxRetain')
        try:
            self._check(lib.cuCtxSetCurrent(self._context), 'cuCtxSetCurrent')
            with open(resource_path(os.path.join(KERNEL_DIR, 'fatbin', 'vrf.fatbin.gz')), 'rb') as f:
                self._image = ctypes.create_string_buffer(gzip.decompress(f.read()))
            self._check(lib.cuModuleLoadData(ctypes.byref(self._module), self._image),
                        'cuModuleLoadData (the NVIDIA driver may be too old)')
            self._check(lib.cuModuleGetFunction(ctypes.byref(self._leaves), self._module, b'xmss_leaves'),
                        'xmss_leaves')
            self._check(lib.cuModuleGetFunction(ctypes.byref(self._reduce), self._module, b'xmss_reduce'),
                        'xmss_reduce')
            self._check(lib.cuModuleGetFunction(ctypes.byref(self._vrf_subtree), self._module, b'subtree'), 'subtree')
            self._check(lib.cuModuleGetFunction(ctypes.byref(self._vrf_reduce), self._module, b'reduce'), 'reduce')
            self._key = self._alloc(8 * 7)
        except BaseException:
            self.close()
            raise

    def _check(self, rc: int, what: str) -> None:
        if rc != 0:
            name = ctypes.c_char_p()
            self._lib.cuGetErrorName(rc, ctypes.byref(name))
            raise GpuError(f'{what}: {(name.value or b"CUDA error").decode()} ({rc})')

    def _alloc(self, size: int) -> ctypes.c_uint64:
        pointer = ctypes.c_uint64()
        self._check(self._lib.cuMemAlloc_v2(ctypes.byref(pointer), size), 'cuMemAlloc')
        return pointer

    def _launch(self, function: ctypes.c_void_p, threads: int, *args: Any) -> None:
        params = (ctypes.c_void_p * len(args))(*[ctypes.cast(ctypes.pointer(a), ctypes.c_void_p) for a in args])
        self._check(self._lib.cuLaunchKernel(function, -(-threads // CUDA_BLOCK), 1, 1, CUDA_BLOCK, 1, 1, 0, None,
                                             params, None), 'cuLaunchKernel')

    def nodes(self, key: bytes, first: int, count: int) -> bytes:
        '''
        Nodes `first` to `first + count - 1` of level 10 of the tree of kernel key `key`, NODE_BUFFER_SIZE bytes each.
        '''
        lib, offsets = self._lib, _layout(count)
        self._check(lib.cuCtxSetCurrent(self._context), 'cuCtxSetCurrent')  # the context is current per thread
        size = (offsets[-1] + count) * NODE_BUFFER_SIZE
        if size > self._size:
            if self._size:
                self._check(lib.cuMemFree_v2(self._nodes), 'cuMemFree')
                self._size = 0
            self._nodes, self._size = self._alloc(size), size
        self._check(lib.cuMemcpyHtoD_v2(self._key, key, len(key)), 'cuMemcpyHtoD')
        first_leaf, leaves = first << CACHE_LEVEL, count << CACHE_LEVEL
        for base in range(0, leaves, PART_LEAVES):
            part = min(PART_LEAVES, leaves - base)
            self._launch(self._leaves, part, self._key, self._nodes, ctypes.c_uint32(first_leaf),
                         ctypes.c_uint32(base), ctypes.c_uint32(part))
            self._check(lib.cuCtxSynchronize(), 'xmss_leaves')
        for level in range(1, CACHE_LEVEL + 1):
            pairs = leaves >> level
            self._launch(self._reduce, pairs, self._key,
                         ctypes.c_uint64(self._nodes.value + offsets[level - 1] * NODE_BUFFER_SIZE),
                         ctypes.c_uint64(self._nodes.value + offsets[level] * NODE_BUFFER_SIZE),
                         ctypes.c_uint32(level), ctypes.c_uint32(first_leaf >> level), ctypes.c_uint32(pairs))
        self._check(lib.cuCtxSynchronize(), 'xmss_reduce')
        out = ctypes.create_string_buffer(count * NODE_BUFFER_SIZE)
        self._check(lib.cuMemcpyDtoH_v2(out, self._nodes.value + offsets[-1] * NODE_BUFFER_SIZE, len(out)),
                    'cuMemcpyDtoH')
        return out.raw

    def vrf_nodes(self, pre: bytes, first: int, count: int) -> bytes:
        '''
        Nodes `first` to `first + count - 1` of level VRF_NODE_LEVEL of the VRF tree of `pre`, VRF_NODE_SIZE bytes
        each.
        '''
        _validate_vrf_args(pre, first, count)
        lib, offsets = self._lib, _vrf_layout(count)
        self._check(lib.cuCtxSetCurrent(self._context), 'cuCtxSetCurrent')  # the context is current per thread
        size = (offsets[-1] + count) * VRF_NODE_SIZE
        if size > self._size:
            if self._size:
                self._check(lib.cuMemFree_v2(self._nodes), 'cuMemFree')
                self._size = 0
            self._nodes, self._size = self._alloc(size), size
        self._check(lib.cuMemcpyHtoD_v2(self._key, pre, len(pre)), 'cuMemcpyHtoD')
        first_subtree, subtrees = first << VRF_REDUCE_LEVELS, count << VRF_REDUCE_LEVELS
        for base in range(0, subtrees, VRF_PART_SUBTREES):
            part = min(VRF_PART_SUBTREES, subtrees - base)
            self._launch(self._vrf_subtree, part, self._key, self._nodes, ctypes.c_uint32(first_subtree),
                         ctypes.c_uint32(base), ctypes.c_uint32(part), ctypes.c_uint32(VRF_SUBTREE_HEIGHT))
            self._check(lib.cuCtxSynchronize(), 'subtree')
        for step in range(1, VRF_REDUCE_LEVELS + 1):
            pairs = subtrees >> step
            self._launch(self._vrf_reduce, pairs,
                         ctypes.c_uint64(self._nodes.value + offsets[step - 1] * VRF_NODE_SIZE),
                         ctypes.c_uint64(self._nodes.value + offsets[step] * VRF_NODE_SIZE),
                         ctypes.c_uint32(pairs))
        self._check(lib.cuCtxSynchronize(), 'reduce')
        out = ctypes.create_string_buffer(count * VRF_NODE_SIZE)
        self._check(lib.cuMemcpyDtoH_v2(out, self._nodes.value + offsets[-1] * VRF_NODE_SIZE, len(out)),
                    'cuMemcpyDtoH')
        return out.raw

    def close(self) -> None:
        try:
            if self._context.value:
                self._lib.cuCtxSetCurrent(self._context)
                if self._size:
                    self._lib.cuMemFree_v2(self._nodes)
                    self._size = 0
                if self._key.value:
                    self._lib.cuMemFree_v2(self._key)
                    self._key = ctypes.c_uint64()
                if self._module.value:
                    self._lib.cuModuleUnload(self._module)
                    self._module = ctypes.c_void_p()
                self._lib.cuDevicePrimaryCtxRelease_v2(self._device)
                self._context = ctypes.c_void_p()
        finally:
            self.release_lock()


def _opencl_library() -> Any:
    found = ctypes.util.find_library('OpenCL')
    lib = _library(['OpenCL.dll'] if sys.platform == 'win32' else ['libOpenCL.so.1'] + ([found] if found else []))
    for function in ('clCreateContext', 'clCreateCommandQueue', 'clCreateProgramWithSource', 'clCreateKernel',
                     'clCreateBuffer'):
        getattr(lib, function).restype = ctypes.c_void_p
    p, u, err_p = ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_int32)
    lib.clGetPlatformIDs.argtypes = [u, p, ctypes.POINTER(u)]
    lib.clGetDeviceIDs.argtypes = [p, ctypes.c_uint64, u, p, ctypes.POINTER(u)]
    lib.clGetDeviceInfo.argtypes = [p, u, ctypes.c_size_t, p, p]
    lib.clCreateContext.argtypes = [p, u, p, p, p, err_p]
    lib.clCreateCommandQueue.argtypes = [p, p, ctypes.c_uint64, err_p]
    lib.clCreateProgramWithSource.argtypes = [p, u, ctypes.POINTER(ctypes.c_char_p),
                                              ctypes.POINTER(ctypes.c_size_t), err_p]
    lib.clBuildProgram.argtypes = [p, u, p, ctypes.c_char_p, p, p]
    lib.clGetProgramBuildInfo.argtypes = [p, p, u, ctypes.c_size_t, p, p]
    lib.clCreateKernel.argtypes = [p, ctypes.c_char_p, err_p]
    for function in ('clFinish', 'clReleaseKernel', 'clReleaseProgram', 'clReleaseCommandQueue',
                     'clReleaseContext'):
        getattr(lib, function).argtypes = [p]
    lib.clSetKernelArg.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
    lib.clEnqueueNDRangeKernel.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
                                           ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
                                           ctypes.c_void_p]
    lib.clEnqueueWriteBuffer.argtypes = lib.clEnqueueReadBuffer.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_void_p,
        ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    lib.clCreateBuffer.argtypes = [ctypes.c_void_p, ctypes.c_uint64, ctypes.c_size_t, ctypes.c_void_p,
                                   ctypes.POINTER(ctypes.c_int32)]
    lib.clReleaseMemObject.argtypes = [ctypes.c_void_p]
    return lib


def _opencl_devices(lib: Any, device_type: int) -> list[ctypes.c_void_p]:
    '''
    The devices of `device_type` of the first OpenCL platform that has one: another platform may have the same GPUs.
    '''
    count = ctypes.c_uint()
    if lib.clGetPlatformIDs(0, None, ctypes.byref(count)) != 0 or not count.value:
        raise GpuError('no OpenCL platform')
    platforms = (ctypes.c_void_p * count.value)()
    lib.clGetPlatformIDs(count, platforms, None)
    for platform in platforms:
        found = ctypes.c_uint()
        if lib.clGetDeviceIDs(ctypes.c_void_p(platform), ctypes.c_uint64(device_type), 0, None,
                              ctypes.byref(found)) == 0 and found.value:
            devices = (ctypes.c_void_p * found.value)()
            lib.clGetDeviceIDs(ctypes.c_void_p(platform), ctypes.c_uint64(device_type), found, devices, None)
            return [ctypes.c_void_p(device) for device in devices]
    raise GpuError('no OpenCL GPU')


class OpenClDevice(_Locked):
    '''
    An OpenCL GPU, its program compiled from the kernel sources by its driver. Use from one thread at a time.
    '''
    KIND = 'opencl'
    DEVICE_TYPE_GPU = 1 << 2
    DEVICE_NAME = 0x102B
    PROGRAM_BUILD_LOG = 0x1183
    MEM_READ_WRITE = 1

    @staticmethod
    def count(device_type: int = DEVICE_TYPE_GPU) -> int:
        return len(_opencl_devices(_opencl_library(), device_type))

    def __init__(self, index: int = 0, device_type: int = DEVICE_TYPE_GPU):
        self._lib = lib = _opencl_library()
        self._context: Any = None
        self._queue: Any = None
        self._program = ctypes.c_void_p()
        self._leaves = ctypes.c_void_p()
        self._reduce = ctypes.c_void_p()
        self._vrf_subtree = ctypes.c_void_p()
        self._vrf_reduce = ctypes.c_void_p()
        self._key = ctypes.c_void_p()
        self._nodes, self._size = ctypes.c_void_p(), 0
        self._device = _opencl_devices(lib, device_type)[index]
        name = ctypes.create_string_buffer(256)
        self._check(lib.clGetDeviceInfo(self._device, self.DEVICE_NAME, 256, name, None), 'clGetDeviceInfo')
        self.name = f'opencl:{index} ({name.value.decode(errors="replace").strip()})'
        try:
            err = ctypes.c_int32()
            self._context = lib.clCreateContext(None, 1, ctypes.byref(self._device), None, None, ctypes.byref(err))
            self._check(err.value, 'clCreateContext')
            self._queue = lib.clCreateCommandQueue(ctypes.c_void_p(self._context), self._device, ctypes.c_uint64(0),
                                                   ctypes.byref(err))
            self._check(err.value, 'clCreateCommandQueue')
            sources = []
            for name_ in ('platform.h', 'vrf.h', 'xmss.h', 'vrf.cl'):
                with open(resource_path(os.path.join(KERNEL_DIR, name_)), 'rb') as f:
                    sources.append(f.read())
            strings = (ctypes.c_char_p * len(sources))(*sources)
            lengths = (ctypes.c_size_t * len(sources))(*map(len, sources))
            program = lib.clCreateProgramWithSource(ctypes.c_void_p(self._context), len(sources), strings, lengths,
                                                    ctypes.byref(err))
            self._check(err.value, 'clCreateProgramWithSource')
            self._program = ctypes.c_void_p(program)
            if lib.clBuildProgram(self._program, 1, ctypes.byref(self._device), b'-cl-std=CL1.2', None, None) != 0:
                log = ctypes.create_string_buffer(65536)
                lib.clGetProgramBuildInfo(self._program, self._device, self.PROGRAM_BUILD_LOG, len(log), log, None)
                raise GpuError(f'the OpenCL driver does not build the kernel: {log.value.decode(errors="replace")}')
            self._leaves = self._kernel(b'xmss_leaves')
            self._reduce = self._kernel(b'xmss_reduce')
            self._vrf_subtree = self._kernel(b'subtree')
            self._vrf_reduce = self._kernel(b'reduce')
            self._key = self._buffer(8 * 7)
        except BaseException:
            self.close()
            raise

    def _check(self, rc: int, what: str) -> None:
        if rc != 0:
            raise GpuError(f'{what}: OpenCL error {rc}')

    def _kernel(self, name: bytes) -> ctypes.c_void_p:
        err = ctypes.c_int32()
        kernel = self._lib.clCreateKernel(self._program, name, ctypes.byref(err))
        self._check(err.value, f'clCreateKernel {name.decode()}')
        return ctypes.c_void_p(kernel)

    def _buffer(self, size: int) -> ctypes.c_void_p:
        err = ctypes.c_int32()
        buffer = self._lib.clCreateBuffer(ctypes.c_void_p(self._context), self.MEM_READ_WRITE, size, None,
                                          ctypes.byref(err))
        self._check(err.value, 'clCreateBuffer')
        return ctypes.c_void_p(buffer)

    def _launch(self, kernel: ctypes.c_void_p, threads: int, *args: Any) -> None:
        for index, arg in enumerate(args):
            self._check(self._lib.clSetKernelArg(kernel, index, ctypes.sizeof(arg), ctypes.byref(arg)),
                        'clSetKernelArg')
        local = ctypes.c_size_t(OPENCL_LOCAL)
        total = ctypes.c_size_t(-(-threads // OPENCL_LOCAL) * OPENCL_LOCAL)
        self._check(self._lib.clEnqueueNDRangeKernel(ctypes.c_void_p(self._queue), kernel, 1, None,
                                                     ctypes.byref(total), ctypes.byref(local), 0, None, None),
                    'clEnqueueNDRangeKernel')

    def nodes(self, key: bytes, first: int, count: int) -> bytes:
        '''
        Nodes `first` to `first + count - 1` of level 10 of the tree of kernel key `key`, NODE_BUFFER_SIZE bytes each.
        '''
        lib, queue, offsets = self._lib, ctypes.c_void_p(self._queue), _layout(count)
        size = (offsets[-1] + count) * NODE_BUFFER_SIZE
        if size > self._size:
            if self._size:
                lib.clReleaseMemObject(self._nodes)
                self._size = 0
            self._nodes, self._size = self._buffer(size), size
        self._check(lib.clEnqueueWriteBuffer(queue, self._key, 1, 0, len(key), key, 0, None, None),
                    'clEnqueueWriteBuffer')
        first_leaf, leaves = first << CACHE_LEVEL, count << CACHE_LEVEL
        for base in range(0, leaves, PART_LEAVES):
            part = min(PART_LEAVES, leaves - base)
            self._launch(self._leaves, part, self._key, self._nodes, ctypes.c_uint32(first_leaf),
                         ctypes.c_uint32(base), ctypes.c_uint32(part))
            self._check(lib.clFinish(queue), 'xmss_leaves')
        for level in range(1, CACHE_LEVEL + 1):
            pairs = leaves >> level
            self._launch(self._reduce, pairs, self._key, self._nodes, ctypes.c_uint32(offsets[level - 1]),
                         ctypes.c_uint32(offsets[level]), ctypes.c_uint32(level), ctypes.c_uint32(first_leaf >> level),
                         ctypes.c_uint32(pairs))
        out = ctypes.create_string_buffer(count * NODE_BUFFER_SIZE)
        self._check(lib.clEnqueueReadBuffer(queue, self._nodes, 1, offsets[-1] * NODE_BUFFER_SIZE, len(out), out, 0,
                                            None, None), 'clEnqueueReadBuffer')
        return out.raw

    def vrf_nodes(self, pre: bytes, first: int, count: int) -> bytes:
        '''
        Nodes `first` to `first + count - 1` of level VRF_NODE_LEVEL of the VRF tree of `pre`, VRF_NODE_SIZE bytes
        each.
        '''
        _validate_vrf_args(pre, first, count)
        lib, queue, offsets = self._lib, ctypes.c_void_p(self._queue), _vrf_layout(count)
        size = (offsets[-1] + count) * VRF_NODE_SIZE
        if size > self._size:
            if self._size:
                lib.clReleaseMemObject(self._nodes)
                self._size = 0
            self._nodes, self._size = self._buffer(size), size
        self._check(lib.clEnqueueWriteBuffer(queue, self._key, 1, 0, len(pre), pre, 0, None, None),
                    'clEnqueueWriteBuffer')
        first_subtree, subtrees = first << VRF_REDUCE_LEVELS, count << VRF_REDUCE_LEVELS
        for base in range(0, subtrees, VRF_PART_SUBTREES):
            part = min(VRF_PART_SUBTREES, subtrees - base)
            self._launch(self._vrf_subtree, part, self._key, self._nodes, ctypes.c_uint32(first_subtree),
                         ctypes.c_uint32(base), ctypes.c_uint32(part), ctypes.c_uint32(VRF_SUBTREE_HEIGHT))
            self._check(lib.clFinish(queue), 'subtree')
        for step in range(1, VRF_REDUCE_LEVELS + 1):
            pairs = subtrees >> step
            self._launch(self._vrf_reduce, pairs, self._nodes, ctypes.c_uint32(offsets[step - 1]),
                         ctypes.c_uint32(offsets[step]), ctypes.c_uint32(pairs))
        out = ctypes.create_string_buffer(count * VRF_NODE_SIZE)
        self._check(lib.clEnqueueReadBuffer(queue, self._nodes, 1, offsets[-1] * VRF_NODE_SIZE, len(out), out, 0,
                                            None, None), 'clEnqueueReadBuffer')
        return out.raw

    def close(self) -> None:
        lib = self._lib
        try:
            if self._size:
                lib.clReleaseMemObject(self._nodes)
                self._nodes, self._size = ctypes.c_void_p(), 0
            if self._key.value:
                lib.clReleaseMemObject(self._key)
                self._key = ctypes.c_void_p()
            for attr in ('_leaves', '_reduce', '_vrf_subtree', '_vrf_reduce'):
                kernel = getattr(self, attr)
                if kernel.value:
                    lib.clReleaseKernel(kernel)
                    setattr(self, attr, ctypes.c_void_p())
            if self._program.value:
                lib.clReleaseProgram(self._program)
                self._program = ctypes.c_void_p()
            if self._queue:
                lib.clReleaseCommandQueue(ctypes.c_void_p(self._queue))
                self._queue = None
            if self._context:
                lib.clReleaseContext(ctypes.c_void_p(self._context))
                self._context = None
        finally:
            self.release_lock()


class MTLSize(ctypes.Structure):
    _fields_ = [('width', ctypes.c_size_t), ('height', ctypes.c_size_t), ('depth', ctypes.c_size_t)]


class MetalDevice(_Locked):
    '''
    The Mac's GPU through Metal, called through the Objective-C runtime, its library compiled from the shader sources.
    Use from one thread at a time.
    '''
    KIND = 'metal'
    STORAGE_MODE_SHARED = 0
    MAX_GROUP = 256
    COMMAND_BUFFER_STATUS_COMPLETED = 4

    @staticmethod
    def count() -> int:
        # shortcut: the system's default GPU only, as Macs since Apple silicon have one; MTLCopyAllDevices for Intel
        # Macs with several
        return 1

    def __init__(self, index: int = 0) -> None:
        self._device: Any = None
        self._leaves: Any = None
        self._reduce: Any = None
        self._vrf_subtree: Any = None
        self._vrf_reduce: Any = None
        self._queue: Any = None
        self._key: Any = None
        self._nodes: Any = None
        self._size = 0
        framework = '/System/Library/Frameworks/{0}.framework/{0}'
        _library([framework.format('Foundation')])
        _library([framework.format('CoreGraphics')])  # without it, a process that is not an app may get no device
        metal = _library([framework.format('Metal')])
        self._objc = objc = _library(['/usr/lib/libobjc.A.dylib'])
        objc.objc_getClass.restype = objc.sel_registerName.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = objc.sel_registerName.argtypes = [ctypes.c_char_p]
        objc.objc_autoreleasePoolPush.restype = ctypes.c_void_p
        objc.objc_autoreleasePoolPop.argtypes = [ctypes.c_void_p]
        send_address = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        if send_address is None:
            raise GpuError('the Objective-C runtime has no objc_msgSend')
        self._send_address: int = send_address
        self._prototypes: dict[tuple[Any, ...], Any] = {}
        metal.MTLCreateSystemDefaultDevice.restype = ctypes.c_void_p
        pool = objc.objc_autoreleasePoolPush()
        try:
            self._device = metal.MTLCreateSystemDefaultDevice()
            if not self._device:
                raise GpuError('no Metal device')
            self.name = f'metal:{index} ({self._string(self._send(self._device, "name"))})'
            sources = []
            for name in ('metal/vrf.metal', 'metal/xmss_prelude.metal', 'xmss.h', 'metal/xmss_entry.metal'):
                with open(resource_path(os.path.join(KERNEL_DIR, *name.split('/'))), encoding='utf-8') as f:
                    sources.append(f.read())
            # SUBH is the compile-time subtree height of vrf.metal's subtree kernel
            source = self._send(self._class('NSString'), 'stringWithUTF8String:',
                                (f'#define SUBH {VRF_SUBTREE_HEIGHT}\n' + ''.join(sources)).encode(),
                                argtypes=[ctypes.c_char_p])
            error = ctypes.c_void_p()
            library = self._send(self._device, 'newLibraryWithSource:options:error:', source, None,
                                 ctypes.byref(error), argtypes=[ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p])
            if not library:
                raise GpuError(f'Metal does not build the kernel: {self._error(error)}')
            try:
                self._leaves = self._pipeline(library, 'xmss_leaves')
                self._reduce = self._pipeline(library, 'xmss_reduce')
                self._vrf_subtree = self._pipeline(library, 'subtree')
                self._vrf_reduce = self._pipeline(library, 'reduce')
            finally:
                self._release(library)
            self._queue = self._send(self._device, 'newCommandQueue')
            if not self._queue:
                raise GpuError(f'{self.name}: Metal could not create a command queue')
            self._key = self._buffer(8 * 7)
        except BaseException:
            self.close()
            raise
        finally:
            objc.objc_autoreleasePoolPop(pool)

    def _send(self, receiver: Any, selector: str, *args: Any, argtypes: list[Any] | None = None,
              restype: Any = ctypes.c_void_p) -> Any:
        # objc_msgSend must be called through the method's own prototype: it is not variadic on arm64
        signature = (restype, *(argtypes or []))
        prototype = self._prototypes.get(signature)
        if prototype is None:
            prototype = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *(argtypes or []))(
                self._send_address)
            self._prototypes[signature] = prototype
        return prototype(receiver, self._objc.sel_registerName(selector.encode()), *args)

    def _class(self, name: str) -> Any:
        return self._objc.objc_getClass(name.encode())

    def _string(self, string: Any) -> str:
        return (self._send(string, 'UTF8String', restype=ctypes.c_char_p) or b'').decode(errors='replace')

    def _error(self, error: ctypes.c_void_p) -> str:
        return self._string(self._send(error, 'localizedDescription')) if error.value else 'unknown error'

    def _release(self, instance: Any) -> None:
        self._send(instance, 'release', restype=None)

    def _pipeline(self, library: Any, name: str) -> Any:
        function_name = self._send(self._class('NSString'), 'stringWithUTF8String:', name.encode(),
                                   argtypes=[ctypes.c_char_p])
        function = self._send(library, 'newFunctionWithName:', function_name, argtypes=[ctypes.c_void_p])
        if not function:
            raise GpuError(f'the Metal library has no {name}')
        error = ctypes.c_void_p()
        pipeline = self._send(self._device, 'newComputePipelineStateWithFunction:error:', function,
                              ctypes.byref(error), argtypes=[ctypes.c_void_p, ctypes.c_void_p])
        self._release(function)
        if not pipeline:
            raise GpuError(f'Metal does not build {name}: {self._error(error)}')
        return pipeline

    def _buffer(self, size: int) -> Any:
        buffer = self._send(self._device, 'newBufferWithLength:options:', size, self.STORAGE_MODE_SHARED,
                            argtypes=[ctypes.c_size_t, ctypes.c_size_t])
        if not buffer:
            raise GpuError(f'Metal could not allocate {size >> 20} MiB')
        return buffer

    def _command_buffer(self) -> Any:
        commands = self._send(self._queue, 'commandBuffer')
        if not commands:
            raise GpuError(f'{self.name}: Metal could not create a command buffer')
        return commands

    def _encode(self, commands: Any, pipeline: Any, threads: int, buffers: list[tuple[Any, int]],
                values: list[int]) -> None:
        encoder = self._send(commands, 'computeCommandEncoder')
        if not encoder:
            raise GpuError(f'{self.name}: Metal could not create a compute command encoder')
        self._send(encoder, 'setComputePipelineState:', pipeline, argtypes=[ctypes.c_void_p], restype=None)
        for index, (buffer, offset) in enumerate(buffers):
            self._send(encoder, 'setBuffer:offset:atIndex:', buffer, offset, index,
                       argtypes=[ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t], restype=None)
        for index, value in enumerate(values, len(buffers)):
            self._send(encoder, 'setBytes:length:atIndex:', ctypes.byref(ctypes.c_uint32(value)), 4, index,
                       argtypes=[ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t], restype=None)
        group = min(self.MAX_GROUP, self._send(pipeline, 'maxTotalThreadsPerThreadgroup', restype=ctypes.c_size_t),
                    threads)
        self._send(encoder, 'dispatchThreads:threadsPerThreadgroup:', MTLSize(threads, 1, 1), MTLSize(group, 1, 1),
                   argtypes=[MTLSize, MTLSize], restype=None)
        self._send(encoder, 'endEncoding', restype=None)

    def _run_commands(self, commands: Any) -> None:
        self._send(commands, 'commit', restype=None)
        self._send(commands, 'waitUntilCompleted', restype=None)
        error = ctypes.c_void_p(self._send(commands, 'error'))
        if error.value:
            raise GpuError(f'{self.name}: {self._error(error)}')
        status = self._send(commands, 'status', restype=ctypes.c_ulong)
        if status != self.COMMAND_BUFFER_STATUS_COMPLETED:
            raise GpuError(f'{self.name}: Metal command buffer did not complete (status {status})')

    def nodes(self, key: bytes, first: int, count: int) -> bytes:
        '''
        Nodes `first` to `first + count - 1` of level 10 of the tree of kernel key `key`, NODE_BUFFER_SIZE bytes each.
        '''
        offsets = _layout(count)
        size = (offsets[-1] + count) * NODE_BUFFER_SIZE
        pool = self._objc.objc_autoreleasePoolPush()
        try:
            if size > self._size:
                if self._nodes:
                    self._release(self._nodes)
                    self._nodes, self._size = None, 0
                self._nodes, self._size = self._buffer(size), size
            ctypes.memmove(self._send(self._key, 'contents'), key, len(key))
            first_leaf, leaves = first << CACHE_LEVEL, count << CACHE_LEVEL
            for base in range(0, leaves, PART_LEAVES):
                # A command buffer each: the watchdog times the whole buffer, not each dispatch in it
                commands = self._command_buffer()
                self._encode(commands, self._leaves, min(PART_LEAVES, leaves - base),
                             [(self._key, 0), (self._nodes, 0)], [base, first_leaf])
                self._run_commands(commands)
            commands = self._command_buffer()
            for level in range(1, CACHE_LEVEL + 1):
                self._encode(commands, self._reduce, leaves >> level,
                             [(self._key, 0), (self._nodes, offsets[level - 1] * NODE_BUFFER_SIZE),
                              (self._nodes, offsets[level] * NODE_BUFFER_SIZE)], [level, first_leaf >> level])
            self._run_commands(commands)
            contents = self._send(self._nodes, 'contents')
            return ctypes.string_at(contents + offsets[-1] * NODE_BUFFER_SIZE, count * NODE_BUFFER_SIZE)
        finally:
            self._objc.objc_autoreleasePoolPop(pool)

    def vrf_nodes(self, pre: bytes, first: int, count: int) -> bytes:
        '''
        Nodes `first` to `first + count - 1` of level VRF_NODE_LEVEL of the VRF tree of `pre`, VRF_NODE_SIZE bytes
        each. vrf.metal works on bit-interleaved (even, odd) u32 words, so `pre` and the output are converted here.
        '''
        _validate_vrf_args(pre, first, count)
        offsets = _vrf_layout(count)
        size = (offsets[-1] + count) * VRF_NODE_SIZE
        pool = self._objc.objc_autoreleasePoolPush()
        try:
            if size > self._size:
                if self._nodes:
                    self._release(self._nodes)
                    self._nodes, self._size = None, 0
                self._nodes, self._size = self._buffer(size), size
            interleaved = _metal_interleave(pre)
            ctypes.memmove(self._send(self._key, 'contents'), interleaved, len(interleaved))
            first_subtree, subtrees = first << VRF_REDUCE_LEVELS, count << VRF_REDUCE_LEVELS
            for base in range(0, subtrees, VRF_PART_SUBTREES):
                commands = self._command_buffer()
                self._encode(commands, self._vrf_subtree, min(VRF_PART_SUBTREES, subtrees - base),
                             [(self._key, 0), (self._nodes, 0)], [base, first_subtree])
                self._run_commands(commands)
            commands = self._command_buffer()
            for step in range(1, VRF_REDUCE_LEVELS + 1):
                self._encode(commands, self._vrf_reduce, subtrees >> step,
                             [(self._nodes, offsets[step - 1] * VRF_NODE_SIZE),
                              (self._nodes, offsets[step] * VRF_NODE_SIZE)], [])
            self._run_commands(commands)
            contents = self._send(self._nodes, 'contents')
            raw = ctypes.string_at(contents + offsets[-1] * VRF_NODE_SIZE, count * VRF_NODE_SIZE)
            return _metal_deinterleave(raw)
        finally:
            self._objc.objc_autoreleasePoolPop(pool)

    def close(self) -> None:
        try:
            for attr in ('_nodes', '_key', '_queue', '_leaves', '_reduce', '_vrf_subtree', '_vrf_reduce', '_device'):
                instance = getattr(self, attr, None)
                if instance:
                    self._release(instance)
                    setattr(self, attr, None)
            self._size = 0
        finally:
            self.release_lock()


Device = CudaDevice | MetalDevice | OpenClDevice


def close_devices(devices: list[Any]) -> None:
    '''
    Closes every GPU in `devices`, continuing if one raises, then re-raises the first error.
    '''
    first_error: BaseException | None = None
    for device in devices:
        try:
            device.close()
        except BaseException as e:
            if first_error is None:
                first_error = e
    if first_error is not None:
        raise first_error


def open_devices(limit: int, waiting: Callable[[str], None]) -> list[Device]:
    '''
    Up to `limit` GPUs: the NVIDIA GPUs through CUDA, on a Mac its GPU through Metal, else the OpenCL GPUs. Each is
    locked for this process, which waits for another process that uses it, calling `waiting` with its name first. A
    GPU that does not open is left out. Raise GpuError, with why each backend failed, if none opens.
    '''
    errors = []
    backends: tuple[type[Device], ...] = (
        (MetalDevice, OpenClDevice) if sys.platform == 'darwin' else (CudaDevice, OpenClDevice))
    for backend in backends:
        devices: list[Device] = []
        try:
            for index in range(min(backend.count(), limit)):
                fd = _lock(f'{backend.KIND}:{index}', waiting)
                try:
                    device = backend(index)
                except BaseException:
                    os.close(fd)
                    raise
                device.lock_fd = fd
                devices.append(device)
        except (GpuError, OSError, AttributeError) as e:  # AttributeError: a library without the function
            errors.append(f'{backend.__name__}: {e}')
        except BaseException:
            close_devices(devices)
            raise
        if devices:
            return devices
    raise GpuError('No usable GPU. ' + ' | '.join(errors))


def gpu_keys_seconds(key_seconds: list[float], num_keys: int) -> float:
    '''
    The seconds `num_keys` keys take on GPUs that take `key_seconds` each for a key, each GPU taking the next key when
    it is done with one.
    '''
    done = [0.0] * len(key_seconds)
    for _ in range(num_keys):
        gpu = done.index(min(done))
        done[gpu] += key_seconds[gpu]
    return max(done)


def _strip(lanes: bytes) -> bytes:
    return b''.join(lanes[i:i + LEANXMSS_NODE_SIZE] for i in range(0, len(lanes), NODE_BUFFER_SIZE))


def _signed_node(pubkey: bytes, message: bytes, signature: bytes) -> bytes:
    '''
    The node of level CACHE_LEVEL above the leaf `signature` is at, recovered from it as a verifier does.
    '''
    param, leaf = pubkey[:LEANXMSS_NODE_SIZE], int.from_bytes(signature[:4], 'big')
    randomizer, *values = [signature[i:i + LEANXMSS_NODE_SIZE] for i in range(4, len(signature), LEANXMSS_NODE_SIZE)]
    path = values[XMSS_CHAINS:]
    digest = keccak256(randomizer + pubkey + XMSS_FRAME + message + signature[:4])
    ends = b''
    for i, value in enumerate(values[:XMSS_CHAINS]):
        for position in range(digest[i // 4] >> (6 - 2 * (i % 4)) & 3, 3):
            value = keccak256(param + adrs(ADRS_CHAIN, leaf, i, position) + value)[:LEANXMSS_NODE_SIZE]
        ends += value
    node = keccak256(param + adrs(ADRS_WOTS_PK, leaf) + ends)[:LEANXMSS_NODE_SIZE]
    for level, sibling in enumerate(path[:CACHE_LEVEL]):
        pair = sibling + node if leaf >> level & 1 else node + sibling
        node = keccak256(param + adrs(ADRS_TREE, 0, level + 1, leaf >> level + 1) + pair)[:LEANXMSS_NODE_SIZE]
    return node


class _ThrowawayKey:
    '''
    A full leanXMSS key of a random seed, used for nothing else, whose nodes the library hashes at any index of level
    10. The library only builds keys pruned to the first leaves, and must not sign with a key being built, whose leaves
    would then be used. So it loads this one from a made-up tree cache, all zeros: a signature holds nothing of the
    cache below level 10, only what the library hashes from the seed.
    '''
    def __init__(self) -> None:
        from eth_xmss_vrf import XmssSecretKey  # not available on every platform

        seed, cache = secrets.token_bytes(32), bytes(LAYER_NODES * LEANXMSS_NODE_SIZE)
        param = xmss_param(seed)
        self.kernel_key = kernel_key(param, seed)
        self._pubkey = param + tree_root(param, cache)
        self._key = XmssSecretKey.from_cache_bytes(seed, self._pubkey, _FULL_KEY_LEAVES + cache)
        self._nodes: dict[int, bytes] = {}
        self._lock = threading.Lock()

    def node(self, index: int) -> bytes:
        with self._lock:  # each leaf signs once: a node is kept for the next key or GPU
            if index not in self._nodes:
                message = bytes(40)
                self._nodes[index] = _signed_node(self._pubkey, message, self._key.sign(message, index << CACHE_LEVEL))
            return self._nodes[index]


@functools.cache
def _throwaway_key() -> _ThrowawayKey:
    return _ThrowawayKey()  # its root takes the CPU many seconds: once per run


def _cross_check(device: Device, key: bytes, first: int, nodes: bytes) -> None:
    '''
    Check three nodes of the job of nodes `first` on, the first, the last and one the nodes pick, as eth2-val-tools
    does, but against eth-xmss-vrf, which cannot hash one node of the key being built. So the device hashes each node
    again on its own, which must give the job's node, and hashes the node at the same index of a throwaway key, which
    must give eth-xmss-vrf's.
    '''
    throwaway = _throwaway_key()
    count = len(nodes) // LEANXMSS_NODE_SIZE
    middle = count // 2 * LEANXMSS_NODE_SIZE
    for i in sorted({0, count - 1, int.from_bytes(nodes[middle:middle + 8], 'little') % count}):
        index, node = first + i, nodes[i * LEANXMSS_NODE_SIZE:(i + 1) * LEANXMSS_NODE_SIZE]
        if _strip(device.nodes(key, index, 1)) != node:
            raise GpuError(f'{device.name} hashed node {index} of level {CACHE_LEVEL} differently alone than in a job')
        if _strip(device.nodes(throwaway.kernel_key, index, 1)) != throwaway.node(index):
            raise GpuError(f'{device.name} and eth-xmss-vrf hash node {index} of level {CACHE_LEVEL} of a throwaway '
                           'key differently')


def _parents(param: bytes, height: int, level: list[bytes]) -> list[bytes]:
    return [keccak256(param + adrs(ADRS_TREE, 0, height, j) + level[2 * j] + level[2 * j + 1])[:LEANXMSS_NODE_SIZE]
            for j in range(len(level) // 2)]


def tree_root(param: bytes, nodes: bytes) -> bytes:
    '''
    The root of the tree above the 2^22 nodes of level 10, hashed on the CPU. The library checks it: see
    leanxmss_key_gpu.
    '''
    level = [nodes[i:i + LEANXMSS_NODE_SIZE] for i in range(0, len(nodes), LEANXMSS_NODE_SIZE)]
    for height in range(CACHE_LEVEL + 1, LEANXMSS_TREE_HEIGHT + 1):
        level = _parents(param, height, level)
    return level[0]


def leanxmss_key_gpu_seconds(device: Device) -> float:
    '''
    The seconds a full key takes on `device`, from one of the 1024 jobs of a key timed with its cross-check, and the
    parents of its nodes hashed on the CPU as the levels above are.
    '''
    xmss_seed = bytes(32)
    param = xmss_param(xmss_seed)
    key = kernel_key(param, xmss_seed)
    device.nodes(key, 0, 1)  # the first launch loads the kernel
    _throwaway_key()  # built once, not for each job
    start = time.perf_counter()
    nodes = _strip(device.nodes(key, 0, JOB_NODES))
    _cross_check(device, key, 0, nodes)
    job_seconds = time.perf_counter() - start
    start = time.perf_counter()
    _parents(param, CACHE_LEVEL + 1,
             [nodes[i:i + LEANXMSS_NODE_SIZE] for i in range(0, len(nodes), LEANXMSS_NODE_SIZE)])
    parent_seconds = (time.perf_counter() - start) / (JOB_NODES // 2)
    return job_seconds * (LAYER_NODES // JOB_NODES) + parent_seconds * LAYER_NODES


def leanxmss_key_gpu(account_seed: bytes, device: Device,
                     progress: Callable[[int], None] | None = None) -> tuple[bytes, bytes]:
    '''
    The leanXMSS public key of an ERC-8517 account seed and its ERC-8519 tree cache, as leanxmss_key gives them, with
    the 2^22 nodes of the cache hashed on `device`, which takes minutes. Each job is cross-checked against eth-xmss-vrf
    (_cross_check); at the end the library loads the key from the cache, which checks that the nodes give the root of
    the public key. `progress` is called with the number of nodes after each job.
    '''
    from eth_xmss_vrf import XmssSecretKey  # not available on every platform

    xmss_seed = derive_xmss_seed(account_seed)
    param = xmss_param(xmss_seed)
    key = kernel_key(param, xmss_seed)
    nodes = bytearray()
    for first in range(0, LAYER_NODES, JOB_NODES):
        job = _strip(device.nodes(key, first, JOB_NODES))
        _cross_check(device, key, first, job)
        nodes += job
        if progress is not None:
            progress(JOB_NODES)
    pubkey = param + tree_root(param, bytes(nodes))
    library_cache = _FULL_KEY_LEAVES + bytes(nodes)
    try:
        XmssSecretKey.from_cache_bytes(xmss_seed, pubkey, library_cache)
    except ValueError as e:
        raise GpuError(f'eth-xmss-vrf refuses the key hashed on {device.name}: {e}') from e
    return pubkey, tree_cache_from_library(library_cache)


def _vrf_parents(level: list[bytes]) -> list[bytes]:
    return [hashlib.shake_256(level[2 * j] + level[2 * j + 1]).digest(VRF_NODE_SIZE)
            for j in range(len(level) // 2)]


def _library_vrf_node(vrf_seed: bytes, index: int) -> bytes:
    '''
    Node `index` of level VRF_NODE_LEVEL of the VRF tree of `vrf_seed`, built by eth-xmss-vrf on the CPU from the key
    pruned to that node's leaves. Unlike leanXMSS, VRF hashes carry no range-dependent public parameter, so a pruned
    key's subtree root equals the full tree's node directly.
    '''
    from eth_xmss_vrf import VrfSecretKey  # not available on every platform

    low, high = index << VRF_NODE_LEVEL, ((index + 1) << VRF_NODE_LEVEL) - 1
    cache = bytes(VrfSecretKey.from_seed(vrf_seed, low, high).cache_to_bytes())[len(_FULL_KEY_LEAVES):]
    level = [cache[i:i + VRF_NODE_SIZE] for i in range(0, len(cache), VRF_NODE_SIZE)]
    while len(level) > 1:
        level = _vrf_parents(level)
    return level[0]


def _vrf_cross_check(device: Device, vrf_seed: bytes, pre: bytes, first: int, nodes: bytes,
                     expected_count: int | None = None) -> None:
    '''
    Check VRF nodes of the job of nodes `first` on: the first, the last, and one output-selected node from every
    dispatched part (VRF_PART_NODES each). Each sampled node is hashed again on its own by `device` and compared
    against eth-xmss-vrf on the CPU.
    '''
    if not nodes or len(nodes) % VRF_NODE_SIZE != 0:
        raise GpuError(f'{device.name} returned {len(nodes)} VRF bytes, not a positive multiple of {VRF_NODE_SIZE}')
    count = len(nodes) // VRF_NODE_SIZE
    if expected_count is not None and count != expected_count:
        raise GpuError(f'{device.name} returned {count} VRF nodes for a job of {expected_count}')
    indices = {0, count - 1}
    for start in range(0, count, VRF_PART_NODES):
        end = min(start + VRF_PART_NODES, count)
        span = end - start
        middle = (start + span // 2) * VRF_NODE_SIZE
        indices.add(start + int.from_bytes(nodes[middle:middle + 8], 'little') % span)
    for i in sorted(indices):
        index, node = first + i, nodes[i * VRF_NODE_SIZE:(i + 1) * VRF_NODE_SIZE]
        if device.vrf_nodes(pre, index, 1) != node:
            raise GpuError(f'{device.name} hashed VRF node {index} of level {VRF_NODE_LEVEL} differently alone than in '
                           'a job')
        if _library_vrf_node(vrf_seed, index) != node:
            raise GpuError(f'{device.name} and eth-xmss-vrf hash VRF node {index} of level {VRF_NODE_LEVEL} '
                           'differently')


def _vrf_job(device: Device, vrf_seed: bytes, pre: bytes, first: int) -> bytes:
    '''
    The VRF nodes of the job of nodes `first` on, hashed twice by `device`: a random fault in any node makes the two
    differ. A fault that repeats is left to the eth-xmss-vrf samples (_vrf_cross_check).
    '''
    nodes = device.vrf_nodes(pre, first, VRF_JOB_NODES)
    _vrf_cross_check(device, vrf_seed, pre, first, nodes, VRF_JOB_NODES)
    if device.vrf_nodes(pre, first, VRF_JOB_NODES) != nodes:
        raise GpuError(f'{device.name} hashed the VRF job of nodes {first} on differently the second time')
    return nodes


def _vrf_root_and_cache(nodes: bytes) -> tuple[bytes, bytes]:
    if len(nodes) != VRF_LAYER_NODES * VRF_NODE_SIZE:
        raise GpuError(f'expected {VRF_LAYER_NODES} VRF level-{VRF_NODE_LEVEL} nodes, got {len(nodes)} bytes')
    level = [nodes[i:i + VRF_NODE_SIZE] for i in range(0, len(nodes), VRF_NODE_SIZE)]
    cache_nodes = b''
    for height in range(VRF_NODE_LEVEL + 1, LEANXMSS_TREE_HEIGHT + 1):
        level = _vrf_parents(level)
        if height == VRF_CACHE_LEVEL:
            cache_nodes = b''.join(level)
    return level[0], cache_nodes


def vrf_tree_root(nodes: bytes) -> bytes:
    '''
    The root of the VRF tree above the 2^18 nodes of level 14, hashed on the CPU. The library checks it: see
    vrf_root_gpu.
    '''
    return _vrf_root_and_cache(nodes)[0]


def vrf_root_gpu_seconds(device: Device) -> float:
    '''
    The seconds a full VRF tree takes on `device`, from one of the 16 jobs of a tree timed with its checks (_vrf_job),
    and the parents of its nodes hashed on the CPU as the levels above are.
    '''
    vrf_seed = bytes(32)
    pre = vrf_pre(vrf_seed)
    device.vrf_nodes(pre, 0, 1)  # the first launch loads the kernel
    start = time.perf_counter()
    nodes = _vrf_job(device, vrf_seed, pre, 0)
    job_seconds = time.perf_counter() - start
    start = time.perf_counter()
    _vrf_parents([nodes[i:i + VRF_NODE_SIZE] for i in range(0, len(nodes), VRF_NODE_SIZE)])
    parent_seconds = (time.perf_counter() - start) / (VRF_JOB_NODES // 2)
    return job_seconds * (VRF_LAYER_NODES // VRF_JOB_NODES) + parent_seconds * VRF_LAYER_NODES


def vrf_root_gpu(account_seed: bytes, device: Device,
                 progress: Callable[[int], None] | None = None) -> bytes:
    '''
    The 40-byte VRF root of an ERC-8517 account seed, as vrf_root gives it, with the 2^18 nodes of level 14 hashed on
    `device`. Each job is hashed twice, and every dispatched part of it is sampled and cross-checked against the library
    (_vrf_job); at the end the library loads the VRF key from its level-16 cache, checking the root and cache boundary
    nodes against the seed.
    `progress` is called with the number of nodes as jobs complete, holding the final increment until verification ends.
    '''
    from eth_xmss_vrf import VrfSecretKey  # not available on every platform

    vrf_seed = derive_vrf_seed(account_seed)
    pre = vrf_pre(vrf_seed)
    nodes = bytearray()
    last_first = VRF_LAYER_NODES - VRF_JOB_NODES
    for first in range(0, VRF_LAYER_NODES, VRF_JOB_NODES):
        nodes += _vrf_job(device, vrf_seed, pre, first)
        if progress is not None:
            progress(0 if first == last_first else VRF_JOB_NODES)
    root, cache_nodes = _vrf_root_and_cache(bytes(nodes))
    library_cache = _FULL_KEY_LEAVES + cache_nodes
    try:
        VrfSecretKey.from_cache_bytes(vrf_seed, root, library_cache)
    except ValueError as e:
        raise GpuError(f'eth-xmss-vrf refuses the VRF tree hashed on {device.name}: {e}') from e
    if progress is not None:
        progress(VRF_JOB_NODES)
    return root
