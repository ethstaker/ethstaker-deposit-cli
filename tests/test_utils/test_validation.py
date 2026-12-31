import pytest
import re
import sys
import json
from decimal import Decimal
from typing import (
    Any,
)

from py_ecc.bls import G2ProofOfPossession as bls

from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.bls_to_execution_change_keystore import (
    bls_to_execution_change_keystore_generation,
    export_bls_to_execution_change_keystore_json,
)
from ethstaker_deposit.utils.exit_transaction import exit_transaction_generation, export_exit_transaction_json
from ethstaker_deposit.settings import EphemerySetting, get_chain_setting, get_devnet_chain_setting
from ethstaker_deposit.utils.validation import (
    normalize_input_list,
    normalize_bls_withdrawal_credentials_to_bytes,
    validate_devnet_leanxmss_leaves,
    validate_int_range,
    validate_builder_deposit_amount,
    validate_deposit_amount,
    validate_bls_withdrawal_credentials,
    validate_withdrawal_address,
    validate_yesno,
    validate_password_strength,
    validate_signed_exit,
    verify_signed_exit_json,
    validate_devnet_chain_setting,
    validate_devnet_chain_setting_json,
    validate_validator_indices,
    validate_keystore_file,
    verify_bls_to_execution_change_json,
    validate_bls_to_execution_change_keystore,
    verify_bls_to_execution_change_keystore_json,
)
from ethstaker_deposit.utils.constants import (
    BLS_WITHDRAWAL_PREFIX,
    BUILDER_MIN_DEPOSIT,
    ETH2GWEI,
    MAX_DEPOSIT_AMOUNT,
)


@pytest.mark.parametrize(
    'password, valid',
    [
        ('MyPasswordIs', True),
        ('MyPassword', False),
    ]
)
def test_validate_password_strength(password: str, valid: bool) -> None:
    if valid:
        validate_password_strength(password=password)
    else:
        with pytest.raises(ValidationError):
            validate_password_strength(password=password)


@pytest.mark.parametrize(
    'password, encoding, platform, valid',
    [
        ('Surströmming', 'utf-8', 'linux', True),
        ('Surströmming', 'latin-1', 'linux', False),
        ('Surstromming', 'latin-1', 'linux', True),
        ('Surströmming', 'utf-8', 'darwin', True),
        ('Surströmming', 'latin-1', 'darwin', False),
        ('Surstromming', 'latin-1', 'darwin', True),
        ('Surströmming', 'utf-8', 'win32', True),
        ('Surströmming', 'latin-1', 'win32', False),
        ('Surstromming', 'latin-1', 'win32', True),
    ]
)
def test_validate_password_strength_encoding(
    monkeypatch, password: str, encoding: str, platform: str, valid: bool
) -> None:
    class MockStdin:
        def __init__(self, encoding):
            self.encoding = encoding
    mock_stdin = MockStdin(encoding=encoding)
    monkeypatch.setattr(sys, 'stdin', mock_stdin)
    monkeypatch.setattr(sys, 'platform', platform)

    if valid:
        validate_password_strength(password=password)
    else:
        with pytest.raises(ValidationError):
            validate_password_strength(password=password)


@pytest.mark.parametrize(
    'num, low, high, valid',
    [
        (2, 0, 4, True),
        (0, 0, 4, True),
        (-1, 0, 4, False),
        (4, 0, 4, False),
        (0.2, 0, 4, False),
        ('0', 0, 4, True),
        ('a', 0, 4, False),
    ]
)
def test_validate_int_range(num: Any, low: int, high: int, valid: bool) -> None:
    if valid:
        validate_int_range(num, low, high)
    else:
        with pytest.raises(ValidationError):
            validate_int_range(num, low, high)


@pytest.mark.parametrize('num', ['65536', 2**20, 2**32])
def test_validate_devnet_leanxmss_leaves(num: Any) -> None:
    assert validate_devnet_leanxmss_leaves(num) == int(num)


@pytest.mark.parametrize('num, error', [
    ('65537', 'at least 65536'), (2**15, 'at least 65536'), (0, 'positive integer'), (2**33, 'positive integer')])
