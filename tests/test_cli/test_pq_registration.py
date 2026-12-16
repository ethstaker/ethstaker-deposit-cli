import json
from pathlib import Path

from click.testing import CliRunner
import pytest

from ethstaker_deposit.credentials import Credential
from ethstaker_deposit.deposit import cli
from ethstaker_deposit.key_handling.key_derivation.pq_tree import leanxmss_available
from ethstaker_deposit.pq_registration import (
    BUILDER_CALLDATA_LENGTH,
    CONSOLIDATION_CALLDATA_LENGTH,
    VALIDATOR_CALLDATA_LENGTH,
    verify_pq_registration_entry,
)
from ethstaker_deposit.settings import get_devnet_chain_setting
from ethstaker_deposit.signing_protection import signing_protection_path
from ethstaker_deposit.utils.constants import (
    DEFAULT_BUILDER_KEYS_FOLDER_NAME,
    DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME,
    DEFAULT_VALIDATOR_KEYS_FOLDER_NAME,
)

MNEMONIC_24 = (
    'abandon abandon abandon abandon abandon abandon abandon abandon '
    'abandon abandon abandon abandon abandon abandon abandon abandon '
    'abandon abandon abandon abandon abandon abandon abandon art'
)
DEVNET_JSON = json.dumps({
    'network_name': 'hegota-devnet-0',
    'genesis_fork_version': '20000910',
    'chain_id': 31337,
    'exit_fork_version': '40000910',
    'genesis_validator_root': '21' * 32,
})
SAMPLE_BLS_PUBKEY = (
    '0x739e40c752e9f0dcf5771f5725dc63db87b606c4de2a37459c06555419eef177'
    '20e5722c178002f0ae7b22a8afe8389f'
)


def _devnet_setting(chain_id: int = 31337):
    return get_devnet_chain_setting(
        network_name='hegota-devnet-0',
        genesis_fork_version='20000910',
        exit_fork_version='40000910',
        genesis_validator_root='21' * 32,
    )._replace(CHAIN_ID=chain_id)


SECOND_BLS_PUBKEY = '0x' + 'a1' * 48
PASSWORD = 'testpassword'
needs_lean_pq = pytest.mark.skipif(not leanxmss_available(), reason='py-lean-pq is not available on this platform')


def _invoke(*args: str):
    return CliRunner().invoke(cli, [
        '--language', 'english',
        '--non_interactive',
        'pq-registration',
        '--devnet_chain_setting', DEVNET_JSON,
        '--mnemonic', MNEMONIC_24,
        '--keystore_password', PASSWORD,
        *args,
    ])


def _entries(registrations_folder: Path) -> list[dict]:
    files = list((registrations_folder / DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME).glob('pq_registration_data-*.json'))
    assert len(files) == 1
    return json.loads(files[0].read_text(encoding='utf-8'))


def _keystore_pubkeys(keystore_folder: Path) -> list[str]:
    return ['0x' + json.loads(f.read_text(encoding='utf-8'))['pubkey']
            for f in sorted(keystore_folder.glob('keystore-*.json'))]


def _used_leaf_ranges(keystore: Path) -> list[dict]:
    interchange = json.loads(Path(signing_protection_path(str(keystore))).read_text(encoding='utf-8'))
    assert interchange['metadata'] == {'interchange_format_version': '6', 'genesis_validators_root': '0x' + '21' * 32}
    [item] = interchange['data']
    assert item['pubkey'] == '0x' + json.loads(keystore.read_text(encoding='utf-8'))['pubkey']
    return item['used_leaf_ranges']


def _build_validators(tmp_path: Path) -> tuple[Path, Path]:
    keys, regs = tmp_path / 'keys', tmp_path / 'regs'
    keys.mkdir()
    regs.mkdir()
    res = _invoke('--num_keys', '2', '--devnet_leanxmss_leaves', '16',
                  '--folder', str(keys), '--pq_registrations_folder', str(regs))
    assert res.exit_code == 0, res.output
    return keys / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME, regs


