import click
import glob
import os
import platform
import re
import signal
import sys
import time
from multiprocessing import Pipe, Process
from typing import Any
from collections.abc import Callable, Iterable, Sequence

from eth_typing import HexAddress
from ethstaker_deposit.credentials import (
    CredentialList,
    format_duration,
    has_pq_seed_path,
    keys_differ_error,
    leanxmss_key_seconds,
    validate_leanxmss_leaves_chain,
)
from ethstaker_deposit.exceptions import KeysDifferError, KeystoreCheckError, ValidationError
from ethstaker_deposit.key_handling.key_derivation.pq_gpu import GpuError, gpu_name, leanxmss_key_gpu_seconds
from ethstaker_deposit.key_handling.key_derivation.pq_tree import leanxmss_available
from ethstaker_deposit.key_handling.keystore import LeanXmssKeystore
from ethstaker_deposit.signing_protection import require_genesis_validators_root, signing_protection_path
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
    GPU_TEST_TIMEOUT,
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
from ethstaker_deposit.utils.export_data import delete_unless_verified
from ethstaker_deposit.utils.file_handling import require_writable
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


def _limit_threads_or_use_gpu(ctx: click.Context, param: Any, value: Any) -> Any:
    '''
    Refuses --max_threads together with --use_gpu. The callback of both, and both are eager: whichever is processed last
    sees the other, before any question is asked.
    '''
    other = 'max_threads' if param.name == 'use_gpu' else 'use_gpu'
    if value and ctx.params.get(other):
        raise ValidationError(load_text(['err_max_threads_use_gpu'], func='generate_keys_arguments_decorator'))
    return value


def use_gpu_option(help: Callable[[], str]) -> Callable[[Any], Any]:
    return jit_option(
        callback=_limit_threads_or_use_gpu,
        default=False,
        help=help,
        is_eager=True,
        is_flag=True,
        param_decls='--use_gpu',
    )


max_threads_option = jit_option(
    # More threads than CPUs would only take more memory
    callback=lambda ctx, param, value: _limit_threads_or_use_gpu(
        ctx, param, value and min(value, os.cpu_count() or value)),
    default=None,
    help=lambda: load_text(['arg_max_threads', 'help'], func='generate_keys_arguments_decorator'),
    is_eager=True,
    param_decls='--max_threads',
    type=click.IntRange(min=1),
)


build_twice_option = jit_option(
    default=False,
    help=lambda: load_text(['arg_build_twice', 'help'], func='generate_keys_arguments_decorator'),
    is_flag=True,
    param_decls='--build_twice',
)

# Not translated
PARANOID_QUOTE = '''"Just that you're paranoid, doesn't mean that THEY are not out to get you"
                                                    (definitely not Joseph Heller)'''


def explain_build_twice(build_twice: bool) -> None:
    if build_twice:
        click.echo(f"\n{load_text(['msg_build_twice'])}\n{PARANOID_QUOTE}\n")


def confirm_build_twice(build_twice: bool) -> None:
    if build_twice:
        click.echo(load_text(['msg_same_keys']))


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
        use_gpu_option(lambda: load_text(['arg_use_gpu', 'help'], func='generate_keys_arguments_decorator')),
        max_threads_option,
        build_twice_option,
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


class GpuTestFailed(Exception):
    pass


def _time_gpu(sender: Any, timers: Sequence[Callable[[], float]]) -> None:
    '''
    The process of time_gpu. Sends its result, or the exception that stopped it.
    '''
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # on Ctrl-C, time_gpu kills this process
    result: tuple[str, list[float]] | Exception
    try:
        result = gpu_name(), [timer() for timer in timers]
    except Exception as e:
        result = e
    sender.send(result)