def test_validate_devnet_leanxmss_leaves_refuses(num: Any, error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        validate_devnet_leanxmss_leaves(num)


@pytest.mark.parametrize('value', ['0x' + '00' * 32, '00' * 32])
def test_normalize_bls_withdrawal_credentials(value: str) -> None:
    assert normalize_bls_withdrawal_credentials_to_bytes(value) == b'\x00' * 32


@pytest.mark.parametrize('value', ['0x123', '0xzz', None])
def test_normalize_bls_withdrawal_credentials_rejects_malformed(value: Any) -> None:
    with pytest.raises(ValidationError):
        normalize_bls_withdrawal_credentials_to_bytes(value)


def test_validate_bls_withdrawal_credentials_accepts_bls_form() -> None:
    credentials = BLS_WITHDRAWAL_PREFIX + b'\x01' * 31

    assert validate_bls_withdrawal_credentials('0x' + credentials.hex()) == credentials


@pytest.mark.parametrize(
    'credentials',
    [
        '01' + '00' * 31,
        '02' + '00' * 31,
        '00' + '00' * 30,
        '00' + '00' * 32,
    ],
)
def test_validate_bls_withdrawal_credentials_rejects_non_bls_forms(credentials: str) -> None:
    with pytest.raises(ValidationError):
        validate_bls_withdrawal_credentials(credentials)


@pytest.mark.parametrize(
    'address, require, expected',
    [
        ('0x00000000219ab540356cBB839Cbe05303d7705Fa', False, '0x00000000219ab540356cbb839cbe05303d7705fa'),
        ('', False, None),
        (None, False, None),
    ],
)
def test_validate_withdrawal_address(address: str | None, require: bool, expected: str | None) -> None:
    assert validate_withdrawal_address(None, None, address, require) == expected


@pytest.mark.parametrize('address', ['', None])
def test_validate_withdrawal_address_required(address: str | None) -> None:
    with pytest.raises(ValidationError):
        validate_withdrawal_address(None, None, address, require=True)


@pytest.mark.parametrize(
    'address',
    [
        '0x1234',
        'not-an-address',
        '0x00000000219ab540356cBB839Cbe05303d7705FA',
    ],
)
def test_validate_withdrawal_address_rejects_invalid(address: str) -> None:
    with pytest.raises(ValidationError):
        validate_withdrawal_address(None, None, address)


@pytest.mark.parametrize(
    'amount, valid, chain',
    [
        ('-1', False, 'mainnet'),
        ('0', False, 'mainnet'),
        ('0.99999', False, 'mainnet'),
        ('0.99999', True, 'gnosis'),
        ('0.99999', True, 'chiado'),
        ('0.99999', False, 'devnet'),
        ('1', True, 'mainnet'),
        ('1.000000001', True, 'mainnet'),
        ('1.0000000001', False, 'mainnet'),
        ('1', False, 'devnet'),
        ('32', True, 'mainnet'),
        ('32', True, 'gnosis'),
        ('32', True, 'chiado'),
        ('32', True, 'devnet'),
        ('2048', True, 'mainnet'),
        ('2048', False, 'gnosis'),
        ('2048', False, 'chiado'),
        ('2048', False, 'devnet'),
        ('2048.000000001', False, 'mainnet'),
        ('2048.0000000001', False, 'mainnet'),
        ('a', False, 'mainnet'),
        ('a', False, 'gnosis'),
        ('a', False, 'chiado'),
        ('a', False, 'devnet'),
        (' ', False, 'mainnet')
    ]
)
def test_validate_deposit_amount(amount: str, valid: bool, chain: str) -> None:
    if chain == 'devnet':
        kwargs = {'params': {'chain_setting': get_devnet_chain_setting(
        "devnet",
        "01017000",
        "04017000",
        "9143aa7c615a7f7115e2b6aac319c03529df8242ae705fba9df39b79c59fa8b1",
        5,
        3,
        2,
    )}}
    else:
        kwargs = {'params': {'chain_setting': get_chain_setting(chain)}}
    if valid:
        validate_deposit_amount(amount, **kwargs)
    else:
        with pytest.raises(ValidationError):
            validate_deposit_amount(amount, **kwargs)


@pytest.mark.parametrize('chain, minimum, maximum', [
    ('mainnet', '1', '2048'), ('gnosis', '0.03125', '64'), ('chiado', '0.03125', '64')])
def test_validate_deposit_amount_names_the_limits_of_the_chain(chain: str, minimum: str, maximum: str) -> None:
    params = {'chain_setting': get_chain_setting(chain)}
    for limit, step in ((minimum, '-0.000000001'), (maximum, '0.000000001')):
        validate_deposit_amount(limit, params=params)
        with pytest.raises(ValidationError, match=fr' {re.escape(limit)}\.( |$)'):
            validate_deposit_amount(str(Decimal(limit) + Decimal(step)), params=params)


@pytest.mark.parametrize(
    'amount, expected',
    [
        ('1', ETH2GWEI),
        ('1.000000001', ETH2GWEI + 1),
        ('2048', MAX_DEPOSIT_AMOUNT),
    ],
)
def test_validate_deposit_amount_returns_gwei(amount: str, expected: int) -> None:
    assert validate_deposit_amount(amount) == expected


@pytest.mark.parametrize(
    'amount',
    [
        '0.0000000001',
        '1.0000000001',
        '2048.000000001',
        'NaN',
        'Infinity',
        '',
        None,
    ],
)
def test_validate_deposit_amount_rejects_invalid_boundaries(amount: Any) -> None:
    with pytest.raises((ValidationError, TypeError)):
        validate_deposit_amount(amount)


@pytest.mark.parametrize(
    'amount, valid',
    [
        ('-1', False),
        ('0', False),
        ('0.99999999', False),
        ('1', True),
        ('1.000000001', True),
        ('1.0000000001', False),
        ('2048', True),
        # Unlike validator deposits, there is no upper bound for builder deposits.
        ('2049', True),
        ('1000000', True),
        ('a', False),
        (' ', False),
    ]
)
def test_validate_builder_deposit_amount(amount: str, valid: bool) -> None:
    if valid:
        validate_builder_deposit_amount(amount)
    else:
        with pytest.raises(ValidationError):
            validate_builder_deposit_amount(amount)


@pytest.mark.parametrize(
    'amount, expected',
    [
        ('1', BUILDER_MIN_DEPOSIT),
        ('1.000000001', BUILDER_MIN_DEPOSIT + 1),
        ('2048', 2048 * ETH2GWEI),
    ],
)
def test_validate_builder_deposit_amount_returns_gwei(amount: str, expected: int) -> None:
    assert validate_builder_deposit_amount(amount) == expected


def test_validate_builder_deposit_amount_fits_64_bits() -> None:
    assert validate_builder_deposit_amount('18446744073') == 18446744073 * ETH2GWEI
    with pytest.raises(ValidationError, match='not in gwei'):
        validate_builder_deposit_amount('32000000000')


@pytest.mark.parametrize('validate', [validate_deposit_amount, validate_builder_deposit_amount])
@pytest.mark.parametrize('amount, error', [
    ('32.00000000000000000000000000000001', 'precision beyond 1 gwei'),
    ('1e999999', 'Invalid amount provided'),
    ('-1e999999', 'Invalid amount provided'),
])
def test_validate_amounts_refuses_what_it_cannot_represent(validate: Any, amount: str, error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        validate(amount)


@pytest.mark.parametrize('validate', [validate_deposit_amount, validate_builder_deposit_amount])
def test_validate_amounts_accepts_any_number_of_trailing_zeros(validate: Any) -> None:
    assert validate('32.' + '0' * 60) == 32 * ETH2GWEI


@pytest.mark.parametrize('num', [0, 1, 2**32 - 1, '0', '4294967295'])
def test_validate_int_range_accepts_lower_inclusive_upper_exclusive(num: Any) -> None:
    assert validate_int_range(num, 0, 2**32) == int(num)


@pytest.mark.parametrize('num', [-1, 2**32, 0.5, True, None, '1.0', 'nan', 'inf'])
def test_validate_int_range_rejects_invalid_values(num: Any) -> None:
    with pytest.raises(ValidationError):
        validate_int_range(num, 0, 2**32)


@pytest.mark.parametrize('value', ['1', 'true', 't', 'yes', 'y', 'on', 'TRUE', 'Yes'])
def test_validate_yesno_true_values(value: str) -> None:
    assert validate_yesno(None, None, value) is True


@pytest.mark.parametrize('value', ['0', 'false', 'f', 'no', 'n', 'off', 'FALSE', 'No'])
def test_validate_yesno_false_values(value: str) -> None:
    assert validate_yesno(None, None, value) is False


@pytest.mark.parametrize('value', ['maybe', '2', None])
def test_validate_yesno_rejects_invalid_values(value: Any) -> None:
    with pytest.raises(ValidationError):
        validate_yesno(None, None, value)


@pytest.mark.parametrize(
    'input, result',
    [
        ('1', ['1']),
        ('1,2,3', ['1', '2', '3']),
        ('[1,2,3]', ['1', '2', '3']),
        ('(1,2,3)', ['1', '2', '3']),
        ('{1,2,3}', ['1', '2', '3']),
        ('1 2 3', ['1', '2', '3']),
        ('1  2  3', ['1', '2', '3']),
    ]
)
def test_normalize_input_list(input, result):
    assert normalize_input_list(input) == result


valid_pubkey = "911e7c7fc980bcf5400980917ee92797d52d226768e1b26985fabaf5f214464059ab2d52170b0605f4c8e7a872cde436"
valid_signature = (
    "0x854053a7faebf4547ca3904ff14d896a994d5fb7289478681842fb72622364cd0cb4922170a370ea53234a734b47cd6"
    "80c7edca86e8d796abd8eaeb8dd85d99e57c962c84d6642dff4b6e9bfb6d6df5fa22910c583f13135f5b2b43e4f95e8cf"
)
invalid_pubkey = "b54186e3dbdde180cc39f52e0cf4207c5745a50e2e8bd12f49b925f87682cab88ef108f60cf3ea1ac82b7c6fe796f5d6"
invalid_signature = (
    "0x8cceb99d17361031e01dfb6aa997554a35f60bcc8a106ac76fdea6f5a4780fb8b65b4cd827bca0c88b340508b69f577"
    "50122db94c319aa05a0165e71b41f30c0982c415727b7e2387cce78d995acd54f038b743dc1426b0fb0d4783617d4fe6e"
)


@pytest.mark.parametrize(
    'chain, epoch, validator_index, pubkey, signature, result',
    [
        # valid
        ('mainnet', 0, 0, valid_pubkey, valid_signature, True),
        # bad chain
        ('hoodi', 0, 0, valid_pubkey, valid_signature, False),
        # bad epoch
        ('mainnet', 1, 0, valid_pubkey, valid_signature, False),
        # bad validator_index
        ('mainnet', 0, 1, valid_pubkey, valid_signature, False),
        # bad pubkey
        ('mainnet', 0, 0, invalid_pubkey, valid_signature, False),
        # bad signature
        ('mainnet', 0, 0, valid_pubkey, invalid_signature, False),
    ]
)
def test_validate_signed_exit(
    chain: str, epoch: int, validator_index: int, pubkey: str, signature: str, result: bool
) -> None:
    chain_setting = get_chain_setting(chain)

    assert validate_signed_exit(validator_index, epoch, signature, pubkey, chain_setting) == result


@pytest.mark.parametrize('changes, error', [
    ({'exit_fork_version': '03000000',
      'genesis_validator_root': '4b363db94e286120d76eb905340fdd4e54bfe9f06bf33ff6cf5ad27f511bfe95'}, '(mainnet)'),
    ({'network_name': 'devnet\x1b[2K\x1b[1A'}, 'Invalid network_name'),
    ({'network_name': 'devnet\nNetwork hoodi'}, 'Invalid network_name'),
])
def test_devnet_chain_setting_cannot_pass_for_another_network(changes: dict[str, str], error: str) -> None:
    devnet = {'network_name': 'devnet', 'genesis_fork_version': '20000910', 'exit_fork_version': '03000000',
              'genesis_validator_root': '21' * 32}
    assert validate_devnet_chain_setting_json(json.dumps(devnet))  # neither value alone is refused
    with pytest.raises(ValidationError) as e:
        validate_devnet_chain_setting_json(json.dumps({**devnet, **changes}))
    assert error in str(e.value)


def test_validate_devnet_chain_setting_json() -> None:
    # Correct devnet chain value
    corret_devnet_chain = {
        "network_name": "hoodicopy",
        "genesis_fork_version": "20000910",
        "exit_fork_version": "04017000",
        "genesis_validator_root": "212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f"
    }
    assert validate_devnet_chain_setting_json(json.dumps(corret_devnet_chain)) is True

    # Invalid devnet chain value missing 1 required key
    missing_1_key_devnet_chain = {
        "network_name": "hoodicopy",
        "exit_fork_version": "04017000",
        "genesis_validator_root": "212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f"
    }
    with pytest.raises(ValidationError):
        assert validate_devnet_chain_setting_json(json.dumps(missing_1_key_devnet_chain)) is False

    # Invalid devnet chain value missing 2 required key
    missing_2_keys_devnet_chain = {
        "exit_fork_version": "04017000",
        "genesis_validator_root": "9143aa7c615a7f7115e2b6aac319c03529df8242ae705fba9df39b79c59fa8b1"
    }
    with pytest.raises(ValidationError):
        assert validate_devnet_chain_setting_json(json.dumps(missing_2_keys_devnet_chain)) is False

    # Correct devnet chain value missing 1 optional key
    correct_missing_genesis_validator_root_devnet_chain = {
        "network_name": "hoodicopy",
        "genesis_fork_version": "20000910",
        "exit_fork_version": "04017000"
    }
    assert validate_devnet_chain_setting_json(json.dumps(correct_missing_genesis_validator_root_devnet_chain)) is True

    # Invalid devnet chain value with known genesis fork version
    invalid_known_genesis_fork_version_devnet_chain = {
        "network_name": "toorealhoodicopy",
        "genesis_fork_version": "10000910",
        "exit_fork_version": "04017000",
        "genesis_validator_root": "212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f"
    }
    with pytest.raises(ValidationError):
        assert validate_devnet_chain_setting_json(json.dumps(invalid_known_genesis_fork_version_devnet_chain)) is False

    # Invalid devnet chain value with wrong fourth key name
    invalid_fourth_key_devnet_chain = {
        "network_name": "hoodicopy",
        "genesis_fork_version": "20000910",
        "exit_fork_version": "04017000",
        "genesis_validator": "212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f"
    }
    with pytest.raises(ValidationError):
        assert validate_devnet_chain_setting_json(json.dumps(invalid_fourth_key_devnet_chain)) is False

    # Invalid devnet chain value with too many keys
    invalid_too_many_keys_devnet_chain = {
        "network_name": "hoodicopy",
        "genesis_fork_version": "20000910",
        "exit_fork_version": "04017000",
        "genesis_validator_root": "212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f",
        "multiplier": 1,
        "min_deposit_amount": 1,
        "more_key": "value"
    }
    with pytest.raises(ValidationError):
        assert validate_devnet_chain_setting_json(json.dumps(invalid_too_many_keys_devnet_chain)) is False

    # Invalid devnet chain value with zero multiplier
    invalid_zero_multiplier_devnet_chain = {
        "network_name": "hoodicopy",
        "genesis_fork_version": "20000910",
        "exit_fork_version": "04017000",
        "genesis_validator_root": "212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f",
        "multiplier": 0
    }

    with pytest.raises(ValidationError):
        assert validate_devnet_chain_setting_json(json.dumps(invalid_zero_multiplier_devnet_chain)) is False

    # Invalid devnet chain value with negative multiplier
    invalid_negative_multiplier_devnet_chain = {
        "network_name": "hoodicopy",
        "genesis_fork_version": "20000910",
        "exit_fork_version": "04017000",
        "genesis_validator_root": "212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f",
        "multiplier": -4
    }

    with pytest.raises(ValidationError):
        assert validate_devnet_chain_setting_json(json.dumps(invalid_negative_multiplier_devnet_chain)) is False

    # Invalid devnet chain with invalid JSON string
    with pytest.raises(ValidationError):
        assert validate_devnet_chain_setting_json('aaz') is False

    # Invalid devnet chain with missing root JSON object
    with pytest.raises(ValidationError):
        assert validate_devnet_chain_setting_json('[1, 2, 3]') is False

    correct_devnet_chain_with_multiplier = {
        "network_name": "hoodicopy",
        "genesis_fork_version": "20000910",
        "exit_fork_version": "04017000",
        "genesis_validator_root": "212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f",
        "multiplier": 1
    }
    assert validate_devnet_chain_setting_json(json.dumps(correct_devnet_chain_with_multiplier)) is True

    correct_devnet_chain_with_multiplier_and_min_deposit_amount = {
        "network_name": "hoodicopy",
        "genesis_fork_version": "20000910",
        "exit_fork_version": "04017000",
        "genesis_validator_root": "212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f",
        "multiplier": 1,
        "min_deposit_amount": 1
    }
    assert validate_devnet_chain_setting_json(
        json.dumps(correct_devnet_chain_with_multiplier_and_min_deposit_amount)) is True

    invalid_devnet_chain_with_min_deposit_amount_and_wrong_key = {
        "network_name": "hoodicopy",
        "genesis_fork_version": "20000910",
        "exit_fork_version": "04017000",
        "genesis_validator_root": "212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f",
        "min_deposit_amount": 1,
        "compounding": "true"
    }
    with pytest.raises(ValidationError):
        assert validate_devnet_chain_setting_json(
            json.dumps(invalid_devnet_chain_with_min_deposit_amount_and_wrong_key)) is False


@pytest.mark.parametrize('field, value', [
    ('genesis_fork_version', '2000'),
    ('genesis_fork_version', 'not-hex'),
    ('exit_fork_version', '0401700000'),
    ('exit_fork_version', 4017000),
    ('genesis_validator_root', '00'),
    ('genesis_validator_root', 'not-hex'),
])
def test_validate_devnet_chain_setting_rejects_invalid_fixed_width_fields(field, value) -> None:
    setting = {
        'network_name': 'custom',
        'genesis_fork_version': '20000910',
        'exit_fork_version': '04017000',
        'genesis_validator_root': '21' * 32,
    }
    setting[field] = value
    with pytest.raises(ValidationError):
        validate_devnet_chain_setting_json(json.dumps(setting))


def test_validate_devnet_chain_setting_keeps_numbers() -> None:
    # The stored values are used in arithmetic, so they must stay numbers
    setting = validate_devnet_chain_setting(None, None, json.dumps({
        'network_name': 'custom', 'genesis_fork_version': '20000910', 'exit_fork_version': '04017000',
        'multiplier': 3, 'min_activation_amount': 0.5, 'min_deposit_amount': 1,
    }))
    assert (setting.MULTIPLIER, setting.MIN_ACTIVATION_AMOUNT, setting.MIN_DEPOSIT_AMOUNT) == (3, 0.5, 1)
    assert setting.MIN_DEPOSIT_AMOUNT * setting.MULTIPLIER * ETH2GWEI == 3 * ETH2GWEI


@pytest.mark.parametrize('field, value', [
    ('network_name', ''),
    ('network_name', None),
    ('multiplier', 0),
    ('multiplier', -1),
    ('multiplier', 1.5),
    ('multiplier', True),
    ('multiplier', '3'),
    ('multiplier', 2.0),
    ('min_activation_amount', 0),
    ('min_activation_amount', -1),
    ('min_activation_amount', 'invalid'),
    ('min_activation_amount', '32'),
    ('min_activation_amount', None),
    ('min_deposit_amount', True),
    ('min_deposit_amount', '1'),
])
def test_validate_devnet_chain_setting_rejects_invalid_values(field, value) -> None:
    setting = {
        'network_name': 'custom',
        'genesis_fork_version': '20000910',
        'exit_fork_version': '04017000',
        'genesis_validator_root': '21' * 32,
    }
    setting[field] = value
    with pytest.raises(ValidationError):
        validate_devnet_chain_setting_json(json.dumps(setting))


def test_devnet_setting_can_give_ephemerys_genesis_validators_root() -> None:
    ephemery = {'network_name': 'ephemery-1', 'genesis_fork_version': EphemerySetting.GENESIS_FORK_VERSION.hex(),
                'exit_fork_version': EphemerySetting.EXIT_FORK_VERSION.hex(), 'genesis_validator_root': '21' * 32}
    assert validate_devnet_chain_setting_json(json.dumps(ephemery))


def test_validate_devnet_chain_setting_allows_missing_root() -> None:
    setting = {
        'network_name': 'custom',
        'genesis_fork_version': '20000910',
        'exit_fork_version': '04017000',
    }
    assert validate_devnet_chain_setting_json(json.dumps(setting)) is True


@pytest.mark.parametrize('chain_id, expected', [(1337, 1337), (None, None)])
def test_validate_devnet_chain_setting_chain_id(chain_id: Any, expected: int | None) -> None:
    setting = {'network_name': 'custom', 'genesis_fork_version': '20000910', 'exit_fork_version': '04017000'}
    if chain_id is not None:
        setting['chain_id'] = chain_id
    assert validate_devnet_chain_setting(None, None, json.dumps(setting)).CHAIN_ID == expected


@pytest.mark.parametrize('chain_id', [0, -1, 1.5, 'x', '1337', True])
def test_validate_devnet_chain_setting_rejects_chain_id(chain_id: Any) -> None:
    setting = {'network_name': 'custom', 'genesis_fork_version': '20000910', 'exit_fork_version': '04017000',
               'chain_id': chain_id}
    with pytest.raises(ValidationError):
        validate_devnet_chain_setting_json(json.dumps(setting))


def test_validate_devnet_chain_setting_rejects_oversized_input() -> None:
    setting = {
        'network_name': 'custom',
        'genesis_fork_version': '20000910',
        'exit_fork_version': '04017000',
        'padding': 'x' * 400,
    }
    with pytest.raises(ValidationError):
        validate_devnet_chain_setting_json(json.dumps(setting))


def test_verify_bls_to_execution_change_json_rejects_truncated_file(tmp_path) -> None:
    btec_file = tmp_path / 'bls_to_execution_change.json'
    btec_file.write_text('[]', encoding='utf-8')

    assert not verify_bls_to_execution_change_json(
        str(btec_file),
        [object()],
        input_validator_indices=[0],
        input_withdrawal_address='0x00000000219ab540356cBB839Cbe05303d7705Fa',
        chain_setting=get_chain_setting('mainnet'),
    )


@pytest.mark.parametrize(
    'vector, params, valid',
    [
        ('test0.json', {'c': 2**18}, True),
        ('test0.json', {'c': 2**40}, False),
        ('test1.json', {'n': 2**18, 'r': 8}, True),
        ('test1.json', {'n': 2**20, 'r': 1024}, False),
    ]
)
def test_validate_keystore_file_rejects_expensive_kdf(tmp_path, vector, params, valid) -> None:
    with open(f'tests/test_key_handling/keystore_test_vectors/{vector}', encoding='utf-8') as f:
        keystore = json.load(f)
    keystore['crypto']['kdf']['params'].update(params)
    keystore_file = tmp_path / vector
    keystore_file.write_text(json.dumps(keystore), encoding='utf-8')

    if valid:
        validate_keystore_file(str(keystore_file))
    else:
        with pytest.raises(ValidationError, match='more memory or computing time'):
            validate_keystore_file(str(keystore_file))


@pytest.mark.parametrize('vector, params', [('test0.json', {'c': 2**17}), ('test1.json', {'n': 2**14})])
def test_validate_keystore_file_names_a_weak_kdf(tmp_path, vector, params) -> None:
    with open(f'tests/test_key_handling/keystore_test_vectors/{vector}', encoding='utf-8') as f:
        keystore = json.load(f)
    keystore['crypto']['kdf']['params'].update(params)
    keystore_file = tmp_path / vector
    keystore_file.write_text(json.dumps(keystore), encoding='utf-8')
    with pytest.raises(ValidationError, match='too weakly'):
        validate_keystore_file(str(keystore_file))


def test_validate_keystore_file_dispatches_v4_and_v5(tmp_path) -> None:
    from ethstaker_deposit.key_handling.keystore import Keystore, LeanXmssKeystore, LeanXmssPbkdf2Keystore

    secret = bytes.fromhex('ee1d40066f53bd0d20a88ab57c1280de92664310e9d761cbbdaeca74a4f423ee')
    pubkey = 'a0269a5e0a6e89aa7d01e5b71fa2d2b1796734a007d57ef201f937965ddd48441e9ab761923d6b4f'
    v5_path = tmp_path / 'v5.json'
    LeanXmssPbkdf2Keystore.encrypt(
        secret=secret,
        password='test-password',
        path='m/5326/3600/1/0/0/0',
        pubkey=pubkey,
        chain_id=1,
        role=0,
        vrf_root='00' * 40,
    ).save(str(v5_path))

    # Default BLS-only validation still rejects v5 keystores (protects exit/BTEC/partial-deposit commands)
    with pytest.raises(ValidationError, match='4 was expected'):
        validate_keystore_file(str(v5_path))

    # 31.9999999999999999 is not read as 32.0, which JSON Schema counts as an integer
    rounded_path = tmp_path / 'rounded.json'
    rounded_path.write_text(json.dumps({**json.loads(v5_path.read_text()), 'xmss_log_lifetime': 32}).replace(
        '"xmss_log_lifetime": 32', '"xmss_log_lifetime": 31.9999999999999999'))
    with pytest.raises(ValidationError, match='31.9999999999999999'):
        validate_keystore_file(str(rounded_path), LeanXmssKeystore)

    # Tuple dispatch accepts both v4 and v5 and returns the matching Keystore subclass
    loaded_v5 = validate_keystore_file(str(v5_path), (Keystore, LeanXmssKeystore))
    assert isinstance(loaded_v5, LeanXmssKeystore)
    loaded_v4 = validate_keystore_file(
        'tests/test_key_handling/keystore_test_vectors/test0.json',
        (Keystore, LeanXmssKeystore),
    )
    assert type(loaded_v4) is Keystore

    # Expensive KDF check still applies to v5 keystores
    expensive_v5 = json.loads(v5_path.read_text(encoding='utf-8'))
    expensive_v5['crypto']['kdf']['params']['c'] = 2**40
    expensive_path = tmp_path / 'v5_expensive.json'
    expensive_path.write_text(json.dumps(expensive_v5), encoding='utf-8')
    with pytest.raises(ValidationError, match='more memory or computing time'):
        validate_keystore_file(str(expensive_path), (Keystore, LeanXmssKeystore))

    # Malformed v5 (missing scheme) reports v5 schema error, and unhashable version reports schema error
    bad_v5 = json.loads(v5_path.read_text(encoding='utf-8'))
    del bad_v5['scheme']
    bad_v5_path = tmp_path / 'v5_bad.json'
    bad_v5_path.write_text(json.dumps(bad_v5), encoding='utf-8')
    with pytest.raises(ValidationError, match="'scheme' is a required property"):
        validate_keystore_file(str(bad_v5_path), (Keystore, LeanXmssKeystore))

    unhashable_ver_path = tmp_path / 'bad_ver.json'
    unhashable_ver_path.write_text(json.dumps({'version': []}), encoding='utf-8')
    with pytest.raises(ValidationError, match='not the correct keystore file format'):
        validate_keystore_file(str(unhashable_ver_path), (Keystore, LeanXmssKeystore))


@pytest.mark.parametrize('signed_index, signed_address, valid', [
    (5, '0x00000000219ab540356cBB839Cbe05303d7705Fa', True),
    (5, '0xcd60A5f152724480c3a95E4Ff4dacEEf4074854d', False),  # another address
    (6, '0x00000000219ab540356cBB839Cbe05303d7705Fa', False),  # another index
])
def test_verify_bls_to_execution_change_keystore_json_binds_request(tmp_path, signed_index, signed_address,
                                                                     valid) -> None:
    chain_setting = get_chain_setting('mainnet')
    signed = bls_to_execution_change_keystore_generation(
        chain_setting=chain_setting, signing_key=42,
        withdrawal_address=signed_address, validator_index=signed_index,
    )
    btec_file = export_bls_to_execution_change_keystore_json(str(tmp_path), signed, 0)
    pubkey = bls.SkToPk(42).hex()

    # Every file is validly signed by the same key; only the requested values can tell them apart
    with open(btec_file, encoding='utf-8') as f:
        message = json.load(f)
    assert validate_bls_to_execution_change_keystore(
        message['message']['validator_index'], message['message']['to_execution_address'],
        message['signature'], pubkey, chain_setting)

    assert verify_bls_to_execution_change_keystore_json(
        btec_file, pubkey, chain_setting,
        validator_index=5, withdrawal_address='0x00000000219AB540356cbb839cbe05303d7705fa',
    ) == valid


@pytest.mark.parametrize('signed_index, signed_epoch, valid', [
    (5, 100, True),
    (5, 101, False),  # another epoch
    (6, 100, False),  # another index
])
def test_verify_signed_exit_json_binds_request(tmp_path, signed_index, signed_epoch, valid) -> None:
    chain_setting = get_chain_setting('mainnet')
    signed_exit = exit_transaction_generation(
        chain_setting=chain_setting, signing_key=42, validator_index=signed_index, epoch=signed_epoch,
    )
    exit_file = export_exit_transaction_json(str(tmp_path), signed_exit, 0)
    pubkey = bls.SkToPk(42).hex()

    # Every file is validly signed by the same key; only the requested values can tell them apart
    with open(exit_file, encoding='utf-8') as f:
        exit_json = json.load(f)
    assert validate_signed_exit(exit_json['message']['validator_index'], exit_json['message']['epoch'],
                                exit_json['signature'], pubkey, chain_setting)

    assert verify_signed_exit_json(exit_file, pubkey, chain_setting, validator_index=5, epoch=100) == valid


def test_repeated_validator_index_is_refused() -> None:
    assert validate_validator_indices('5, 6 7') == [5, 6, 7]
    with pytest.raises(ValidationError, match='Validator index 5 is in the list more than once'):
        validate_validator_indices('5,6,05')
