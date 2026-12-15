import glob
import os
import time
from typing import Any

import click
from eth_utils import decode_hex

from ethstaker_deposit.cli.existing_mnemonic import validate_mnemonic
from ethstaker_deposit.cli.generate_keys import export_leanxmss_keystores, keystore_password_option
from ethstaker_deposit.credentials import CredentialList, leanxmss_key_seconds, run_key_jobs
from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.key_handling.key_derivation.pq_tree import HARDENED_OFFSET
from ethstaker_deposit.pq_registration import (
    BLS_PUBKEY_LENGTH,
    XMSS_MAX_LEAVES,
    _pq_registration_builder,
    _require_lean_pq,
    parse_role,
    validate_pq_registration_setting,
    verify_pq_registration_data_json,
)
from ethstaker_deposit.settings import BaseChainSetting
from ethstaker_deposit.utils import config
from ethstaker_deposit.utils.ascii_art import RHINO_0
from ethstaker_deposit.utils.click import (
    captive_prompt_callback,
    chain_arguments_decorator,
    choice_prompt_func,
    jit_option,
    prompt_if_none,
)
from ethstaker_deposit.utils.constants import (
    DEFAULT_BUILDER_KEYS_FOLDER_NAME,
    DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME,
    DEFAULT_VALIDATOR_KEYS_FOLDER_NAME,
    MNEMONIC_LANG_OPTIONS,
)
from ethstaker_deposit.utils.export_data import export_pq_registration_data_json
from ethstaker_deposit.utils.intl import fuzzy_reverse_dict_lookup, load_text
from ethstaker_deposit.utils.symlink import warn_if_output_directory_symlink
from ethstaker_deposit.utils.terminal import clear_terminal
from ethstaker_deposit.utils.validation import normalize_input_list, validate_int_range

FUNC_NAME = 'pq_registration'
ROLE_CHOICES = ('validator', 'builder')


def _validate_bls_pubkeys(raw: str | None) -> list[bytes] | None:
    if raw is None or not raw.strip():
        return None
    items = [item for item in normalize_input_list(raw) if item]
    if not items:
        return None
    pubkeys: list[bytes] = []
    for item in items:
        try:
            decoded = decode_hex(item)
        except (TypeError, ValueError) as exc:
            raise ValidationError(load_text(['err_invalid_bls_pubkey'], func=FUNC_NAME)) from exc
        if len(decoded) != BLS_PUBKEY_LENGTH:
            raise ValidationError(load_text(['err_invalid_bls_pubkey'], func=FUNC_NAME))
        pubkeys.append(decoded)
    return pubkeys


def _find_pq_keystores(folder: str, credentials: CredentialList) -> list[str]:
    '''
    The one existing leanXMSS keystore of each credential in `folder`, by the name its export gives it.
    '''
    filefolders = []
    for credential in credentials.credentials:
        pattern = f'keystore-{credential._keystore_target(pq=True)[2].replace("/", "_")}-*.json'
        matches = glob.glob(pattern, root_dir=folder)
        if not matches:
            raise ValidationError(load_text(['err_pq_keystore_missing'], func=FUNC_NAME).format(
                path=os.path.join(folder, pattern)))
        if len(matches) > 1:
            raise ValidationError(load_text(['err_pq_keystore_ambiguous'], func=FUNC_NAME).format(
                path=os.path.join(folder, pattern)))
        filefolders.append(os.path.join(folder, matches[0]))
    return filefolders


