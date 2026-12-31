import errno
import hashlib
import json
import multiprocessing
import os
import stat
import sys
from pathlib import Path

from jsonschema import validate
import pytest

from ethstaker_deposit import signing_protection as sp
from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.signing_protection import (
    create_signing_protection,
    signing_protection_path,
    POP_LEAF_REGION,
    use_pop_leaf,
)

GVR = bytes.fromhex('4b363db94e286120d76eb905340fdd4e54bfe9f06bf33ff6cf5ad27f511bfe95')
PUBKEY = bytes(range(40))

_RANGE = {'type': 'object', 'properties': {'first': {'type': 'string'}, 'last': {'type': 'string'}},
          'required': ['first', 'last']}
# The JSON schema of EIP-8559
EIP_8559_SCHEMA = {
    'type': 'object',
    'properties': {
        'metadata': {
            'type': 'object',
            'properties': {
                'interchange_format_version': {'type': 'string'},
                'genesis_validators_root': {'type': 'string'},
            },
            'required': ['interchange_format_version', 'genesis_validators_root'],
        },
        'data': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'pubkey': {'type': 'string'},
                    'used_leaf_ranges': {'type': 'array', 'items': _RANGE},
                    'signed_blocks': {'type': 'array', 'items': {
                        'type': 'object',
                        'properties': {'slot': {'type': 'string'}, 'signing_root': {'type': 'string'}},
                        'required': ['slot']}},
                    'signed_attestations': {'type': 'array', 'items': {
                        'type': 'object',
                        'properties': {'source_epoch': {'type': 'string'}, 'target_epoch': {'type': 'string'},
                                       'signing_root': {'type': 'string'}},
                        'required': ['source_epoch', 'target_epoch']}},
                },
                'required': ['pubkey', 'used_leaf_ranges', 'signed_blocks', 'signed_attestations'],
            },
        },
    },
    'required': ['metadata', 'data'],
}


def _read(path: Path) -> dict:
    interchange = json.loads(path.read_text(encoding='utf-8'))
    validate(interchange, EIP_8559_SCHEMA)
    return interchange


def test_path_shares_the_keystores_derivation_path_and_timestamp() -> None:
    assert signing_protection_path(os.path.join('keys', 'keystore-m_5326_3600_1_0_7-1734567890.json')) == \
        os.path.join('keys', 'signing_protection-m_5326_3600_1_0_7-1734567890.json')


def test_create_has_no_used_leaves(tmp_path: Path) -> None:
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    assert _read(path) == {
        'metadata': {'interchange_format_version': '6', 'genesis_validators_root': '0x' + GVR.hex()},
        'data': [{'pubkey': '0x' + PUBKEY.hex(), 'used_leaf_ranges': [], 'signed_blocks': [],
                  'signed_attestations': []}],
    }
    assert [entry.name for entry in tmp_path.iterdir()] == ['sp.json']


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
def test_create_does_not_follow_a_planted_temporary_link(tmp_path: Path) -> None:
    victim = tmp_path / 'victim'
    victim.write_text('untouched', encoding='utf-8')
    (tmp_path / 'sp.json.tmp').symlink_to(victim)
    create_signing_protection(str(tmp_path / 'sp.json'), GVR, PUBKEY)
    assert victim.read_text(encoding='utf-8') == 'untouched'
    assert _read(tmp_path / 'sp.json')['data'][0]['pubkey'] == '0x' + PUBKEY.hex()


MESSAGE, OTHER_MESSAGE = b'\x11' * 40, b'\x22' * 40
LAST_LEAF = 2**32 - 1


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
def test_pop_leaf_is_recorded_in_the_file_a_link_points_to(tmp_path: Path) -> None:
    (tmp_path / 'real').mkdir()
    real, link = tmp_path / 'real' / 'sp.json', tmp_path / 'sp.json'
    create_signing_protection(str(real), GVR, PUBKEY)
    link.symlink_to(real)
    leaf = use_pop_leaf(str(link), GVR, PUBKEY, MESSAGE, LAST_LEAF)
    assert link.is_symlink()
    assert _read(real)['data'][0]['used_leaf_ranges'] == [{'first': str(leaf), 'last': str(leaf)}]


def _in_pop_region(leaf: int) -> bool:
    return 0 <= leaf < POP_LEAF_REGION


def test_pop_leaf_is_the_message_hash_modulo_the_region(tmp_path: Path) -> None:
    leaf = use_pop_leaf(str(tmp_path / 'sp.json'), GVR, PUBKEY, MESSAGE, LAST_LEAF)
    assert POP_LEAF_REGION == 2**15 - 2**10
    assert leaf == int.from_bytes(hashlib.sha256(MESSAGE).digest(), 'big') % (2**15 - 2**10)


