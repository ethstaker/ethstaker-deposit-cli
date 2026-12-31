import contextlib
import errno
import json
import os
import sys
import tempfile
from collections.abc import Generator
from typing import Any

from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.settings import BaseChainSetting
from ethstaker_deposit.utils.crypto import SHA256
from ethstaker_deposit.utils.file_handling import object_without_duplicates

# EIP-8559: the EIP-3076 interchange format with used leanXMSS leaves
# Ref: https://eips.ethereum.org/EIPS/eip-8559
INTERCHANGE_FORMAT_VERSION = '6'

# Proofs of possession are signed in leaves 0 to 2^15 - 2^10 - 1, the OCCASIONAL range that ERC-8570 reserves for
# occasional signers such as this tool. The 2^10 leaves after it are reserved for messages with a leaf of their own,
# such as exits, and those from 2^15 for validator clients
# Ref: https://github.com/ethereum/ERCs/pull/2401
POP_LEAF_REGION = 2**15 - 2**10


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


def _sync_fd(fd: int) -> None:
    if sys.platform == 'darwin':
        import fcntl
        fullfsync = getattr(fcntl, 'F_FULLFSYNC', None)
        if fullfsync is not None:
            try:
                fcntl.fcntl(fd, fullfsync)
                return
            except OSError:
                os.fsync(fd)
                return
    os.fsync(fd)


def _sync_dir(directory: str) -> None:
    o_directory = getattr(os, 'O_DIRECTORY', None)
    if sys.platform == 'win32' or o_directory is None:
        return
    try:
        dir_fd = os.open(directory, os.O_RDONLY | o_directory)
    except OSError as e:
        if e.errno in (errno.EINVAL, errno.EROFS, errno.EPERM, errno.EACCES):
            return
        raise
    try:
        _sync_fd(dir_fd)
    except OSError as e:
        if e.errno not in (errno.EINVAL, errno.EROFS, errno.EPERM, errno.EBADF):
            raise
    finally:
        os.close(dir_fd)


