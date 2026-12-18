import json
import multiprocessing
import os
from pathlib import Path

from jsonschema import validate
import pytest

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


def _in_pop_region(leaf: int) -> bool:
    return LAST_LEAF - POP_LEAF_REGION < leaf <= LAST_LEAF


def test_pop_leaf_is_the_same_for_the_same_message_in_every_copy(tmp_path: Path) -> None:
    missing, empty = tmp_path / 'missing.json', tmp_path / 'empty.json'
    create_signing_protection(str(empty), GVR, PUBKEY)
    leaf = use_pop_leaf(str(missing), GVR, PUBKEY, MESSAGE, LAST_LEAF)
    assert _in_pop_region(leaf)
    # A copy that does not know the first leaf signs the same message at the same leaf: the same signature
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
    # The same message again: its leaf is used, so the next one down, wrapping within the region
    second = use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE, LAST_LEAF)
    assert _in_pop_region(second) and second == (first - 1 if first > LAST_LEAF - POP_LEAF_REGION + 1 else LAST_LEAF)
    interchange['data'][0]['used_leaf_ranges'].append({'first': str(second), 'last': str(second)})
    assert _read(path) == interchange


def test_pop_leaf_of_a_pruned_key_is_in_its_top_half(tmp_path: Path) -> None:
    path = tmp_path / 'sp.json'
    leaves = {use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE, 15) for _ in range(8)}
    assert leaves == set(range(8, 16))
    with pytest.raises(ValidationError, match='No unused leaf left'):
        use_pop_leaf(str(path), GVR, PUBKEY, MESSAGE, 15)
    assert len(_read(path)['data'][0]['used_leaf_ranges']) == 8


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
    # A 16-leaf key's region is leaves 8 to 15: each once
    assert sorted(leaves) == list(range(8, 16))
    with open(path, encoding='utf-8') as f:
        assert sorted(int(r['first']) for r in json.load(f)['data'][0]['used_leaf_ranges']) == list(range(8, 16))
