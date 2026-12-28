import click
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from typing import Any
from collections.abc import Callable

from eth_typing import HexAddress
from ethstaker_deposit.credentials import (
    CredentialList,
    format_duration,
    leanxmss_key_seconds,
)
from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.key_handling.key_derivation.pq_gpu import (
    GpuError,
    close_devices,
    gpu_keys_seconds,
    leanxmss_key_gpu_seconds,
    open_devices,
)
from ethstaker_deposit.key_handling.key_derivation.pq_tree import leanxmss_available
from ethstaker_deposit.signing_protection import require_genesis_validators_root
from ethstaker_deposit.utils import config
from ethstaker_deposit.utils.bls_deposit_stop import (
    bls_deposits_stopped,
    explain_bls_deposit_stop,
    late_bls_deposit_option,
    only_for_bls_deposit,
)
from ethstaker_deposit.utils.validation import (
    verify_deposit_data_json,
    validate_devnet_leanxmss_leaves,
    validate_int_range,
    validate_password_strength,
    validate_withdrawal_address,
    validate_yesno,
    validate_deposit_amount,
)
from ethstaker_deposit.utils.constants import (
    CLEARLY_SLOWER,
    DEFAULT_VALIDATOR_KEYS_FOLDER_NAME,
    GB_PER_LEANXMSS_KEY,
    GB_PER_LEANXMSS_KEY_GPU,
    ETH2GWEI,
    SLOW_GPU_KEY_SECONDS,
)
from ethstaker_deposit.utils.ascii_art import RHINO_0
from ethstaker_deposit.utils.click import (
    chain_arguments_decorator_list,
    captive_prompt_callback,
    jit_option,
    prompt_if_none,
    prompt_if_other_exists,
    prompt_if_other_value,
)
from ethstaker_deposit.utils.intl import (
    load_text,
)
from ethstaker_deposit.utils.terminal import clear_terminal
from ethstaker_deposit.utils.symlink import create_output_directory
from ethstaker_deposit.settings import (
    MainnetSetting,
    BaseChainSetting,
)


keystore_password_option = jit_option(
    callback=captive_prompt_callback(
        lambda password, _: validate_password_strength(password),
        lambda: load_text(['keystore_password', 'prompt'], func='generate_keys_arguments_decorator'),
        lambda: load_text(['keystore_password', 'confirm'], func='generate_keys_arguments_decorator'),
        lambda: load_text(['keystore_password', 'mismatch'], func='generate_keys_arguments_decorator'),
        True,
        prompt_if=prompt_if_none,
    ),
    help=lambda: load_text(['keystore_password', 'help'], func='generate_keys_arguments_decorator'),
    hide_input=True,
    param_decls='--keystore_password',
    prompt=False,  # the callback handles the prompt
)


# For a command that knows only after its other questions whether it writes keystores: the option is checked when
# given, and ask_keystore_password asks for it when it is needed
late_keystore_password_option = jit_option(
    callback=lambda ctx, param, value: (
        validate_password_strength(value) if value is not None and config.non_interactive else value
    ),
    default=None,
    help=lambda: load_text(['keystore_password', 'help'], func='generate_keys_arguments_decorator'),
    hide_input=True,
    param_decls='--keystore_password',
    prompt=False,
)


def ask_keystore_password(password: str | None) -> str:
    '''
    The keystore password, as keystore_password_option gets it in an interactive run: asked for when not given,
    checked, and confirmed.
    '''
    def text(key: str) -> str:
        return load_text(['keystore_password', key], func='generate_keys_arguments_decorator')

    if password is None:
        password = click.prompt(text('prompt'), hide_input=True)
    while True:
        try:
            validate_password_strength(password)
            if click.prompt(text('confirm'), hide_input=True) != password:
                raise ValidationError(text('mismatch'))
            return password
        except ValidationError as e:
            click.echo('\n[Error] ' + str(e))
            password = click.prompt(text('prompt'), hide_input=True)


