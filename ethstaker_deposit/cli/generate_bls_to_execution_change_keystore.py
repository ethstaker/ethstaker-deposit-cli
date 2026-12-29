import click
import os
import sys
import time
from typing import Any

from eth_typing import HexAddress

from ethstaker_deposit.bls_to_execution_change_keystore import (
    bls_to_execution_change_keystore_generation,
    export_bls_to_execution_change_keystore_json,
)
from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.key_handling.keystore import Keystore
from ethstaker_deposit.utils import config
from ethstaker_deposit.utils.validation import (
    validate_withdrawal_address,
    validate_int_range,
    validate_keystore_file,
    validate_keystore_pubkey,
    verify_bls_to_execution_change_keystore_json,
    validate_genesis_validators_root,
)
from ethstaker_deposit.utils.constants import (
    DEFAULT_BLS_TO_EXECUTION_CHANGES_KEYSTORE_FOLDER_NAME,
)
from ethstaker_deposit.utils.symlink import create_output_directory
from ethstaker_deposit.utils.click import (
    JITCommand,
    chain_arguments_decorator,
    captive_prompt_callback,
    jit_option,
    prompt_if_none,
)
from ethstaker_deposit.utils.export_data import delete_unless_verified
from ethstaker_deposit.utils.intl import load_text
from ethstaker_deposit.settings import (
    BaseChainSetting,
)


FUNC_NAME = 'generate_bls_to_execution_change_keystore'


@click.command(
    cls=JITCommand,
    help=lambda: load_text(['arg_generate_bls_to_execution_change', 'help'], func=FUNC_NAME),
)
@chain_arguments_decorator(FUNC_NAME, __file__, 'arg_chain')
@jit_option(
    callback=captive_prompt_callback(
        lambda file, _: validate_keystore_file(file),
        lambda: load_text(['arg_bls_to_execution_changes_keystore_keystore', 'prompt'], func=FUNC_NAME),
        prompt_if=prompt_if_none,
    ),
    help=lambda: load_text(['arg_bls_to_execution_changes_keystore_keystore', 'help'], func=FUNC_NAME),
    param_decls='--keystore',
    prompt=False,
)
@jit_option(
    callback=captive_prompt_callback(
        lambda x, _: x,
        lambda: load_text(['arg_bls_to_execution_changes_keystore_keystore_password', 'prompt'], func=FUNC_NAME),
        None,
        lambda: load_text(['arg_bls_to_execution_changes_keystore_keystore_password', 'invalid'], func=FUNC_NAME),
        True,
    ),
    help=lambda: load_text(['arg_bls_to_execution_changes_keystore_keystore_password', 'help'], func=FUNC_NAME),
    hide_input=True,
    param_decls='--keystore_password',
    prompt=lambda: load_text(['arg_bls_to_execution_changes_keystore_keystore_password', 'prompt'], func=FUNC_NAME),
)
@jit_option(
    callback=captive_prompt_callback(
        lambda num, _: validate_int_range(num, 0, 2**32),
        lambda: load_text(['arg_validator_index', 'prompt'], func=FUNC_NAME),
    ),
    help=lambda: load_text(['arg_validator_index', 'help'], func=FUNC_NAME),
    param_decls='--validator_index',
    prompt=lambda: load_text(['arg_validator_index', 'prompt'], func=FUNC_NAME),
)
@jit_option(
    callback=captive_prompt_callback(
        lambda address, _: validate_withdrawal_address(None, None, address, True),
        lambda: load_text(['arg_withdrawal_address', 'prompt'], func=FUNC_NAME),
        lambda: load_text(['arg_withdrawal_address', 'confirm'], func=FUNC_NAME),
        lambda: load_text(['arg_withdrawal_address', 'mismatch'], func=FUNC_NAME),
        prompt_if=prompt_if_none,
    ),
    help=lambda: load_text(['arg_withdrawal_address', 'help'], func=FUNC_NAME),
    param_decls=['--withdrawal_address'],
    prompt=False,  # the callback handles the prompt
)
@jit_option(
    default=os.getcwd(),
    help=lambda: load_text(['arg_bls_to_execution_changes_keystore_output_folder', 'help'], func=FUNC_NAME),
    param_decls='--output_folder',
    type=click.Path(exists=True, file_okay=False, dir_okay=True),
)
@click.pass_context
def generate_bls_to_execution_change_keystore(
        ctx: click.Context,
        chain_setting: BaseChainSetting,
        keystore: Keystore,
        keystore_password: str,
        validator_index: int,
        withdrawal_address: HexAddress,
        output_folder: str,
        **kwargs: Any) -> None:
    folder = os.path.join(output_folder, DEFAULT_BLS_TO_EXECUTION_CHANGES_KEYSTORE_FOLDER_NAME)
    create_output_directory(folder)

    try:
        secret_bytes = keystore.decrypt(keystore_password)
    except ValueError:
        click.echo(load_text(['arg_bls_to_execution_changes_keystore_keystore_password', 'mismatch']), err=True)
        sys.exit(1)
    validate_keystore_pubkey(keystore, secret_bytes)

    signing_key = int.from_bytes(secret_bytes, 'big')

    validate_genesis_validators_root(chain_setting)

    signed_btec = bls_to_execution_change_keystore_generation(
        chain_setting=chain_setting,
        signing_key=signing_key,
        validator_index=validator_index,
        withdrawal_address=withdrawal_address,
    )

    click.echo(load_text(['msg_key_creation']))
    saved_folder = export_bls_to_execution_change_keystore_json(folder=folder,
                                                                signed_execution_change=signed_btec,
                                                                timestamp=time.time())

    click.echo(load_text(['msg_verify_btec']))
    with delete_unless_verified(saved_folder):
        if not verify_bls_to_execution_change_keystore_json(saved_folder, keystore.pubkey, chain_setting,
                                                            validator_index=validator_index,
                                                            withdrawal_address=withdrawal_address):
            raise ValidationError(load_text(['err_verify_btec']))

    click.echo(load_text(['msg_creation_success']) + saved_folder)
    if not config.non_interactive:
        click.pause(load_text(['msg_pause']))
