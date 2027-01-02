import glob
import hashlib
import json
import math
import os
import re
import time
from collections.abc import Callable, Sequence
from typing import Any, NamedTuple

import click
from eth_typing import BLSPubkey
from eth_utils import decode_hex
from py_ecc.bls import G2ProofOfPossession as bls

from ethstaker_deposit.cli.existing_mnemonic import clear_clipboard, validate_mnemonic
from ethstaker_deposit.cli.generate_keys import (
    ask_keystore_password,
    build_twice_option,
    confirm_build_twice,
    explain_build_twice,
    export_leanxmss_keystores,
    late_keystore_password_option,
    leanxmss_files,
    max_threads_option,
    use_gpu_option,
)
from ethstaker_deposit.cli.new_mnemonic import languages, present_new_mnemonic
from ethstaker_deposit.credentials import (
    Credential,
    CredentialList,
    pq_seed_path,
    run_key_jobs,
)
from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.key_handling.key_derivation.pq_tree import HARDENED_OFFSET
from ethstaker_deposit.key_handling.keystore import LeanXmssKeystore
from ethstaker_deposit.pq_registration import (
    ASSUMED_EFFECTIVE_BALANCE,
    BLS_PUBKEY_LENGTH,
    HYSTERESIS_UPWARD,
    MAX_EFFECTIVE_BALANCE,
    MAX_SWEEP_THRESHOLD,
    MIN_EFFECTIVE_BALANCE,
    MIN_SWEEP_THRESHOLD,
    REWARD_APR_PERCENT,
    SWEEP_DAYS,
    _pq_registration_builder,
    _require_library,
    parse_role,
    pq_consolidation_entry,
    max_consolidated_balance,
    validate_pq_registration_setting,
    validate_sweep_threshold,
    verify_pq_registration_data_json,
)
from ethstaker_deposit.settings import ALL_CHAINS, BaseChainSetting
from ethstaker_deposit.signing_protection import (
    check_signing_protection,
    require_genesis_validators_root,
    signing_protection_path,
)
from ethstaker_deposit.utils import config
from ethstaker_deposit.utils.ascii_art import RHINO_0
from ethstaker_deposit.utils.click import (
    JITCommand,
    captive_prompt_callback,
    chain_arguments_decorator,
    choice_prompt_func,
    jit_option,
)
from ethstaker_deposit.utils.constants import (
    DEFAULT_BUILDER_KEYS_FOLDER_NAME,
    DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME,
    DEFAULT_VALIDATOR_KEYS_FOLDER_NAME,
    MNEMONIC_LANG_OPTIONS,
)
from ethstaker_deposit.utils.export_data import delete_unless_verified, export_pq_registration_data_json
from ethstaker_deposit.utils.file_handling import object_without_duplicates, require_writable
from ethstaker_deposit.utils.intl import fuzzy_reverse_dict_lookup, load_text
from ethstaker_deposit.utils.symlink import create_output_directory, warn_if_output_directory_symlink
from ethstaker_deposit.utils.terminal import clear_terminal
from ethstaker_deposit.utils.validation import (
    validate_devnet_leanxmss_leaves,
    validate_int_range,
    validate_keystore_file,
)

FUNC_NAME = 'pq_registration'
ROLE_CHOICES = ('validator', 'builder')
MNEMONIC_SOURCE_CHOICES = ('existing', 'new')
JSON_ENTRY_KEYS = {
    'validator': ('pubkey', 'index', 'sweep_threshold', 'consolidation_target', 'eb'),
    'builder': ('pubkey', 'index'),
}
MAX_LISTED = 5  # entries, files or consolidation targets: more would push the warnings off the screen
MAX_UNLISTED_SWEPT = 4  # ETH: unswept rewards are at most about 3.5 ETH, on 8192 ETH
FROM_JSON_EXCLUSIVE_OPTIONS = ('bls_pubkeys', 'num_keys', 'sweep_thresholds', 'consolidation_targets')


class JsonEntry(NamedTuple):
    pubkey: bytes
    account_index: int | None
    sweep_threshold: int  # 0 for none
    consolidation_target: bytes | None
    effective_balance: int | None  # whole ETH, only for the consolidation check


def _list_items(raw: str | None) -> list[str]:
    # Blank entries stay, to be refused: dropping one would move the others to another validator
    return [] if raw is None else re.split(r'\s*[,;]\s*|\s+', raw.strip().strip('[({})]').strip())


def _decode_bls_pubkey(item: str, error: str) -> bytes:
    try:
        decoded = decode_hex(item)
    except (TypeError, ValueError) as exc:
        raise ValidationError(error) from exc
    # KeyValidate catches a typo: a random 48 bytes are not a key
    if len(decoded) != BLS_PUBKEY_LENGTH or not bls.KeyValidate(BLSPubkey(decoded)):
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


def _json_error(where: str, reason: str, **kwargs: Any) -> ValidationError:
    return ValidationError(load_text(['err_from_json'], func=FUNC_NAME).format(
        where=where, reason=load_text(['from_json_errors', reason], func=FUNC_NAME).format(**kwargs)))


