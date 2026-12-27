"""
ERC-8517 post-quantum seed derivation: SLIP-0010-style hardened HMAC-SHA512 nodes.

Ref: https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8517.md
"""
import hashlib
import importlib.util
import hmac
import platform
import sys
from typing import Any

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
    return importlib.util.find_spec('py_lean_pq') is not None


def leanxmss_cpu_supported(cpuinfo_path: str = '/proc/cpuinfo') -> bool:
    # py-lean-pq's x86_64 wheels need AVX2 and PCLMULQDQ; its other wheels need neither
    if platform.machine().lower() not in ('x86_64', 'amd64'):
        return True
    if sys.platform == 'win32':
        import ctypes
        # PF_AVX2_INSTRUCTIONS_AVAILABLE; Windows cannot report PCLMULQDQ, which every AVX2 CPU has
        return bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(40))
    try:
        with open(cpuinfo_path, encoding='utf-8') as f:
            flags = next((line.split(':', 1)[1].split() for line in f if line.startswith('flags')), [])
    except OSError:
        return True  # shortcut: no /proc/cpuinfo (e.g. BSD) means we cannot tell, so let py-lean-pq try
    return {'avx2', 'pclmulqdq'} <= set(flags)


# shortcut: py-lean-pq builds a key on one thread; once it can use more, set this, pass it the number of CPUs of each
# build, and scale the estimate of run_key_jobs by the speedup
LEANXMSS_MULTITHREADED = False

# ERC-8519 tree cache: version | level L | the 2**(32 - L) nodes of level L, node 0 first
TREE_CACHE_VERSION = 1
LEANXMSS_TREE_HEIGHT = 32
LEANXMSS_NODE_SIZE = 20
# py-lean-pq's own tree cache starts with the key's first and last leaf index, little endian: all of them for a full key
_FULL_KEY_LEAVES = (0).to_bytes(4, 'little') + (2**32 - 1).to_bytes(4, 'little')


def pruned_b(devnet_leaves: int) -> int:
    """
    leanVM's `b` of a leanXMSS key pruned to `devnet_leaves` leaves, 0 to 2**b - 1. Raise ValueError unless they are a
    power of two, up to 2**32: leanVM prunes to no other number of leaves.
    """
    b = devnet_leaves.bit_length() - 1
    if not 0 <= b <= LEANXMSS_TREE_HEIGHT or devnet_leaves != 1 << b:
        raise ValueError(f"The number of leanXMSS leaves must be a power of two up to 2^32. Got {devnet_leaves}.")
    return b


def leanxmss_key(account_seed: bytes, devnet_leaves: int | None = None) -> tuple[bytes, bytes | None]:
    """
    Return the leanXMSS public key of an ERC-8517 account seed and its ERC-8519 tree cache. The full key hashes all
    2**32 one-time keys, which takes hours. With `devnet_leaves`, a power of two, the key is pruned to leaves 0 to
    `devnet_leaves - 1` and builds in seconds, but its public key is not the full key's, and it has no tree cache: an
    ERC-8519 tree cache holds a whole level of the full tree.
    """
    from py_lean_pq import XmssSecretKey  # not available on every platform

    xmss_seed = derive_xmss_seed(account_seed)
    if devnet_leaves is not None:
        return XmssSecretKey.from_seed_pruned(xmss_seed, pruned_b(devnet_leaves)).public_key, None
    key = XmssSecretKey.from_seed(xmss_seed)
    return key.public_key, tree_cache_from_library(key.cache_to_bytes())


def vrf_root(account_seed: bytes, devnet_leaves: int | None = None) -> bytes:
    """
    The root of the VRF tree of an ERC-8517 account seed. The full tree covers all 2**32 leaves, which takes minutes;
    with `devnet_leaves`, it is pruned to leaves 0 to `devnet_leaves - 1`, as the leanXMSS key is.
    """
    from py_lean_pq import VrfKey  # not available on every platform

    vrf_seed = derive_vrf_seed(account_seed)
    if devnet_leaves is not None:
        return bytes(VrfKey.from_seed_pruned(vrf_seed, 0, devnet_leaves - 1).root())
    return bytes(VrfKey.from_seed(vrf_seed).root())


def tree_cache_from_library(library_cache: bytes) -> bytes:
    """
    The ERC-8519 tree cache of a full key's py-lean-pq tree cache: its leaf indices replaced by version and level.
    """
    nodes = library_cache[len(_FULL_KEY_LEAVES):]
    count = len(nodes) // LEANXMSS_NODE_SIZE
    level = LEANXMSS_TREE_HEIGHT - (count.bit_length() - 1)
    if (library_cache[:len(_FULL_KEY_LEAVES)] != _FULL_KEY_LEAVES or not 0 <= level <= LEANXMSS_TREE_HEIGHT
            or len(nodes) != LEANXMSS_NODE_SIZE * 2**(LEANXMSS_TREE_HEIGHT - level)):
        raise ValueError("Not the tree cache of a full leanXMSS key")
    return bytes([TREE_CACHE_VERSION, level]) + nodes


def tree_cache_to_library(cache: bytes) -> bytes:
    """
    The py-lean-pq tree cache of a full key's ERC-8519 tree cache, refusing a version it does not know or a length
    that does not match its level, as ERC-8519 requires.
    """
    if (len(cache) < 2 or cache[0] != TREE_CACHE_VERSION or cache[1] > LEANXMSS_TREE_HEIGHT
            or len(cache) != 2 + LEANXMSS_NODE_SIZE * 2**(LEANXMSS_TREE_HEIGHT - cache[1])):
        raise ValueError("Not an ERC-8519 leanXMSS tree cache")
    return _FULL_KEY_LEAVES + cache[2:]


def leanxmss_key_from_cache(account_seed: bytes, pubkey: bytes, cache: bytes) -> Any:
    """
    The full leanXMSS signing key of `account_seed`, loaded from `cache`. Raise ValueError unless `cache` is an
    ERC-8519 tree cache whose nodes give the root of `pubkey`, the public key of that key. Takes seconds, where
    rebuilding the key takes hours. py-lean-pq 0.26.0 only loads level 10, the level it writes, and refuses any
    other. `pubkey` must be authentic, as a keystore's checksum makes it: the check does not tie the root to the seed.
    """
    from py_lean_pq import XmssSecretKey  # not available on every platform

    return XmssSecretKey.from_cache_bytes(derive_xmss_seed(account_seed), pubkey, tree_cache_to_library(cache))
