import contextlib
import json
import os
import secrets
import sys
import tempfile
from collections.abc import Generator
from typing import Any

from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.settings import BaseChainSetting

# EIP-8559: the EIP-3076 interchange format with used leanXMSS leaves
# Ref: https://github.com/ethereum/EIPs/pull/12926
INTERCHANGE_FORMAT_VERSION = '6'

# Proofs of possession are signed in leaves 0 to 2^20 - 1, the OCCASIONAL range that the proposed ERC "leanXMSS Leaf
# Management", not yet numbered, reserves for occasional signers such as this tool
# Ref: https://github.com/ethereum/ERCs/pull/2401
POP_LEAF_REGION = 2**20


def signing_protection_path(keystore_path: str) -> str:
    '''
    The EIP-8559 file of the keystore at `keystore_path`: next to it, with its derivation path and timestamp.
    '''
    folder, name = os.path.split(keystore_path)
    return os.path.join(folder, 'signing_protection-' + name.removeprefix('keystore-'))


def require_genesis_validators_root(chain_setting: BaseChainSetting) -> bytes:
    if chain_setting.GENESIS_VALIDATORS_ROOT is None:
        raise ValidationError("leanXMSS keys need the chain's genesis validators root for their EIP-8559 signing "
                              "protection file: add genesis_validator_root to --devnet_chain_setting.")
    return chain_setting.GENESIS_VALIDATORS_ROOT


def _write(path: str, interchange: dict[str, Any]) -> None:
    # A partial write could lose used leaves. Owner read and write: the file is updated, unlike a keystore. The
    # temporary name is random and created exclusively, so a link planted beside the file cannot redirect the write
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + '.', suffix='.tmp',
                               dir=os.path.dirname(path) or os.curdir)
    try:
        with open(fd, 'w', encoding='utf-8') as f:
            json.dump(interchange, f, indent=2)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


@contextlib.contextmanager
def _locked(path: str) -> Generator[None]:
    '''
    Holds an exclusive lock for the EIP-8559 file at `path`, waiting for any other process that holds it.
    '''
    # A sibling file, never removed: _write replaces the file itself, and a lock on a replaced file excludes no one
    fd = os.open(path + '.lock', os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    try:
        if sys.platform == 'win32':
            import msvcrt
            try:
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)  # retries for about 10 seconds
            except OSError as e:
                raise ValidationError(f"Another process is using {path}: {e}") from e
            try:
                yield
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield  # closing the file releases the lock
    finally:
        os.close(fd)


def create_signing_protection(path: str, genesis_validators_root: bytes, pubkey: bytes) -> None:
    '''
    Write the EIP-8559 file of a key that has not signed: it has no used leaves.
    '''
    _write(path, {
        'metadata': {
            'interchange_format_version': INTERCHANGE_FORMAT_VERSION,
            'genesis_validators_root': '0x' + genesis_validators_root.hex(),
        },
        'data': [{'pubkey': '0x' + pubkey.hex(), 'used_leaf_ranges': [], 'signed_blocks': [],
                  'signed_attestations': []}],
    })


def use_pop_leaf(path: str, genesis_validators_root: bytes, pubkey: bytes, last_leaf: int) -> int:
    '''
    Record and return the leaf at which to sign an EIP-8483 proof of possession, in the EIP-8559 file at `path`. The
    leaf is drawn by a cryptographically secure random number generator, uniformly among the leaves of the reserved
    region, leaves 0 to 2^20 - 1, or all leaves of a smaller, pruned key, that the file does not record as used: a used
    leaf is never signed at again. The file is created if missing; its other records are kept. Call it before signing
    at that leaf. Another process calling it for the same file waits, so that no two get the same leaf.
    '''
    with _locked(path):
        return _use_pop_leaf(path, genesis_validators_root, pubkey, last_leaf)


def _use_pop_leaf(path: str, genesis_validators_root: bytes, pubkey: bytes, last_leaf: int) -> int:
    if not os.path.exists(path):
        create_signing_protection(path, genesis_validators_root, pubkey)
    try:
        with open(path, encoding='utf-8') as f:
            interchange = json.load(f)
        metadata = interchange['metadata']
        items = [item for item in interchange['data'] if bytes.fromhex(item['pubkey'][2:]) == pubkey]
        valid = (metadata['interchange_format_version'] == INTERCHANGE_FORMAT_VERSION
                 and bytes.fromhex(metadata['genesis_validators_root'][2:]) == genesis_validators_root
                 and len(items) > 0)
        used = [(int(leaf_range['first']), int(leaf_range['last']))
                for item in items for leaf_range in item['used_leaf_ranges']]
    except (OSError, KeyError, TypeError, ValueError) as e:
        raise ValidationError(f"{path} is not a valid EIP-8559 signing protection file: {e}") from e
    if not valid:
        raise ValidationError(f"{path} is not the EIP-8559 signing protection file of this key on this chain.")
    region = min(POP_LEAF_REGION, last_leaf + 1)
    is_used = bytearray(region)
    for first, last in used:
        first, last = max(first, 0), min(last, region - 1)
        if first <= last:
            is_used[first:last + 1] = b'\x01' * (last + 1 - first)
    if is_used.count(0) == 0:
        raise ValidationError(f"No unused leaf left in {path}: the key's leaves 0 to {region - 1} are used.")
    # Redrawing until a leaf is unused keeps the draw uniform among the unused leaves
    leaf = secrets.randbelow(region)
    while is_used[leaf]:
        leaf = secrets.randbelow(region)
    items[0]['used_leaf_ranges'].append({'first': str(leaf), 'last': str(leaf)})
    _write(path, interchange)
    return leaf