def _check_keys(value: Any, allowed: tuple[str, ...], required: tuple[str, ...], where: str) -> None:
    if not isinstance(value, dict):
        raise _json_error(where, 'not_object')
    for key in value:
        if key not in allowed:
            raise _json_error(f'{where}.{key}', 'unexpected_key', allowed=', '.join(allowed))
    for key in required:
        if key not in value:
            raise _json_error(f'{where}.{key}', 'missing_key')


def _json_pubkey(value: Any, where: str) -> bytes:
    try:
        return _decode_bls_pubkey(value, '')
    except ValidationError:
        raise _json_error(where, 'bad_pubkey') from None


def _reject_constant(name: str) -> None:
    raise ValueError(f'{name} is not a number')


def _validate_batch_targets(
    pubkeys: Sequence[bytes],
    targets: Sequence[bytes | None],
    on_duplicate: Callable[[int, int], ValidationError],
    on_chained: Callable[[int], ValidationError],
) -> None:
    '''
    Refuse duplicate BLS public keys and consolidations whose target consolidates away in the same batch.
    '''
    pubkey_positions: dict[bytes, int] = {}
    for position, pubkey in enumerate(pubkeys):
        if pubkey in pubkey_positions:
            raise on_duplicate(position, pubkey_positions[pubkey])
        pubkey_positions[pubkey] = position

    # A target that consolidates away never registers, so any consolidation into it would be ignored
    consolidating = {pubkey for pubkey, target in zip(pubkeys, targets) if target is not None}
    for position, target in enumerate(targets):
        if target is not None and target in consolidating:
            raise on_chained(position)


def _load_from_json(path: str | None) -> tuple[str, list[JsonEntry], int] | None:
    '''
    The role, entries and chain ID of a --from_json file. A file that breaks any rule is rejected, never guessed at.
    '''
    if path is None:
        return None
    try:
        with open(path, encoding='utf-8') as f:
            document = json.load(f, object_pairs_hook=object_without_duplicates, parse_constant=_reject_constant)
    except (OSError, RecursionError, ValueError) as exc:  # ValueError: also bad JSON and bad UTF-8
        raise ValidationError(load_text(['err_from_json_unreadable'], func=FUNC_NAME).format(
            path=path, error=exc)) from exc
    _check_keys(document, ('role', 'chain_id', 'data'), ('role', 'chain_id', 'data'), '$')
    role, data, chain_id = document['role'], document['data'], document['chain_id']
    if role not in ROLE_CHOICES:
        raise _json_error('$.role', 'bad_role')
    if type(chain_id) is not int or chain_id < 1:
        raise _json_error('$.chain_id', 'bad_chain_id')
    if not isinstance(data, list) or not data:
        raise _json_error('$.data', 'bad_data')

    entries = []
    for position, item in enumerate(data):
        where = f'$.data[{position}]'
        _check_keys(item, JSON_ENTRY_KEYS[role], ('pubkey',), where)
        pubkey = _json_pubkey(item['pubkey'], f'{where}.pubkey')
        target = None
        if 'consolidation_target' in item:
            for key in ('index', 'sweep_threshold'):
                if key in item:
                    raise _json_error(f'{where}.{key}', 'with_target')
            target = _json_pubkey(item['consolidation_target'], f'{where}.consolidation_target')
            if target == pubkey:
                raise _json_error(f'{where}.consolidation_target', 'self_target')
        # type() rather than isinstance(): JSON true is not an index, nor a threshold
        index = item.get('index')
        if 'index' in item and (type(index) is not int or not 0 <= index < HARDENED_OFFSET):
            raise _json_error(f'{where}.index', 'bad_index', max=HARDENED_OFFSET - 1)
        threshold = item.get('sweep_threshold', 0)
        if 'sweep_threshold' in item and (
                type(threshold) is not int or not MIN_SWEEP_THRESHOLD <= threshold <= MAX_SWEEP_THRESHOLD):
            raise _json_error(f'{where}.sweep_threshold', 'bad_threshold',
                              min=MIN_SWEEP_THRESHOLD, max=MAX_SWEEP_THRESHOLD)
        eb = item.get('eb')
        if 'eb' in item and (type(eb) is not int or not MIN_EFFECTIVE_BALANCE <= eb <= MAX_EFFECTIVE_BALANCE):
            raise _json_error(f'{where}.eb', 'bad_eb', min=MIN_EFFECTIVE_BALANCE, max=MAX_EFFECTIVE_BALANCE,
                              assumed=ASSUMED_EFFECTIVE_BALANCE)
        entries.append(JsonEntry(pubkey, index, threshold, target, eb))

    _validate_batch_targets(
        [entry.pubkey for entry in entries],
        [entry.consolidation_target for entry in entries],
        lambda position, first: _json_error(f'$.data[{position}].pubkey', 'duplicate_pubkey', first=first),
        lambda position: _json_error(f'$.data[{position}].consolidation_target', 'chained_target'),
    )
    # Indices are given for every registering entry or for none: a mix is two ways of choosing them
    explicit = any(entry.account_index is not None for entry in entries)
    index_positions: dict[int, int] = {}
    for position, entry in enumerate(entries):
        where = f'$.data[{position}]'
        if entry.consolidation_target is not None:
            continue
        if entry.account_index is not None:
            if entry.account_index in index_positions:
                raise _json_error(f'{where}.index', 'duplicate_index', first=index_positions[entry.account_index])
            index_positions[entry.account_index] = position
        elif explicit:
            raise _json_error(f'{where}.index', 'missing_index')
    return role, entries, chain_id


