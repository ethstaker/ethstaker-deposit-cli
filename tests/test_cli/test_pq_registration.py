import json
from pathlib import Path

from click.testing import CliRunner
import pytest

from ethstaker_deposit.credentials import Credential
from ethstaker_deposit.deposit import cli
from ethstaker_deposit.key_handling.key_derivation.pq_tree import leanxmss_available
from ethstaker_deposit.pq_registration import (
    BUILDER_CALLDATA_LENGTH,
    VALIDATOR_CALLDATA_LENGTH,
    verify_pq_registration_entry,
)
from ethstaker_deposit.settings import get_devnet_chain_setting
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
    return ['0x' + json.loads(f.read_text(encoding='utf-8'))['pubkey'] for f in sorted(keystore_folder.glob('*.json'))]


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
        'keystore-m_5326_3600_31337_0_0', 'keystore-m_5326_3600_31337_0_1']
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
    assert 'leaf 0' in res.output.rsplit('Success!', 1)[1]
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
def test_reuse_ambiguous_keystore(tmp_path: Path) -> None:
    keystores, _ = _build_validators(tmp_path)
    first = sorted(keystores.glob('*.json'))[0]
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
