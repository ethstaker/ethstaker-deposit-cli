import json
import os
import pytest
import time

from decimal import Decimal
from click.testing import CliRunner

from eth_utils import to_normalized_address, decode_hex
from py_ecc.bls import G2ProofOfPossession as bls

from ethstaker_deposit.cli import partial_deposit
from ethstaker_deposit.credentials import Credential
from ethstaker_deposit.deposit import cli
from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.settings import get_chain_setting, get_devnet_chain_setting
from ethstaker_deposit.utils.constants import (
    DEFAULT_PARTIAL_DEPOSIT_FOLDER_NAME,
    DEFAULT_VALIDATOR_KEYS_FOLDER_NAME,
    EXECUTION_ADDRESS_WITHDRAWAL_PREFIX,
    COMPOUNDING_WITHDRAWAL_PREFIX,
    DEFAULT_ACTIVATION_AMOUNT,
    ETH2GWEI,
)
from ethstaker_deposit.utils.export_data import export_deposit_data_json
from ethstaker_deposit.utils.ssz import (
    DepositData,
    DepositMessage,
    compute_deposit_domain,
    compute_signing_root,
)
from .helpers import clean_key_folder, clean_partial_deposit_folder
from tests.shared_helpers import clean_folder, get_permissions


@pytest.mark.parametrize(
    'amount',
    [
        ("32"),
        ("1"),
        ("432.123456789"),
        ("2048"),
    ]
)
def test_partial_deposit(amount: str) -> None:
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    partial_deposit_folder = os.path.join(my_folder_path, DEFAULT_PARTIAL_DEPOSIT_FOLDER_NAME)
    clean_partial_deposit_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)
    if not os.path.exists(partial_deposit_folder):
        os.mkdir(partial_deposit_folder)

    chain_settings = get_chain_setting()
    password = "MyPasswordIs"
    withdrawal_address = "0xcd60A5f152724480c3a95E4Ff4dacEEf4074854d"
    mnemonic = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"

    credential = Credential(mnemonic=mnemonic,
                            mnemonic_password="",
                            index=0,
                            amount=32000000000,
                            chain_setting=chain_settings,
                            hex_withdrawal_address=to_normalized_address(withdrawal_address),
                            compounding=False)

    keystore_file_folder = credential.save_signing_keystore(password, partial_deposit_folder, time.time())

    runner = CliRunner()
    inputs = ['english', 'hoodi', password, amount, withdrawal_address, withdrawal_address, 'no']
    data = '\n'.join(inputs) + '\n'
    arguments = [
        '--ignore_connectivity',
        'partial-deposit',
        '--keystore', keystore_file_folder,
        '--output_folder', my_folder_path,
    ]
    result = runner.invoke(cli, arguments, input=data)
    assert result.exit_code == 0

    _, _, folder_files = next(os.walk(partial_deposit_folder))

    deposit_files = [deposit_file for deposit_file in folder_files if deposit_file.startswith('bls_deposit_data')]

    assert len(deposit_files) == 1

    deposit_file = deposit_files[0]
    with open(partial_deposit_folder + '/' + deposit_file, encoding='utf-8') as f:
        deposits_dict = json.load(f)
    for deposit in deposits_dict:
        withdrawal_credentials = bytes.fromhex(deposit['withdrawal_credentials'])
        assert withdrawal_credentials == (
            EXECUTION_ADDRESS_WITHDRAWAL_PREFIX + b'\x00' * 11 + decode_hex(withdrawal_address)
        )
        result_amount = deposit['amount']
        assert result_amount == int(Decimal(amount) * ETH2GWEI)

    if os.name == 'posix':
        assert get_permissions(partial_deposit_folder, deposit_files[0]) == '0o400'

    clean_partial_deposit_folder(my_folder_path)


