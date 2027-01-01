import contextlib
import errno
import json
import math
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

# leanXMSS trees have 2^32 leaves (indices 0 to 2^32 - 1)
MAX_LEAF_INDEX = 2**32 - 1


def signing_protection_path(keystore_path: str) -> str:
    '''
    The EIP-8559 file of the keystore at `keystore_path`: next to it, with its derivation path and timestamp. For a
    link to a keystore, that is the file next to the keystore itself.
    '''
    if os.path.islink(keystore_path):
        keystore_path = os.path.realpath(keystore_path)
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
            json.dump(interchange, f, indent=2, allow_nan=False)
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


def _check_not_dangling_symlink(path: str) -> None:
    if os.path.islink(path) and not os.path.exists(path):
        raise ValidationError(
            f'{path} is not a valid EIP-8559 signing protection file: symbolic link target does not exist'
        )


def use_pop_leaf(path: str, genesis_validators_root: bytes, pubkey: bytes, pop_message: bytes) -> int:
    '''
    Record and return the leaf at which to sign the EIP-8483 proof of possession `pop_message`, in the EIP-8559 file at
    `path`. The leaf is SHA-256(message) modulo the size of the reserved region, leaves 0 to 2^15 - 2^10 - 1: another
    message very likely gets another leaf. A leaf the file records as used is never signed at again: the hash is hashed
    again until it gives an unused one. The file is created if missing; its other records are kept, with the
    entries of each key merged. Call it before signing at that leaf. Another process calling it for the same file
    waits, so that no two get the same leaf.
    '''
    _check_not_dangling_symlink(path)
    resolved = os.path.realpath(path)  # _write would replace a link, and the file it points to would lack the leaf
    with _locked(resolved):
        _check_not_dangling_symlink(path)
        if os.path.realpath(path) != resolved:
            raise ValidationError(
                f'{path} is not a valid EIP-8559 signing protection file: symbolic link target changed'
            )
        return _use_pop_leaf(resolved, genesis_validators_root, pubkey, pop_message)


def check_signing_protection(path: str, genesis_validators_root: bytes, pubkey: bytes) -> None:
    '''
    Raises what use_pop_leaf would for the EIP-8559 file at `path`, without using a leaf.
    '''
    _check_not_dangling_symlink(path)
    _use_pop_leaf(path, genesis_validators_root, pubkey, b'', record=False)


def _decode_0x_hex(value: str) -> bytes:
    if not value.startswith('0x'):
        raise ValueError(f'{value!r} does not start with 0x')
    return bytes.fromhex(value[2:])


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f'invalid JSON constant {value!r}')


def _parse_finite_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError(f'non-finite JSON number {value!r}')
    return parsed


def _parse_leaf_index(value: Any) -> int:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit():
        raise ValueError(f'invalid leaf index {value!r}')
    leaf = int(value)
    if leaf > MAX_LEAF_INDEX:
        raise ValueError(f'leaf index {leaf} exceeds {MAX_LEAF_INDEX}')
    return leaf


def _parse_used_leaf_ranges(leaf_ranges: Any) -> list[tuple[int, int]]:
    # A malformed record must not read as an unused leaf, which would then be signed at again
    if not isinstance(leaf_ranges, list):
        raise ValueError('used_leaf_ranges is not a list')
    used = [(_parse_leaf_index(leaf_range['first']), _parse_leaf_index(leaf_range['last']))
            for leaf_range in leaf_ranges]
    for first, last in used:
        if not 0 <= first <= last:
            raise ValueError(f'invalid used leaf range {first} to {last}')
    return used


def _other_fields(record: dict[str, Any], *known: str) -> str:
    return json.dumps({key: value for key, value in record.items() if key not in known}, sort_keys=True,
                      allow_nan=False)


