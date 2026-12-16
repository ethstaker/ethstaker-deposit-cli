import glob
import os
import time
from collections import Counter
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
    MAX_CONSOLIDATIONS_PER_TARGET,
    MAX_SWEEP_THRESHOLD,
    MIN_SWEEP_THRESHOLD,
    XMSS_MAX_LEAVES,
    _pq_registration_builder,
    _require_lean_pq,
    parse_role,
    pq_consolidation_entry,
    validate_pq_registration_setting,
    validate_sweep_threshold,
    verify_pq_registration_data_json,
)
from ethstaker_deposit.settings import BaseChainSetting
from ethstaker_deposit.signing_protection import signing_protection_path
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


def _list_items(raw: str | None) -> list[str]:
    return [item for item in normalize_input_list(raw) if item] if raw is not None and raw.strip() else []


def _decode_bls_pubkey(item: str, error: str) -> bytes:
    try:
        decoded = decode_hex(item)
    except (TypeError, ValueError) as exc:
        raise ValidationError(error) from exc
    if len(decoded) != BLS_PUBKEY_LENGTH:
        raise ValidationError(error)
    return decoded


def _validate_bls_pubkeys(raw: str | None) -> list[bytes] | None:
    items = _list_items(raw)
    return [_decode_bls_pubkey(item, load_text(['err_invalid_bls_pubkey'], func=FUNC_NAME))
            for item in items] or None


def _validate_sweep_thresholds(raw: str | None) -> list[int] | None:
    '''
    Sweep thresholds in whole ETH, 0 for `0` or `none` (any case): no custom threshold.
    '''
    thresholds = []
    for item in _list_items(raw):
        try:
            thresholds.append(0 if item.lower() == 'none' else validate_sweep_threshold(int(item)))
        except ValueError as exc:
            raise ValidationError(load_text(['err_invalid_sweep_threshold'], func=FUNC_NAME).format(
                value=item, min=MIN_SWEEP_THRESHOLD, max=MAX_SWEEP_THRESHOLD)) from exc
    return thresholds or None


def _validate_consolidation_targets(raw: str | None) -> list[bytes | None] | None:
    '''
    Target BLS public keys, None for `none` or `self` (any case): the validator registers.
    '''
    error = load_text(['err_invalid_consolidation_target'], func=FUNC_NAME)
    return [None if item.lower() in ('none', 'self') else _decode_bls_pubkey(item, error)
            for item in _list_items(raw)] or None


