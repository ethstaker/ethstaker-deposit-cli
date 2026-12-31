from decimal import Decimal, Inexact, InvalidOperation, Overflow, localcontext
import click
import json
import re
import sys
import concurrent.futures
from typing import Any
from collections import Counter
from collections.abc import Sequence
from jsonschema.exceptions import ValidationError as JSValidationError

from click.types import BoolParamType
from click.exceptions import BadParameter

from eth_typing import (
    BLSPubkey,
    BLSSignature,
    HexAddress,
)
from eth_utils import (
    ValidationError as EthUtilsValidationError,
    is_hex_address,
    is_checksum_address,
    to_normalized_address,
    decode_hex,
)
from py_ecc.bls import G2ProofOfPossession as bls

from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.key_handling.key_derivation.pq_tree import pruned_b
from ethstaker_deposit.key_handling.keystore import Keystore, exact_number
from ethstaker_deposit.utils.intl import load_text
from ethstaker_deposit.utils.ssz import (
    BLSToExecutionChange,
    BLSToExecutionChangeKeystore,
    DepositData,
    DepositMessage,
    SignedBLSToExecutionChangeKeystore,
    SignedVoluntaryExit,
    VoluntaryExit,
    compute_bls_to_execution_change_domain,
    compute_bls_to_execution_change_keystore_domain,
    compute_builder_deposit_domain,
    compute_deposit_domain,
    compute_signing_root,
    compute_voluntary_exit_domain,
)
from ethstaker_deposit.credentials import (
    Credential,
)
from ethstaker_deposit.utils.constants import (
    BLS_WITHDRAWAL_PREFIX,
    BUILDER_MIN_DEPOSIT,
    BUILDER_WITHDRAWAL_PREFIX,
    COMPOUNDING_WITHDRAWAL_PREFIX,
    ETH2GWEI,
    EXECUTION_ADDRESS_WITHDRAWAL_PREFIX,
    MAX_DEPOSIT_AMOUNT,
)
from ethstaker_deposit.utils.crypto import (
    PBKDF2_MAX_COUNT,
    PBKDF2_MIN_COUNT,
    SCRYPT_MAX_COST,
    SCRYPT_MIN_COST,
    SHA256,
)
from ethstaker_deposit.settings import (
    BaseChainSetting,
    MainnetSetting,
    get_devnet_chain_setting,
    ALL_CHAINS
)

UINT64_MAX = 2**64 - 1

ALL_FORK_VERSIONS: dict[bytes, str] = {
    settings.GENESIS_FORK_VERSION: network_name
    for network_name, settings in ALL_CHAINS.items()
    # Ephemery's root changes with each reset: exits need a devnet setting that gives the current one
    if settings.GENESIS_VALIDATORS_ROOT is not None
}


#
# Deposit
#


def verify_deposit_data_json(filefolder: str, credentials: Sequence[Credential],
                             chain_setting: BaseChainSetting) -> bool:
    """
    Validate every deposit found in the bls_deposit_data JSON file folder.
    """
    all_valid_deposits = True
    deposit_json = []
    with open(filefolder, encoding='utf-8') as f:
        deposit_json = json.load(f)

    if len(deposit_json) != len(credentials):
        raise ValidationError(
            f"Number of deposits ({len(deposit_json)}) doesn't match "
            f"the number of credentials ({len(credentials)})."
        )

    with click.progressbar(length=len(deposit_json),
                           label=load_text(['msg_deposit_verification']),
                           show_percent=False, show_pos=True) as bar:

        with concurrent.futures.ProcessPoolExecutor() as executor:
            chain_settings = [chain_setting] * len(deposit_json)
            for valid_deposit in executor.map(validate_deposit, deposit_json, chain_settings, credentials):
                all_valid_deposits &= valid_deposit
                bar.update(1)

    return all_valid_deposits