def _merge_leaf_ranges(leaf_ranges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    '''
    The same leaves as sorted ranges, merged where they overlap or touch. Ranges whose other fields differ stay apart.
    '''
    merged: list[dict[str, Any]] = []
    for leaf_range in sorted(leaf_ranges, key=lambda r: (int(r['first']), int(r['last']))):
        first, last = int(leaf_range['first']), int(leaf_range['last'])
        if (merged and first <= int(merged[-1]['last']) + 1
                and _other_fields(leaf_range, 'first', 'last') == _other_fields(merged[-1], 'first', 'last')):
            merged[-1]['last'] = str(max(int(merged[-1]['last']), last))
        else:
            merged.append({**leaf_range, 'first': str(first), 'last': str(last)})
    return merged


def _merge_entries(data: Any) -> list[dict[str, Any]]:
    '''
    The entries of `data`, with those of the same key merged into its first one, which has all their used leaves, signed
    blocks and signed attestations. Entries with different fields that EIP-8559 does not define stay apart: a later
    version may define them, and only it can tell how to merge them.
    '''
    groups: dict[tuple[bytes, str], list[dict[str, Any]]] = {}
    for item in data:
        pubkey = _decode_0x_hex(item['pubkey'])
        _parse_used_leaf_ranges(item['used_leaf_ranges'])  # refuses malformed ranges
        for key in ('signed_blocks', 'signed_attestations'):
            if not isinstance(item[key], list):
                raise ValueError(f'{key} is not a list')
        other_fields = _other_fields(item, 'pubkey', 'used_leaf_ranges', 'signed_blocks', 'signed_attestations')
        groups.setdefault((pubkey, other_fields), []).append(item)
    for items in groups.values():
        items[0]['used_leaf_ranges'] = _merge_leaf_ranges(
            [leaf_range for item in items for leaf_range in item['used_leaf_ranges']])
        for key in ('signed_blocks', 'signed_attestations'):
            # Only exact duplicates: two records of one slot or epoch with different signing roots both matter
            items[0][key] = list({json.dumps(record, sort_keys=True, allow_nan=False): record
                                  for item in items for record in item[key]}.values())
    return [items[0] for items in groups.values()]


def _use_pop_leaf(path: str, genesis_validators_root: bytes, pubkey: bytes, pop_message: bytes,
                  record: bool = True) -> int:
    if not os.path.lexists(path):  # not for a link to a missing file, whose used leaves are unknown
        create_signing_protection(path, genesis_validators_root, pubkey)
    try:
        with open(path, encoding='utf-8') as f:
            if os.fstat(f.fileno()).st_nlink > 1:  # _write would leave the other links without the leaf
                raise ValueError('it has several hard links. Keep one, as each would become a separate record')
            interchange = json.load(
                f,
                object_pairs_hook=object_without_duplicates,
                parse_constant=_reject_json_constant,
                parse_float=_parse_finite_float,
            )
        metadata = interchange['metadata']
        interchange['data'] = _merge_entries(interchange['data'])
        if any(len(_decode_0x_hex(entry['pubkey'])) != len(pubkey) for entry in interchange['data']):
            raise ValueError(f'a pubkey is not {len(pubkey)} bytes')
        entries = [entry for entry in interchange['data'] if _decode_0x_hex(entry['pubkey']) == pubkey]
        valid = (metadata['interchange_format_version'] == INTERCHANGE_FORMAT_VERSION
                 and _decode_0x_hex(metadata['genesis_validators_root']) == genesis_validators_root
                 and len(entries) > 0)
    except (OSError, AttributeError, KeyError, OverflowError, RecursionError, TypeError, ValueError) as e:
        raise ValidationError(f"{path} is not a valid EIP-8559 signing protection file: {e}") from e
    if not valid:
        raise ValidationError(f"{path} is not the EIP-8559 signing protection file of this key on this chain.")
    used = [leaf_range for entry in entries for leaf_range in _parse_used_leaf_ranges(entry['used_leaf_ranges'])]
    used_leaves = {leaf for first, last in used for leaf in range(first, min(last + 1, POP_LEAF_REGION))}
    if len(used_leaves) == POP_LEAF_REGION:
        raise ValidationError(f"No unused leaf left in {path}: the key's leaves 0 to {POP_LEAF_REGION - 1} are used.")
    # Not the next leaf up: with an outdated file, different messages would all get the first one above a used range
    digest = SHA256(pop_message)
    while (leaf := int.from_bytes(digest, 'big') % POP_LEAF_REGION) in used_leaves:
        digest = SHA256(digest)
    if record:
        entries[0]['used_leaf_ranges'] = _merge_leaf_ranges(
            [*entries[0]['used_leaf_ranges'], {'first': str(leaf), 'last': str(leaf)}])
        _write(path, interchange)
    return leaf