def _per_validator(values: list[Any] | None, num_keys: int, unset: Any, option: str) -> list[Any]:
    '''
    One value per validator from `values`: none given is `unset` for all, and a single value applies to all.
    '''
    if values is None:
        return [unset] * num_keys
    if len(values) == 1:
        return values * num_keys
    if len(values) != num_keys:
        raise ValidationError(load_text(['err_list_length'], func=FUNC_NAME).format(
            option=option, count=len(values), num_keys=num_keys))
    return values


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
    callback=captive_prompt_callback(
        lambda value, _: _validate_sweep_thresholds(value),
        lambda: load_text(['arg_sweep_thresholds', 'prompt'], func=FUNC_NAME),
        default='none',
        prompt_if=lambda ctx, param, value: ctx.params.get('role') == 'validator',
    ),
    default=None,
    help=lambda: load_text(['arg_sweep_thresholds', 'help'], func=FUNC_NAME).format(
        min=MIN_SWEEP_THRESHOLD, max=MAX_SWEEP_THRESHOLD),
    param_decls='--sweep_thresholds',
    prompt=False,  # the callback handles the prompt
    type=str,
)
@jit_option(
    callback=captive_prompt_callback(
        lambda value, _: _validate_consolidation_targets(value),
        lambda: load_text(['arg_consolidation_targets', 'prompt'], func=FUNC_NAME),
        default='none',
        prompt_if=lambda ctx, param, value: ctx.params.get('role') == 'validator',
    ),
    default=None,
    help=lambda: load_text(['arg_consolidation_targets', 'help'], func=FUNC_NAME),
    param_decls='--consolidation_targets',
    prompt=False,  # the callback handles the prompt
    type=str,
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
    sweep_thresholds: list[int] | None,
    consolidation_targets: list[bytes | None] | None,
    devnet_leanxmss_leaves: int | None,
    folder: str,
    pq_registrations_folder: str | None,
    pq_keystores_folder: str | None,
    keystore_password: str,
    **kwargs: Any,
) -> None:
    _require_lean_pq()
    validate_pq_registration_setting(chain_setting, devnet_leanxmss_leaves)
    if role == 'builder' and (sweep_thresholds is not None or consolidation_targets is not None):
        raise ValidationError(load_text(['err_builder_options'], func=FUNC_NAME))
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

    pubkeys = bls_pubkeys or [credential.signing_pk for credential in credentials.credentials]
    targets = _per_validator(consolidation_targets, num_keys, None, '--consolidation_targets')
    # A validator registers when it has no target, or targets itself; otherwise it consolidates into its target
    registering = [target is None or target == pubkey for pubkey, target in zip(pubkeys, targets)]
    consolidating = Counter(target for target, registers in zip(targets, registering) if not registers)
    for target, count in consolidating.items():
        if count > MAX_CONSOLIDATIONS_PER_TARGET:
            raise ValidationError(load_text(['err_too_many_consolidations'], func=FUNC_NAME).format(
                count=count, target='0x' + target.hex(), max=MAX_CONSOLIDATIONS_PER_TARGET))
    if sweep_thresholds is not None and len(sweep_thresholds) == 1:  # one for all registering validators
        thresholds = [sweep_thresholds[0] if registers else 0 for registers in registering]
    else:
        thresholds = _per_validator(sweep_thresholds, num_keys, 0, '--sweep_thresholds')
    for index, (registers, threshold) in enumerate(zip(registering, thresholds)):
        if not registers and threshold != 0:
            raise ValidationError(load_text(['err_threshold_on_consolidation'], func=FUNC_NAME).format(
                index=start_index + index))

    registrations: list[dict[str, Any]] = []
    keystore_folder = None
    registrant_indices = [index for index, registers in enumerate(registering) if registers]
    if registrant_indices:
        registrants = CredentialList([credentials.credentials[index] for index in registrant_indices])
        if pq_keystores_folder is not None:
            keystore_filefolders = _find_pq_keystores(pq_keystores_folder, registrants)
            if not registrants.verify_keystores(keystore_filefolders, keystore_password, pq=True):
                raise ValidationError(load_text(['err_verify_keystores'], func=FUNC_NAME))
        else:
            keystore_folder = os.path.join(
                folder, DEFAULT_BUILDER_KEYS_FOLDER_NAME if role == 'builder' else DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
            warn_if_output_directory_symlink(keystore_folder)
            if not os.path.exists(keystore_folder):
                os.mkdir(keystore_folder)
            exported = export_leanxmss_keystores(registrants, keystore_password, keystore_folder, time.time())
            if exported is None:  # it has said why
                raise ValidationError("No leanXMSS keystores were created.")
            keystore_filefolders = exported

        # A full validator's VRF tree takes minutes: time it as a leanXMSS key is, and run one per core
        key_seconds = None
        if role == 'validator' and devnet_leanxmss_leaves is None:
            key_seconds = leanxmss_key_seconds(vrf=True)
        registrations = run_key_jobs(_pq_registration_builder, [{
            'credential': credentials.credentials[index],
            'keystore_filefolder': keystore_filefolder,
            'bls_pubkey': pubkeys[index],
            'sweep_threshold': thresholds[index],
        } for index, keystore_filefolder in zip(registrant_indices, keystore_filefolders)],
            load_text(['msg_registration_creation'], func=FUNC_NAME), key_seconds)
    # Consolidations carry no PQ material: nothing to build or sign
    consolidations = [pq_consolidation_entry(pubkey, target, chain_setting)
                      for pubkey, target, registers in zip(pubkeys, targets, registering)
                      if not registers and target is not None]
    # Registrations first: the consensus layer ignores a consolidation into a target not yet registered
    entries = registrations + consolidations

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
    if consolidations:
        click.echo(load_text(['msg_consolidation_order'], func=FUNC_NAME))
    if registrations:
        frame = '!' * 72
        files = '\n'.join(signing_protection_path(path) for path in keystore_filefolders)
        warning = load_text(['msg_leaf_zero_warning'], func=FUNC_NAME).format(files=files)
        click.secho(f"\n{frame}\n{warning}\n{frame}", fg='red', bold=True)
    if not config.non_interactive:
        click.pause(load_text(['msg_pause'], func=FUNC_NAME))