def time_gpu(*timers: Callable[[], float]) -> tuple[str, list[float]]:
    '''
    The name of the GPU, and the seconds each of `timers` gives for one key on it. Raises GpuError if there is none, and
    GpuTestFailed if its driver crashes or hangs: it runs in a process of its own. That also keeps the driver's threads,
    unsafe to fork from, out of this process.
    '''
    receiver, sender = Pipe(duplex=False)
    process = Process(target=_time_gpu, args=(sender, timers), daemon=True)
    process.start()
    sender.close()  # the process has its own: when that one closes, it has ended
    try:
        if receiver.poll(GPU_TEST_TIMEOUT):
            result = receiver.recv()
            if isinstance(result, Exception):
                raise result
            return result
    except (EOFError, OSError) as e:  # OSError: on Windows, an access violation or the pipe of an ended process
        raise GpuTestFailed('The GPU speed test crashed: this GPU or its driver cannot be used to build keys.') from e
    finally:
        process.kill()
        receiver.close()
    raise GpuTestFailed(f'The GPU speed test did not finish in {format_duration(GPU_TEST_TIMEOUT)}: this GPU is too '
                        'slow, or its driver hangs.')


def missing_nvidia_packages(root: str = '/') -> list[str]:
    '''
    The Ubuntu or Debian packages that --use_gpu needs and a server lacks when only the compute part of the NVIDIA
    driver was installed. Empty when nothing is missing, there is no such driver, or it does not come from a package.
    '''
    def installed(package: str) -> bool:
        info = os.path.join(root, 'var/lib/dpkg/info', package)
        return bool(glob.glob(f'{info}.list') or glob.glob(f'{info}:*.list'))

    try:
        with open(os.path.join(root, 'proc/driver/nvidia/version'), encoding='utf-8') as f:
            series = re.search(r' (\d+)\.\d', f.read())
    except OSError:  # not Linux, WSL2, or no NVIDIA driver is loaded
        return []
    needed: list[str] = []
    if series is not None:
        for variant in (series[1], f'{series[1]}-server'):
            if installed(f'libnvidia-compute-{variant}'):  # Ubuntu, whose libnvidia-gl does not depend on libvulkan1
                needed = [f'libnvidia-gl-{variant}', 'libvulkan1']
    if installed('nvidia-alternative'):  # Debian
        needed = ['nvidia-vulkan-icd']
    return [package for package in needed if not installed(package)]


def _gpu_driver_help() -> str:
    '''
    What this system needs for --use_gpu, when no GPU can be used.
    '''
    func = 'export_leanxmss_keystores'
    if 'microsoft' in platform.release().lower():
        return load_text(['msg_driver_wsl2'], func=func) + ' '
    packages = missing_nvidia_packages()
    if packages:
        return load_text(['msg_driver_nvidia'], func=func).format(packages=' '.join(packages)) + '\n'
    return load_text(['msg_driver_linux'], func=func) + ' ' if sys.platform == 'linux' else ''


def time_required_gpu(*timers: Callable[[], float]) -> tuple[str, list[float]]:
    '''
    time_gpu for --use_gpu: raises ValidationError, with what the user can do, when no GPU can be used.
    '''
    func = 'export_leanxmss_keystores'
    try:
        result = time_gpu(*timers)
    except GpuTestFailed as e:
        raise ValidationError(f'{e} Run the command without --use_gpu to build the keys on the CPU.') from e
    except GpuError as e:
        raise ValidationError(load_text(['err_no_gpu'], func=func).format(error=e) + '\n' + _gpu_driver_help()
                              + load_text(['msg_cpu_instead'], func=func)) from e
    packages = missing_nvidia_packages()
    if packages:  # another GPU was found, most likely a slow one inside the CPU
        click.echo('\n' + load_text(['msg_driver_nvidia'], func=func).format(packages=' '.join(packages)))
    return result


def leanxmss_unavailable() -> str | None:
    '''
    Says why this machine cannot build leanXMSS keys, or returns None when it can.
    '''
    if not leanxmss_available():
        return load_text(['msg_unavailable'], func='export_leanxmss_keystores')
    return None


def check_before_new_mnemonic(chain_setting: BaseChainSetting, unsafe_create_bls_deposit_late: bool,
                              devnet_leanxmss_leaves: int | None, use_gpu: bool, output_folder: str) -> None:
    '''
    Raises for what would otherwise stop the run only after a new mnemonic was written down and typed back.
    '''
    if not os.path.isdir(output_folder):  # it is created in its parent
        output_folder = os.path.dirname(output_folder)
    require_writable(output_folder)
    validate_leanxmss_leaves_chain(chain_setting, devnet_leanxmss_leaves)
    unavailable = leanxmss_unavailable()
    if unavailable is not None:
        if bls_deposits_stopped(chain_setting, unsafe_create_bls_deposit_late):  # nothing could be created
            raise ValidationError(unavailable.strip())
        return
    if not has_pq_seed_path(chain_setting.CHAIN_ID):
        return
    require_genesis_validators_root(chain_setting)
    if use_gpu and devnet_leanxmss_leaves is None:
        time_required_gpu()


