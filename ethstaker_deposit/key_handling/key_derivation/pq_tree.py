"""
ERC-8517 post-quantum seed derivation: SLIP-0010-style hardened HMAC-SHA512 nodes.

Ref: https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8517.md
"""
import hashlib
import importlib.util
import hmac
from collections.abc import Callable
from typing import Any

from ethstaker_deposit.key_handling.key_derivation.pq_gpu import vrf_keygen, xmss_keygen

MASTER_KEY_DOMAIN = b'Ethereum PQ seed'
HARDENED_OFFSET = 2**31


def derive_master_node(seed: bytes) -> tuple[bytes, bytes]:
    if not 16 <= len(seed) <= 64:
        raise ValueError(f"`len(seed)` should be between 16 and 64. Got {len(seed)}.")
    i = hmac.new(MASTER_KEY_DOMAIN, seed, hashlib.sha512).digest()
    return i[:32], i[32:]


def derive_child_node(key: bytes, chain_code: bytes, index: int) -> tuple[bytes, bytes]:
    if not 0 <= index < HARDENED_OFFSET:
        raise ValueError(f"`index` should be greater than or equal to 0 and less than 2**31. Got {index}.")
    data = b'\x00' + key + (index + HARDENED_OFFSET).to_bytes(4, 'big')
    i = hmac.new(chain_code, data, hashlib.sha512).digest()
    return i[:32], i[32:]


def derive_xmss_seed(account_seed: bytes) -> bytes:
    # HKDF-Expand(account_seed, "leanXMSS key", 32) with SHA-256 is a single HMAC block
    return hmac.new(account_seed, b'leanXMSS key' + b'\x01', hashlib.sha256).digest()


def derive_vrf_seed(account_seed: bytes) -> bytes:
    if len(account_seed) != 32:
        raise ValueError(f"`len(account_seed)` should be 32. Got {len(account_seed)}.")
    # HKDF-Expand(account_seed, "VRF key", 32) with SHA-256 is a single HMAC block
    return hmac.new(account_seed, b'VRF key' + b'\x01', hashlib.sha256).digest()


def leanxmss_available() -> bool:
    return importlib.util.find_spec('eth_xmss_vrf') is not None


# ERC-8519 tree cache of a full tree: version | level L | first and last leaf index | the 2**(32 - L) nodes of level L.
# From the leaf indices on, it is the library's own tree cache
TREE_CACHE_VERSION = 1
LEANXMSS_TREE_HEIGHT = 32
LEANXMSS_MIN_PRUNED_B = 16
LEANXMSS_NODE_SIZE = 20
VRF_NODE_SIZE = 40
# Level 13 of a leanXMSS tree: the largest cache that eth-xmss-vrf loads
TREE_CACHE_MAX_SIZE = 10 + LEANXMSS_NODE_SIZE * 2**19
_FULL_TREE_LEAVES = (0).to_bytes(4, 'little') + (2**32 - 1).to_bytes(4, 'little')


def pruned_b(devnet_leaves: int) -> int:
    """
    The library's `log_lifetime` of a leanXMSS key pruned to `devnet_leaves` leaves, 0 to 2**b - 1. Raise ValueError
    unless they are a power of two from 2**16 to 2**32: eth-xmss-vrf prunes to powers of two only, and ERC-8570 leaves
    a validator client no leaves in a key of 2**15 or fewer.
    """
    b = devnet_leaves.bit_length() - 1
    if not LEANXMSS_MIN_PRUNED_B <= b <= LEANXMSS_TREE_HEIGHT or devnet_leaves != 1 << b:
        raise ValueError(
            f"The number of leanXMSS leaves must be a power of two from 2^16 to 2^32. Got {devnet_leaves}.")
    return b


def leanxmss_key(account_seed: bytes, devnet_leaves: int | None = None,
                 max_threads: int | None = None,
                 on_progress: Callable[[int, int], None] | None = None,
                 use_gpu: bool = False) -> tuple[bytes, bytes | None]:
    """
    Return the leanXMSS public key of an ERC-8517 account seed and its ERC-8519 tree cache. The full key hashes all
    2**32 one-time keys, which takes hours. With `devnet_leaves`, see pruned_b, the key is pruned to leaves 0 to
    `devnet_leaves - 1` and builds in seconds, but its public key is not the full key's, and it gets no tree cache.
    Uses every CPU, or up to `max_threads` threads, or for a
    full key the GPU with `use_gpu`.
    Calls `on_progress` with the work done and the total, up to about 16 times a second.
    """
    from eth_xmss_vrf import XmssSecretKey  # not available on every platform

    xmss_seed = derive_xmss_seed(account_seed)
    if devnet_leaves is not None:
        return XmssSecretKey.from_seed(xmss_seed, pruned_b(devnet_leaves), threads=max_threads,
                                       on_progress=on_progress).public_key, None
    if use_gpu:
        pubkey, cache = xmss_keygen(xmss_seed, LEANXMSS_TREE_HEIGHT, on_progress)
        return pubkey, tree_cache_from_library(cache, LEANXMSS_NODE_SIZE)
    key = XmssSecretKey.from_seed(xmss_seed, LEANXMSS_TREE_HEIGHT, threads=max_threads, on_progress=on_progress)
    return key.public_key, tree_cache_from_library(key.cache_to_bytes(), LEANXMSS_NODE_SIZE)