@pytest.mark.parametrize(
    'amount',
    [
        ("32"),
        ("1"),
        ("0.03125"),
        ("64"),
    ]
)
def test_gnosis_partial_deposit(amount: str) -> None:
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    partial_deposit_folder = os.path.join(my_folder_path, DEFAULT_PARTIAL_DEPOSIT_FOLDER_NAME)
    clean_partial_deposit_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)
    if not os.path.exists(partial_deposit_folder):
        os.mkdir(partial_deposit_folder)

    chain_settings = get_chain_setting('gnosis')
    password = "MyPasswordIs"
    withdrawal_address = "0xcd60A5f152724480c3a95E4Ff4dacEEf4074854d"
    mnemonic = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"

    credential = Credential(mnemonic=mnemonic,
                            mnemonic_password="",
                            index=0,
                            amount=32000000000,
                            chain_setting=chain_settings,
                            hex_withdrawal_address=to_normalized_address(withdrawal_address),
                            compounding=False)

    keystore_file_folder = credential.save_signing_keystore(password, partial_deposit_folder, time.time())

    runner = CliRunner()
    inputs = ['english', 'gnosis', password, amount, withdrawal_address, withdrawal_address, 'no']
    data = '\n'.join(inputs) + '\n'
    arguments = [
        '--ignore_connectivity',
        'partial-deposit',
        '--keystore', keystore_file_folder,
        '--output_folder', my_folder_path,
    ]
    result = runner.invoke(cli, arguments, input=data)
    assert result.exit_code == 0

    _, _, folder_files = next(os.walk(partial_deposit_folder))

    deposit_files = [deposit_file for deposit_file in folder_files if deposit_file.startswith('bls_deposit_data')]

    assert len(deposit_files) == 1

    deposit_file = deposit_files[0]
    with open(partial_deposit_folder + '/' + deposit_file, encoding='utf-8') as f:
        deposits_dict = json.load(f)
    for deposit in deposits_dict:
        withdrawal_credentials = bytes.fromhex(deposit['withdrawal_credentials'])
        assert withdrawal_credentials == (
            EXECUTION_ADDRESS_WITHDRAWAL_PREFIX + b'\x00' * 11 + decode_hex(withdrawal_address)
        )
        result_amount = deposit['amount']
        assert result_amount == int(Decimal(amount) * chain_settings.MULTIPLIER * ETH2GWEI)

    if os.name == 'posix':
        assert get_permissions(partial_deposit_folder, deposit_files[0]) == '0o400'

    clean_partial_deposit_folder(my_folder_path)


def test_partial_deposit_compounding() -> None:
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    partial_deposit_folder = os.path.join(my_folder_path, DEFAULT_PARTIAL_DEPOSIT_FOLDER_NAME)
    clean_partial_deposit_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)
    if not os.path.exists(partial_deposit_folder):
        os.mkdir(partial_deposit_folder)

    chain_settings = get_chain_setting()
    password = "MyPasswordIs"
    withdrawal_address = "0xcd60A5f152724480c3a95E4Ff4dacEEf4074854d"
    mnemonic = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"

    credential = Credential(mnemonic=mnemonic,
                            mnemonic_password="",
                            index=0,
                            amount=32000000000,
                            chain_setting=chain_settings,
                            hex_withdrawal_address=to_normalized_address(withdrawal_address),
                            compounding=False)

    keystore_file_folder = credential.save_signing_keystore(password, partial_deposit_folder, time.time())

    runner = CliRunner()
    inputs = ['english', 'hoodi', password, '32', withdrawal_address, withdrawal_address, 'yes']
    data = '\n'.join(inputs)
    arguments = [
        '--ignore_connectivity',
        'partial-deposit',
        '--keystore', keystore_file_folder,
        '--output_folder', my_folder_path,
    ]
    result = runner.invoke(cli, arguments, input=data)
    assert result.exit_code == 0

    _, _, folder_files = next(os.walk(partial_deposit_folder))

    deposit_files = [deposit_file for deposit_file in folder_files if deposit_file.startswith('bls_deposit_data')]

    assert len(deposit_files) == 1

    deposit_file = deposit_files[0]
    with open(partial_deposit_folder + '/' + deposit_file, encoding='utf-8') as f:
        deposits_dict = json.load(f)
    for deposit in deposits_dict:
        withdrawal_credentials = bytes.fromhex(deposit['withdrawal_credentials'])
        assert withdrawal_credentials == (
            COMPOUNDING_WITHDRAWAL_PREFIX + b'\x00' * 11 + decode_hex(withdrawal_address)
        )
        amount = deposit['amount']
        assert amount == DEFAULT_ACTIVATION_AMOUNT * ETH2GWEI

    if os.name == 'posix':
        assert get_permissions(partial_deposit_folder, deposit_files[0]) == '0o400'

    clean_partial_deposit_folder(my_folder_path)