def generate_keys_arguments_decorator(function: Callable[..., Any]) -> Callable[..., Any]:
    '''
    This is a decorator that, when applied to a parent-command, implements the
    to obtain the necessary arguments for the generate_keys() subcommand.
    '''
    decorators = [
        jit_option(
            callback=captive_prompt_callback(
                lambda num, _: validate_int_range(num, 1, 2**32),
                lambda: load_text(['num_validators', 'prompt'], func='generate_keys_arguments_decorator')
            ),
            help=lambda: load_text(['num_validators', 'help'], func='generate_keys_arguments_decorator'),
            param_decls="--num_validators",
            prompt=lambda: load_text(['num_validators', 'prompt'], func='generate_keys_arguments_decorator'),
        ),
        jit_option(
            default=os.getcwd(),
            help=lambda: load_text(['folder', 'help'], func='generate_keys_arguments_decorator'),
            param_decls='--folder',
            type=click.Path(exists=True, file_okay=False, dir_okay=True),
        ),
        *chain_arguments_decorator_list(file_path=__file__),
        keystore_password_option,
        jit_option(
            callback=only_for_bls_deposit(captive_prompt_callback(
                lambda address, _: validate_withdrawal_address(None, None, address, True),
                lambda: load_text(['arg_withdrawal_address', 'prompt'], func='generate_keys_arguments_decorator'),
                lambda: load_text(['arg_withdrawal_address', 'confirm'], func='generate_keys_arguments_decorator'),
                lambda: load_text(['arg_withdrawal_address', 'mismatch'], func='generate_keys_arguments_decorator'),
                prompt_if=prompt_if_none,
            )),
            help=lambda: load_text(['arg_withdrawal_address', 'help'], func='generate_keys_arguments_decorator'),
            param_decls=['--withdrawal_address', '--execution_address', '--eth1_withdrawal_address'],
            prompt=False,  # the callback handles the prompt
        ),
        jit_option(
            callback=only_for_bls_deposit(captive_prompt_callback(
                lambda value, _: validate_yesno(None, None, value),
                lambda: load_text(['arg_compounding', 'prompt'], func='generate_keys_arguments_decorator'),
                default='yes',
                prompt_if=prompt_if_other_exists('withdrawal_address'),
            )),
            default='yes',
            help=lambda: load_text(['arg_compounding', 'help'], func='generate_keys_arguments_decorator'),
            param_decls='--compounding/--regular_withdrawal',
            prompt=False,  # the callback handles the prompt
            type=bool,
            show_default='compounding',
        ),
        jit_option(
            callback=only_for_bls_deposit(captive_prompt_callback(
                lambda amount, **kwargs: validate_deposit_amount(amount, **kwargs),
                get_amount_prompt_from_template,
                prompt_if=prompt_if_other_value('compounding', True),
                default=get_default_amount,
                prompt_marker="amount",
            )),
            help=lambda: load_text(['arg_amount', 'help'], func='generate_keys_arguments_decorator'),
            param_decls='--amount',
            prompt=False,  # the callback handles the prompt
            show_default=True,
        ),
        jit_option(
            default=False,
            is_flag=True,
            param_decls='--pbkdf2',
            help=lambda: load_text(['arg_pbkdf2', 'help'], func='generate_keys_arguments_decorator'),
        ),
        jit_option(
            callback=captive_prompt_callback(
                lambda num, _: None if num is None else validate_devnet_leanxmss_leaves(num),
                lambda: load_text(['arg_devnet_leanxmss_leaves', 'prompt'], func='generate_keys_arguments_decorator'),
            ),
            default=None,
            envvar='DEVNET_LEANXMSS_LEAVES',
            help=lambda: load_text(['arg_devnet_leanxmss_leaves', 'help'], func='generate_keys_arguments_decorator'),
            param_decls='--devnet_leanxmss_leaves',
            prompt=False,  # the callback handles the prompt
        ),
        jit_option(
            default=False,
            is_flag=True,
            param_decls='--use-gpu',
            help=lambda: load_text(['arg_use_gpu', 'help'], func='generate_keys_arguments_decorator'),
        ),
        late_bls_deposit_option,
    ]
    for decorator in reversed(decorators):
        function = decorator(function)
    return function


def get_amount_prompt_from_template() -> str:
    ctx = click.get_current_context(silent=True)
    chain_setting = ctx.params.get('chain_setting') if ctx is not None else None
    if chain_setting is None:
        chain_setting = MainnetSetting
    min_deposit = chain_setting.MIN_DEPOSIT_AMOUNT
    activation_amount = chain_setting.MIN_ACTIVATION_AMOUNT
    template = load_text(['arg_amount', 'prompt'], func='generate_keys_arguments_decorator')
    return template.format(min_deposit=min_deposit, activation_amount=activation_amount)


def get_default_amount() -> str:
    ctx = click.get_current_context(silent=True)
    chain_setting = ctx.params.get('chain_setting') if ctx is not None else None
    if chain_setting is None:
        chain_setting = MainnetSetting
    return str(chain_setting.MIN_ACTIVATION_AMOUNT)