def _summary(entries: list[dict[str, Any]]) -> str:
    '''
    What each entry of the registration file does, or only their counts when there are more than MAX_LISTED.
    '''
    if len(entries) > MAX_LISTED:
        consolidations = sum('target_pubkey' in entry for entry in entries)
        return load_text(['msg_summary_counts'], func=FUNC_NAME).format(
            registrations=len(entries) - consolidations, consolidations=consolidations)
    lines = []
    for entry in entries:
        kind = 'consolidation' if 'target_pubkey' in entry else entry['role']
        threshold = entry.get('sweep_threshold')
        lines.append(load_text([f'msg_summary_{kind}'], func=FUNC_NAME).format(
            pubkey=entry['bls_pubkey'], target=entry.get('target_pubkey'),
            threshold=f'{threshold} ETH' if threshold else 'none'))
    return '\n'.join(lines)


def _from_json_chain(ctx: click.Context) -> BaseChainSetting | None:
    '''
    The built-in network of a --from_json file, None without a file.
    '''
    from_json = ctx.params.get('from_json')
    if from_json is None:
        return None
    for chain_setting in ALL_CHAINS.values():
        if chain_setting.CHAIN_ID == from_json[2]:
            return chain_setting
    raise ValidationError(load_text(['err_from_json_unknown_chain'], func=FUNC_NAME).format(chain_id=from_json[2]))


def _json_uses_start_index(from_json: tuple[str, list[JsonEntry], int]) -> bool:
    '''
    Whether --start_index assigns the indices of a --from_json file: it registers and gives no index.
    '''
    registering = [entry for entry in from_json[1] if entry.consolidation_target is None]
    return bool(registering) and all(entry.account_index is None for entry in registering)


def _check_consolidations(pairs: list[tuple[bytes, bytes]], thresholds: dict[bytes, int],
                          effective_balances: dict[bytes, int]) -> list[str]:
    '''
    The notes for the user on what each target takes at the switchover, with `thresholds` of the validators that
    register in this run and `effective_balances` known in whole ETH. Above MAX_LISTED targets, only those with more
    than unswept rewards to lose get their own notes, and the others are counted.
    '''
    sources: dict[bytes, list[bytes]] = {}
    for source, target in pairs:
        sources.setdefault(target, []).append(source)
    count_only = len(sources) > MAX_LISTED
    notes = []
    assumed = external = not_fitting = 0
    for target, target_sources in sources.items():
        members = [target, *target_sources]
        missing = sum(member not in effective_balances for member in members)
        assumed += missing
        balances = [effective_balances.get(member, ASSUMED_EFFECTIVE_BALANCE) for member in members]
        total = sum(balances)
        shown = '0x' + target.hex()
        target_notes = []
        # Izar fills a target up to its sweep threshold by balance; every source exits, and what does not fit stays on
        # it and is swept
        estimate = max_consolidated_balance(balances)
        required = min(math.ceil(estimate), MAX_SWEEP_THRESHOLD)  # with the rewards, which also have to fit
        threshold = thresholds.get(target)
        if threshold is None:  # not in this run: the best it can be
            external += 1
            if not count_only:
                target_notes.append(click.style(load_text(['msg_consolidation_external_target'], func=FUNC_NAME).format(
                    target=shown, total=required), fg='red', bold=True))
            fill = MAX_SWEEP_THRESHOLD
        elif threshold == 0:
            # No threshold keeps the default of the target's type, which only its eb tells: 0x02 above 32 ETH
            compounding = effective_balances.get(target, ASSUMED_EFFECTIVE_BALANCE) > ASSUMED_EFFECTIVE_BALANCE
            fill = MAX_EFFECTIVE_BALANCE if compounding else ASSUMED_EFFECTIVE_BALANCE
            target_notes.append(load_text(['msg_consolidation_default_threshold'], func=FUNC_NAME).format(
                target=shown, kind='0x02' if compounding else '0x01', limit=fill, required=required,
                max=MAX_SWEEP_THRESHOLD))
        else:
            fill = max(threshold, balances[0])  # the fork raises a threshold to the target's own effective balance
            if not missing:
                target_notes.append(load_text(['msg_consolidation_exact'], func=FUNC_NAME).format(
                    target=shown, total=total, threshold=threshold))
        # Rounded down: the most that is likely swept
        swept = math.floor((estimate - fill) * 10) / 10
        if total > fill:
            target_notes.append(click.style(load_text(['msg_consolidation_over_max'], func=FUNC_NAME).format(
                target=shown, total=total, excess=total - fill, limit=fill, swept=f'{swept:.1f}'),
                fg='red', bold=True))
        elif swept >= 0.1:
            target_notes.append(click.style(load_text(['msg_consolidation_last_exited'], func=FUNC_NAME).format(
                target=shown, total=total, estimate=f'{estimate:.2f}', apr=REWARD_APR_PERCENT, days=SWEEP_DAYS,
                hysteresis=HYSTERESIS_UPWARD, limit=fill, swept=f'{swept:.1f}'), fg='red', bold=True))
        not_fitting += total > fill or swept >= 0.1
        if not count_only or total > fill or estimate - fill > MAX_UNLISTED_SWEPT:
            notes += target_notes
    if count_only and not_fitting:
        notes.append(click.style(load_text(['msg_consolidation_swept_count'], func=FUNC_NAME).format(
            count=not_fitting, targets=len(sources), max=MAX_UNLISTED_SWEPT), fg='red', bold=True))
    if count_only and external:
        notes.append(click.style(load_text(['msg_consolidation_external_count'], func=FUNC_NAME).format(
            count=external, targets=len(sources)), fg='red', bold=True))
    if pairs:
        notes.append(load_text(['msg_consolidation_balance'], func=FUNC_NAME).format(max=MAX_SWEEP_THRESHOLD))
    if assumed:
        notes.append(load_text(['msg_consolidation_assumed'], func=FUNC_NAME).format(
            count=assumed, eb=ASSUMED_EFFECTIVE_BALANCE, max=MAX_SWEEP_THRESHOLD))
    return notes


