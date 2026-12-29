import json
import os
import time

from click.testing import CliRunner

from eth_utils import decode_hex
import pytest

from ethstaker_deposit.deposit import cli
from ethstaker_deposit.utils.constants import (
    DEFAULT_VALIDATOR_KEYS_FOLDER_NAME,
    EXECUTION_ADDRESS_WITHDRAWAL_PREFIX,
    COMPOUNDING_WITHDRAWAL_PREFIX,
    ETH2GWEI,
    DEFAULT_ACTIVATION_AMOUNT,
)
from .helpers import clean_key_folder
from tests.shared_helpers import expected_permissions, get_permissions, get_uuid


def test_existing_mnemonic_withdrawal_address() -> None:
    # Prepare folder
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)

    runner = CliRunner()
    withdrawal_address = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
    inputs = [
        'TREZOR',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        '2', '2', '5', 'hoodi', 'MyPasswordIs', 'MyPasswordIs', withdrawal_address, withdrawal_address, 'no', '']
    data = '\n'.join(inputs)
    arguments = [
        '--language', 'english',
        '--ignore_connectivity',
        'existing-mnemonic',
        '--folder', my_folder_path,
        '--mnemonic_password', 'TREZOR',
    ]
    result = runner.invoke(cli, arguments, input=data)

    assert result.exit_code == 0

    # Check files
    validator_keys_folder_path = os.path.join(my_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    _, _, key_files = next(os.walk(validator_keys_folder_path))

    deposit_file = [key_file for key_file in key_files if key_file.startswith('bls_deposit_data')][0]
    with open(validator_keys_folder_path + '/' + deposit_file, encoding='utf-8') as f:
        deposits_dict = json.load(f)
    for deposit in deposits_dict:
        withdrawal_credentials = bytes.fromhex(deposit['withdrawal_credentials'])
        assert withdrawal_credentials == (
            EXECUTION_ADDRESS_WITHDRAWAL_PREFIX + b'\x00' * 11 + decode_hex(withdrawal_address)
        )

    all_uuid = [
        get_uuid(validator_keys_folder_path + '/' + key_file)
        for key_file in key_files
        if key_file.startswith('keystore-m_12381_')
    ]
    assert len(set(all_uuid)) == 5

    # Verify file permissions
    if os.name == 'posix':
        for file_name in key_files:
            assert get_permissions(validator_keys_folder_path, file_name) == expected_permissions(file_name)
    # Clean up
    clean_key_folder(my_folder_path)


def test_existing_mnemonic_compounding_validators() -> None:
    # Prepare folder
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)

    runner = CliRunner()
    withdrawal_address = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
    inputs = [
        'TREZOR',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        '2', '2', '5', 'hoodi', 'MyPasswordIs', 'MyPasswordIs', withdrawal_address, withdrawal_address, 'yes', '', '']
    data = '\n'.join(inputs)
    arguments = [
        '--language', 'english',
        '--ignore_connectivity',
        'existing-mnemonic',
        '--folder', my_folder_path,
        '--mnemonic_password', 'TREZOR',
    ]
    result = runner.invoke(cli, arguments, input=data)

    assert result.exit_code == 0

    # Check files
    validator_keys_folder_path = os.path.join(my_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    _, _, key_files = next(os.walk(validator_keys_folder_path))

    deposit_file = [key_file for key_file in key_files if key_file.startswith('bls_deposit_data')][0]
    with open(validator_keys_folder_path + '/' + deposit_file, encoding='utf-8') as f:
        deposits_dict = json.load(f)
    for deposit in deposits_dict:
        withdrawal_credentials = bytes.fromhex(deposit['withdrawal_credentials'])
        assert withdrawal_credentials == (
            COMPOUNDING_WITHDRAWAL_PREFIX + b'\x00' * 11 + decode_hex(withdrawal_address)
        )
        amount = deposit['amount']
        assert amount == DEFAULT_ACTIVATION_AMOUNT * ETH2GWEI

    all_uuid = [
        get_uuid(validator_keys_folder_path + '/' + key_file)
        for key_file in key_files
        if key_file.startswith('keystore-m_12381_')
    ]
    assert len(set(all_uuid)) == 5

    # Verify file permissions
    if os.name == 'posix':
        for file_name in key_files:
            assert get_permissions(validator_keys_folder_path, file_name) == expected_permissions(file_name)
    # Clean up
    clean_key_folder(my_folder_path)


def test_existing_mnemonic_compounding_custom_amount() -> None:
    # Prepare folder
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)

    custom_amount = 1050

    runner = CliRunner()
    withdrawal_address = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
    inputs = [
        'TREZOR',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        '2', '2', '5', 'hoodi', 'MyPasswordIs', 'MyPasswordIs', withdrawal_address, withdrawal_address, 'yes', '']
    data = '\n'.join(inputs)
    arguments = [
        '--language', 'english',
        '--ignore_connectivity',
        'existing-mnemonic',
        '--folder', my_folder_path,
        '--amount', str(custom_amount),
        '--mnemonic_password', 'TREZOR',
    ]
    result = runner.invoke(cli, arguments, input=data)

    assert result.exit_code == 0

    # Check files
    validator_keys_folder_path = os.path.join(my_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    _, _, key_files = next(os.walk(validator_keys_folder_path))

    deposit_file = [key_file for key_file in key_files if key_file.startswith('bls_deposit_data')][0]
    with open(validator_keys_folder_path + '/' + deposit_file, encoding='utf-8') as f:
        deposits_dict = json.load(f)
    for deposit in deposits_dict:
        withdrawal_credentials = bytes.fromhex(deposit['withdrawal_credentials'])
        assert withdrawal_credentials == (
            COMPOUNDING_WITHDRAWAL_PREFIX + b'\x00' * 11 + decode_hex(withdrawal_address)
        )
        amount = deposit['amount']
        assert amount == (custom_amount * ETH2GWEI)

    all_uuid = [
        get_uuid(validator_keys_folder_path + '/' + key_file)
        for key_file in key_files
        if key_file.startswith('keystore-m_12381_')
    ]
    assert len(set(all_uuid)) == 5

    # Verify file permissions
    if os.name == 'posix':
        for file_name in key_files:
            assert get_permissions(validator_keys_folder_path, file_name) == expected_permissions(file_name)
    # Clean up
    clean_key_folder(my_folder_path)


def test_existing_mnemonic_compounding_cli_args() -> None:
    # Prepare folder
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)

    custom_amount = 247

    runner = CliRunner()
    withdrawal_address = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
    inputs = [
        'TREZOR',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        '2', '2', '5', 'hoodi', 'MyPasswordIs', 'MyPasswordIs', withdrawal_address, withdrawal_address, '']
    data = '\n'.join(inputs)
    arguments = [
        '--language', 'english',
        '--ignore_connectivity',
        'existing-mnemonic',
        '--folder', my_folder_path,
        '--compounding',
        '--amount', str(custom_amount),
        '--mnemonic_password', 'TREZOR',
    ]
    result = runner.invoke(cli, arguments, input=data)

    assert result.exit_code == 0

    # Check files
    validator_keys_folder_path = os.path.join(my_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    _, _, key_files = next(os.walk(validator_keys_folder_path))

    deposit_file = [key_file for key_file in key_files if key_file.startswith('bls_deposit_data')][0]
    with open(validator_keys_folder_path + '/' + deposit_file, encoding='utf-8') as f:
        deposits_dict = json.load(f)
    for deposit in deposits_dict:
        withdrawal_credentials = bytes.fromhex(deposit['withdrawal_credentials'])
        assert withdrawal_credentials == (
            COMPOUNDING_WITHDRAWAL_PREFIX + b'\x00' * 11 + decode_hex(withdrawal_address)
        )
        amount = deposit['amount']
        assert amount == (custom_amount * ETH2GWEI)

    all_uuid = [
        get_uuid(validator_keys_folder_path + '/' + key_file)
        for key_file in key_files
        if key_file.startswith('keystore-m_12381_')
    ]
    assert len(set(all_uuid)) == 5

    # Verify file permissions
    if os.name == 'posix':
        for file_name in key_files:
            assert get_permissions(validator_keys_folder_path, file_name) == expected_permissions(file_name)
    # Clean up
    clean_key_folder(my_folder_path)


def test_existing_mnemonic_amount_overridden_with_regular_withdrawal() -> None:
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)

    custom_amount = 100

    runner = CliRunner()
    withdrawal_address = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
    inputs = [
        'TREZOR',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        '2', '2', '5', 'hoodi', 'MyPasswordIs', 'MyPasswordIs', withdrawal_address, withdrawal_address, '']
    data = '\n'.join(inputs)
    arguments = [
        '--language', 'english',
        '--ignore_connectivity',
        'existing-mnemonic',
        '--folder', my_folder_path,
        '--regular_withdrawal',
        '--amount', str(custom_amount),
        '--mnemonic_password', 'TREZOR',
    ]
    result = runner.invoke(cli, arguments, input=data)
    assert result.exit_code == 0

    validator_keys_folder_path = os.path.join(my_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    _, _, key_files = next(os.walk(validator_keys_folder_path))

    deposit_file = [key_file for key_file in key_files if key_file.startswith('bls_deposit_data')][0]
    with open(validator_keys_folder_path + '/' + deposit_file, encoding='utf-8') as f:
        deposits_dict = json.load(f)
    for deposit in deposits_dict:
        withdrawal_credentials = bytes.fromhex(deposit['withdrawal_credentials'])
        assert withdrawal_credentials == (
            EXECUTION_ADDRESS_WITHDRAWAL_PREFIX + b'\x00' * 11 + decode_hex(withdrawal_address)
        )
        amount = deposit['amount']
        assert amount == DEFAULT_ACTIVATION_AMOUNT * ETH2GWEI

    all_uuid = [
        get_uuid(validator_keys_folder_path + '/' + key_file)
        for key_file in key_files
        if key_file.startswith('keystore-m_12381_')
    ]
    assert len(set(all_uuid)) == 5

    if os.name == 'posix':
        for file_name in key_files:
            assert get_permissions(validator_keys_folder_path, file_name) == expected_permissions(file_name)
    clean_key_folder(my_folder_path)


def test_existing_mnemonic_withdrawal_address_bad_checksum() -> None:
    # Prepare folder
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)

    runner = CliRunner()

    # NOTE: final 'A' needed to be an 'a'
    wrong_withdrawal_address = '0x00000000219ab540356cBB839Cbe05303d7705FA'
    correct_withdrawal_address = '0x00000000219ab540356cBB839Cbe05303d7705Fa'

    inputs = [
        'TREZOR',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        '2', '2', '5', 'hoodi', 'MyPasswordIs', 'MyPasswordIs',
        wrong_withdrawal_address, correct_withdrawal_address, correct_withdrawal_address, 'no', ''
    ]
    data = '\n'.join(inputs)
    arguments = [
        '--language', 'english',
        '--ignore_connectivity',
        'existing-mnemonic',
        '--folder', my_folder_path,
        '--mnemonic_password', 'TREZOR',
    ]
    result = runner.invoke(cli, arguments, input=data)

    assert result.exit_code == 0

    # Check files
    validator_keys_folder_path = os.path.join(my_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    _, _, key_files = next(os.walk(validator_keys_folder_path))

    deposit_file = [key_file for key_file in key_files if key_file.startswith('bls_deposit_data')][0]
    with open(validator_keys_folder_path + '/' + deposit_file, encoding='utf-8') as f:
        deposits_dict = json.load(f)
    for deposit in deposits_dict:
        withdrawal_credentials = bytes.fromhex(deposit['withdrawal_credentials'])
        assert withdrawal_credentials == (
            EXECUTION_ADDRESS_WITHDRAWAL_PREFIX + b'\x00' * 11 + decode_hex(correct_withdrawal_address)
        )

    all_uuid = [
        get_uuid(validator_keys_folder_path + '/' + key_file)
        for key_file in key_files
        if key_file.startswith('keystore-m_12381_')
    ]
    assert len(set(all_uuid)) == 5

    # Verify file permissions
    if os.name == 'posix':
        for file_name in key_files:
            assert get_permissions(validator_keys_folder_path, file_name) == expected_permissions(file_name)
    # Clean up
    clean_key_folder(my_folder_path)


def test_missing_mnemonic_is_named(tmp_path) -> None:
    result = CliRunner().invoke(cli, [
        '--language', 'english', '--non_interactive', 'existing-mnemonic', '--folder', str(tmp_path)])
    assert result.exit_code == 2
    assert "Missing option '--mnemonic'" in result.output


def test_pbkdf2_new_mnemonic() -> None:
    # Prepare pbkdf2 folder
    pbkdf2_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    clean_key_folder(pbkdf2_folder_path)
    if not os.path.exists(pbkdf2_folder_path):
        os.mkdir(pbkdf2_folder_path)

    # Prepare scrypt folder
    scrypt_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER_2')
    clean_key_folder(scrypt_folder_path)
    if not os.path.exists(scrypt_folder_path):
        os.mkdir(scrypt_folder_path)

    runner = CliRunner()
    withdrawal_address = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
    inputs = [
        'TREZOR',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        '0', '0', '1', 'hoodi', 'MyPasswordIs', 'MyPasswordIs',
        withdrawal_address, withdrawal_address, 'no', '',
    ]
    data = '\n'.join(inputs)
    arguments = [
        '--language', 'english',
        'existing-mnemonic',
        '--folder', pbkdf2_folder_path,
        '--pbkdf2',
        '--mnemonic_password', 'TREZOR',
    ]
    result = runner.invoke(cli, arguments, input=data)
    assert result.exit_code == 0

    arguments = [
        '--language', 'english',
        'existing-mnemonic',
        '--folder', scrypt_folder_path,
        '--mnemonic_password', 'TREZOR',
    ]
    result = runner.invoke(cli, arguments, input=data)
    assert result.exit_code == 0

    # Load store generated files
    validator_keys_folder_path = os.path.join(pbkdf2_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    _, _, key_files = next(os.walk(validator_keys_folder_path))

    deposit_file = [key_file for key_file in key_files if key_file.startswith('bls_deposit_data')][0]
    with open(validator_keys_folder_path + '/' + deposit_file, encoding='utf-8') as f:
        pbkdf2_deposit_dict = json.load(f)[0]

    keystore_file = [key_file for key_file in key_files if key_file.startswith('keystore-m_12381_')][0]
    with open(validator_keys_folder_path + '/' + keystore_file, encoding='utf-8') as f:
        pbkdf2_keystore_dict = json.load(f)

    validator_keys_folder_path = os.path.join(scrypt_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    _, _, key_files = next(os.walk(validator_keys_folder_path))

    deposit_file = [key_file for key_file in key_files if key_file.startswith('bls_deposit_data')][0]
    with open(validator_keys_folder_path + '/' + deposit_file, encoding='utf-8') as f:
        scrypt_deposit_dict = json.load(f)[0]

    keystore_file = [key_file for key_file in key_files if key_file.startswith('keystore-m_12381_')][0]
    with open(validator_keys_folder_path + '/' + keystore_file, encoding='utf-8') as f:
        scrypt_keystore_dict = json.load(f)

    # Verify deposit files
    assert pbkdf2_deposit_dict['withdrawal_credentials'] == scrypt_deposit_dict['withdrawal_credentials']
    assert pbkdf2_deposit_dict['pubkey'] == scrypt_deposit_dict['pubkey']
    assert pbkdf2_deposit_dict['signature'] == scrypt_deposit_dict['signature']
    assert pbkdf2_deposit_dict['deposit_message_root'] == scrypt_deposit_dict['deposit_message_root']
    assert pbkdf2_deposit_dict['deposit_data_root'] == scrypt_deposit_dict['deposit_data_root']

    # Verify keystore files
    assert pbkdf2_keystore_dict['crypto']['kdf']['function'] == 'pbkdf2'
    assert scrypt_keystore_dict['crypto']['kdf']['function'] == 'scrypt'
    assert pbkdf2_keystore_dict['pubkey'] == scrypt_keystore_dict['pubkey']

    # Clean up
    clean_key_folder(pbkdf2_folder_path)
    clean_key_folder(scrypt_folder_path)


def test_existing_mnemonic_custom_testnet() -> None:
    # Prepare folder
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)

    devnet_chain = {
        "network_name": "hoodicopy",
        "chain_id": 1337,
        "genesis_fork_version": "20000910",
        "exit_fork_version": "04017000",
        "genesis_validator_root": "212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f"
    }

    devnet_chain_setting = json.dumps(devnet_chain)

    runner = CliRunner()
    withdrawal_address = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
    inputs = [
        'TREZOR',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        '2', '2', '5', 'MyPasswordIs', 'MyPasswordIs',
        withdrawal_address, withdrawal_address, 'no', '']
    data = '\n'.join(inputs)
    arguments = [
        '--language', 'english',
        '--ignore_connectivity',
        'existing-mnemonic',
        '--folder', my_folder_path,
        '--mnemonic_password', 'TREZOR',
        '--devnet_chain_setting', devnet_chain_setting,
    ]
    result = runner.invoke(cli, arguments, input=data)

    assert result.exit_code == 0

    # Check files
    validator_keys_folder_path = os.path.join(my_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    _, _, key_files = next(os.walk(validator_keys_folder_path))

    all_uuid = [
        get_uuid(validator_keys_folder_path + '/' + key_file)
        for key_file in key_files
        if key_file.startswith('keystore-m_12381_')
    ]
    assert len(set(all_uuid)) == 5

    # Verify file permissions
    if os.name == 'posix':
        for file_name in key_files:
            assert get_permissions(validator_keys_folder_path, file_name) == expected_permissions(file_name)
    # Clean up
    clean_key_folder(my_folder_path)


@pytest.mark.parametrize('command, options, folder', [
    ('existing-mnemonic', ['--num_validators', '1', '--keystore_password', 'MyPasswordIs', '--regular_withdrawal'],
     'validator_keys'),
    ('generate-bls-to-execution-change', [
        '--validator_indices', '1', '--bls_withdrawal_credentials_list',
        '00eca1f12f398e3ceef109f5f76d8e99f9105e800a90390f1a18895919fd4b3b'], 'bls_to_execution_changes'),
])
def test_devnet_activation_amount_can_be_a_float(tmp_path, command: str, options: list[str], folder: str) -> None:
    devnet = {
        'network_name': 'devnet', 'genesis_fork_version': '01017000', 'exit_fork_version': '04017000',
        'genesis_validator_root': '21' * 32, 'min_activation_amount': 32.0}
    output = ['--bls_to_execution_changes_folder' if command.startswith('generate') else '--folder', str(tmp_path)]
    result = CliRunner().invoke(cli, [
        '--language', 'english', '--non_interactive', command, '--mnemonic', 'abandon ' * 11 + 'about',
        '--validator_start_index', '0', '--devnet_chain_setting', json.dumps(devnet),
        '--withdrawal_address', '0x00000000219ab540356cBB839Cbe05303d7705Fa', *options, *output])
    assert result.exit_code == 0, result.output
    assert list((tmp_path / folder).iterdir())
    for path in (tmp_path / folder).glob('bls_deposit_data*'):
        assert json.loads(path.read_text(encoding='utf-8'))[0]['amount'] == 32 * ETH2GWEI


def test_existing_mnemonic_multiple_languages() -> None:
    # Prepare folder
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)

    runner = CliRunner()
    withdrawal_address = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
    inputs = [
        'TREZOR',
        '的 的 的 的 的 的 的 的 的 的 的 在', '7',
        '的 的 的 的 的 的 的 的 的 的 的 在', '7',
        '2', '2', '5', 'MyPasswordIs', 'MyPasswordIs',
        withdrawal_address, withdrawal_address, 'no', '']
    data = '\n'.join(inputs)
    arguments = [
        '--language', 'english',
        '--ignore_connectivity',
        'existing-mnemonic',
        '--chain', 'hoodi',
        '--folder', my_folder_path,
        '--mnemonic_password', 'TREZOR',
    ]
    result = runner.invoke(cli, arguments, input=data)

    assert result.exit_code == 0

    # Check files
    validator_keys_folder_path = os.path.join(my_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    _, _, key_files = next(os.walk(validator_keys_folder_path))

    all_uuid = [
        get_uuid(validator_keys_folder_path + '/' + key_file)
        for key_file in key_files
        if key_file.startswith('keystore-m_12381_')
    ]
    assert len(set(all_uuid)) == 5

    # Verify file permissions
    if os.name == 'posix':
        for file_name in key_files:
            assert get_permissions(validator_keys_folder_path, file_name) == expected_permissions(file_name)
    # Clean up
    clean_key_folder(my_folder_path)


def test_existing_mnemonic_multiple_languages_argument() -> None:
    # Prepare folder
    my_folder_path = os.path.join(os.getcwd(), 'TESTING_TEMP_FOLDER')
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)

    runner = CliRunner()
    withdrawal_address = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
    inputs = [
        'TREZOR',
        '的 的 的 的 的 的 的 的 的 的 的 在',
        '的 的 的 的 的 的 的 的 的 的 的 在',
        '2', '2', '5', 'MyPasswordIs', 'MyPasswordIs',
        withdrawal_address, withdrawal_address, 'no', '']
    data = '\n'.join(inputs)
    arguments = [
        '--language', 'english',
        '--ignore_connectivity',
        'existing-mnemonic',
        '--chain', 'hoodi',
        '--folder', my_folder_path,
        '--mnemonic_language', '简体中文',
        '--mnemonic_password', 'TREZOR',
    ]
    result = runner.invoke(cli, arguments, input=data)

    assert result.exit_code == 0

    # Check files
    validator_keys_folder_path = os.path.join(my_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    _, _, key_files = next(os.walk(validator_keys_folder_path))

    all_uuid = [
        get_uuid(validator_keys_folder_path + '/' + key_file)
        for key_file in key_files
        if key_file.startswith('keystore-m_12381_')
    ]
    assert len(set(all_uuid)) == 5

    # Verify file permissions
    if os.name == 'posix':
        for file_name in key_files:
            assert get_permissions(validator_keys_folder_path, file_name) == expected_permissions(file_name)
    # Clean up
    clean_key_folder(my_folder_path)


def test_existing_mnemonic_is_typed_twice(tmp_path) -> None:
    mnemonic = 'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about'
    other_valid = 'legal winner thank year wave sausage worth useful legal winner thank yellow'
    arguments = [
        '--language', 'english', '--ignore_connectivity', 'existing-mnemonic', '--folder', str(tmp_path),
        '--validator_start_index', '0', '--num_validators', '1', '--chain', 'hoodi',
        '--keystore_password', 'MyPasswordIs',
        '--withdrawal_address', '0x00000000219ab540356cBB839Cbe05303d7705Fa', '--regular_withdrawal',
    ]
    # The options above are confirmed before the mnemonic is asked for
    confirmations = ['0', 'MyPasswordIs', '0x00000000219ab540356cBB839Cbe05303d7705Fa']

    # Another valid mnemonic the second time, then the right one twice, abbreviated once
    abbreviated = ' '.join(word[:4] for word in mnemonic.split())
    result = CliRunner().invoke(cli, arguments, input='\n'.join(
        [*confirmations, mnemonic, other_valid, mnemonic, abbreviated, '']))
    assert result.exit_code == 0, result.output
    assert result.output.count('Repeat your mnemonic for confirmation') == 2
    assert 'The two mnemonics you entered do not match' in result.output

    time.sleep(1)  # file names have the time in seconds
    # Given as an option: not asked for at all
    result = CliRunner().invoke(cli, [*arguments, '--mnemonic', mnemonic], input='\n'.join([*confirmations, '']))
    assert result.exit_code == 0, result.output
    assert 'Repeat your mnemonic' not in result.output

    time.sleep(1)  # file names have the time in seconds
    # Typed after an invalid option: twice
    result = CliRunner().invoke(cli, [*arguments, '--mnemonic', 'abandon ' * 12], input='\n'.join(
        [*confirmations, mnemonic, mnemonic, '']))
    assert result.exit_code == 0, result.output
    assert result.output.count('Repeat your mnemonic for confirmation') == 1
