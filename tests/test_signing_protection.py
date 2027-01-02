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
    assert signing_protection_path(os.path.join('keys', 'keystore-m_5326_3600_1_0_7_0-1734567890.json')) == \
        os.path.join('keys', 'signing_protection-m_5326_3600_1_0_7_0-1734567890.json')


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


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
def test_pop_leaf_is_recorded_in_the_file_a_link_points_to(tmp_path: Path) -> None:
    (tmp_path / 'real').mkdir()
    real, link = tmp_path / 'real' / 'sp.json', tmp_path / 'sp.json'
    create_signing_protection(str(real), GVR, PUBKEY)
    link.symlink_to(real)
    leaf = use_pop_leaf(str(link), GVR, PUBKEY, MESSAGE)
    assert link.is_symlink()
    assert _read(real)['data'][0]['used_leaf_ranges'] == [{'first': str(leaf), 'last': str(leaf)}]


def test_path_of_a_linked_keystore_is_next_to_the_keystore(tmp_path: Path) -> None:
    (tmp_path / 'real').mkdir()
    real, link = tmp_path / 'real' / 'keystore-a.json', tmp_path / 'keystore-b.json'
    real.touch()
    link.symlink_to(real)
    assert signing_protection_path(str(link)) == os.path.realpath(tmp_path / 'real' / 'signing_protection-a.json')


def test_pop_leaf_refuses_a_file_with_hard_links(tmp_path: Path) -> None:
    path, other = tmp_path / 'sp.json', tmp_path / 'other.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    os.link(path, other)
    before = path.read_text(encoding='utf-8')
    with pytest.raises(ValidationError, match='several hard links'):
        use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE)
    assert path.read_text(encoding='utf-8') == before and path.samefile(other)


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
@pytest.mark.parametrize('create_parent', [False, True])
def test_check_and_use_pop_leaf_refuse_a_link_to_a_missing_file(tmp_path: Path, create_parent: bool) -> None:
    target_dir = tmp_path / 'unplugged'
    if create_parent:
        target_dir.mkdir()
    target = target_dir / 'sp.json'
    link = tmp_path / 'sp.json'
    link.symlink_to(target)
    with pytest.raises(ValidationError, match='not a valid EIP-8559 signing protection file'):
        sp.check_signing_protection(str(link), GVR, PUBKEY)
    with pytest.raises(ValidationError, match='not a valid EIP-8559 signing protection file'):
        use_pop_leaf(str(link), GVR, PUBKEY, MESSAGE)
    assert not target.exists()
    assert not (target_dir / 'sp.json.lock').exists()


def test_pop_leaf_refuses_a_missing_file(tmp_path: Path) -> None:
    path = tmp_path / 'sp.json'
    with pytest.raises(ValidationError, match='not a valid EIP-8559 signing protection file'):
        use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE)
    assert not list(tmp_path.iterdir())  # no lock file either


def _in_pop_region(leaf: int) -> bool:
    return 0 <= leaf < POP_LEAF_REGION


def test_pop_leaf_is_the_message_hash_modulo_the_region(tmp_path: Path) -> None:
    create_signing_protection(str(tmp_path / 'sp.json'), GVR, PUBKEY)
    leaf = use_pop_leaf(str(tmp_path / 'sp.json'), GVR, PUBKEY, MESSAGE)
    assert POP_LEAF_REGION == 2**15 - 2**10
    assert leaf == int.from_bytes(hashlib.sha256(MESSAGE).digest(), 'big') % (2**15 - 2**10)


def test_pop_leaf_is_the_same_for_the_same_message_in_every_copy(tmp_path: Path) -> None:
    first, second = tmp_path / 'first.json', tmp_path / 'second.json'
    for path in (first, second):
        create_signing_protection(str(path), GVR, PUBKEY)
    leaf = use_pop_leaf(str(first), GVR, PUBKEY, MESSAGE)
    assert _in_pop_region(leaf)
    # A copy that does not know the first leaf picks the same leaf for the same message: never sign with such a copy
    assert use_pop_leaf(str(second), GVR, PUBKEY, MESSAGE) == leaf
    for path in (first, second):
        assert _read(path)['data'][0]['used_leaf_ranges'] == [{'first': str(leaf), 'last': str(leaf)}]


