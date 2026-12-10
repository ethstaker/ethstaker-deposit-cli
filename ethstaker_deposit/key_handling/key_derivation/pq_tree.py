"""
ERC-8517 post-quantum seed derivation: SLIP-0010-style hardened HMAC-SHA512 nodes.

Ref: https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8517.md
"""
import hashlib
import importlib.util
import hmac
import platform
import sys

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


def leanxmss_pubkey(account_seed: bytes, devnet_leaves: int | None = None) -> bytes:
    """
    Return the leanXMSS public key of an ERC-8517 account seed. The full key hashes all 2**32 one-time keys, which
    takes hours. With `devnet_leaves`, the key is pruned to leaves 0 to `devnet_leaves - 1` and builds in seconds,
    but its public key is not the specification's.
    """
    from py_lean_pq import XmssSecretKey  # not available on every platform

    xmss_seed = derive_xmss_seed(account_seed)
    if devnet_leaves is None:
        return XmssSecretKey.from_seed(xmss_seed).public_key
    return XmssSecretKey.from_seed_pruned(xmss_seed, 0, devnet_leaves - 1).public_key