@needs_lean_pq
def test_validator_build_writes_keystores_and_registrations(tmp_path: Path) -> None:
    keystores, regs = _build_validators(tmp_path)
    assert [f.name.rsplit('-', 1)[0] for f in sorted(keystores.iterdir())] == [
        'keystore-m_5326_3600_31337_0_0', 'keystore-m_5326_3600_31337_0_1',
        'signing_protection-m_5326_3600_31337_0_0', 'signing_protection-m_5326_3600_31337_0_1']
    for keystore in keystores.glob('keystore-*.json'):
        assert _used_leaf_ranges(keystore) == [{'first': '0', 'last': '0'}]
    entries = _entries(regs)
    assert [entry['xmss_pubkey'] for entry in entries] == _keystore_pubkeys(keystores)
    for index, entry in enumerate(entries):
        assert entry['role'] == 'validator'
        assert entry['bls_pubkey'] == '0x' + Credential(
            mnemonic=MNEMONIC_24, mnemonic_password='', index=index, amount=0,
            chain_setting=_devnet_setting(), hex_withdrawal_address=None,
        ).signing_pk.hex()
        assert len(bytes.fromhex(entry['calldata'][2:])) == VALIDATOR_CALLDATA_LENGTH
        assert verify_pq_registration_entry(entry, _devnet_setting(31337)) is True


@needs_lean_pq
def test_build_ends_with_leaf_zero_warning(tmp_path: Path) -> None:
    keys, regs = tmp_path / 'keys', tmp_path / 'regs'
    keys.mkdir()
    regs.mkdir()
    res = _invoke('--num_keys', '1', '--devnet_leanxmss_leaves', '16',
                  '--folder', str(keys), '--pq_registrations_folder', str(regs))
    assert res.exit_code == 0, res.output
    warning = res.output.rsplit('Success!', 1)[1]
    assert 'leaf 0' in warning
    [keystore] = (keys / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME).glob('keystore-*.json')
    assert signing_protection_path(str(keystore)) in warning.replace('\n', '')
    assert res.output.rstrip().endswith('!' * 72)