def leanxmss_files(keystore_paths: Iterable[str]) -> list[str]:
    '''
    The files a run writes for the leanXMSS keystores at `keystore_paths`, those included.
    '''
    files = []
    for path in keystore_paths:
        protection = signing_protection_path(path)
        files += [path, LeanXmssKeystore.cache_path(path), LeanXmssKeystore.vrf_cache_path(path), protection,
                  protection + '.lock']
    return files


def export_leanxmss_keystores(credentials: CredentialList, password: str, folder: str,
                              timestamp: float, bls_written: bool = False,
                              run_files: Sequence[str] = ()) -> list[str] | None:
    '''
    Writes and checks the ERC-8519 leanXMSS keystores, last, as building full leanXMSS keys takes hours, or minutes
    each on a GPU. Returns their paths, or None when this machine or chain cannot have them.
    `bls_written` says the BLS keystores and deposit data are written already, which the user is told.
    `run_files` are the files this run has written so far: they are deleted, with the leanXMSS ones, if two builds of a
    key differ.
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
    gpu = None
    if credentials.credentials[0].use_gpu and credentials.credentials[0].devnet_leanxmss_leaves is None:
        name, [gpu_seconds] = time_required_gpu(leanxmss_key_gpu_seconds)
        gpu = name, gpu_seconds
    try:
        return _export_leanxmss_keystores(credentials, password, folder, timestamp, gpu)
    except KeystoreCheckError as e:
        raise ValidationError(f"{load_text(['err_verify_keystores'])}\n{e}") from e
    except (GpuError, KeysDifferError) as e:
        files = leanxmss_files(
            credential.keystore_path(folder, timestamp, pq=True) for credential in credentials.credentials)
        if isinstance(e, KeysDifferError):
            raise keys_differ_error([*run_files, *files]) from e
        # Not deleted: the GPU may only have been lost, after it built these well
        built = [path for path in files if os.path.exists(path)]
        if not built:
            raise
        raise ValidationError(
            f"{e}\n{load_text(['err_gpu_built_before'])}\n" + '\n'.join(built)) from e


def _echo_cpu_gpu_times(cpu_seconds: float, gpu_seconds: float, use_gpu: bool) -> None:
    '''
    Shows how long the keys take on the CPU and on the GPU, in a red frame that says how to switch when the
    one not used is clearly faster.
    '''
    times = f'CPU: {format_duration(cpu_seconds)}\nGPU: {format_duration(gpu_seconds)}'
    used, other = (gpu_seconds, cpu_seconds) if use_gpu else (cpu_seconds, gpu_seconds)
    if used > other * CLEARLY_SLOWER:
        frame = '!' * 72
        advice = '\n'.join(load_text([key], func='export_leanxmss_keystores')
                           for key in ('msg_cpu_faster' if use_gpu else 'msg_gpu_faster', 'msg_before_switch'))
        click.secho(f'\n{frame}\n{times}\n\n{advice}\n{frame}\n', fg='red', bold=True)
    else:
        click.echo(f'\n{times}\n')


def idle_gpu_seconds() -> float | None:
    '''
    The seconds one key takes on this machine's GPU, or None when it has none that works: a build on the CPU does not
    fail because of a GPU.
    '''
    try:
        return time_gpu(leanxmss_key_gpu_seconds)[1][0]
    except GpuTestFailed as e:
        click.echo(f'\nWARNING: {e} The keys are built on the CPU.')
    except Exception:  # noqa: S110
        pass
    return None


def _export_leanxmss_keystores(credentials: CredentialList, password: str, folder: str, timestamp: float,
                               gpu: tuple[str, float] | None) -> list[str]:
    num_keys = len(credentials.credentials)
    num_builds = num_keys * (2 if credentials.credentials[0].build_twice else 1)
    max_threads = credentials.credentials[0].max_threads
    leanxmss_seconds = None
    if gpu is not None:
        device, leanxmss_seconds = gpu
        gpu_seconds = leanxmss_seconds * num_builds
        click.echo(load_text(['msg_gpu_keygen'], func='export_leanxmss_keystores').format(
            device=device, num_keys=num_keys, time=format_duration(gpu_seconds), gb=f'{GB_PER_LEANXMSS_KEY_GPU:g}'))
        if leanxmss_seconds >= SLOW_GPU_KEY_SECONDS:
            _echo_cpu_gpu_times(leanxmss_key_seconds() * num_builds, gpu_seconds, use_gpu=True)
    elif credentials.credentials[0].devnet_leanxmss_leaves is None:
        # Measured on this machine, before the warning, so that it gives this machine's time
        leanxmss_seconds = leanxmss_key_seconds(max_threads)
        cpu_seconds = leanxmss_seconds * num_builds
        click.echo(load_text(['msg_full_keygen'], func='export_leanxmss_keystores').format(
            num_keys=num_keys, time=format_duration(cpu_seconds), gb=f'{GB_PER_LEANXMSS_KEY:g}'))
        idle_seconds = idle_gpu_seconds()
        if idle_seconds is not None:
            _echo_cpu_gpu_times(cpu_seconds, idle_seconds * num_builds, use_gpu=False)
    else:
        click.echo(load_text(['msg_devnet_keygen'], func='export_leanxmss_keystores'))
    return credentials.export_keystores(password=password, folder=folder, timestamp=timestamp, pq=True,
                                        leanxmss_seconds=leanxmss_seconds)


@click.command()
@click.pass_context
def generate_keys(ctx: click.Context, validator_start_index: int,
                  num_validators: int, folder: str, chain_setting: BaseChainSetting, keystore_password: str,
                  withdrawal_address: HexAddress, compounding: bool, amount: float, pbkdf2: bool,
                  devnet_leanxmss_leaves: int | None, use_gpu: bool, max_threads: int | None,
                  build_twice: bool,
                  unsafe_create_bls_deposit_late: bool, **kwargs: Any) -> None:
    mnemonic = ctx.obj['mnemonic']
    mnemonic_password = ctx.obj['mnemonic_password']

    stopped = bls_deposits_stopped(chain_setting, unsafe_create_bls_deposit_late)
    pq_only = stopped and ctx.obj.get('new_mnemonic', False)

    if stopped or not compounding:
        amount = round(chain_setting.MIN_ACTIVATION_AMOUNT * ETH2GWEI)  # a devnet setting can have a float
    amounts = [amount] * num_validators
    folder = os.path.join(folder, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    create_output_directory(folder)

    amounts = [amount * chain_setting.MULTIPLIER for amount in amounts]

    clear_terminal()
    click.echo(RHINO_0)
    explain_bls_deposit_stop(chain_setting, unsafe_create_bls_deposit_late, pq_only)
    explain_build_twice(build_twice)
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
        max_threads=max_threads,
        use_gpu=use_gpu,
        build_twice=build_twice,
    )

    timestamp = time.time()
    run_files: list[str] = []

    if not pq_only:
        keystore_filefolders = credentials.export_keystores(
            password=keystore_password, folder=folder, timestamp=timestamp)
        deposits_file = None if stopped else credentials.export_deposit_data_json(
            folder=folder, timestamp=timestamp)
        with delete_unless_verified(deposits_file):
            if not credentials.verify_keystores(keystore_filefolders=keystore_filefolders, password=keystore_password):
                raise ValidationError(load_text(['err_verify_keystores']))
            if deposits_file is not None and not verify_deposit_data_json(
                    deposits_file, credentials.credentials, chain_setting):
                raise ValidationError(load_text(['err_verify_deposit']))
        run_files = [*keystore_filefolders, *([] if deposits_file is None else [deposits_file])]
    leanxmss_keystores = export_leanxmss_keystores(
        credentials, keystore_password, folder, timestamp, bls_written=not stopped, run_files=run_files)
    if pq_only and leanxmss_keystores is None:
        sys.exit(1)  # nothing was created, and the reason is printed already
    confirm_build_twice(build_twice)
    click.echo(load_text(['msg_creation_success']) + folder)
    if not config.non_interactive:
        click.pause(load_text(['msg_pause']))