def test_pop_leaf_differs_by_message(tmp_path: Path) -> None:
    for name in ('a.json', 'b.json'):
        create_signing_protection(str(tmp_path / name), GVR, PUBKEY)
    leaf = use_pop_leaf(str(tmp_path / 'a.json'), GVR, PUBKEY, MESSAGE)
    other = use_pop_leaf(str(tmp_path / 'b.json'), GVR, PUBKEY, OTHER_MESSAGE)
    assert _in_pop_region(other) and other != leaf


def test_pop_leaf_skips_a_used_leaf_and_keeps_other_records(tmp_path: Path) -> None:
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    first = use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE)
    interchange = _read(path)
    interchange['data'][0]['used_leaf_ranges'].insert(0, {'first': '0', 'last': '9'})
    interchange['data'][0]['signed_attestations'] = [{'source_epoch': '1', 'target_epoch': '2'}]
    path.write_text(json.dumps(interchange), encoding='utf-8')
    # The same message again: its leaf is used, so never signed at again: the hash of its hash gives another
    second = use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE)
    assert second != first
    rehashed = hashlib.sha256(hashlib.sha256(MESSAGE).digest()).digest()
    assert second == int.from_bytes(rehashed, 'big') % POP_LEAF_REGION
    interchange['data'][0]['used_leaf_ranges'] = [{'first': '0', 'last': '9'}] + [
        {'first': str(leaf), 'last': str(leaf)} for leaf in sorted((first, second))]
    assert _read(path) == interchange


def test_pop_leaf_sorts_and_merges_used_leaf_ranges(tmp_path: Path) -> None:
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    interchange = _read(path)
    leaf = int.from_bytes(hashlib.sha256(MESSAGE).digest(), 'big') % POP_LEAF_REGION
    end = 2**32 - 1
    # Unsorted, nested, overlapping, and on both sides of the new leaf. Leaf 40001 is unused, and must stay so
    interchange['data'][0]['used_leaf_ranges'] = [{'first': str(first), 'last': str(last)} for first, last in [
        (40_002, end), (50_000, 50_001), (leaf + 1, leaf + 5), (leaf + 3, 40_000), (leaf - 2, leaf - 1)]]
    path.write_text(json.dumps(interchange), encoding='utf-8')
    assert use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE) == leaf
    assert _read(path)['data'][0]['used_leaf_ranges'] == [
        {'first': str(leaf - 2), 'last': '40000'}, {'first': '40002', 'last': str(end)}]


def test_pop_leaf_merges_the_entries_of_each_key(tmp_path: Path) -> None:
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    interchange = _read(path)
    leaf = int.from_bytes(hashlib.sha256(MESSAGE).digest(), 'big') % POP_LEAF_REGION
    other = '0x' + bytes(40).hex()
    block, same_slot = {'slot': '5', 'signing_root': '0x01'}, {'slot': '5', 'signing_root': '0x02'}
    vote, later_vote = {'source_epoch': '1', 'target_epoch': '2'}, {'source_epoch': '2', 'target_epoch': '3'}

    def entry(pubkey: str, ranges: list[tuple[int, int]], blocks: list[dict], attestations: list[dict]) -> dict:
        return {'pubkey': pubkey, 'used_leaf_ranges': [{'first': str(a), 'last': str(b)} for a, b in ranges],
                'signed_blocks': blocks, 'signed_attestations': attestations}

    pubkey = '0x' + PUBKEY.hex()
    interchange['data'] = [
        entry(pubkey, [(40_000, 40_001)], [block], [vote]),
        entry(other, [(7, 8)], [], [later_vote]),
        # The first message's leaf is used only here
        entry('0x' + PUBKEY.hex().upper(), [(leaf, leaf), (40_002, 40_003)], [same_slot, block], [later_vote, vote]),
        entry(other, [(0, 6)], [block], [later_vote]),
    ]
    path.write_text(json.dumps(interchange), encoding='utf-8')
    second = use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE)
    assert second != leaf
    # A record of the same slot with another signing root is no duplicate
    assert _read(path)['data'] == [
        entry(pubkey, [(used, used) for used in sorted((leaf, second))] + [(40_000, 40_003)],
              [block, same_slot], [vote, later_vote]),
        entry(other, [(0, 8)], [block], [later_vote]),
    ]