def test_gnosis_partial_deposit_compounding() -> None:
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    partial_deposit_folder = os.path.join(my_folder_path, DEFAULT_PARTIAL_DEPOSIT_FOLDER_NAME)
    clean_partial_deposit_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)
    if not os.path.exists(partial_deposit_folder):
        os.mkdir(partial_deposit_folder)

    chain_settings = get_chain_setting('gnosis')
    password = "MyPasswordIs"
    withdrawal_address = "0xcd60A5f152724480c3a95E4Ff4dacEEf4074854d"
    mnemonic = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"

    credential = Credential(mnemonic=mnemonic,
                            mnemonic_password="",
                            index=0,
                            amount=32000000000,
                            chain_setting=chain_settings,
                            hex_withdrawal_address=to_normalized_address(withdrawal_address),
                            compounding=False)

    keystore_file_folder = credential.save_signing_keystore(password, partial_deposit_folder, time.time())

    runner = CliRunner()
    inputs = ['english', 'gnosis', password, '1', withdrawal_address, withdrawal_address, 'yes']
    data = '\n'.join(inputs)
    arguments = [
        '--ignore_connectivity',
        'partial-deposit',
        '--keystore', keystore_file_folder,
        '--output_folder', my_folder_path,
    ]
    result = runner.invoke(cli, arguments, input=data)
    assert result.exit_code == 0

    _, _, folder_files = next(os.walk(partial_deposit_folder))

    deposit_files = [deposit_file for deposit_file in folder_files if deposit_file.startswith('bls_deposit_data')]

    assert len(deposit_files) == 1

    deposit_file = deposit_files[0]
    with open(partial_deposit_folder + '/' + deposit_file, encoding='utf-8') as f:
        deposits_dict = json.load(f)
    for deposit in deposits_dict:
        withdrawal_credentials = bytes.fromhex(deposit['withdrawal_credentials'])
        assert withdrawal_credentials == (
            COMPOUNDING_WITHDRAWAL_PREFIX + b'\x00' * 11 + decode_hex(withdrawal_address)
        )
        amount = deposit['amount']
        assert amount == chain_settings.MIN_ACTIVATION_AMOUNT * chain_settings.MULTIPLIER * ETH2GWEI

    if os.name == 'posix':
        assert get_permissions(partial_deposit_folder, deposit_files[0]) == '0o400'

    clean_partial_deposit_folder(my_folder_path)


def test_partial_deposit_matches_existing_mnemonic_deposit() -> None:
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    validator_key_folder = os.path.join(my_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    partial_deposit_folder = os.path.join(my_folder_path, DEFAULT_PARTIAL_DEPOSIT_FOLDER_NAME)
    clean_partial_deposit_folder(my_folder_path)
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)

    password = "MyPasswordIs"
    withdrawal_address = "0xcd60A5f152724480c3a95E4Ff4dacEEf4074854d"

    runner = CliRunner()
    arguments = [
        '--language', 'english',
        '--non_interactive',
        'existing-mnemonic',
        '--num_validators', '1',
        '--mnemonic', "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about",
        '--validator_start_index', '1',
        '--chain', 'hoodi',
        '--keystore_password', password,
        '--withdrawal_address', f"{withdrawal_address}",
        '--regular_withdrawal',
        '--folder', my_folder_path,
    ]
    data = '\n'
    result = runner.invoke(cli, arguments, input=data)
    assert result.exit_code == 0

    _, _, validator_key_files = next(os.walk(validator_key_folder))

    key_files = [key_file for key_file in validator_key_files if key_file.startswith('keystore-m_12381_')]

    deposit_files = [key_file for key_file in validator_key_files if key_file.startswith('bls_deposit_data')]

    assert len(key_files) == 1
    assert len(deposit_files) == 1
    key_file_location = os.path.join(validator_key_folder, key_files[0])

    inputs = ['english', 'hoodi', password, "32", withdrawal_address, withdrawal_address, 'no']
    data = '\n'.join(inputs) + '\n'
    arguments = [
        '--ignore_connectivity',
        'partial-deposit',
        '--keystore', key_file_location,
        '--output_folder', my_folder_path,
    ]
    result = runner.invoke(cli, arguments, input=data)
    assert result.exit_code == 0

    _, _, folder_files = next(os.walk(partial_deposit_folder))

    partial_deposit_files = [file for file in folder_files if file.startswith('bls_deposit_data')]

    assert len(partial_deposit_files) == 1

    with open(os.path.join(validator_key_folder, deposit_files[0]), encoding='utf-8') as file1:
        deposit_contents = file1.read()

    with open(os.path.join(partial_deposit_folder, partial_deposit_files[0]), encoding='utf-8') as file2:
        partial_deposit_contents = file2.read()

    assert deposit_contents == partial_deposit_contents

    if os.name == 'posix':
        assert get_permissions(partial_deposit_folder, partial_deposit_files[0]) == '0o400'

    clean_folder(my_folder_path, validator_key_folder, True)
    clean_partial_deposit_folder(my_folder_path)


