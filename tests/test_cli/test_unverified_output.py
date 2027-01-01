import concurrent.futures
import importlib
import json
from pathlib import Path

from click.testing import CliRunner
from py_ecc.bls import G2ProofOfPossession as bls
import pytest

from ethstaker_deposit.credentials import Credential, CredentialList
from ethstaker_deposit.deposit import cli
from ethstaker_deposit.settings import get_chain_setting
from ethstaker_deposit.utils.crypto import SHA256

MNEMONIC = 'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about'
PASSWORD = 'MyPasswordIs'
ADDRESS = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
BLS_WITHDRAWAL_CREDENTIALS = '0x00eca1f12f398e3ceef109f5f76d8e99f9105e800a90390f1a18895919fd4b3b'
EXISTING_MNEMONIC = ['existing-mnemonic', '--mnemonic', MNEMONIC, '--validator_start_index', '0',
                     '--num_validators', '1', '--keystore_password', PASSWORD, '--withdrawal_address', ADDRESS]
BUILDER = ['builder', '--mnemonic', MNEMONIC, '--builder_start_index', '0', '--num_builders', '1',
           '--builder_amount', '1', '--keystore_password', PASSWORD, '--withdrawal_address', ADDRESS]


def _reject(*args, **kwargs) -> bool:
    return False


@pytest.mark.parametrize('command', ['exit-transaction-mnemonic', 'generate-bls-to-execution-change'])
def test_each_key_is_shown_with_its_validator_index(tmp_path: Path, command: str) -> None:
    keys = [Credential(mnemonic=MNEMONIC, mnemonic_password='', index=index, amount=0,
                       chain_setting=get_chain_setting('hoodi'), hex_withdrawal_address=None) for index in (0, 1)]
    options = ['--epoch', '0', '--output_folder', str(tmp_path)] if command.startswith('exit') else [
        '--withdrawal_address', ADDRESS, '--bls_to_execution_changes_folder', str(tmp_path),
        '--bls_withdrawal_credentials_list', ','.join('00' + SHA256(key.withdrawal_pk).hex()[2:] for key in keys)]
    result = CliRunner().invoke(cli, [
        '--language', 'english', '--non_interactive', command, '--chain', 'hoodi', '--mnemonic', MNEMONIC,
        '--validator_start_index', '0', '--validator_indices', '7,5', *options])
    assert result.exit_code == 0, result.output
    assert f'7: 0x{keys[0].signing_pk.hex()}\n5: 0x{keys[1].signing_pk.hex()}\n' in result.output