def test_pop_leaf_is_the_same_for_the_same_message_in_every_copy(tmp_path: Path) -> None:
    missing, empty = tmp_path / 'missing.json', tmp_path / 'empty.json'
    create_signing_protection(str(empty), GVR, PUBKEY)
    leaf = use_pop_leaf(str(missing), GVR, PUBKEY, MESSAGE, LAST_LEAF)
    assert _in_pop_region(leaf)
    # A copy that does not know the first leaf picks the same leaf for the same message: never sign with such a copy
    assert use_pop_leaf(str(empty), GVR, PUBKEY, MESSAGE, LAST_LEAF) == leaf
    for path in (missing, empty):
        assert _read(path)['data'][0]['used_leaf_ranges'] == [{'first': str(leaf), 'last': str(leaf)}]


def test_pop_leaf_differs_by_message(tmp_path: Path) -> None:
    leaf = use_pop_leaf(str(tmp_path / 'a.json'), GVR, PUBKEY, MESSAGE, LAST_LEAF)
    other = use_pop_leaf(str(tmp_path / 'b.json'), GVR, PUBKEY, OTHER_MESSAGE, LAST_LEAF)
    assert _in_pop_region(other) and other != leaf


def test_pop_leaf_skips_a_used_leaf_and_keeps_other_records(tmp_path: Path) -> None:
    path = tmp_path / 'sp.json'
    first = use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE, LAST_LEAF)
    interchange = _read(path)
    interchange['data'][0]['used_leaf_ranges'].insert(0, {'first': '0', 'last': '9'})
    interchange['data'][0]['signed_attestations'] = [{'source_epoch': '1', 'target_epoch': '2'}]
    path.write_text(json.dumps(interchange), encoding='utf-8')
    # The same message again: its leaf is used, so never signed at again: the hash of its hash gives another
    second = use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE, LAST_LEAF)
    assert second != first
    rehashed = hashlib.sha256(hashlib.sha256(MESSAGE).digest()).digest()
    assert second == int.from_bytes(rehashed, 'big') % POP_LEAF_REGION
    interchange['data'][0]['used_leaf_ranges'].append({'first': str(second), 'last': str(second)})
    assert _read(path) == interchange


def test_pop_leaf_differs_by_message_above_a_used_range(tmp_path: Path) -> None:
    # Two messages that hash into a used range, each with the same outdated file, must not get the same leaf
    messages = [m for m in (bytes([i]) * 40 for i in range(256))
                if int.from_bytes(hashlib.sha256(m).digest(), 'big') % POP_LEAF_REGION < 20_000][:2]
    leaves = []
    for name, message in zip('ab', messages, strict=True):
        path = tmp_path / name
        create_signing_protection(str(path), GVR, PUBKEY)
        interchange = _read(path)
        interchange['data'][0]['used_leaf_ranges'] = [{'first': '0', 'last': '19999'}]
        path.write_text(json.dumps(interchange), encoding='utf-8')
        leaves.append(use_pop_leaf(str(path), GVR, PUBKEY, message, LAST_LEAF))
    assert leaves[0] != leaves[1]
    assert all(20_000 <= leaf < POP_LEAF_REGION for leaf in leaves)


@pytest.mark.parametrize('last_leaf', [2**16 - 1, LAST_LEAF])
def test_pop_leaf_is_never_a_dedicated_leaf_or_above(tmp_path: Path, last_leaf: int) -> None:
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    interchange = _read(path)
    # The validator client's own leaves, above the region, do not matter. Only leaf 7 is unused in it
    interchange['data'][0]['used_leaf_ranges'] = [
        {'first': '0', 'last': '6'}, {'first': '8', 'last': '31743'}, {'first': '40000', 'last': str(2**32 - 1)}]
    path.write_text(json.dumps(interchange), encoding='utf-8')
    assert use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE, last_leaf) == 7
    with pytest.raises(ValidationError, match='leaves 0 to 31743 are used'):
        use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE, last_leaf)


def test_pop_leaf_of_a_pruned_key_uses_all_its_leaves(tmp_path: Path) -> None:
    path = tmp_path / 'sp.json'
    leaves = [use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE, 15) for _ in range(16)]
    assert sorted(leaves) == list(range(16))
    with pytest.raises(ValidationError, match='No unused leaf left'):
        use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE, 15)
    assert len(_read(path)['data'][0]['used_leaf_ranges']) == 16


@pytest.mark.parametrize('gvr, pubkey, version', [
    (bytes(32), PUBKEY, '6'),
    (GVR, bytes(40), '6'),
    (GVR, PUBKEY, '5'),
])
def test_pop_leaf_refuses_other_key_chain_or_version(tmp_path: Path, gvr: bytes, pubkey: bytes, version: str) -> None:
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), gvr, pubkey)
    interchange = _read(path)
    interchange['metadata']['interchange_format_version'] = version
    path.write_text(json.dumps(interchange), encoding='utf-8')
    with pytest.raises(ValidationError, match='not the EIP-8559 signing protection file of this key'):
        use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE, 15)