def _prompt_until_valid(prompt: str, process: Callable[[str], Any], default: str | None = None) -> Any:
    while True:
        try:
            return process(click.prompt(prompt, default=default))
        except ValidationError as e:
            click.echo('\n' + str(e) + '\n', err=True)


def _parse_mnemonic_source(value: str) -> str:
    value = value.strip().lower()
    if value not in MNEMONIC_SOURCE_CHOICES:
        raise ValidationError(load_text(['err_invalid_mnemonic_source'], func=FUNC_NAME))
    return value


def _new_pq_mnemonic(mnemonic_language: str | None) -> str:
    '''
    A new mnemonic for the PQ seeds, shown until it is typed back.
    '''
    if mnemonic_language is None:
        mnemonic_language = _prompt_until_valid(
            choice_prompt_func(lambda: load_text(['arg_mnemonic_language', 'prompt'], func=FUNC_NAME), languages,
                               add_colon=False)(),
            lambda value: fuzzy_reverse_dict_lookup(value, MNEMONIC_LANG_OPTIONS),
            default=load_text(['arg_mnemonic_language', 'default'], func=FUNC_NAME),
        )
    return present_new_mnemonic(mnemonic_language, load_text(['msg_new_mnemonic_presentation'], func=FUNC_NAME))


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
        filefolder = os.path.join(folder, matches[0])
        try:
            validate_keystore_file(filefolder, LeanXmssKeystore)
        except ValidationError as exc:
            raise ValidationError(f'{filefolder}: {exc}') from exc
        filefolders.append(filefolder)
    return filefolders


def _refuse_existing_accounts(folder: str, chain_id: int | None, role: str, indices: list[int]) -> None:
    '''
    Raises if `folder` holds a leanXMSS keystore of one of these accounts. A second run with the same index can bind
    the same PQ key to another BLS pubkey, which the consensus layer ignores, and would sign with a key whose used
    leaves it does not know.
    '''
    for index in indices:
        path = pq_seed_path(chain_id, role == 'builder', index)
        pattern = f'keystore-{path.replace("/", "_")}-*.json'
        for name in glob.glob(pattern, root_dir=folder):
            raise ValidationError(load_text(['err_pq_keystore_exists'], func=FUNC_NAME).format(
                path=os.path.join(folder, name), index=index))


def _registered_keys(folder: str) -> dict[bytes, list[tuple[bytes, str]]]:
    '''
    The BLS pubkeys that the registration files in `folder` bind each leanXMSS key to, each with the path of its file.
    '''
    registered: dict[bytes, list[tuple[bytes, str]]] = {}
    for name in glob.glob('pq_registration_data-*.json', root_dir=folder):
        path = os.path.join(folder, name)
        try:
            with open(path, encoding='utf-8') as f:
                for entry in json.load(f):
                    if 'xmss_pubkey' in entry:
                        registered.setdefault(decode_hex(entry['xmss_pubkey']), []).append(
                            (decode_hex(entry['bls_pubkey']), path))
        except (KeyError, OSError, TypeError, ValueError) as exc:
            raise ValidationError(f'{path}: {exc}') from exc
    return registered


def _refuse_registered_keys(registered: dict[bytes, list[tuple[bytes, str]]], keystores: list[str],
                            bls_pubkeys: list[bytes], built: bool) -> None:
    '''
    Raises if `registered` binds the leanXMSS key of one of these keystores to another BLS pubkey. The consensus layer
    ignores the second registration of a PQ key, although its transaction succeeds.
    `built` says that this run built the keystores, which do not know the leaves that a registered key has used: then it
    refuses the same BLS pubkey too, and names the files to delete.
    '''
    if not registered:
        return
    refused = [(keystore, path, registrant == bls_pubkey)
               for keystore, bls_pubkey in zip(keystores, bls_pubkeys)
               for registrant, path in registered.get(bytes.fromhex(LeanXmssKeystore.from_file(keystore).pubkey), [])
               if built or registrant != bls_pubkey]
    if not refused:
        return
    keystore, path, same_registrant = refused[0]
    error = 'err_pq_key_signed' if same_registrant else 'err_pq_key_registered'
    message = load_text([error], func=FUNC_NAME).format(keystore=keystore, path=path)
    if built:
        files = leanxmss_files(dict.fromkeys(keystore for keystore, _, _ in refused))
        message += '\n\n' + load_text(['err_pq_key_rebuilt'], func=FUNC_NAME).format(
            files='\n'.join(file for file in files if os.path.exists(file)))
    raise ValidationError(message)