def validate_deposit(deposit_data_dict: dict[str, Any], chain_setting: BaseChainSetting,
                     credential: Credential | None = None) -> bool:
    '''
    Checks whether a deposit is valid based on the staking deposit rules.
    https://github.com/ethereum/consensus-specs/blob/dev/specs/phase0/beacon-chain.md#deposits
    '''
    pubkey = BLSPubkey(bytes.fromhex(deposit_data_dict['pubkey']))
    withdrawal_credentials = bytes.fromhex(deposit_data_dict['withdrawal_credentials'])
    amount = deposit_data_dict['amount']
    signature = BLSSignature(bytes.fromhex(deposit_data_dict['signature']))
    deposit_message_root = bytes.fromhex(deposit_data_dict['deposit_message_root'])
    deposit_data_root = bytes.fromhex(deposit_data_dict['deposit_data_root'])
    fork_version = bytes.fromhex(deposit_data_dict['fork_version'])

    # Verify pubkey
    if len(pubkey) != 48:
        return False
    if credential and pubkey != credential.signing_pk:
        return False
    if credential and (amount != credential.amount
                       or fork_version != credential.chain_setting.GENESIS_FORK_VERSION):
        return False

    # Verify withdrawal credential
    if len(withdrawal_credentials) != 32:
        return False
    if (
        withdrawal_credentials[:1] == EXECUTION_ADDRESS_WITHDRAWAL_PREFIX
        or withdrawal_credentials[:1] == COMPOUNDING_WITHDRAWAL_PREFIX
    ):
        if credential and withdrawal_credentials[:1] != credential.withdrawal_prefix:
            return False
        if withdrawal_credentials[1:12] != b'\x00' * 11:
            return False
        if credential and credential.withdrawal_address is None:
            return False
        if credential and withdrawal_credentials[12:] != credential.withdrawal_address:
            return False
    else:
        return False

    # Verify deposit amount
    # on deposit message, the amount should be multiplied by the multiplier
    min_amount = chain_setting.MIN_DEPOSIT_AMOUNT * chain_setting.MULTIPLIER * ETH2GWEI
    if not min_amount <= amount <= MAX_DEPOSIT_AMOUNT:
        return False

    # Verify deposit signature && pubkey
    deposit_message = DepositMessage(  # type: ignore[no-untyped-call]
        pubkey=pubkey,
        withdrawal_credentials=withdrawal_credentials,
        amount=amount
    )

    if deposit_message.hash_tree_root != deposit_message_root:
        return False

    domain = compute_deposit_domain(fork_version)
    signing_root = compute_signing_root(deposit_message, domain)
    if not bls.Verify(pubkey, signing_root, signature):
        return False

    # Verify Deposit Root
    signed_deposit = DepositData(  # type: ignore[no-untyped-call]
        pubkey=pubkey,
        withdrawal_credentials=withdrawal_credentials,
        amount=amount,
        signature=signature,
    )
    return signed_deposit.hash_tree_root == deposit_data_root


def verify_builder_deposit_data_json(filefolder: str, credentials: Sequence[Credential]) -> bool:
    """
    Validate every builder deposit found in the builder_deposit_data JSON file folder.
    """
    all_valid_deposits = True
    with open(filefolder, encoding='utf-8') as f:
        deposit_json = json.load(f)

    if len(deposit_json) != len(credentials):
        raise ValidationError(
            f"Number of builder deposits ({len(deposit_json)}) doesn't match "
            f"the number of credentials ({len(credentials)})."
        )

    with click.progressbar(length=len(deposit_json),
                           label=load_text(['msg_deposit_verification']),
                           show_percent=False, show_pos=True) as bar:

        with concurrent.futures.ProcessPoolExecutor() as executor:
            for valid_deposit in executor.map(validate_builder_deposit, deposit_json, credentials):
                all_valid_deposits &= valid_deposit
                bar.update(1)

    return all_valid_deposits