def test_pop_leaf_keeps_fields_that_eip_8559_does_not_define(tmp_path: Path) -> None:
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    interchange = _read(path)
    leaf = int.from_bytes(hashlib.sha256(MESSAGE).digest(), 'big') % POP_LEAF_REGION
    [plain] = interchange['data']
    interchange['new'] = interchange['metadata']['new'] = {'a': 1}
    block = {'slot': '5', 'new': 1}
    plain['used_leaf_ranges'] = [
        {'first': '40000', 'last': '40001'}, {'first': '40002', 'last': '40003', 'new': 1},
        {'first': '40004', 'last': '40005', 'new': 1}, {'first': '40006', 'last': '40007', 'new': True}]
    # The first message's leaf is used only in the entry that stays apart
    new = {**plain, 'used_leaf_ranges': [{'first': str(leaf), 'last': str(leaf)}], 'signed_blocks': [block], 'new': [1]}
    same = {**new, 'used_leaf_ranges': [{'first': str(leaf + 1), 'last': str(leaf + 1)}]}
    other_value = {**new, 'new': [2]}
    interchange['data'] = [plain, new, other_value, same]
    path.write_text(json.dumps(interchange), encoding='utf-8')
    second = use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE)
    assert second not in (leaf, leaf + 1)
    interchange['data'] = [
        {**plain, 'used_leaf_ranges': [
            {'first': str(second), 'last': str(second)}, {'first': '40000', 'last': '40001'},
            {'first': '40002', 'last': '40005', 'new': 1}, {'first': '40006', 'last': '40007', 'new': True}]},
        {**new, 'used_leaf_ranges': [{'first': str(leaf), 'last': str(leaf + 1)}]},
        other_value,
    ]
    # As text: 1 and true are equal in Python
    assert json.dumps(_read(path), sort_keys=True) == json.dumps(interchange, sort_keys=True)


@pytest.mark.parametrize('key', ['signed_blocks', 'signed_attestations'])
@pytest.mark.parametrize('records', ['null', '{"slot": "5"}', '"5"'])
def test_pop_leaf_refuses_malformed_signed_records(tmp_path: Path, key: str, records: str) -> None:
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    content = path.read_text(encoding='utf-8')
    assert content.count(f'"{key}": []') == 1
    _assert_refused_and_unchanged(path, content.replace(f'"{key}": []', f'"{key}": {records}'))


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
        leaves.append(use_pop_leaf(str(path), GVR, PUBKEY, message))
    assert leaves[0] != leaves[1]
    assert all(20_000 <= leaf < POP_LEAF_REGION for leaf in leaves)


def test_pop_leaf_is_never_a_dedicated_leaf_or_above(tmp_path: Path) -> None:
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    interchange = _read(path)
    # The validator client's own leaves, above the region, do not matter. Only leaf 7 is unused in it
    interchange['data'][0]['used_leaf_ranges'] = [
        {'first': '0', 'last': '6'}, {'first': '8', 'last': '31743'}, {'first': '40000', 'last': str(2**32 - 1)}]
    path.write_text(json.dumps(interchange), encoding='utf-8')
    assert use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE) == 7
    with pytest.raises(ValidationError, match='leaves 0 to 31743 are used'):
        use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE)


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
        use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE)