def vrf_tree(account_seed: bytes, devnet_leaves: int | None = None, max_threads: int | None = None,
             on_progress: Callable[[int, int], None] | None = None,
             use_gpu: bool = False) -> tuple[bytes, bytes | None]:
    """
    The root of the VRF tree of an ERC-8517 account seed and its ERC-8519 tree cache. The full tree covers all 2**32
    leaves, which takes minutes; with `devnet_leaves`, it is pruned to leaves 0 to `devnet_leaves - 1`, as the leanXMSS
    key is, and gets no tree cache. Uses every CPU, or up to `max_threads` threads, or the GPU, and calls `on_progress`,
    as leanxmss_key does.
    """
    from eth_xmss_vrf import VrfSecretKey  # not available on every platform

    vrf_seed = derive_vrf_seed(account_seed)
    last = (2**32 if devnet_leaves is None else devnet_leaves) - 1
    if use_gpu and devnet_leaves is None:
        root, cache = vrf_keygen(vrf_seed, last, on_progress)
        return root, tree_cache_from_library(cache, VRF_NODE_SIZE)
    key = VrfSecretKey.from_seed(vrf_seed, 0, last, threads=max_threads, on_progress=on_progress)
    return key.public_key, (
        tree_cache_from_library(key.cache_to_bytes(), VRF_NODE_SIZE) if devnet_leaves is None else None)


def tree_cache_from_library(library_cache: bytes, node_size: int) -> bytes:
    """
    The ERC-8519 tree cache of a full tree's eth-xmss-vrf tree cache: version and level before it.
    """
    count = (len(library_cache) - len(_FULL_TREE_LEAVES)) // node_size
    level = LEANXMSS_TREE_HEIGHT - (count.bit_length() - 1)
    cache = bytes([TREE_CACHE_VERSION, level]) + library_cache
    tree_cache_to_library(cache, node_size)
    return cache


def read_tree_cache(path: str) -> bytes:
    """
    The tree cache file at `path`. Of a file that is too large, reads only as much as tree_cache_to_library needs to
    refuse it, so that it cannot fill the memory.
    """
    with open(path, 'rb') as f:
        return f.read(TREE_CACHE_MAX_SIZE + 1)


def tree_cache_to_library(cache: bytes, node_size: int) -> bytes:
    """
    The eth-xmss-vrf tree cache of a full tree's ERC-8519 tree cache, refusing a version it does not know, the leaves of
    a pruned tree, or a length that does not match its level, as ERC-8519 requires.
    """
    if (cache[:1] != bytes([TREE_CACHE_VERSION]) or cache[2:10] != _FULL_TREE_LEAVES or cache[1] > LEANXMSS_TREE_HEIGHT
            or len(cache) != 10 + node_size * 2**(LEANXMSS_TREE_HEIGHT - cache[1])):
        raise ValueError("Not the ERC-8519 tree cache of a full leanXMSS key or VRF tree")
    return cache[2:]


def leanxmss_key_from_cache(account_seed: bytes, pubkey: bytes, cache: bytes) -> Any:
    """
    The full leanXMSS signing key of `account_seed`, loaded from `cache`. Raise ValueError unless `cache` is an
    ERC-8519 tree cache whose nodes give the root of `pubkey`, the public key of that key. Takes seconds, where
    rebuilding the key takes hours. eth-xmss-vrf only loads level 13, the level it writes, and refuses any
    other. `pubkey` must be authentic, as a keystore's checksum makes it: the check does not tie the root to the seed.
    """
    from eth_xmss_vrf import XmssSecretKey  # not available on every platform

    return XmssSecretKey.from_cache_bytes(
        derive_xmss_seed(account_seed), pubkey, tree_cache_to_library(cache, LEANXMSS_NODE_SIZE))


def check_vrf_cache(account_seed: bytes, root: bytes, cache: bytes) -> None:
    """
    Raise ValueError unless `cache` is an ERC-8519 tree cache of a full VRF tree whose nodes give `root`. eth-xmss-vrf
    only loads level 16, the level it writes. `root` must be authentic, as `pubkey` in leanxmss_key_from_cache.
    """
    from eth_xmss_vrf import VrfSecretKey  # not available on every platform

    VrfSecretKey.from_cache_bytes(derive_vrf_seed(account_seed), root, tree_cache_to_library(cache, VRF_NODE_SIZE))