@click.command(
    name='pq-registration',
    help=load_text(['arg_pq_registration', 'help'], func=FUNC_NAME),
)
@chain_arguments_decorator(FUNC_NAME, __file__, 'arg_chain')
@jit_option(
    callback=captive_prompt_callback(
        lambda value, _: parse_role(value),
        choice_prompt_func(lambda: load_text(['arg_role', 'prompt'], func=FUNC_NAME), ROLE_CHOICES),
        default='validator',
        prompt_if=prompt_if_none,
    ),
    default='validator',
    help=lambda: load_text(['arg_role', 'help'], func=FUNC_NAME),
    param_decls='--role',
    prompt=False,
    type=str,
)
@jit_option(
    callback=lambda ctx, param, value: (
        fuzzy_reverse_dict_lookup(value, MNEMONIC_LANG_OPTIONS) if value else None
    ),
    default=None,
    help=lambda: load_text(['arg_mnemonic_language', 'help'], func=FUNC_NAME),
    param_decls='--mnemonic_language',
    prompt=False,
    type=str,
)
@jit_option(
    callback=lambda ctx, param, value: (
        validate_mnemonic(mnemonic=value, language=ctx.params.get('mnemonic_language')) if value else None
    ),
    default=None,
    help=lambda: load_text(['arg_mnemonic', 'help'], func=FUNC_NAME),
    param_decls='--mnemonic',
    prompt=False,
    type=str,
)
@jit_option(
    default='',
    help=lambda: load_text(['arg_mnemonic_password', 'help'], func=FUNC_NAME),
    hidden=True,
    param_decls='--mnemonic_password',
    prompt=False,
    type=str,
)
@jit_option(
    callback=lambda ctx, param, value: _validate_bls_pubkeys(value),
    default=None,
    help=lambda: load_text(['arg_bls_pubkeys', 'help'], func=FUNC_NAME),
    param_decls='--bls_pubkeys',
    prompt=False,
    type=str,
)
@jit_option(
    callback=captive_prompt_callback(
        lambda num, _: validate_int_range(num, 0, HARDENED_OFFSET),
        lambda: load_text(['arg_start_index', 'prompt'], func=FUNC_NAME),
        default='0',
        prompt_if=prompt_if_none,
    ),
    default=0,
    help=lambda: load_text(['arg_start_index', 'help'], func=FUNC_NAME),
    param_decls='--start_index',
    prompt=False,
)
@jit_option(
    callback=captive_prompt_callback(
        lambda num, _: validate_int_range(num, 1, HARDENED_OFFSET),
        lambda: load_text(['arg_num_keys', 'prompt'], func=FUNC_NAME),
        default='1',
        prompt_if=lambda ctx, param, val: ctx.params.get('bls_pubkeys') is None,
    ),
    default=1,
    help=lambda: load_text(['arg_num_keys', 'help'], func=FUNC_NAME),
    param_decls='--num_keys',
    prompt=False,
)
@jit_option(
    callback=lambda ctx, param, value: (
        validate_int_range(value, 1, XMSS_MAX_LEAVES + 1) if value is not None else None
    ),
    default=None,
    help=lambda: load_text(['arg_devnet_leanxmss_leaves', 'help'], func=FUNC_NAME),
    param_decls='--devnet_leanxmss_leaves',
    prompt=False,
)
@jit_option(
    default=os.getcwd(),
    help=lambda: load_text(['arg_folder', 'help'], func=FUNC_NAME),
    param_decls='--folder',
    type=click.Path(exists=True, file_okay=False, dir_okay=True),
)
@jit_option(
    default=None,
    help=lambda: load_text(['arg_pq_registrations_folder', 'help'], func=FUNC_NAME),
    param_decls='--pq_registrations_folder',
    type=click.Path(exists=True, file_okay=False, dir_okay=True),
)
@jit_option(
    default=None,
    help=lambda: load_text(['arg_pq_keystores_folder', 'help'], func=FUNC_NAME),
    param_decls='--pq_keystores_folder',
    type=click.Path(exists=True, file_okay=False, dir_okay=True),
)
@keystore_password_option
@click.pass_context
def pq_registration(
    ctx: click.Context,
    chain_setting: BaseChainSetting,
    role: str,
    mnemonic_language: str | None,
    mnemonic: str | None,
    mnemonic_password: str,
    bls_pubkeys: list[bytes] | None,
    start_index: int,
    num_keys: int,
    devnet_leanxmss_leaves: int | None,
    folder: str,
    pq_registrations_folder: str | None,
    pq_keystores_folder: str | None,
    keystore_password: str,
    **kwargs: Any,
) -> None:
    _require_lean_pq()
    validate_pq_registration_setting(chain_setting, devnet_leanxmss_leaves)
    if mnemonic is None:
        if config.non_interactive:
            raise ValidationError(load_text(['err_missing_mnemonic'], func=FUNC_NAME))
        raw_mnemonic = click.prompt(load_text(['arg_mnemonic', 'prompt'], func=FUNC_NAME))
        mnemonic = validate_mnemonic(mnemonic=raw_mnemonic, language=mnemonic_language)

    if not config.non_interactive:
        clear_terminal()
        click.echo(RHINO_0)
    click.echo(load_text(['msg_pq_creation'], func=FUNC_NAME))

    num_keys = len(bls_pubkeys) if bls_pubkeys is not None else num_keys
    credentials = CredentialList.from_mnemonic(
        mnemonic=mnemonic,
        mnemonic_password=mnemonic_password,
        num_keys=num_keys,
        amounts=[0] * num_keys,  # registrations make no deposits
        chain_setting=chain_setting,
        start_index=start_index,
        hex_withdrawal_address=None,
        is_builder=role == 'builder',
        devnet_leanxmss_leaves=devnet_leanxmss_leaves,
    )

    keystore_folder = None
    if pq_keystores_folder is not None:
        keystore_filefolders = _find_pq_keystores(pq_keystores_folder, credentials)
        if not credentials.verify_keystores(keystore_filefolders, keystore_password, pq=True):
            raise ValidationError(load_text(['err_verify_keystores'], func=FUNC_NAME))
    else:
        keystore_folder = os.path.join(
            folder, DEFAULT_BUILDER_KEYS_FOLDER_NAME if role == 'builder' else DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
        warn_if_output_directory_symlink(keystore_folder)
        if not os.path.exists(keystore_folder):
            os.mkdir(keystore_folder)
        exported = export_leanxmss_keystores(credentials, keystore_password, keystore_folder, time.time())
        if exported is None:  # it has said why
            raise ValidationError("No leanXMSS keystores were created.")
        keystore_filefolders = exported

    # A full validator's VRF tree takes minutes: time it as a leanXMSS key is, and run one per core
    key_seconds = None
    if role == 'validator' and devnet_leanxmss_leaves is None:
        key_seconds = leanxmss_key_seconds(vrf=True)
    entries = run_key_jobs(_pq_registration_builder, [{
        'credential': credential,
        'keystore_filefolder': keystore_filefolder,
        'bls_pubkey': bls_pubkey,
    } for credential, keystore_filefolder, bls_pubkey in zip(
        credentials.credentials,
        keystore_filefolders,
        bls_pubkeys or [credential.signing_pk for credential in credentials.credentials],
    )], load_text(['msg_registration_creation'], func=FUNC_NAME), key_seconds)

    out_folder = os.path.join(pq_registrations_folder or folder, DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME)
    warn_if_output_directory_symlink(out_folder)
    if not os.path.exists(out_folder):
        os.mkdir(out_folder)

    reg_file = export_pq_registration_data_json(out_folder, time.time(), entries)
    if not verify_pq_registration_data_json(reg_file, entries, chain_setting):
        raise ValidationError(load_text(['err_verify_registration'], func=FUNC_NAME))

    if keystore_folder is not None:
        click.echo(load_text(['msg_keystores_success'], func=FUNC_NAME) + keystore_folder)
    click.echo(load_text(['msg_creation_success'], func=FUNC_NAME) + out_folder)
    frame = '!' * 72
    click.secho(f"\n{frame}\n{load_text(['msg_leaf_zero_warning'], func=FUNC_NAME)}\n{frame}", fg='red', bold=True)
    if not config.non_interactive:
        click.pause(load_text(['msg_pause'], func=FUNC_NAME))