def _require_one_signing_protection(keystore: str) -> None:
    '''
    Raises unless `keystore` has its signing protection file, and no other one of the same key is next to that file:
    the key would sign without knowing every leaf that it has used.
    '''
    path = signing_protection_path(keystore)
    if not os.path.lexists(path):
        raise ValidationError(load_text(['err_signing_protection_missing'], func=FUNC_NAME).format(
            keystore=keystore, path=path))
    folder, name = os.path.split(path)
    pubkey = bytes.fromhex(LeanXmssKeystore.from_file(keystore).pubkey).hex().encode()
    files = [path]
    for other in sorted(glob.glob(glob.escape(name.rsplit('-', 1)[0]) + '-*.json', root_dir=folder)):
        other = os.path.join(folder, other)
        if os.path.realpath(other) == os.path.realpath(path):
            continue
        try:
            with open(other, 'rb') as f:
                if pubkey in f.read().lower():  # not parsed, so that a damaged file counts too
                    files.append(other)
        except OSError as exc:
            raise ValidationError(f'{other}: {exc}') from exc
    if len(files) > 1:
        raise ValidationError(load_text(['err_signing_protection_ambiguous'], func=FUNC_NAME).format(
            keystore=keystore, files='\n'.join(files), path=path))


@click.command(
    name='pq-registration',
    cls=JITCommand,
    help=lambda: load_text(['arg_pq_registration', 'help'], func=FUNC_NAME),
)
@chain_arguments_decorator(FUNC_NAME, __file__, 'arg_chain', implied_chain=_from_json_chain)
@jit_option(
    callback=captive_prompt_callback(
        lambda value, _: parse_role(value),
        choice_prompt_func(lambda: load_text(['arg_role', 'prompt'], func=FUNC_NAME), ROLE_CHOICES),
        default='validator',
        prompt_if=lambda ctx, param, value: ctx.params.get('from_json') is None,
    ),
    default='validator',
    help=lambda: load_text(['arg_role', 'help'], func=FUNC_NAME),
    param_decls='--role',
    prompt=False,
    type=str,
)
@jit_option(
    # Eager: a bad file fails before any prompt, and the other options' callbacks can see it
    callback=lambda ctx, param, value: _load_from_json(value),
    default=None,
    help=lambda: load_text(['arg_from_json', 'help'], func=FUNC_NAME),
    is_eager=True,
    param_decls='--from_json',
    prompt=False,
    type=click.Path(exists=True, file_okay=True, dir_okay=False),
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
        prompt_if=lambda ctx, param, value: (
            ctx.params.get('from_json') is None or _json_uses_start_index(ctx.params['from_json'])),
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
        prompt_if=lambda ctx, param, val: ctx.params.get('bls_pubkeys') is None and ctx.params.get('from_json') is None,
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
        prompt_if=lambda ctx, param, value: (
            ctx.params.get('role') == 'validator' and ctx.params.get('from_json') is None),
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
        prompt_if=lambda ctx, param, value: (
            ctx.params.get('role') == 'validator' and ctx.params.get('from_json') is None),
    ),
    default=None,
    help=lambda: load_text(['arg_consolidation_targets', 'help'], func=FUNC_NAME),
    param_decls='--consolidation_targets',
    prompt=False,  # the callback handles the prompt
    type=str,
)
@jit_option(
    callback=lambda ctx, param, value: (
        validate_devnet_leanxmss_leaves(value) if value is not None else None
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
@use_gpu_option(lambda: load_text(['arg_use_gpu', 'help'], func=FUNC_NAME))
@max_threads_option
@build_twice_option
@late_keystore_password_option
@click.pass_context
def pq_registration(
    ctx: click.Context,
    chain_setting: BaseChainSetting,
    role: str,
    from_json: tuple[str, list[JsonEntry], int] | None,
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
    keystore_password: str | None,
    use_gpu: bool,
    max_threads: int | None,
    build_twice: bool,
    **kwargs: Any,
) -> None:
    _require_library()
    validate_pq_registration_setting(chain_setting, devnet_leanxmss_leaves)
    if from_json is not None:
        json_role, json_entries, json_chain_id = from_json
        if json_chain_id != chain_setting.CHAIN_ID:
            raise ValidationError(load_text(['err_from_json_chain_id'], func=FUNC_NAME).format(
                json_chain_id=json_chain_id, network=chain_setting.NETWORK_NAME, chain_id=chain_setting.CHAIN_ID))
        if ctx.get_parameter_source('role') != click.core.ParameterSource.DEFAULT and role != json_role:
            raise ValidationError(load_text(['err_from_json_role'], func=FUNC_NAME).format(
                role=role, json_role=json_role))
        role = json_role
        for name in FROM_JSON_EXCLUSIVE_OPTIONS:
            if ctx.get_parameter_source(name) != click.core.ParameterSource.DEFAULT:
                raise ValidationError(load_text(['err_from_json_option'], func=FUNC_NAME).format(option='--' + name))
        if (ctx.get_parameter_source('start_index') != click.core.ParameterSource.DEFAULT
                and any(entry.account_index is not None for entry in json_entries)):
            raise ValidationError(load_text(['err_from_json_start_index'], func=FUNC_NAME))
    if role == 'builder' and (sweep_thresholds is not None or consolidation_targets is not None):
        raise ValidationError(load_text(['err_builder_options'], func=FUNC_NAME))

    resolved_keystore_password: str | None = None

    def resolve_keystore_password() -> str:
        # Only when something registers: a run of consolidations writes no keystore
        nonlocal resolved_keystore_password
        if resolved_keystore_password is None:
            if not config.non_interactive:
                resolved_keystore_password = ask_keystore_password(keystore_password)
            elif keystore_password is None:
                raise ValidationError(load_text(['err_missing_keystore_password'], func=FUNC_NAME))
            else:
                resolved_keystore_password = keystore_password
        return resolved_keystore_password

    out_folder = os.path.join(pq_registrations_folder or folder, DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME)
    keystore_folder = None if pq_keystores_folder is not None else os.path.join(
        folder, DEFAULT_BUILDER_KEYS_FOLDER_NAME if role == 'builder' else DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    created_folders: set[str] = set()

    def create_output_folders(registering: bool) -> None:
        # Once each, as their checks can ask whether to go on
        for output_folder in (out_folder, keystore_folder if registering else None):
            if output_folder is not None and output_folder not in created_folders:
                create_output_directory(output_folder)
                created_folders.add(output_folder)

    banner_shown = False

    def show_banner() -> None:
        # Once, after the last question and before the first progress bar, which it would otherwise clear away
        nonlocal banner_shown
        if banner_shown:
            return
        banner_shown = True
        if not config.non_interactive:
            clear_terminal()
            click.echo(RHINO_0)
        click.echo(load_text(['msg_pq_creation'], func=FUNC_NAME))

    def resolve_mnemonic() -> tuple[str, str]:
        """
        The mnemonic and its passphrase, asked for only when keys are derived: after every input check, so that an
        input error never comes after a new mnemonic was written down
        """
        if mnemonic is not None:
            return mnemonic, mnemonic_password
        if config.non_interactive:
            raise ValidationError(load_text(['err_missing_mnemonic'], func=FUNC_NAME))
        # With the BLS pubkeys given, the mnemonic only seeds the PQ keys, so it can be a new one; existing keystores
        # are of an existing mnemonic
        if (bls_pubkeys is not None or from_json is not None) and pq_keystores_folder is None:
            # Every input check is done on this path: create the folders now, so that a question of their checks
            # cannot stop the run after a new mnemonic was written down
            create_output_folders(True)
            source = _prompt_until_valid(
                choice_prompt_func(lambda: load_text(['arg_mnemonic_source', 'prompt'], func=FUNC_NAME),
                                   MNEMONIC_SOURCE_CHOICES, add_colon=False)(),
                _parse_mnemonic_source,
                default='existing',
            )
            if source == 'new':
                if mnemonic_password:  # it would be ignored: the new mnemonic gets none
                    raise ValidationError(load_text(
                        ['err_mnemonic_password_not_allowed'], os.path.join('ethstaker_deposit', 'cli', 'builder.py'),
                        'builder'))
                return _new_pq_mnemonic(mnemonic_language), ''  # no passphrase, as new-mnemonic
        elif pq_keystores_folder is None:
            click.echo(load_text(['msg_new_mnemonic_hint'], func=FUNC_NAME))

        def confirmed_mnemonic(value: str) -> str:
            entered = validate_mnemonic(mnemonic=value, language=mnemonic_language)
            # A typo can pass the mnemonic's checksum. Existing keystores are checked against the mnemonic instead
            if pq_keystores_folder is None:
                repeated = click.prompt(load_text(['arg_mnemonic', 'confirm'], func=FUNC_NAME))
                if validate_mnemonic(mnemonic=repeated, language=mnemonic_language) != entered:
                    raise ValidationError(load_text(['arg_mnemonic', 'mismatch'], func=FUNC_NAME))
            return entered

        entered_mnemonic = _prompt_until_valid(
            load_text(['arg_mnemonic', 'prompt'], func=FUNC_NAME), confirmed_mnemonic)
        clear_clipboard()
        return entered_mnemonic, mnemonic_password

    registered: dict[bytes, list[tuple[bytes, str]]] = {}

    def credentials_for(indices: list[int], registering: list[int]) -> list[Credential]:
        # `registering` are those of `indices` sure to register
        if not indices:  # a run of consolidations only needs no mnemonic
            return []
        # Before the questions, so that nobody writes down a new mnemonic for nothing
        if keystore_folder is not None:
            _refuse_existing_accounts(keystore_folder, chain_setting.CHAIN_ID, role, registering)
        registered.update(_registered_keys(out_folder))
        if registering:  # asked before the mnemonic, as it always was
            resolve_keystore_password()
        resolved_mnemonic, resolved_password = resolve_mnemonic()
        show_banner()
        explain_build_twice(build_twice and pq_keystores_folder is None)  # existing keystores are not built again
        return CredentialList.from_mnemonic(
            mnemonic=resolved_mnemonic,
            mnemonic_password=resolved_password,
            num_keys=len(indices),
            amounts=[0] * len(indices),  # registrations make no deposits
            chain_setting=chain_setting,
            start_index=start_index,
            hex_withdrawal_address=None,
            is_builder=role == 'builder',
            devnet_leanxmss_leaves=devnet_leanxmss_leaves,
            max_threads=max_threads,
            use_gpu=use_gpu,
            build_twice=build_twice,
            indices=indices,
        ).credentials

    # Both inputs come to the same: (credential, BLS pubkey, sweep threshold) per registration, and
    # (BLS pubkey, target) per consolidation. The credentials are derived last, once the input is known to be good
    if from_json is None:
        num_keys = len(bls_pubkeys) if bls_pubkeys is not None else num_keys
        indices = list(range(start_index, start_index + num_keys))
        targets = _per_validator(consolidation_targets, num_keys, None, '--consolidation_targets')
        # Without --bls_pubkeys, the pubkeys are the mnemonic's own: it is needed to know them. A validator with no
        # target registers for sure
        derived = credentials_for(indices, [index for index, target in zip(indices, targets) if target is None]
                                  ) if bls_pubkeys is None else None
        pubkeys = [credential.signing_pk for credential in derived] if derived is not None else bls_pubkeys or []
        # A validator registers when it has no target, or targets itself; otherwise it consolidates into its target
        registering = [target is None or target == pubkey for pubkey, target in zip(pubkeys, targets)]
        effective_targets = [None if registers else target for target, registers in zip(targets, registering)]
        _validate_batch_targets(
            pubkeys,
            effective_targets,
            lambda position, first: ValidationError(load_text(['err_duplicate_bls_pubkey'], func=FUNC_NAME).format(
                index=start_index + position, first=start_index + first)),
            lambda position: ValidationError(load_text(['err_chained_consolidation_target'], func=FUNC_NAME).format(
                index=start_index + position)),
        )
        if sweep_thresholds is not None and len(sweep_thresholds) == 1:  # one for all registering validators
            thresholds = [sweep_thresholds[0] if registers else 0 for registers in registering]
        else:
            thresholds = _per_validator(sweep_thresholds, num_keys, 0, '--sweep_thresholds')
        for index, (registers, threshold) in enumerate(zip(registering, thresholds)):
            if not registers and threshold != 0:
                raise ValidationError(load_text(['err_threshold_on_consolidation'], func=FUNC_NAME).format(
                    index=start_index + index))
        positions = [position for position, registers in enumerate(registering) if registers]
        accounts = [indices[position] for position in positions]
        if derived is not None and keystore_folder is not None:  # also those that target themselves
            _refuse_existing_accounts(keystore_folder, chain_setting.CHAIN_ID, role, accounts)
        credentials = ([derived[position] for position in positions] if derived is not None
                       else credentials_for(accounts, accounts))
        registrants = [(credential, pubkeys[position], thresholds[position])
                       for credential, position in zip(credentials, positions)]
        if derived is not None and pq_keystores_folder is not None and not registrants:
            # The keystores would not be checked against the mnemonic, which may be a wrong one: its pubkeys never
            # equal a target, so none of them registers
            raise ValidationError(load_text(['err_keystores_unused'], func=FUNC_NAME))
        consolidation_pairs = [(pubkey, target) for pubkey, target, registers in zip(pubkeys, targets, registering)
                               if not registers and target is not None]
    else:
        # A consolidating entry keeps its position, so its index is skipped, as with the options
        registering_entries = [(position, entry) for position, entry in enumerate(json_entries)
                               if entry.consolidation_target is None]
        indices = [start_index + position if entry.account_index is None else entry.account_index
                   for position, entry in registering_entries]
        registrants = [(credential, entry.pubkey, entry.sweep_threshold)
                       for credential, (_, entry) in zip(credentials_for(indices, indices), registering_entries)]
        consolidation_pairs = [(entry.pubkey, entry.consolidation_target) for entry in json_entries
                               if entry.consolidation_target is not None]
        registering = [entry.consolidation_target is None for entry in json_entries]

    # Validators that all target their own pubkey, given in full, are only known now to register
    password = resolve_keystore_password() if registrants else ''
    show_banner()  # not shown yet when no key is derived

    # The file lists every registration first: a consolidation given before one in the input is moved
    reordered = registering != sorted(registering, reverse=True)

    consolidation_notes = _check_consolidations(
        consolidation_pairs, {pubkey: threshold for _, pubkey, threshold in registrants},
        {} if from_json is None else {entry.pubkey: entry.effective_balance for entry in from_json[1]
                                      if entry.effective_balance is not None})

    registrant_list = CredentialList([credential for credential, _, _ in registrants])
    if registrants and pq_keystores_folder is not None:
        warn_if_output_directory_symlink(pq_keystores_folder)  # their signing protection files are written there
        keystore_filefolders = _find_pq_keystores(pq_keystores_folder, registrant_list)
        for keystore in keystore_filefolders:
            _require_one_signing_protection(keystore)
        checked_folders = {os.path.realpath(pq_keystores_folder)}
        for keystore in keystore_filefolders:
            # A link to either one puts the signing protection file in another folder
            for path in (keystore, signing_protection_path(keystore)):
                folder_written = os.path.dirname(os.path.realpath(path))
                if folder_written not in checked_folders:
                    checked_folders.add(folder_written)
                    warn_if_output_directory_symlink(path, folder_written)
        for protection_folder in {os.path.dirname(os.path.realpath(signing_protection_path(path)))
                                  for path in keystore_filefolders}:
            try:
                require_writable(protection_folder)
            except ValidationError as exc:
                raise ValidationError(f"{exc}\n{load_text(['err_keystores_not_writable'], func=FUNC_NAME)}") from exc
        if not registrant_list.verify_keystores(keystore_filefolders, password, pq=True):
            raise ValidationError(load_text(['err_verify_keystores'], func=FUNC_NAME))
        # Before any key of the batch signs
        _refuse_registered_keys(registered, keystore_filefolders, [pubkey for _, pubkey, _ in registrants], built=False)
        for path in keystore_filefolders:
            check_signing_protection(
                signing_protection_path(path), require_genesis_validators_root(chain_setting),
                bytes.fromhex(LeanXmssKeystore.from_file(path).pubkey))

    # After the input checks, so an error leaves no folder, and before the keys are built, which can take hours, so
    # a warning about it comes first
    create_output_folders(bool(registrants))

    registrations: list[dict[str, Any]] = []
    if registrants:
        if keystore_folder is not None:
            exported = export_leanxmss_keystores(registrant_list, password, keystore_folder, time.time())
            if exported is None:  # it has said why
                raise ValidationError("No leanXMSS keystores were created.")
            keystore_filefolders = exported
            # Only now are the keys known
            _refuse_registered_keys(registered, exported, [pubkey for _, pubkey, _ in registrants], built=True)
        registrations = run_key_jobs(_pq_registration_builder, [{
            'credential': credential,
            'keystore_filefolder': keystore_filefolder,
            'bls_pubkey': pubkey,
            'sweep_threshold': threshold,
        } for (credential, pubkey, threshold), keystore_filefolder in zip(registrants, keystore_filefolders)],
            load_text(['msg_registration_creation'], func=FUNC_NAME),
            # A full key takes GB_PER_LEANXMSS_KEY of memory, and a pruned one uses max_threads itself
            workers=1 if devnet_leanxmss_leaves is None or max_threads else None)
    # Consolidations carry no PQ material: nothing to build or sign
    consolidations = [pq_consolidation_entry(pubkey, target, chain_setting) for pubkey, target in consolidation_pairs]
    # Registrations first: the consensus layer ignores a consolidation into a target not yet registered
    entries = registrations + consolidations

    reg_file = export_pq_registration_data_json(out_folder, time.time(), entries)
    with delete_unless_verified(reg_file):
        if not verify_pq_registration_data_json(reg_file, entries, chain_setting):
            raise ValidationError(load_text(['err_verify_registration'], func=FUNC_NAME))

    # Without these, no key was derived: only consolidations of the BLS pubkeys given
    confirm_build_twice(build_twice and pq_keystores_folder is None and bool(
        registrants or (from_json is None and bls_pubkeys is None)))
    if registrants and keystore_folder is not None:
        click.echo(load_text(['msg_keystores_success'], func=FUNC_NAME) + keystore_folder)
    click.echo(load_text(['msg_creation_success'], func=FUNC_NAME) + out_folder)
    if consolidations:
        if reordered:
            click.echo(load_text(['msg_consolidation_reordered'], func=FUNC_NAME))
        click.echo(load_text(['msg_consolidation_order'], func=FUNC_NAME))
        for note in consolidation_notes:
            click.echo('\n' + note)
    if registrations:
        frame = '!' * 72
        files = [os.path.realpath(sp_path) if os.path.islink(sp_path) else sp_path
                 for sp_path in (signing_protection_path(path) for path in keystore_filefolders)]
        if len(files) > MAX_LISTED:
            files = list(dict.fromkeys(os.path.dirname(path) for path in files))
        warning = load_text(['msg_leaf_used_warning'], func=FUNC_NAME).format(files='\n'.join(files))
        click.secho(f"\n{frame}\n{warning}\n{frame}", fg='red', bold=True)
    # Last, so that no number of notes pushes the hash off the screen
    if from_json is None:  # the batch file says it already
        click.echo('\n' + _summary(entries))
    with open(reg_file, 'rb') as f:
        sha256 = hashlib.sha256(f.read()).hexdigest()
    click.echo(load_text(['msg_file_hash'], func=FUNC_NAME).format(file=os.path.basename(reg_file), sha256=sha256))
    if not config.non_interactive:
        click.pause(load_text(['msg_pause'], func=FUNC_NAME))