@needs_lean_pq
def test_builder_with_bls_pubkeys_ignores_num_keys(tmp_path: Path) -> None:
    # Without --pq_registrations_folder, the registrations go under --folder too
    res = _invoke('--role', 'builder', '--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SECOND_BLS_PUBKEY}', '--num_keys', '5',
                  '--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path))
    assert res.exit_code == 0, res.output
    assert not (tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME).exists()
    entries = _entries(tmp_path)
    assert [entry['bls_pubkey'] for entry in entries] == [SAMPLE_BLS_PUBKEY, SECOND_BLS_PUBKEY]
    assert [entry['xmss_pubkey'] for entry in entries] == _keystore_pubkeys(tmp_path / DEFAULT_BUILDER_KEYS_FOLDER_NAME)
    for entry in entries:
        assert 'vrf_root' not in entry
        assert len(bytes.fromhex(entry['calldata'][2:])) == BUILDER_CALLDATA_LENGTH
        assert verify_pq_registration_entry(entry, _devnet_setting(31337)) is True


@needs_lean_pq
def test_reuse_existing_keystores(tmp_path: Path) -> None:
    keystores, regs = _build_validators(tmp_path)
    before = sorted(keystores.iterdir())
    regs2 = tmp_path / 'regs2'
    regs2.mkdir()
    res = _invoke('--num_keys', '2', '--devnet_leanxmss_leaves', '16',
                  '--pq_keystores_folder', str(keystores), '--pq_registrations_folder', str(regs2))
    assert res.exit_code == 0, res.output
    assert 'leanXMSS keystores and tree caches can be found' not in res.output
    assert sorted(keystores.iterdir()) == before
    # Leaf 0 again: the same message, so the same signature, and no second range
    for keystore in keystores.glob('keystore-*.json'):
        assert _used_leaf_ranges(keystore) == [{'first': '0', 'last': '0'}]
    reused, built = _entries(regs2), _entries(regs)
    for key in ('bls_pubkey', 'xmss_pubkey', 'vrf_root'):
        assert [entry[key] for entry in reused] == [entry[key] for entry in built]
    assert all(verify_pq_registration_entry(entry, _devnet_setting(31337)) for entry in reused)


@needs_lean_pq
@pytest.mark.parametrize('args, error', [
    (['--start_index', '5'], 'No leanXMSS keystore found'),
    (['--keystore_password', 'wrongpassword'], 'Failed to verify the leanXMSS keystores'),
    (['--devnet_leanxmss_leaves', '32'], 'does not match the keystore'),
])
def test_reuse_errors(tmp_path: Path, args: list[str], error: str) -> None:
    keystores, _ = _build_validators(tmp_path)
    res = _invoke('--num_keys', '1', '--devnet_leanxmss_leaves', '16', '--pq_keystores_folder', str(keystores),
                  '--pq_registrations_folder', str(tmp_path), *args)
    assert res.exit_code != 0
    assert error in str(res.exception) + res.output
    assert not (tmp_path / DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME).exists()


@needs_lean_pq
def test_reuse_keeps_and_creates_signing_protection(tmp_path: Path) -> None:
    keystores, _ = _build_validators(tmp_path)
    first, second = sorted(keystores.glob('keystore-*.json'))
    # A signer used more leaves of the first key; the second key's file is missing, as before this file existed
    path = Path(signing_protection_path(str(first)))
    interchange = json.loads(path.read_text(encoding='utf-8'))
    interchange['data'][0]['used_leaf_ranges'] = [{'first': '1', 'last': '9'}]
    path.write_text(json.dumps(interchange), encoding='utf-8')
    Path(signing_protection_path(str(second))).unlink()
    res = _invoke('--num_keys', '2', '--devnet_leanxmss_leaves', '16', '--pq_keystores_folder', str(keystores),
                  '--pq_registrations_folder', str(tmp_path))
    assert res.exit_code == 0, res.output
    assert _used_leaf_ranges(first) == [{'first': '1', 'last': '9'}, {'first': '0', 'last': '0'}]
    assert _used_leaf_ranges(second) == [{'first': '0', 'last': '0'}]


@needs_lean_pq
def test_reuse_refuses_another_chains_signing_protection(tmp_path: Path) -> None:
    keystores, _ = _build_validators(tmp_path)
    path = Path(signing_protection_path(str(sorted(keystores.glob('keystore-*.json'))[0])))
    interchange = json.loads(path.read_text(encoding='utf-8'))
    interchange['metadata']['genesis_validators_root'] = '0x' + '22' * 32
    path.write_text(json.dumps(interchange), encoding='utf-8')
    res = _invoke('--num_keys', '1', '--devnet_leanxmss_leaves', '16', '--pq_keystores_folder', str(keystores),
                  '--pq_registrations_folder', str(tmp_path))
    assert res.exit_code != 0
    assert 'not the EIP-8559 signing protection file of this key' in str(res.exception) + res.output


def test_devnet_without_genesis_validators_root_is_refused(tmp_path: Path) -> None:
    no_gvr = json.dumps({k: v for k, v in json.loads(DEVNET_JSON).items() if k != 'genesis_validator_root'})
    res = _invoke('--devnet_chain_setting', no_gvr, '--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path))
    assert res.exit_code != 0
    assert 'genesis_validator_root' in str(res.exception) + res.output
    assert list(tmp_path.iterdir()) == []


@needs_lean_pq
def test_reuse_ambiguous_keystore(tmp_path: Path) -> None:
    keystores, _ = _build_validators(tmp_path)
    first = sorted(keystores.glob('keystore-*.json'))[0]
    (keystores / first.name.replace(first.name.rsplit('-', 1)[1], '1.json')).write_bytes(first.read_bytes())
    res = _invoke('--num_keys', '1', '--devnet_leanxmss_leaves', '16', '--pq_keystores_folder', str(keystores),
                  '--pq_registrations_folder', str(tmp_path))
    assert res.exit_code != 0
    assert 'More than one leanXMSS keystore found' in str(res.exception) + res.output


@pytest.mark.parametrize(
    'extra_args',
    [
        ['--chain', 'mainnet', '--mnemonic', MNEMONIC_24, '--devnet_leanxmss_leaves', '16'],
        [  # no chain_id
            '--devnet_chain_setting', json.dumps({k: v for k, v in json.loads(DEVNET_JSON).items() if k != 'chain_id'}),
            '--mnemonic', MNEMONIC_24, '--devnet_leanxmss_leaves', '16',
        ],
        ['--devnet_chain_setting', DEVNET_JSON],
        [
            '--devnet_chain_setting', DEVNET_JSON,
            '--mnemonic', MNEMONIC_24, '--bls_pubkeys', '0x1234',
        ],
    ],
)
def test_pq_registration_rejects_invalid_args(tmp_path: Path, extra_args: list[str]) -> None:
    runner = CliRunner()
    res = runner.invoke(
        cli,
        [
            '--language', 'english',
            '--non_interactive',
            'pq-registration',
            '--folder', str(tmp_path),
            *extra_args,
        ],
    )
    assert res.exit_code != 0


def test_pq_registration_help() -> None:
    res = CliRunner().invoke(cli, ['--language', 'english', 'pq-registration', '--help'])
    assert res.exit_code == 0
    for opt in ('--role', '--bls_pubkeys', '--devnet_leanxmss_leaves', '--pq_registrations_folder',
                '--pq_keystores_folder', '--keystore_password'):
        assert opt in res.output


@needs_lean_pq
@pytest.mark.parametrize('role, key_seconds', [('validator', 900.0), ('builder', None)])
def test_full_keys_time_vrf_and_pin_jobs(tmp_path: Path, monkeypatch, role: str, key_seconds: float | None) -> None:
    # Full keys take hours: the keystores and signing jobs are stood in for, to test how the jobs are run
    from ethstaker_deposit.cli import pq_registration as command

    exported, timed, runs = [], [], []
    monkeypatch.setattr(command, 'export_leanxmss_keystores',
                        lambda credentials, *args: exported.append(len(credentials.credentials)) or ['a', 'b'])
    monkeypatch.setattr(command, 'leanxmss_key_seconds', lambda vrf: timed.append(vrf) or 900.0)
    monkeypatch.setattr(command, 'run_key_jobs', lambda job, kwargs, label, seconds: runs.append(
        ([k['keystore_filefolder'] for k in kwargs], seconds)) or [{}, {}])
    monkeypatch.setattr(command, 'export_pq_registration_data_json', lambda *args: 'file')
    monkeypatch.setattr(command, 'verify_pq_registration_data_json', lambda *args: True)

    res = _invoke('--role', role, '--num_keys', '2', '--folder', str(tmp_path),
                  '--pq_registrations_folder', str(tmp_path))
    assert res.exit_code == 0, res.output
    assert exported == [2]
    assert timed == ([True] if role == 'validator' else [])
    assert runs == [(['a', 'b'], key_seconds)]


EXTERNAL_TARGET = '0x' + 'b2' * 48


def _pubkey(index: int) -> str:
    return '0x' + Credential(
        mnemonic=MNEMONIC_24, mnemonic_password='', index=index, amount=0,
        chain_setting=_devnet_setting(), hex_withdrawal_address=None,
    ).signing_pk.hex()


def _calldata(entry: dict) -> bytes:
    return bytes.fromhex(entry['calldata'][2:])


@needs_lean_pq
@pytest.mark.parametrize('thresholds, expected', [('32,none,2048', [32, 0, 2048]), ('100', [100, 100, 100]),
                                                  ('NONE', [0, 0, 0]), ('0 64 0', [0, 64, 0])])
def test_sweep_thresholds_per_validator(tmp_path: Path, thresholds: str, expected: list[int]) -> None:
    res = _invoke('--num_keys', '3', '--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path),
                  '--sweep_thresholds', thresholds)
    assert res.exit_code == 0, res.output
    entries = _entries(tmp_path)
    assert [entry['sweep_threshold'] for entry in entries] == expected
    for entry, threshold in zip(entries, expected):
        calldata = _calldata(entry)
        assert len(calldata) == VALIDATOR_CALLDATA_LENGTH
        assert calldata[128:130] == threshold.to_bytes(2, 'little')
        assert verify_pq_registration_entry(entry, _devnet_setting()) is True


@needs_lean_pq
def test_one_target_for_all_registers_the_target(tmp_path: Path) -> None:
    target = _pubkey(0)
    res = _invoke('--num_keys', '3', '--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path),
                  '--consolidation_targets', target, '--sweep_thresholds', '64')
    assert res.exit_code == 0, res.output
    assert [f.name.rsplit('-', 1)[0] for f in (tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME).glob('keystore-*')] == [
        'keystore-m_5326_3600_31337_0_0']
    registration, *consolidations = _entries(tmp_path)
    assert registration['bls_pubkey'] == target and registration['sweep_threshold'] == 64
    assert [entry['bls_pubkey'] for entry in consolidations] == [_pubkey(1), _pubkey(2)]
    for entry in consolidations:
        assert entry['target_pubkey'] == target and 'sweep_threshold' not in entry
        assert _calldata(entry) == bytes.fromhex(entry['bls_pubkey'][2:]) + bytes(32) + bytes.fromhex(target[2:])
        assert verify_pq_registration_entry(entry, _devnet_setting()) is True
    assert 'Submit the registrations before the consolidations' in res.output
    assert 'leaf 0' in res.output


@needs_lean_pq
def test_targets_list_mixes_self_none_and_external(tmp_path: Path) -> None:
    res = _invoke('--num_keys', '3', '--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path),
                  '--consolidation_targets', f'{EXTERNAL_TARGET}, SELF, none')
    assert res.exit_code == 0, res.output
    entries = _entries(tmp_path)
    # Registrations first, then consolidations
    assert [(entry['bls_pubkey'], entry.get('target_pubkey')) for entry in entries] == [
        (_pubkey(1), None), (_pubkey(2), None), (_pubkey(0), EXTERNAL_TARGET)]
    assert len(_keystore_pubkeys(tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)) == 2


def test_consolidation_only_run_builds_nothing(tmp_path: Path) -> None:
    res = _invoke('--num_keys', '2', '--folder', str(tmp_path), '--consolidation_targets', EXTERNAL_TARGET)
    assert res.exit_code == 0, res.output
    assert not (tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME).exists()
    entries = _entries(tmp_path)
    assert [entry['target_pubkey'] for entry in entries] == [EXTERNAL_TARGET] * 2
    assert all(len(_calldata(entry)) == CONSOLIDATION_CALLDATA_LENGTH for entry in entries)
    assert 'leaf 0' not in res.output and 'leanXMSS keystores' not in res.output


def test_at_most_63_consolidations_per_target(tmp_path: Path) -> None:
    def sources(count: int) -> str:
        return ','.join('0x' + bytes([i + 1]).hex() * 48 for i in range(count))

    res = _invoke('--bls_pubkeys', sources(63), '--folder', str(tmp_path), '--consolidation_targets', EXTERNAL_TARGET)
    assert res.exit_code == 0, res.output
    assert len(_entries(tmp_path)) == 63
    res = _invoke('--bls_pubkeys', sources(64), '--folder', str(tmp_path), '--consolidation_targets', EXTERNAL_TARGET)
    assert res.exit_code != 0
    assert 'at most 63 can consolidate into one target' in str(res.exception)


@pytest.mark.parametrize('args, error', [
    (['--num_keys', '3', '--sweep_thresholds', '32,64'], '--sweep_thresholds has 2 values'),
    (['--num_keys', '3', '--consolidation_targets', f'{EXTERNAL_TARGET},none'], '--consolidation_targets has 2'),
    (['--num_keys', '2', '--consolidation_targets', f'self,{EXTERNAL_TARGET}', '--sweep_thresholds', 'none,64'],
     'Validator 1 consolidates into another validator'),
    (['--sweep_thresholds', '31'], 'Invalid sweep threshold 31'),
    (['--sweep_thresholds', '2049'], 'Invalid sweep threshold 2049'),
    (['--sweep_thresholds', 'lots'], 'Invalid sweep threshold lots'),
    (['--consolidation_targets', '0x1234'], 'Invalid consolidation target'),
    (['--role', 'builder', '--sweep_thresholds', '64'], 'for validators only'),
    (['--role', 'builder', '--consolidation_targets', EXTERNAL_TARGET], 'for validators only'),
])
def test_threshold_and_target_errors(tmp_path: Path, args: list[str], error: str) -> None:
    res = _invoke('--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path), *args)
    assert res.exit_code != 0
    assert error in str(res.exception) + res.output
    assert not (tmp_path / DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME).exists()


@needs_lean_pq
def test_reuse_with_thresholds(tmp_path: Path) -> None:
    keystores, _ = _build_validators(tmp_path)
    regs = tmp_path / 'reuse'
    regs.mkdir()
    res = _invoke('--num_keys', '2', '--devnet_leanxmss_leaves', '16', '--pq_keystores_folder', str(keystores),
                  '--pq_registrations_folder', str(regs), '--sweep_thresholds', '32 2048')
    assert res.exit_code == 0, res.output
    assert [entry['sweep_threshold'] for entry in _entries(regs)] == [32, 2048]