def open_gpu_devices(num_keys: int) -> list[Any]:
    '''
    Opens up to `num_keys` GPUs, waiting for any other run that holds one, and turns GpuError into ValidationError.
    '''
    try:  # each GPU is locked until its devices are closed
        return open_devices(num_keys, lambda name: click.echo(
            load_text(['msg_gpu_waiting'], func='export_leanxmss_keystores').format(device=name)))
    except GpuError as e:
        raise ValidationError(str(e)) from e


def leanxmss_unavailable() -> str | None:
    '''
    Says why this machine cannot build leanXMSS keys, or returns None when it can.
    '''
    if not leanxmss_available():
        return load_text(['msg_unavailable'], func='export_leanxmss_keystores')
    return None


def export_leanxmss_keystores(credentials: CredentialList, password: str, folder: str,
                              timestamp: float, use_gpu: bool = False, bls_written: bool = False,
                              devices: list[Any] | None = None) -> list[str] | None:
    '''
    Writes and verifies the ERC-8519 leanXMSS keystores, last, as building full leanXMSS keys takes hours, or minutes
    each on a GPU with `use_gpu`, one key at a time on each GPU. Returns their paths, or None when this machine or
    chain cannot have them.
    `bls_written` says the BLS keystores and deposit data are written already, which the user is told.
    When `devices` is given, those already-opened GPUs are used and left open for the caller to close.
    '''
    unavailable = leanxmss_unavailable()
    if unavailable is not None:
        click.echo(unavailable)
        return None
    if any(credential.pq_seed is None for credential in credentials.credentials):
        click.echo(load_text(['msg_unsupported']))
        return None
    require_genesis_validators_root(credentials.credentials[0].chain_setting)  # before hours of key building
    if bls_written and credentials.credentials[0].devnet_leanxmss_leaves is None:
        click.echo(load_text(['msg_bls_written']))
    full_keys = credentials.credentials[0].devnet_leanxmss_leaves is None
    opened_devices: list[Any] = []
    if devices is None and full_keys and use_gpu:
        opened_devices = open_gpu_devices(len(credentials.credentials))
    active_devices = (opened_devices if devices is None else devices) if full_keys else []
    try:
        filefolders = _export_leanxmss_keystores(credentials, password, folder, timestamp, active_devices)
    finally:
        close_devices(opened_devices)
    if not credentials.verify_keystores(keystore_filefolders=filefolders, password=password, pq=True):
        raise ValidationError(load_text(['err_verify_keystores']))
    return filefolders


def _echo_cpu_gpu_times(cpu_seconds: float, gpu_seconds: float, use_gpu: bool) -> None:
    '''
    Shows how long the keys take on the CPU and on the GPU, in a red frame when the one not used is clearly faster.
    '''
    times = f'CPU: {format_duration(cpu_seconds)}\nGPU: {format_duration(gpu_seconds)}'
    used, other = (gpu_seconds, cpu_seconds) if use_gpu else (cpu_seconds, gpu_seconds)
    if used > other * CLEARLY_SLOWER:
        frame = '!' * 72
        click.secho(f'\n{frame}\n{times}\n{frame}\n', fg='red', bold=True)
    else:
        click.echo(f'\n{times}\n')


def _time_idle_gpus(num_keys: int) -> float:
    def in_use(name: str) -> None:
        raise RuntimeError(name)  # not a GpuError, after which open_devices tries the same GPU through OpenCL

    devices = open_devices(num_keys, in_use)
    try:
        return gpu_keys_seconds([leanxmss_key_gpu_seconds(device) for device in devices], num_keys)
    finally:
        close_devices(devices)


def idle_gpus_seconds(num_keys: int) -> float | None:
    '''
    The seconds `num_keys` keys take on this machine's GPUs, or None when it has none that works, or another run uses
    one: a build on the CPU neither waits for a GPU nor fails because of one. Timed in a process of its own, as a GPU
    driver may crash, and leaves threads behind that make it unsafe to fork the workers that build the keys.
    '''
    try:
        with ProcessPoolExecutor(1) as pool:
            return pool.submit(_time_idle_gpus, num_keys).result()
    except Exception:
        return None


