import os
import click
import concurrent.futures
from typing import Any
from collections.abc import Sequence

from eth_typing import HexAddress

from ethstaker_deposit.credentials import (
    CredentialList,
    Credential
)
from ethstaker_deposit.utils.ascii_art import OWL_0
from ethstaker_deposit.utils.validation import (
    validate_bls_withdrawal_credentials_list,
    validate_bls_withdrawal_credentials_matching,
    validate_withdrawal_address,
    validate_int_range,
    verify_bls_to_execution_change_json,
    validate_validator_indices,
    validate_genesis_validators_root,
)
from ethstaker_deposit.utils.constants import (
    DEFAULT_BLS_TO_EXECUTION_CHANGES_FOLDER_NAME,
    ETH2GWEI
)
from ethstaker_deposit.utils.click import (
    JITCommand,
    chain_arguments_decorator,
    captive_prompt_callback,
    jit_option,
    prompt_if_none,
)
from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.utils.symlink import create_output_directory
from ethstaker_deposit.utils.export_data import delete_unless_verified
from ethstaker_deposit.utils.intl import load_text
from ethstaker_deposit.utils import config
from ethstaker_deposit.utils.terminal import clear_terminal
from ethstaker_deposit.settings import (
    BaseChainSetting,
)
from .existing_mnemonic import (
    load_mnemonic_arguments_decorator,
)


def _validate_credentials_match(kwargs: dict[str, Any]) -> ValidationError | None:
    credential: Credential = kwargs.pop('credential')
    bls_withdrawal_credentials: bytes = kwargs.pop('bls_withdrawal_credentials')

    try:
        validate_bls_withdrawal_credentials_matching(bls_withdrawal_credentials, credential)
    except ValidationError as e:
        return e
    return None


FUNC_NAME = 'generate_bls_to_execution_change'