def test_pop_leaf_refuses_a_malformed_file(tmp_path: Path) -> None:
    path = tmp_path / 'sp.json'
    path.write_text('{"metadata": {}}', encoding='utf-8')
    with pytest.raises(ValidationError, match='not a valid EIP-8559 signing protection file'):
        use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE)


def _assert_refused_and_unchanged(path: Path, content: str) -> None:
    path.write_text(content, encoding='utf-8')
    with pytest.raises(ValidationError, match='not a valid EIP-8559 signing protection file'):
        use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE)
    assert path.read_text(encoding='utf-8') == content


@pytest.mark.parametrize('leaf_ranges', [
    '[{"first": "2", "last": "-1"}]',
    '[{"first": "2", "last": "1"}]',
    '[{"first": "-1", "last": "2"}]',
    '[{"first": 1e999, "last": "2"}]',
    '[{"first": false, "last": "2"}]',
    '[{"first": true, "last": "2"}]',
    '[{"first": "0", "last": 100.9}]',
    '[{"first": 0, "last": 1}]',
    '[{"first": "0", "last": "4294967296"}]',
    '[{"first": "4294967296", "last": "4294967296"}]',
    '[{"first": " 0 ", "last": "1"}]',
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


@pytest.mark.parametrize('value', ['NaN', 'Infinity', '-Infinity', '1e999'])
def test_pop_leaf_refuses_non_standard_json_numbers(tmp_path: Path, value: str) -> None:
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    content = path.read_text(encoding='utf-8')
    assert content.count('"used_leaf_ranges": []') == 1
    _assert_refused_and_unchanged(
        path, content.replace('"used_leaf_ranges": []', f'"used_leaf_ranges": [], "extra": {value}'))


def test_pop_leaf_refuses_duplicate_keys(tmp_path: Path) -> None:
    # json.load would keep the last one, and leaves 0 to 15 would read as unused
    path = tmp_path / 'sp.json'
    create_signing_protection(str(path), GVR, PUBKEY)
    used = '"used_leaf_ranges": [{"first": "0", "last": "15"}], "used_leaf_ranges": []'
    _assert_refused_and_unchanged(path, path.read_text(encoding='utf-8').replace('"used_leaf_ranges": []', used))


@pytest.mark.parametrize('pubkey', [PUBKEY.hex(), None, '0x' + PUBKEY[:-1].hex()])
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
    return use_pop_leaf(path, GVR, PUBKEY, MESSAGE)


def test_pop_leaf_is_never_given_to_two_processes(tmp_path: Path) -> None:
    path = str(tmp_path / 'signing_protection.json')
    create_signing_protection(path, GVR, PUBKEY)
    context = multiprocessing.get_context('spawn')
    # Each worker blocks at the barrier on its first leaf, so the 8 leaves go to 8 processes at once
    with context.Pool(8, initializer=_start_together, initargs=(context.Barrier(8, timeout=60),)) as pool:
        leaves = pool.map(_take_leaf, [path] * 8, chunksize=1)
    assert len(set(leaves)) == 8
    with open(path, encoding='utf-8') as f:
        ranges = json.load(f)['data'][0]['used_leaf_ranges']
    assert [leaf for r in ranges for leaf in range(int(r['first']), int(r['last']) + 1)] == sorted(leaves)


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
    use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE)
    assert events == expected


@pytest.mark.skipif(sys.platform == 'win32' or not hasattr(os, 'O_DIRECTORY'),
                    reason='POSIX directory fsync only')
def test_sync_dir_ignores_unsupported_filesystem_einval(tmp_path: Path, monkeypatch) -> None:
    def fail_einval(fd: int) -> None:
        raise OSError(errno.EINVAL, 'Invalid argument')

    monkeypatch.setattr(sp, '_sync_fd', fail_einval)
    sp._sync_dir(str(tmp_path))