def _export_leanxmss_keystores(credentials: CredentialList, password: str, folder: str, timestamp: float,
                               devices: list[Any]) -> list[str]:
    num_keys = len(credentials.credentials)
    if devices:
        try:
            key_seconds = [leanxmss_key_gpu_seconds(device) for device in devices]
        except GpuError as e:
            raise ValidationError(str(e)) from e
        leanxmss_seconds = None
        gpu_seconds = gpu_keys_seconds(key_seconds, num_keys)
        click.echo(load_text(['msg_gpu_keygen'], func='export_leanxmss_keystores').format(
            devices=', '.join(device.name for device in devices), num_keys=num_keys,
            time=format_duration(gpu_seconds),
            gb=f'{GB_PER_LEANXMSS_KEY_GPU * len(devices):g}'))
        if gpu_seconds / num_keys >= SLOW_GPU_KEY_SECONDS:
            _echo_cpu_gpu_times(leanxmss_key_seconds() * num_keys, gpu_seconds, use_gpu=True)
    elif credentials.credentials[0].devnet_leanxmss_leaves is None:
        # Measured on this machine, before the warning, so that it gives this machine's time
        leanxmss_seconds = leanxmss_key_seconds()
        cpu_seconds = leanxmss_seconds * num_keys
        click.echo(load_text(['msg_full_keygen'], func='export_leanxmss_keystores').format(
            num_keys=num_keys, time=format_duration(cpu_seconds), gb=f'{GB_PER_LEANXMSS_KEY:g}'))
        idle_seconds = idle_gpus_seconds(num_keys)
        if idle_seconds is not None:
            _echo_cpu_gpu_times(cpu_seconds, idle_seconds, use_gpu=False)
    else:
        leanxmss_seconds = None
        click.echo(load_text(['msg_devnet_keygen'], func='export_leanxmss_keystores'))
    return credentials.export_keystores(password=password, folder=folder, timestamp=timestamp, pq=True,
                                        leanxmss_seconds=leanxmss_seconds, gpu_devices=devices)


@click.command()
@click.pass_context
def generate_keys(ctx: click.Context, validator_start_index: int,
                  num_validators: int, folder: str, chain_setting: BaseChainSetting, keystore_password: str,
                  withdrawal_address: HexAddress, compounding: bool, amount: float, pbkdf2: bool,
                  devnet_leanxmss_leaves: int | None, use_gpu: bool, unsafe_create_bls_deposit_late: bool,
                  **kwargs: Any) -> None:
    mnemonic = ctx.obj['mnemonic']
    mnemonic_password = ctx.obj['mnemonic_password']

    stopped = bls_deposits_stopped(chain_setting, unsafe_create_bls_deposit_late)
    pq_only = stopped and ctx.obj.get('new_mnemonic', False)

    if stopped or not compounding:
        amount = chain_setting.MIN_ACTIVATION_AMOUNT * ETH2GWEI
    amounts = [amount] * num_validators
    folder = os.path.join(folder, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    create_output_directory(folder)

    amounts = [amount * chain_setting.MULTIPLIER for amount in amounts]

    clear_terminal()
    click.echo(RHINO_0)
    explain_bls_deposit_stop(chain_setting, unsafe_create_bls_deposit_late, pq_only)
    click.echo(load_text(['msg_key_creation']))
    credentials = CredentialList.from_mnemonic(
        mnemonic=mnemonic,
        mnemonic_password=mnemonic_password,
        num_keys=num_validators,
        amounts=amounts,
        chain_setting=chain_setting,
        start_index=validator_start_index,
        hex_withdrawal_address=withdrawal_address,
        compounding=compounding,
        use_pbkdf2=pbkdf2,
        devnet_leanxmss_leaves=devnet_leanxmss_leaves,
    )

    timestamp = time.time()

    if not pq_only:
        keystore_filefolders = credentials.export_keystores(
            password=keystore_password, folder=folder, timestamp=timestamp)
        deposits_file = None if stopped else credentials.export_deposit_data_json(
            folder=folder, timestamp=timestamp)
        if not credentials.verify_keystores(keystore_filefolders=keystore_filefolders, password=keystore_password):
            raise ValidationError(load_text(['err_verify_keystores']))
        if deposits_file is not None and not verify_deposit_data_json(
                deposits_file, credentials.credentials, chain_setting):
            raise ValidationError(load_text(['err_verify_deposit']))
    leanxmss_keystores = export_leanxmss_keystores(
        credentials, keystore_password, folder, timestamp, use_gpu, bls_written=not stopped)
    if pq_only and leanxmss_keystores is None:
        sys.exit(1)  # nothing was created, and the reason is printed already
    click.echo(load_text(['msg_creation_success']) + folder)
    if not config.non_interactive:
        click.pause(load_text(['msg_pause']))