def test_partial_deposit_does_not_match_if_amount_differs() -> None:
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    validator_key_folder = os.path.join(my_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    partial_deposit_folder = os.path.join(my_folder_path, DEFAULT_PARTIAL_DEPOSIT_FOLDER_NAME)
    clean_partial_deposit_folder(my_folder_path)
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)

    password = "MyPasswordIs"
    withdrawal_address = "0xcd60A5f152724480c3a95E4Ff4dacEEf4074854d"

    runner = CliRunner()
    arguments = [
        '--language', 'english',
        '--non_interactive',
        'existing-mnemonic',
        '--num_validators', '1',
        '--mnemonic', "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about",
        '--validator_start_index', '1',
        '--chain', 'hoodi',
        '--keystore_password', password,
        '--withdrawal_address', f"{withdrawal_address}",
        '--regular_withdrawal',
        '--folder', my_folder_path,
    ]
    data = '\n'
    result = runner.invoke(cli, arguments, input=data)
    assert result.exit_code == 0

    _, _, validator_key_files = next(os.walk(validator_key_folder))

    key_files = [key_file for key_file in validator_key_files if key_file.startswith('keystore-m_12381_')]

    deposit_files = [key_file for key_file in validator_key_files if key_file.startswith('bls_deposit_data')]

    assert len(key_files) == 1
    assert len(deposit_files) == 1
    key_file_location = os.path.join(validator_key_folder, key_files[0])

    inputs = ['english', 'hoodi', password, "33", withdrawal_address, withdrawal_address, 'no']
    data = '\n'.join(inputs) + '\n'
    arguments = [
        '--ignore_connectivity',
        'partial-deposit',
        '--keystore', key_file_location,
        '--output_folder', my_folder_path,
    ]
    result = runner.invoke(cli, arguments, input=data)
    assert result.exit_code == 0

    _, _, folder_files = next(os.walk(partial_deposit_folder))

    partial_deposit_files = [file for file in folder_files if file.startswith('bls_deposit_data')]

    assert len(partial_deposit_files) == 1

    with open(os.path.join(validator_key_folder, deposit_files[0]), encoding='utf-8') as file1:
        deposit_contents = file1.read()

    with open(os.path.join(partial_deposit_folder, partial_deposit_files[0]), encoding='utf-8') as file2:
        partial_deposit_contents = file2.read()

    assert deposit_contents != partial_deposit_contents
    deposit_contents_dict = json.loads(deposit_contents)[0]
    partial_deposit_contents_dict = json.loads(partial_deposit_contents)[0]
    assert deposit_contents_dict["pubkey"] == partial_deposit_contents_dict["pubkey"]
    assert deposit_contents_dict["withdrawal_credentials"] == partial_deposit_contents_dict["withdrawal_credentials"]
    assert deposit_contents_dict["amount"] != partial_deposit_contents_dict["amount"]
    assert deposit_contents_dict["signature"] != partial_deposit_contents_dict["signature"]
    assert deposit_contents_dict["deposit_message_root"] != partial_deposit_contents_dict["deposit_message_root"]
    assert deposit_contents_dict["deposit_data_root"] != partial_deposit_contents_dict["deposit_data_root"]
    assert deposit_contents_dict["fork_version"] == partial_deposit_contents_dict["fork_version"]
    assert deposit_contents_dict["network_name"] == partial_deposit_contents_dict["network_name"]
    assert deposit_contents_dict["deposit_cli_version"] == partial_deposit_contents_dict["deposit_cli_version"]

    if os.name == 'posix':
        assert get_permissions(partial_deposit_folder, partial_deposit_files[0]) == '0o400'

    clean_folder(my_folder_path, validator_key_folder, True)
    clean_partial_deposit_folder(my_folder_path)