@pytest.mark.parametrize('module, verifier, folder_option, args, kept', [
    ('generate_keys', 'verify_deposit_data_json', '--folder', EXISTING_MNEMONIC, 1),
    ('generate_keys', None, '--folder', EXISTING_MNEMONIC, 1),
    ('generate_builder_keys', 'verify_builder_deposit_data_json', '--folder', BUILDER, 1),
    ('generate_builder_keys', None, '--folder', BUILDER, 1),
    ('partial_deposit', 'validate_deposit', '--output_folder',
     ['partial-deposit', '--amount', '1', '--withdrawal_address', ADDRESS], 0),
    ('exit_transaction_keystore', 'verify_signed_exit_json', '--output_folder',
     ['exit-transaction-keystore', '--validator_index', '5', '--epoch', '0'], 0),
    ('exit_transaction_mnemonic', 'verify_signed_exit_json', '--output_folder',
     ['exit-transaction-mnemonic', '--mnemonic', MNEMONIC, '--validator_start_index', '0',
      '--validator_indices', '5,6', '--epoch', '0'], 0),
    ('generate_bls_to_execution_change', 'verify_bls_to_execution_change_json', '--bls_to_execution_changes_folder',
     ['generate-bls-to-execution-change', '--mnemonic', MNEMONIC, '--validator_start_index', '0',
      '--validator_indices', '5', '--bls_withdrawal_credentials_list', BLS_WITHDRAWAL_CREDENTIALS,
      '--withdrawal_address', ADDRESS], 0),
    ('generate_bls_to_execution_change_keystore', 'verify_bls_to_execution_change_keystore_json', '--output_folder',
     ['generate-bls-to-execution-change-keystore', '--validator_index', '5', '--withdrawal_address', ADDRESS], 0),
    ('pq_registration', 'verify_pq_registration_data_json', '--folder',
     ['pq-registration', '--bls_pubkeys', '0x' + bls.SkToPk(1).hex(),
      '--consolidation_targets', '0x' + bls.SkToPk(2).hex()], 0),
])
def test_unverified_output_is_deleted(tmp_path: Path, monkeypatch, module: str, verifier: str | None,
                                      folder_option: str, args: list[str], kept: int) -> None:
    # Threads instead of processes, which would not see the replaced verifier
    monkeypatch.setattr(concurrent.futures, 'ProcessPoolExecutor', concurrent.futures.ThreadPoolExecutor)
    monkeypatch.setattr('ethstaker_deposit.credentials._init_worker', lambda: None)  # signals: main thread only
    if verifier is None:
        monkeypatch.setattr(CredentialList, 'verify_keystores', _reject)
    else:
        monkeypatch.setattr(importlib.import_module(f'ethstaker_deposit.cli.{module}'), verifier, _reject)
    if any(arg.endswith('-keystore') or arg == 'partial-deposit' for arg in args):
        credential = Credential(mnemonic=MNEMONIC, mnemonic_password='', index=0, amount=0,
                                chain_setting=get_chain_setting('hoodi'), hex_withdrawal_address=None)
        keystore = credential.save_signing_keystore(PASSWORD, str(tmp_path), 1)
        args = [*args, '--keystore', keystore, '--keystore_password', PASSWORD]
    output = tmp_path / 'output'
    output.mkdir()

    result = CliRunner().invoke(cli, ['--language', 'english', '--non_interactive', *args, '--chain', 'hoodi',
                                      folder_option, str(output)])

    assert result.exit_code == 1
    assert 'erif' in str(result.exception), result.output  # stopped by the verification, not before it
    assert 'Deleted, because its verification did not succeed' in result.output
    files = [path.name for path in output.rglob('*') if path.is_file()]
    assert len(files) == kept, files
    assert all(name.startswith('keystore-m_12381_') for name in files)  # keystores are never deleted


@pytest.mark.parametrize('folder_option, args', [
    ('--output_folder', ['partial-deposit', '--amount', '1', '--withdrawal_address', ADDRESS, '--chain', 'hoodi']),
    ('--output_folder', ['exit-transaction-keystore', '--validator_index', '5', '--epoch', '0', '--chain', 'hoodi']),
    ('--output_folder', ['generate-bls-to-execution-change-keystore', '--validator_index', '5',
                         '--withdrawal_address', ADDRESS, '--chain', 'hoodi']),
    (None, ['test-keystore']),
])
def test_keystore_with_another_pubkey_is_refused(tmp_path: Path, folder_option: str | None, args: list[str]) -> None:
    credentials = [Credential(mnemonic=MNEMONIC, mnemonic_password='', index=index, amount=0,
                              chain_setting=get_chain_setting('hoodi'), hex_withdrawal_address=None)
                   for index in range(2)]
    keystore = Path(credentials[0].save_signing_keystore(PASSWORD, str(tmp_path), 1))
    keystore.chmod(0o600)
    keystore.write_text(json.dumps({**json.loads(keystore.read_text()), 'pubkey': credentials[1].signing_pk.hex()}))

    result = CliRunner().invoke(cli, ['--language', 'english', '--non_interactive', *args,
                                      '--keystore', str(keystore), '--keystore_password', PASSWORD,
                                      *([folder_option, str(tmp_path)] if folder_option else [])])

    assert result.exit_code == 1
    assert 'public key in this keystore file is not the one of its private key' in str(result.exception)
    assert [path for path in tmp_path.rglob('*') if path.is_file()] == [keystore]
