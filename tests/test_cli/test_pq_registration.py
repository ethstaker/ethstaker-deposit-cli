import json
from pathlib import Path

from click.testing import CliRunner
import pytest

from ethstaker_deposit.deposit import cli
from ethstaker_deposit.key_handling.key_derivation.pq_tree import leanxmss_available
from ethstaker_deposit.pq_registration import (
    BUILDER_CALLDATA_LENGTH,
    VALIDATOR_CALLDATA_LENGTH,
    verify_pq_registration_entry,
)
from ethstaker_deposit.settings import get_devnet_chain_setting
from ethstaker_deposit.utils.constants import DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME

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


@pytest.mark.skipif(not leanxmss_available(), reason='py-lean-pq is not available on this platform')
def test_pq_registration_validator_and_builder_cli(tmp_path: Path) -> None:
    runner = CliRunner()

    val_dir = tmp_path / 'val'
    val_dir.mkdir()
    res_val = runner.invoke(
        cli,
        [
            '--language', 'english',
            '--non_interactive',
            'pq-registration',
            '--role', 'validator',
            '--devnet_chain_setting', DEVNET_JSON,
            '--mnemonic', MNEMONIC_24,
            '--start_index', '0',
            '--num_keys', '2',
            '--devnet_leanxmss_leaves', '16',
            '--folder', str(val_dir),
        ],
    )
    assert res_val.exit_code == 0, res_val.output
    val_out = val_dir / DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME
    entries = json.loads(next(val_out.glob('pq_registration_data-*.json')).read_text(encoding='utf-8'))
    assert len(entries) == 2
    for entry in entries:
        assert entry['role'] == 'validator'
        assert 'vrf_root' in entry
        assert len(bytes.fromhex(entry['calldata'][2:])) == VALIDATOR_CALLDATA_LENGTH
        assert verify_pq_registration_entry(entry, _devnet_setting(31337)) is True

    bldr_dir = tmp_path / 'bldr'
    bldr_dir.mkdir()
    res_bldr = runner.invoke(
        cli,
        [
            '--language', 'english',
            '--non_interactive',
            'pq-registration',
            '--role', 'builder',
            '--devnet_chain_setting', DEVNET_JSON,
            '--mnemonic', MNEMONIC_24,
            '--bls_pubkeys', SAMPLE_BLS_PUBKEY,
            '--devnet_leanxmss_leaves', '16',
            '--folder', str(bldr_dir),
        ],
    )
    assert res_bldr.exit_code == 0, res_bldr.output
    bldr_out = bldr_dir / DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME
    bldr_entries = json.loads(next(bldr_out.glob('pq_registration_data-*.json')).read_text(encoding='utf-8'))
    assert len(bldr_entries) == 1
    assert bldr_entries[0]['bls_pubkey'] == SAMPLE_BLS_PUBKEY
    assert 'vrf_root' not in bldr_entries[0]
    assert len(bytes.fromhex(bldr_entries[0]['calldata'][2:])) == BUILDER_CALLDATA_LENGTH
    assert verify_pq_registration_entry(bldr_entries[0], _devnet_setting(31337)) is True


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
    for opt in ('--role', '--bls_pubkeys', '--devnet_leanxmss_leaves'):
        assert opt in res.output