def validate_builder_deposit(builder_deposit_data_dict: dict[str, Any], credential: Credential | None = None) -> bool:
    '''
    Checks whether a builder deposit is valid, per EIP-8282:
    https://github.com/ethereum/consensus-specs/blob/master/specs/gloas/beacon-chain.md
    Unlike validator deposits, there is no maximum amount.
    deposit_message_root and deposit_data_root are used purely as file-integrity checks
    '''
    pubkey = BLSPubkey(bytes.fromhex(builder_deposit_data_dict['pubkey']))
    withdrawal_credentials = bytes.fromhex(builder_deposit_data_dict['withdrawal_credentials'])
    amount = builder_deposit_data_dict['amount']
    signature = BLSSignature(bytes.fromhex(builder_deposit_data_dict['signature']))
    deposit_message_root = bytes.fromhex(builder_deposit_data_dict['deposit_message_root'])
    deposit_data_root = bytes.fromhex(builder_deposit_data_dict['deposit_data_root'])
    fork_version = bytes.fromhex(builder_deposit_data_dict['fork_version'])

    # Verify pubkey
    if len(pubkey) != 48:
        return False
    if credential and pubkey != credential.signing_pk:
        return False
    if credential and (amount != credential.amount
                       or fork_version != credential.chain_setting.GENESIS_FORK_VERSION):
        return False

    # Verify withdrawal credential: builders always use the execution-address form
    if len(withdrawal_credentials) != 32:
        return False
    if withdrawal_credentials[:1] != BUILDER_WITHDRAWAL_PREFIX:
        return False
    if credential and withdrawal_credentials[:1] != credential.withdrawal_prefix:
        return False
    if withdrawal_credentials[1:12] != b'\x00' * 11:
        return False
    if credential and credential.withdrawal_address is None:
        return False
    if credential and withdrawal_credentials[12:] != credential.withdrawal_address:
        return False

    # Verify deposit amount; no upper bound for builders
    if amount < BUILDER_MIN_DEPOSIT:
        return False

    # Verify deposit signature && pubkey
    builder_deposit_message = DepositMessage(  # type: ignore[no-untyped-call]
        pubkey=pubkey,
        withdrawal_credentials=withdrawal_credentials,
        amount=amount,
    )

    if builder_deposit_message.hash_tree_root != deposit_message_root:
        return False

    domain = compute_builder_deposit_domain(fork_version)
    signing_root = compute_signing_root(builder_deposit_message, domain)
    if not bls.Verify(pubkey, signing_root, signature):
        return False

    builder_deposit_data = DepositData(  # type: ignore[no-untyped-call]
        pubkey=pubkey,
        withdrawal_credentials=withdrawal_credentials,
        amount=amount,
        signature=signature,
    )
    return builder_deposit_data.hash_tree_root == deposit_data_root


def validate_password_strength(password: str) -> str:
    if len(password) < 12:
        raise ValidationError(load_text(['msg_password_length']))

    encoding = sys.stdin.encoding.lower()
    if encoding != 'utf-8' and not password.isascii():
        if sys.platform == 'win32':
            raise ValidationError(load_text(['msg_password_utf8_win32']))
        else:
            raise ValidationError(load_text(['msg_password_utf8']))

    return password


def validate_int_range(num: Any, low: int, high: int) -> int:
    '''
    Verifies that `num` is an `int` and low <= num < high
    '''
    try:
        if isinstance(num, bool):
            raise ValidationError('Num is bool')
        num_int = int(num)  # Try cast to int
        if num_int != float(num):  # Check num is not float
            raise ValidationError('Num is float')
        if not (low <= num_int < high):  # Check num in range
            raise ValidationError('Num is not in range')
        return num_int
    except (TypeError, ValueError, ValidationError):
        raise ValidationError(load_text(['err_not_positive_integer']))


def validate_devnet_leanxmss_leaves(num: Any) -> int:
    '''
    Verifies that `num` is a power of two from 2^16 to 2^32, see pruned_b
    '''
    leaves = validate_int_range(num, 1, 2**32 + 1)
    try:
        pruned_b(leaves)
    except ValueError:
        raise ValidationError(load_text(['err_not_power_of_two']))
    return leaves


def validate_withdrawal_address(ctx: click.Context | None, param: Any, address: str,
                                require: bool = False) -> HexAddress | None:
    if address in ("", None):
        if require:
            raise ValidationError(load_text(['err_missing_address']))
        return None
    if not is_hex_address(address):
        raise ValidationError(load_text(['err_invalid_ECDSA_hex_addr']))
    if not is_checksum_address(address):
        raise ValidationError(load_text(['err_invalid_ECDSA_hex_addr_checksum']))

    normalized_address = to_normalized_address(address)
    click.echo(f'\n{load_text(["msg_ECDSA_hex_addr_withdrawal"])}\n')
    return normalized_address


def validate_yesno(ctx: click.Context | None, param: Any, value: str) -> bool:
    '''
    Verifies that a value is part of the bool values accepted by click. The string values “1”, “true”,
    “t”, “yes”, “y”, and “on” convert to True. “0”, “false”, “f”, “no”, “n”, and “off” convert to False.
    '''
    try:
        param = BoolParamType()
        converted = param.convert(value, param, ctx)
        if converted is None:
            raise BadParameter('Invalid boolean value')
        return converted
    except (AttributeError, BadParameter):
        raise ValidationError(load_text(['err_invalid_bool_value']))