def _write(path: str, interchange: dict[str, Any]) -> None:
    # A partial write could lose used leaves. Owner read and write: the file is updated, unlike a keystore. The
    # temporary name is random and created exclusively, so a link planted beside the file cannot redirect the write
    directory = os.path.dirname(path) or os.curdir
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + '.', suffix='.tmp', dir=directory)
    try:
        with open(fd, 'w', encoding='utf-8') as f:
            json.dump(interchange, f, indent=2)
            f.flush()
            _sync_fd(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    _sync_dir(directory)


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


def use_pop_leaf(path: str, genesis_validators_root: bytes, pubkey: bytes, pop_message: bytes) -> int:
    '''
    Record and return the leaf at which to sign the EIP-8483 proof of possession `pop_message`, in the EIP-8559 file at
    `path`. The leaf is SHA-256(message) modulo the size of the reserved region, leaves 0 to 2^15 - 2^10 - 1: another
    message very likely gets another leaf. A leaf the file records as used is never signed at again: the hash is hashed
    again until it gives an unused one. The file is created if missing; its other records are kept, merged into one
    entry per key. Call it before signing at that leaf. Another process calling it for the same file waits, so that no
    two get the same leaf.
    '''
    path = os.path.realpath(path)  # _write would replace a link, and the file it points to would lack the leaf
    with _locked(path):
        return _use_pop_leaf(path, genesis_validators_root, pubkey, pop_message)


def check_signing_protection(path: str, genesis_validators_root: bytes, pubkey: bytes) -> None:
    '''
    Raises what use_pop_leaf would for the EIP-8559 file at `path`, without using a leaf.
    '''
    _use_pop_leaf(path, genesis_validators_root, pubkey, b'', record=False)


def _decode_0x_hex(value: str) -> bytes:
    if not value.startswith('0x'):
        raise ValueError(f'{value!r} does not start with 0x')
    return bytes.fromhex(value[2:])


def _parse_used_leaf_ranges(leaf_ranges: Any) -> list[tuple[int, int]]:
    # A malformed record must not read as an unused leaf, which would then be signed at again
    if not isinstance(leaf_ranges, list):
        raise ValueError('used_leaf_ranges is not a list')
    used = [(int(leaf_range['first']), int(leaf_range['last'])) for leaf_range in leaf_ranges]
    for first, last in used:
        if not 0 <= first <= last:
            raise ValueError(f'invalid used leaf range {first} to {last}')
    return used


def _merge_leaf_ranges(leaf_ranges: list[tuple[int, int]]) -> list[dict[str, str]]:
    '''
    The same leaves as `used_leaf_ranges`: sorted ranges that neither overlap nor touch.
    '''
    merged: list[tuple[int, int]] = []
    for first, last in sorted(leaf_ranges):
        if merged and first <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        else:
            merged.append((first, last))
    return [{'first': str(first), 'last': str(last)} for first, last in merged]


def _merge_entries(data: Any) -> dict[bytes, dict[str, Any]]:
    '''
    The entries of `data` by public key. Those of the same key are merged into its first one, which has all their used
    leaves, signed blocks and signed attestations.
    '''
    items_by_pubkey: dict[bytes, list[dict[str, Any]]] = {}
    for item in data:
        items_by_pubkey.setdefault(_decode_0x_hex(item['pubkey']), []).append(item)
    for items in items_by_pubkey.values():
        items[0]['used_leaf_ranges'] = _merge_leaf_ranges(
            [leaf_range for item in items for leaf_range in _parse_used_leaf_ranges(item['used_leaf_ranges'])])
        for key in ('signed_blocks', 'signed_attestations'):
            if not all(isinstance(item[key], list) for item in items):
                raise ValueError(f'{key} is not a list')
            # Only exact duplicates: two records of one slot or epoch with different signing roots both matter
            items[0][key] = list({json.dumps(record, sort_keys=True): record
                                  for item in items for record in item[key]}.values())
    return {pubkey: items[0] for pubkey, items in items_by_pubkey.items()}


def _use_pop_leaf(path: str, genesis_validators_root: bytes, pubkey: bytes, pop_message: bytes,
                  record: bool = True) -> int:
    if not os.path.exists(path):
        create_signing_protection(path, genesis_validators_root, pubkey)
    try:
        with open(path, encoding='utf-8') as f:
            interchange = json.load(f, object_pairs_hook=object_without_duplicates)
        metadata = interchange['metadata']
        entries = _merge_entries(interchange['data'])
        valid = (metadata['interchange_format_version'] == INTERCHANGE_FORMAT_VERSION
                 and _decode_0x_hex(metadata['genesis_validators_root']) == genesis_validators_root
                 and pubkey in entries)
    except (OSError, AttributeError, KeyError, OverflowError, RecursionError, TypeError, ValueError) as e:
        raise ValidationError(f"{path} is not a valid EIP-8559 signing protection file: {e}") from e
    if not valid:
        raise ValidationError(f"{path} is not the EIP-8559 signing protection file of this key on this chain.")
    used = _parse_used_leaf_ranges(entries[pubkey]['used_leaf_ranges'])
    used_leaves = {leaf for first, last in used for leaf in range(first, min(last + 1, POP_LEAF_REGION))}
    if len(used_leaves) == POP_LEAF_REGION:
        raise ValidationError(f"No unused leaf left in {path}: the key's leaves 0 to {POP_LEAF_REGION - 1} are used.")
    # Not the next leaf up: with an outdated file, different messages would all get the first one above a used range
    digest = SHA256(pop_message)
    while (leaf := int.from_bytes(digest, 'big') % POP_LEAF_REGION) in used_leaves:
        digest = SHA256(digest)
    if record:
        entries[pubkey]['used_leaf_ranges'] = _merge_leaf_ranges([*used, (leaf, leaf)])
        interchange['data'] = list(entries.values())
        _write(path, interchange)
    return leaf