@click.command(
    cls=JITCommand,
    help=lambda: load_text(['arg_generate_bls_to_execution_change', 'help'], func=FUNC_NAME),
)
@jit_option(
    default=os.getcwd(),
    help=lambda: load_text(['arg_bls_to_execution_changes_folder', 'help'], func=FUNC_NAME),
    param_decls='--bls_to_execution_changes_folder',
    type=click.Path(exists=True, file_okay=False, dir_okay=True),
)
@chain_arguments_decorator(FUNC_NAME, __file__, 'arg_chain')
@load_mnemonic_arguments_decorator
@jit_option(
    callback=captive_prompt_callback(
        lambda num, _: validate_int_range(num, 0, 2**32),
        lambda: load_text(['arg_validator_start_index', 'prompt'], func=FUNC_NAME),
    ),
    default=0,
    help=lambda: load_text(['arg_validator_start_index', 'help'], func=FUNC_NAME),
    param_decls="--validator_start_index",
    prompt=lambda: load_text(['arg_validator_start_index', 'prompt'], func=FUNC_NAME),
)
@jit_option(
    callback=captive_prompt_callback(
        lambda validator_indices, _: validate_validator_indices(validator_indices),
        lambda: load_text(['arg_validator_indices', 'prompt'], func=FUNC_NAME),
    ),
    help=lambda: load_text(['arg_validator_indices', 'help'], func=FUNC_NAME),
    param_decls='--validator_indices',
    prompt=lambda: load_text(['arg_validator_indices', 'prompt'], func=FUNC_NAME),
)
@jit_option(
    callback=captive_prompt_callback(
        lambda bls_withdrawal_credentials_list, _:
            validate_bls_withdrawal_credentials_list(bls_withdrawal_credentials_list),
        lambda: load_text(['arg_bls_withdrawal_credentials_list', 'prompt'], func=FUNC_NAME),
        prompt_if=prompt_if_none,
    ),
    help=lambda: load_text(['arg_bls_withdrawal_credentials_list', 'help'], func=FUNC_NAME),
    param_decls='--bls_withdrawal_credentials_list',
    prompt=False,  # the callback handles the prompt, to avoid second callback with bytes
)
@jit_option(
    callback=captive_prompt_callback(
        lambda address, _: validate_withdrawal_address(None, None, address),
        lambda: load_text(['arg_withdrawal_address', 'prompt'], func=FUNC_NAME),
        lambda: load_text(['arg_withdrawal_address', 'confirm'], func=FUNC_NAME),
        lambda: load_text(['arg_withdrawal_address', 'mismatch'], func=FUNC_NAME),
        prompt_if=prompt_if_none,
    ),
    help=lambda: load_text(['arg_withdrawal_address', 'help'], func=FUNC_NAME),
    param_decls=['--withdrawal_address'],
    prompt=False,  # the callback handles the prompt
)
@click.pass_context
def generate_bls_to_execution_change(
        ctx: click.Context,
        bls_to_execution_changes_folder: str,
        chain_setting: BaseChainSetting,
        mnemonic: str,
        mnemonic_password: str,
        validator_start_index: int,
        validator_indices: Sequence[int],
        bls_withdrawal_credentials_list: Sequence[bytes],
        withdrawal_address: HexAddress,
        **kwargs: Any) -> None:
    # Generate folder
    bls_to_execution_changes_folder = os.path.join(
        bls_to_execution_changes_folder,
        DEFAULT_BLS_TO_EXECUTION_CHANGES_FOLDER_NAME,
    )
    create_output_directory(bls_to_execution_changes_folder)

    validate_genesis_validators_root(chain_setting)

    if len(validator_indices) != len(bls_withdrawal_credentials_list):
        raise ValueError(
            f"The size of `validator_indices` ({len(validator_indices)}) should be the same as "
            f"`bls_withdrawal_credentials_list` ({len(bls_withdrawal_credentials_list)})."
        )

    num_validators = len(validator_indices)
    amounts = [round(chain_setting.MIN_ACTIVATION_AMOUNT * ETH2GWEI)] * num_validators

    credentials = CredentialList.from_mnemonic(
        mnemonic=mnemonic,
        mnemonic_password=mnemonic_password,
        num_keys=num_validators,
        amounts=amounts,
        chain_setting=chain_setting,
        start_index=validator_start_index,
        hex_withdrawal_address=withdrawal_address,
        compounding=False,
    )

    # Check if the given old bls_withdrawal_credentials is as same as the mnemonic generated
    with click.progressbar(length=len(credentials.credentials),
                           label=load_text(['msg_credentials_verification']),
                           show_percent=False, show_pos=True) as bar:
        executor_kwargs = [{
            'credential': credential,
            'bls_withdrawal_credentials': bls_withdrawal_credentials_list[i],
        } for i, credential in enumerate(credentials.credentials)]

        with concurrent.futures.ProcessPoolExecutor() as executor:
            for e in executor.map(_validate_credentials_match, executor_kwargs):
                bar.update(1)
                if e is not None:
                    raise e

    btec_file = credentials.export_bls_to_execution_change_json(bls_to_execution_changes_folder, validator_indices)

    with delete_unless_verified(btec_file):
        json_file_validation_result = verify_bls_to_execution_change_json(
            btec_file,
            credentials.credentials,
            input_validator_indices=validator_indices,
            input_withdrawal_address=withdrawal_address,
            chain_setting=chain_setting,
        )
        if not json_file_validation_result:
            raise ValidationError(load_text(['err_verify_btec']))

    clear_terminal()
    click.echo(OWL_0)
    click.echo(load_text(['msg_creation_success']) + str(bls_to_execution_changes_folder))
    # A signature by another validator's key verifies here, but not on the beacon chain
    click.echo(load_text(['msg_check_indices']))
    for credential, validator_index in zip(credentials.credentials, validator_indices):
        click.echo(f'{validator_index}: 0x{credential.signing_pk.hex()}')

    if not config.non_interactive:
        click.pause(load_text(['msg_pause']))