@pytest.mark.parametrize(
    'amount',
    [
        ("32"),
        ("1"),
    ]
)
def test_partial_deposit_custom_network(amount: str) -> None:
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    partial_deposit_folder = os.path.join(my_folder_path, DEFAULT_PARTIAL_DEPOSIT_FOLDER_NAME)
    clean_partial_deposit_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)
    if not os.path.exists(partial_deposit_folder):
        os.mkdir(partial_deposit_folder)

    devnet_chain = {
        "network_name": "hoodicopy",
        "genesis_fork_version": "20000910",
        "exit_fork_version": "04017000",
        "genesis_validator_root": "212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f"
    }
    devnet_chain_setting = json.dumps(devnet_chain)

    password = "MyPasswordIs"
    withdrawal_address = "0xcd60A5f152724480c3a95E4Ff4dacEEf4074854d"
    mnemonic = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"

    credential = Credential(mnemonic=mnemonic,
                            mnemonic_password="",
                            index=0,
                            amount=32000000000,
                            chain_setting=get_devnet_chain_setting(**devnet_chain),
                            hex_withdrawal_address=to_normalized_address(withdrawal_address),
                            compounding=False)

    keystore_file_folder = credential.save_signing_keystore(password, partial_deposit_folder, time.time())

    runner = CliRunner()
    inputs = ['english', password, amount, withdrawal_address, withdrawal_address, 'no']
    data = '\n'.join(inputs) + '\n'
    arguments = [
        '--ignore_connectivity',
        'partial-deposit',
        '--keystore', keystore_file_folder,
        '--output_folder', my_folder_path,
        '--devnet_chain_setting', devnet_chain_setting,
    ]
    result = runner.invoke(cli, arguments, input=data)
    assert result.exit_code == 0

    _, _, folder_files = next(os.walk(partial_deposit_folder))

    deposit_files = [deposit_file for deposit_file in folder_files if deposit_file.startswith('bls_deposit_data')]

    assert len(deposit_files) == 1

    if os.name == 'posix':
        assert get_permissions(partial_deposit_folder, deposit_files[0]) == '0o400'

    clean_partial_deposit_folder(my_folder_path)


def test_invalid_custom_network_json() -> None:
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    partial_deposit_folder = os.path.join(my_folder_path, DEFAULT_PARTIAL_DEPOSIT_FOLDER_NAME)
    clean_partial_deposit_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)
    if not os.path.exists(partial_deposit_folder):
        os.mkdir(partial_deposit_folder)

    devnet_chain = {
        "network_name": "hoodicopy",
        "genesis_fork_version": "20000910",
        "exit_fork_version": "04017000",
        "genesis_validator_root": "212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f"
    }
    devnet_chain_setting = 'abcd'

    password = "MyPasswordIs"
    withdrawal_address = "0xcd60A5f152724480c3a95E4Ff4dacEEf4074854d"
    mnemonic = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"

    credential = Credential(mnemonic=mnemonic,
                            mnemonic_password="",
                            index=0,
                            amount=32000000000,
                            chain_setting=get_devnet_chain_setting(**devnet_chain),
                            hex_withdrawal_address=to_normalized_address(withdrawal_address),
                            compounding=False)

    keystore_file_folder = credential.save_signing_keystore(password, partial_deposit_folder, time.time())

    runner = CliRunner()
    inputs = ['english', password, '32', withdrawal_address, withdrawal_address, 'no']
    data = '\n'.join(inputs)
    arguments = [
        '--ignore_connectivity',
        'partial-deposit',
        '--keystore', keystore_file_folder,
        '--output_folder', my_folder_path,
        '--devnet_chain_setting', devnet_chain_setting,
    ]
    result = runner.invoke(cli, arguments, input=data)
    assert result.exit_code == 1

    _, _, folder_files = next(os.walk(partial_deposit_folder))

    deposit_files = [deposit_file for deposit_file in folder_files if deposit_file.startswith('bls_deposit_data')]

    assert len(deposit_files) == 0

    clean_partial_deposit_folder(my_folder_path)


