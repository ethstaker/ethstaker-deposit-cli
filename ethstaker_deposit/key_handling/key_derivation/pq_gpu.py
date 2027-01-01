"""
Full leanXMSS keys and validator VRF trees built on a GPU by eth-xmss-vrf-gpu, which picks one GPU and uses it through
Vulkan, Metal or DirectX 12. It checks three nodes of each tree against the CPU.

Only for worker processes: a GPU driver can crash or hang, and its threads make a process unsafe to fork.
"""
import functools
import os
import time
from collections.abc import Callable
from typing import Any

from ethstaker_deposit.exceptions import ValidationError

OnProgress = Callable[[int, int], None]


class GpuError(ValidationError):
    ...


@functools.cache  # opening it compiles the kernels: once per process
def _gpu() -> Any:
    try:
        from eth_xmss_vrf_gpu import EthXmssVrfGpuError, GpuKeygen  # not available on every platform
    except ImportError as e:
        raise GpuError(str(e)) from e
    stderr = os.dup(2)
    with open(os.devnull, 'w') as devnull:
        os.dup2(devnull.fileno(), 2)  # drivers for GPUs this computer does not have complain there
    try:
        return GpuKeygen()
    except EthXmssVrfGpuError as e:
        raise GpuError(str(e)) from e
    finally:
        os.dup2(stderr, 2)
        os.close(stderr)


def gpu_name() -> str:
    """
    The name of the GPU, opening it. Raises GpuError if there is none, or only one emulated by the CPU.
    """
    return str(_gpu().adapter_name)


def _build(keygen: Callable[..., tuple[bytes, bytes]], *args: Any,
           on_progress: OnProgress | None) -> tuple[bytes, bytes]:
    from eth_xmss_vrf_gpu import EthXmssVrfGpuError

    try:
        return keygen(*args, on_progress=on_progress)
    except EthXmssVrfGpuError as e:
        raise GpuError(str(e)) from e


def xmss_keygen(xmss_seed: bytes, b: int, on_progress: OnProgress | None = None) -> tuple[bytes, bytes]:
    """
    The public key and eth-xmss-vrf tree cache of the leanXMSS key of `xmss_seed` with 2**b leaves.
    """
    return _build(_gpu().xmss_keygen, xmss_seed, b, on_progress=on_progress)


def vrf_keygen(vrf_seed: bytes, last: int, on_progress: OnProgress | None = None) -> tuple[bytes, bytes]:
    """
    The root and eth-xmss-vrf tree cache of the VRF tree of `vrf_seed` over leaves 0 to `last`.
    """
    return _build(_gpu().vrf_keygen, vrf_seed, 0, last, on_progress=on_progress)


def leanxmss_key_gpu_seconds() -> float:
    """
    The seconds a full leanXMSS key takes on the GPU, from pruned ones of 2**22 and 2**24 of its 2**32 leaves. Its
    VRF tree, about 1% more, is within the error of this.
    """
    def seconds(b: int) -> float:
        start = time.perf_counter()
        xmss_keygen(bytes(32), b)
        return time.perf_counter() - start

    xmss_keygen(bytes(32), 13)  # the first build compiles the kernel for the GPU. The CPU builds smaller keys
    small = seconds(22)
    if small > 20:  # a slow GPU: the check on the CPU, 1 to 2 seconds for a key of any size, matters little
        return small * 2**10
    # The faster of two each: a short pause in one of them would count hundreds of times
    small, large = min(small, seconds(22)), min(seconds(24), seconds(24))
    if large <= small:
        return large * 2**8
    return (large - small) * 2**10 / 3  # 3 * 2**22 leaves more, without the time of that check