def test_pop_leaf_refuses_a_malformed_file(tmp_path: Path) -> None:
    path = tmp_path / 'sp.json'
    path.write_text('{"metadata": {}}', encoding='utf-8')
    with pytest.raises(ValidationError, match='not a valid EIP-8559 signing protection file'):
        use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE, 15)


def _assert_refused_and_unchanged(path: Path, content: str) -> None:
    path.write_text(content, encoding='utf-8')
    with pytest.raises(ValidationError, match='not a valid EIP-8559 signing protection file'):
        use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE, 15)
    assert path.read_text(encoding='utf-8') == content


@pytest.mark.parametrize('leaf_ranges', [
    '[{"first": "2", "last": "-1"}]',
    '[{"first": "2", "last": "1"}]',
    '[{"first": "-1", "last": "2"}]',
    '[{"first": 1e999, "last": "2"}]',
    '[{"first": "2"}]',
    '["2"]',
    '{}',
    '""',
    'null',
])
def test_pop_leaf_refuses_malformed_used_leaf_ranges(tmp_path: Path, leaf_ranges: str) -> None:
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    content = path.read_text(encoding='utf-8')
    assert content.count('"used_leaf_ranges": []') == 1
    _assert_refused_and_unchanged(path, content.replace('"used_leaf_ranges": []', f'"used_leaf_ranges": {leaf_ranges}'))


def test_pop_leaf_refuses_duplicate_keys(tmp_path: Path) -> None:
    # json.load would keep the last one, and leaves 0 to 15 would read as unused
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    used = '"used_leaf_ranges": [{"first": "0", "last": "15"}], "used_leaf_ranges": []'
    _assert_refused_and_unchanged(path, path.read_text(encoding='utf-8').replace('"used_leaf_ranges": []', used))


@pytest.mark.parametrize('pubkey', [PUBKEY.hex(), None])
def test_pop_leaf_refuses_a_second_entry_with_a_malformed_pubkey(tmp_path: Path, pubkey: str | None) -> None:
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    interchange = _read(path)
    interchange['data'].append({**interchange['data'][0], 'pubkey': pubkey,
                                'used_leaf_ranges': [{'first': '0', 'last': '15'}]})
    _assert_refused_and_unchanged(path, json.dumps(interchange))


@pytest.mark.skipif(sys.version_info < (3, 12), reason='Python 3.11 crashes, as py_ecc raises the recursion limit')
def test_pop_leaf_refuses_deeply_nested_json(tmp_path: Path) -> None:
    _assert_refused_and_unchanged(tmp_path / 'sp.json', '[' * 100_000)


_barrier = None


def _start_together(barrier: object) -> None:
    global _barrier
    _barrier = barrier


def _take_leaf(path: str) -> int:
    _barrier.wait()  # type: ignore[union-attr]
    return use_pop_leaf(path, GVR, PUBKEY, MESSAGE, 15)


def test_pop_leaf_is_never_given_to_two_processes(tmp_path: Path) -> None:
    path = str(tmp_path / 'signing_protection.json')
    context = multiprocessing.get_context('spawn')
    # Each worker blocks at the barrier on its first leaf, so the 8 leaves go to 8 processes at once
    with context.Pool(8, initializer=_start_together, initargs=(context.Barrier(8, timeout=60),)) as pool:
        leaves = pool.map(_take_leaf, [path] * 8, chunksize=1)
    assert len(set(leaves)) == 8
    with open(path, encoding='utf-8') as f:
        assert sorted(int(r['first']) for r in json.load(f)['data'][0]['used_leaf_ranges']) == sorted(leaves)


def test_write_syncs_temp_file_before_replace_and_parent_dir_after(tmp_path: Path, monkeypatch) -> None:
    events: list[str] = []
    real_sync_fd = sp._sync_fd
    real_replace = os.replace

    def traced_sync_fd(fd: int) -> None:
        status = os.fstat(fd)
        assert stat.S_ISDIR(status.st_mode) or status.st_size > 0  # flushed before it is synced
        events.append('sync')
        real_sync_fd(fd)

    def traced_replace(src: str, dst: str) -> None:
        events.append('replace')
        real_replace(src, dst)

    monkeypatch.setattr(sp, '_sync_fd', traced_sync_fd)
    monkeypatch.setattr(os, 'replace', traced_replace)

    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    expected = ['sync', 'replace'] if (sys.platform == 'win32' or not hasattr(os, 'O_DIRECTORY')) else [
        'sync', 'replace', 'sync']
    assert events == expected

    events.clear()
    use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE, LAST_LEAF)
    assert events == expected


@pytest.mark.skipif(sys.platform == 'win32' or not hasattr(os, 'O_DIRECTORY'),
                    reason='POSIX directory fsync only')
def test_sync_dir_ignores_unsupported_filesystem_einval(tmp_path: Path, monkeypatch) -> None:
    def fail_einval(fd: int) -> None:
        raise OSError(errno.EINVAL, 'Invalid argument')

    monkeypatch.setattr(sp, '_sync_fd', fail_einval)
    sp._sync_dir(str(tmp_path))