def test_partial_deposit_rejects_substituted_deposit(monkeypatch) -> None:
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    partial_deposit_folder = os.path.join(my_folder_path, DEFAULT_PARTIAL_DEPOSIT_FOLDER_NAME)
    clean_partial_deposit_folder(my_folder_path)
    os.makedirs(partial_deposit_folder, exist_ok=True)

    chain_settings = get_chain_setting()
    password = "MyPasswordIs"
    withdrawal_address = "0xcd60A5f152724480c3a95E4Ff4dacEEf4074854d"
    mnemonic = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"
    credential = Credential(mnemonic=mnemonic,
                            mnemonic_password="",
                            index=0,
                            amount=32000000000,
                            chain_setting=chain_settings,
                            hex_withdrawal_address=to_normalized_address(withdrawal_address),
                            compounding=False)
    keystore_file_folder = credential.save_signing_keystore(password, partial_deposit_folder, time.time())

    # Write a valid, self-consistent deposit for another validator key instead of the operator's
    def export_attacker_deposit(folder, timestamp, deposit_data):
        message = DepositMessage(
            pubkey=bls.SkToPk(42),
            withdrawal_credentials=deposit_data[0]['withdrawal_credentials'],
            amount=deposit_data[0]['amount'],
        )
        domain = compute_deposit_domain(fork_version=chain_settings.GENESIS_FORK_VERSION)
        signed = DepositData(**message.as_dict(), signature=bls.Sign(42, compute_signing_root(message, domain)))
        attacker_deposit = dict(deposit_data[0], **signed.as_dict(), deposit_data_root=signed.hash_tree_root)
        return export_deposit_data_json(folder, timestamp, [attacker_deposit])

    monkeypatch.setattr(partial_deposit, 'export_deposit_data_json', export_attacker_deposit)

    runner = CliRunner()
    inputs = ['english', 'mainnet', password, '32', withdrawal_address, withdrawal_address, 'no']
    arguments = [
        '--ignore_connectivity',
        'partial-deposit',
        '--keystore', keystore_file_folder,
        '--output_folder', my_folder_path,
    ]
    result = runner.invoke(cli, arguments, input='\n'.join(inputs) + '\n')
    assert result.exit_code == 1
    assert isinstance(result.exception, ValidationError)
    assert 'Success' not in result.output

    clean_partial_deposit_folder(my_folder_path)


@pytest.mark.parametrize('command', ['partial-deposit', 'existing-mnemonic'])
def test_amount_before_chain(tmp_path, command: str) -> None:
    mnemonic = 'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about'
    credential = Credential(mnemonic=mnemonic, mnemonic_password='', index=0, amount=0,
                            chain_setting=get_chain_setting('gnosis'), hex_withdrawal_address=None)
    if command == 'partial-deposit':
        options = ['--keystore', credential.save_signing_keystore('MyPasswordIs', str(tmp_path), 1),
                   '--output_folder', str(tmp_path)]
    else:
        options = ['--mnemonic', mnemonic, '--validator_start_index', '0', '--num_validators', '1',
                   '--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path)]

    def run(amount: str):
        return CliRunner().invoke(cli, [
            '--language', 'english', '--non_interactive', command, '--amount', amount, '--chain', 'gnosis',
            '--keystore_password', 'MyPasswordIs', '--withdrawal_address', '0x' + '34' * 20, *options])

    result = run('100')
    assert isinstance(result.exception, ValidationError)
    assert 'The max deposit amount is' in str(result.exception)
    assert not list(tmp_path.rglob('bls_deposit_data-*.json'))

    result = run('0.5')
    assert result.exit_code == 0, result.exception
    deposit_file, = tmp_path.rglob('bls_deposit_data-*.json')
    assert json.loads(deposit_file.read_text())[0]['amount'] == 16 * ETH2GWEI