def _ether_to_gwei(amount: str) -> Decimal:
    '''
    `amount` in gwei. Raises Inexact instead of rounding it, or its subclass Overflow if it is too large.
    '''
    with localcontext() as context:
        context.traps[Inexact] = True
        return Decimal(amount) * ETH2GWEI


def validate_deposit_amount(amount: str, **kwargs: dict[str, Any]) -> int:
    '''
    Verifies that `amount` is a valid gwei denomination and 1 ether <= amount <= MAX_DEPOSIT_AMOUNT gwei
    Amount is expected to be in ether and the returned value will be converted to gwei and represented as an int
    Optional `kwargs`:
    - `params` (dict): can include the resolved `chain_setting` to override
    default chain settings.
    '''
    try:
        amount_gwei = _ether_to_gwei(amount)

        params = kwargs.get('params', {})
        chain_setting = params.get('chain_setting') or MainnetSetting
        min_amount = chain_setting.MIN_DEPOSIT_AMOUNT

        if amount_gwei % 1 != 0:
            raise ValidationError(load_text(['err_not_gwei_denomination']))

        if amount_gwei < min_amount * ETH2GWEI:
            raise ValidationError(load_text(['err_min_deposit']).format(min_deposit=min_amount))

        if chain_setting.MULTIPLIER == 0:
            raise ValidationError(load_text(['err_zero_multiplier']))

        if amount_gwei > MAX_DEPOSIT_AMOUNT / chain_setting.MULTIPLIER:
            max_amount = Decimal(MAX_DEPOSIT_AMOUNT // chain_setting.MULTIPLIER) / ETH2GWEI
            raise ValidationError(load_text(['err_max_deposit']).format(max_deposit=max_amount))

        return int(amount_gwei)
    except (InvalidOperation, Overflow):
        raise ValidationError(load_text(['err_invalid_amount']))
    except Inexact:
        raise ValidationError(load_text(['err_not_gwei_denomination']))


def validate_builder_deposit_amount(amount: str, **kwargs: dict[str, Any]) -> int:
    '''
    Verifies that `amount` is a valid gwei denomination and amount >= BUILDER_MIN_DEPOSIT gwei.
    Amount is expected to be in ether and the returned value will be converted to gwei and
    represented as an int. Builders have no upper bound but the 64 bits of the amount.
    '''
    try:
        amount_gwei = _ether_to_gwei(amount)

        if amount_gwei % 1 != 0:
            raise ValidationError(load_text(['err_not_gwei_denomination']))

        if amount_gwei < BUILDER_MIN_DEPOSIT:
            raise ValidationError(load_text(['err_min_deposit']))

        if amount_gwei > UINT64_MAX:
            raise ValidationError(load_text(['err_max_deposit']).format(max_deposit=UINT64_MAX // ETH2GWEI))

        return int(amount_gwei)
    except (InvalidOperation, Overflow):
        raise ValidationError(load_text(['err_invalid_amount']))
    except Inexact:
        raise ValidationError(load_text(['err_not_gwei_denomination']))


#
# BLSToExecutionChange
#

def _bls_to_execution_change_validator(kwargs: dict[str, Any]) -> bool:
    return validate_bls_to_execution_change(**kwargs)


def verify_bls_to_execution_change_json(filefolder: str,
                                        credentials: Sequence[Credential],
                                        *,
                                        input_validator_indices: Sequence[int],
                                        input_withdrawal_address: str,
                                        chain_setting: BaseChainSetting) -> bool:
    """
    Validate every BLSToExecutionChange found in the bls_to_execution_change JSON file folder.
    """
    btec_json = []
    with open(filefolder, encoding='utf-8') as f:
        btec_json = json.load(f)

    if len(btec_json) != len(credentials):
        return False

    all_valid_bls_changes = True
    with click.progressbar(length=len(btec_json),
                           label=load_text(['msg_bls_to_execution_change_verification']),
                           show_percent=False, show_pos=True) as bar:

        executor_kwargs = [{
            'btec_dict': btec,
            'credential': credential,
            'input_validator_index': input_validator_index,
            'input_withdrawal_address': input_withdrawal_address,
            'chain_setting': chain_setting,
        } for btec, credential, input_validator_index in zip(btec_json, credentials, input_validator_indices)]

        with concurrent.futures.ProcessPoolExecutor() as executor:
            for valid_bls_change in executor.map(_bls_to_execution_change_validator, executor_kwargs):
                all_valid_bls_changes &= valid_bls_change
                bar.update(1)

    return all_valid_bls_changes


def validate_bls_to_execution_change(btec_dict: dict[str, Any],
                                     credential: Credential,
                                     *,
                                     input_validator_index: int,
                                     input_withdrawal_address: str,
                                     chain_setting: BaseChainSetting) -> bool:
    validator_index = int(btec_dict['message']['validator_index'])
    from_bls_pubkey = BLSPubkey(decode_hex(btec_dict['message']['from_bls_pubkey']))
    to_execution_address = decode_hex(btec_dict['message']['to_execution_address'])
    signature = BLSSignature(decode_hex(btec_dict['signature']))
    genesis_validators_root = decode_hex(btec_dict['metadata']['genesis_validators_root'])

    if validator_index != input_validator_index:
        return False
    if from_bls_pubkey != credential.withdrawal_pk:
        return False
    if (
        to_execution_address != credential.withdrawal_address
        or to_execution_address != decode_hex(input_withdrawal_address)
    ):
        return False
    if genesis_validators_root != chain_setting.GENESIS_VALIDATORS_ROOT:
        return False

    message = BLSToExecutionChange(  # type: ignore[no-untyped-call]
        validator_index=validator_index,
        from_bls_pubkey=from_bls_pubkey,
        to_execution_address=to_execution_address,
    )
    domain = compute_bls_to_execution_change_domain(
        fork_version=chain_setting.GENESIS_FORK_VERSION,
        genesis_validators_root=genesis_validators_root,
    )
    signing_root = compute_signing_root(message, domain)

    if not bls.Verify(BLSPubkey(credential.withdrawal_pk), signing_root, signature):
        return False

    return True


def normalize_bls_withdrawal_credentials_to_bytes(bls_withdrawal_credentials: str) -> bytes:
    try:
        if bls_withdrawal_credentials.startswith('0x'):
            bls_withdrawal_credentials = bls_withdrawal_credentials[2:]
        bls_withdrawal_credentials_bytes = bytes.fromhex(bls_withdrawal_credentials)
    except (AttributeError, TypeError, ValueError):
        raise ValidationError(load_text(['err_incorrect_hex_form']) + '\n')
    return bls_withdrawal_credentials_bytes


def is_execution_address_withdrawal_credentials(withdrawal_credentials: bytes) -> bool:
    return (
        len(withdrawal_credentials) == 32
        and withdrawal_credentials[:1] == EXECUTION_ADDRESS_WITHDRAWAL_PREFIX
        and withdrawal_credentials[1:12] == b'\x00' * 11
    )


def validate_bls_withdrawal_credentials(bls_withdrawal_credentials: str) -> bytes:
    bls_withdrawal_credentials_bytes = normalize_bls_withdrawal_credentials_to_bytes(bls_withdrawal_credentials)

    if is_execution_address_withdrawal_credentials(bls_withdrawal_credentials_bytes):
        raise ValidationError(load_text(['err_is_already_01_form']) + '\n')

    try:
        if len(bls_withdrawal_credentials_bytes) != 32:
            raise ValidationError('Length is not 32')
        if bls_withdrawal_credentials_bytes[:1] != BLS_WITHDRAWAL_PREFIX:
            raise ValidationError('Prefix is wrong')
    except (ValueError, ValidationError):
        raise ValidationError(load_text(['err_not_bls_form']) + '\n')

    return bls_withdrawal_credentials_bytes


def normalize_input_list(input: str) -> Sequence[str]:
    try:
        input = input.strip('[({})]')
        input = re.sub(' +', ' ', input)
        result = re.split(r'; |, | |,|;', input)
    except Exception:
        raise ValidationError(load_text(['err_incorrect_list']) + '\n')
    return result


def validate_bls_withdrawal_credentials_list(input_bls_withdrawal_credentials_list: str) -> Sequence[bytes]:
    bls_withdrawal_credentials_list = normalize_input_list(input_bls_withdrawal_credentials_list)
    return [validate_bls_withdrawal_credentials(cred) for cred in bls_withdrawal_credentials_list]


def validate_validator_indices(input_validator_indices: str) -> Sequence[int]:
    normalized_list = normalize_input_list(input_validator_indices)
    indices = [validate_int_range(index, 0, 2**32) for index in normalized_list]
    for index, count in Counter(indices).items():
        if count > 1:
            raise ValidationError(load_text(['err_repeated_index'], func='normalize_input_list').format(index=index))
    return indices


def validate_bls_withdrawal_credentials_matching(bls_withdrawal_credentials: bytes, credential: Credential) -> None:
    if bls_withdrawal_credentials[1:] != SHA256(credential.withdrawal_pk)[1:]:
        raise ValidationError(load_text(['err_not_matching']) + '\n')


#
# Exit Message Validation
#


def validate_keystore_file(
    file_path: str,
    keystore_class: type[Keystore] | tuple[type[Keystore], ...] = Keystore,
) -> Keystore:
    try:
        classes = keystore_class if isinstance(keystore_class, tuple) else (keystore_class,)
        with open(file_path, encoding='utf-8') as f:
            data = json.load(f, parse_float=exact_number)
        version = data.get('version') if isinstance(data, dict) else None
        saved_keystore = next((cls for cls in classes if cls.version == version), classes[0]).from_json(data)
    except FileNotFoundError:
        # Required as captive_prompt_callback does not utilize click type argument for validation
        raise ValidationError(load_text(['err_file_not_found']) + '\n')
    except JSValidationError as err:
        raise ValidationError(load_text(['err_invalid_keystore_file']) + '\n\n' + str(err) + '\n')
    except Exception:
        raise ValidationError(load_text(['err_unknown_keystore_file']) + '\n')
    # The schema guarantees c for pbkdf2 and n, r, p for scrypt
    params = saved_keystore.crypto.kdf.params
    if 'c' in params:
        cost, minimum, maximum = params['c'], PBKDF2_MIN_COUNT, PBKDF2_MAX_COUNT
    else:
        cost, minimum, maximum = params['n'] * params['r'] * params['p'], SCRYPT_MIN_COST, SCRYPT_MAX_COST
    if cost > maximum:
        raise ValidationError(load_text(['err_keystore_kdf_too_expensive']) + '\n')
    if cost < minimum:  # else the refusal to decrypt it would read as a wrong password
        raise ValidationError(load_text(['err_keystore_kdf_too_weak']) + '\n')
    return saved_keystore


def verify_signed_exit_json(file_folder: str, pubkey: str, chain_setting: BaseChainSetting, *,
                            validator_index: int, epoch: int) -> bool:
    with open(file_folder, encoding='utf-8') as f:
        deposit_json: SignedVoluntaryExit = json.load(f)
        signature = deposit_json["signature"]
        message = deposit_json["message"]
        if int(message["validator_index"]) != validator_index or int(message["epoch"]) != epoch:
            return False
        return validate_signed_exit(message["validator_index"], message["epoch"], signature, pubkey, chain_setting)


def validate_signed_exit(validator_index: str,
                         epoch: str,
                         signature: str,
                         pubkey: str,
                         chain_setting: BaseChainSetting) -> bool:
    if chain_setting.GENESIS_VALIDATORS_ROOT is None:
        raise ValidationError(load_text(['missing_genesis_validators_root'],
                                        func='validate_genesis_validators_root'))

    bls_pubkey = BLSPubkey(bytes.fromhex(pubkey))
    bls_signature = BLSSignature(decode_hex(signature))
    message = VoluntaryExit(  # type: ignore[no-untyped-call]
        epoch=int(epoch),
        validator_index=int(validator_index)
    )

    domain = compute_voluntary_exit_domain(
        fork_version=chain_setting.EXIT_FORK_VERSION,
        genesis_validators_root=chain_setting.GENESIS_VALIDATORS_ROOT
    )

    signing_root = compute_signing_root(message, domain)
    return bls.Verify(bls_pubkey, signing_root, bls_signature)


#
# BLS to Execution Change Keystore Validation
#


def verify_bls_to_execution_change_keystore_json(file_folder: str,
                                                 pubkey: str,
                                                 chain_setting: BaseChainSetting,
                                                 *,
                                                 validator_index: int,
                                                 withdrawal_address: str) -> bool:
    with open(file_folder, encoding='utf-8') as f:
        deposit_json: SignedBLSToExecutionChangeKeystore = json.load(f)
        signature = deposit_json["signature"]
        message = deposit_json["message"]
        if (int(message["validator_index"]) != validator_index
                or to_normalized_address(message["to_execution_address"])
                != to_normalized_address(withdrawal_address)):
            return False
        return validate_bls_to_execution_change_keystore(message["validator_index"],
                                                         message["to_execution_address"],
                                                         signature,
                                                         pubkey,
                                                         chain_setting)


def validate_bls_to_execution_change_keystore(validator_index: str,
                                              to_execution_address: str,
                                              signature: str,
                                              pubkey: str,
                                              chain_setting: BaseChainSetting) -> bool:
    if chain_setting.GENESIS_VALIDATORS_ROOT is None:
        raise ValidationError(load_text(['missing_genesis_validators_root'],
                                        func='validate_genesis_validators_root'))

    bls_pubkey = BLSPubkey(bytes.fromhex(pubkey))
    bls_signature = BLSSignature(decode_hex(signature))
    message = BLSToExecutionChangeKeystore(  # type: ignore[no-untyped-call]
        to_execution_address=decode_hex(to_execution_address),
        validator_index=int(validator_index)
    )

    domain = compute_bls_to_execution_change_keystore_domain(
        fork_version=chain_setting.GENESIS_FORK_VERSION,
        genesis_validators_root=chain_setting.GENESIS_VALIDATORS_ROOT
    )

    signing_root = compute_signing_root(message, domain)
    return bls.Verify(bls_pubkey, signing_root, bls_signature)


def validate_keystore_pubkey(keystore: Keystore, secret: bytes) -> None:
    '''
    Raises unless `secret`, decrypted from `keystore`, is the key of its pubkey, which the EIP-2335 checksum does not
    cover.
    '''
    try:
        matches = keystore._pubkey(secret) == keystore.pubkey.lower()
    except EthUtilsValidationError:  # not a private key
        matches = False
    if not matches:
        raise ValidationError('\n' + load_text(['err_keystore_pubkey'], func='validate_keystore_file') + '\n')


#
# Devnet Chain Setting Validation
#

def validate_devnet_chain_setting(ctx: click.Context, param: Any, value: str | None) -> BaseChainSetting | None:
    if value is None:
        return None

    # Protect against unnecessarily large JSON payloads, see https://docs.python.org/3/library/json.html
    if len(value) > 400:
        raise ValidationError(
            load_text(['err_devnet_chain_setting_too_large'], func='validate_devnet_chain_setting_json') + '\n'
        )
    trimmed_value = value

    if validate_devnet_chain_setting_json(trimmed_value):
        click.echo(f'\n{load_text(["arg_devnet_chain_setting_warning"])}\n')
        devnet_chain_setting_dict = json.loads(trimmed_value)
        chain_setting = get_devnet_chain_setting(
            network_name=devnet_chain_setting_dict['network_name'],
            genesis_fork_version=devnet_chain_setting_dict['genesis_fork_version'],
            exit_fork_version=devnet_chain_setting_dict['exit_fork_version'],
            genesis_validator_root=devnet_chain_setting_dict.get('genesis_validator_root', None),
            multiplier=devnet_chain_setting_dict.get('multiplier', 1),
            min_activation_amount=devnet_chain_setting_dict.get('min_activation_amount', 32),
            min_deposit_amount=devnet_chain_setting_dict.get('min_deposit_amount', 1),
            chain_id=(_validate_positive_integer(devnet_chain_setting_dict['chain_id'], 'chain_id')
                      if 'chain_id' in devnet_chain_setting_dict else None),
        )
        click.echo(str(chain_setting) + '\n')
        return chain_setting
    else:
        raise ValidationError(load_text(['err_invalid_devnet_chain_setting']) + '\n')


def validate_devnet_chain_setting_json(json_value: str) -> bool:
    try:
        devnet_chain_setting_dict = json.loads(json_value)

        if not isinstance(devnet_chain_setting_dict, dict):
            raise ValidationError(load_text(['err_devnet_chain_setting_not_object']) + '\n')

        required_keys = ('network_name', 'genesis_fork_version', 'exit_fork_version')
        optional_keys = ('genesis_validator_root', 'multiplier', 'min_activation_amount', 'min_deposit_amount',
                         'chain_id')

        all_keys = all(key in devnet_chain_setting_dict for key in required_keys)

        if not all_keys:
            raise ValidationError(load_text(['err_devnet_chain_setting_missing_keys']) + '\n')

        network_name = devnet_chain_setting_dict['network_name']
        # It is shown in the terminal, where control characters could hide or replace the values shown with it
        if not isinstance(network_name, str) or not network_name.strip() or not network_name.isprintable():
            raise ValidationError(
                load_text(['err_devnet_chain_setting_invalid_network_name'],
                          func='validate_devnet_chain_setting_json') + '\n'
            )

        genesis_fork_version = _decode_fixed_hex(
            devnet_chain_setting_dict['genesis_fork_version'], 4,
            'invalid_genesis_fork_version',
        )
        if genesis_fork_version in ALL_FORK_VERSIONS:
            known_network = ALL_FORK_VERSIONS[genesis_fork_version]
            raise ValidationError(load_text(['err_devnet_known_genesis_fork_version']) + f' ({known_network})' + '\n')

        exit_fork_version = _decode_fixed_hex(
            devnet_chain_setting_dict['exit_fork_version'], 4,
            'invalid_exit_fork_version',
        )

        if 'genesis_validator_root' in devnet_chain_setting_dict:
            genesis_validators_root = _decode_fixed_hex(
                devnet_chain_setting_dict['genesis_validator_root'], 32,
                'invalid_genesis_validator_root',
            )
            for name, setting in ALL_CHAINS.items():  # the two make the domain of an exit
                if (exit_fork_version, genesis_validators_root) == (
                        setting.EXIT_FORK_VERSION, setting.GENESIS_VALIDATORS_ROOT):
                    raise ValidationError(load_text(['err_devnet_known_exit_fork_version']) + f' ({name})' + '\n')

        if 'multiplier' in devnet_chain_setting_dict:
            _validate_positive_integer(devnet_chain_setting_dict['multiplier'], 'multiplier')

        if 'chain_id' in devnet_chain_setting_dict:  # EIP-155, for ERC-8517 leanXMSS seed paths
            _validate_positive_integer(devnet_chain_setting_dict['chain_id'], 'chain_id')

        for key in ('min_activation_amount', 'min_deposit_amount'):
            if key in devnet_chain_setting_dict:
                _validate_positive_number(devnet_chain_setting_dict[key], key)

        allowed_keys = set(required_keys + optional_keys)
        unknown_keys = set(devnet_chain_setting_dict) - allowed_keys
        if unknown_keys:
            raise ValidationError(load_text(['err_devnet_chain_setting_unknown_keys']) + '\n')

        return True
    except json.JSONDecodeError:
        raise ValidationError(load_text(['err_devnet_chain_setting_invalid_json']) + '\n')


def _decode_fixed_hex(value: Any, size: int, message_key: str) -> bytes:
    if not isinstance(value, str):
        raise ValidationError(
            load_text(['dynamic', message_key], func='validate_devnet_chain_setting_json') + '\n'
        )
    try:
        decoded = decode_hex(value)
    except (TypeError, ValueError):
        raise ValidationError(
            load_text(['dynamic', message_key], func='validate_devnet_chain_setting_json') + '\n'
        )
    if len(decoded) != size:
        raise ValidationError(
            load_text(['dynamic', message_key], func='validate_devnet_chain_setting_json') + '\n'
        )
    return decoded


def _validate_positive_integer(value: Any, field_name: str) -> int:
    # The raw value is stored and used in arithmetic: a string would repeat, a float would make amounts floats
    if type(value) is not int:
        raise ValidationError(
            load_text(['err_devnet_chain_setting_invalid_number'],
                      func='validate_devnet_chain_setting_json') + f' ({field_name})\n'
        )
    integer = value
    if integer <= 0:
        raise ValidationError(
            load_text(['err_devnet_chain_setting_positive_number'],
                      func='validate_devnet_chain_setting_json') + f' ({field_name})\n'
        )
    return integer


def _validate_positive_number(value: Any, field_name: str) -> Decimal:
    # The raw value is stored and used in arithmetic, where a string would repeat
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationError(
            load_text(['err_devnet_chain_setting_invalid_number'],
                      func='validate_devnet_chain_setting_json') + f' ({field_name})\n'
        )
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValidationError(
            load_text(['err_devnet_chain_setting_invalid_number'],
                      func='validate_devnet_chain_setting_json') + f' ({field_name})\n'
        )
    if not number.is_finite() or number <= 0:
        raise ValidationError(
            load_text(['err_devnet_chain_setting_positive_number'],
                      func='validate_devnet_chain_setting_json') + f' ({field_name})\n'
        )
    return number


def validate_genesis_validators_root(chain_setting: BaseChainSetting) -> None:
    if chain_setting.GENESIS_VALIDATORS_ROOT is None:
        raise ValidationError(load_text(
            ['missing_genesis_validators_root'],
            func='validate_genesis_validators_root',
        ))
