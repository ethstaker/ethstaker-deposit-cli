import contextlib
import click
import signal
import socket
import sys
from multiprocessing import freeze_support
from typing import Any

from ethstaker_deposit.cli.builder import builder
from ethstaker_deposit.cli.existing_mnemonic import existing_mnemonic
from ethstaker_deposit.cli.exit_transaction_keystore import exit_transaction_keystore
from ethstaker_deposit.cli.exit_transaction_mnemonic import exit_transaction_mnemonic
from ethstaker_deposit.cli.generate_bls_to_execution_change import generate_bls_to_execution_change
from ethstaker_deposit.cli.generate_bls_to_execution_change_keystore import generate_bls_to_execution_change_keystore
from ethstaker_deposit.cli.new_mnemonic import new_mnemonic
from ethstaker_deposit.cli.generate_mnemonic import generate_mnemonic
from ethstaker_deposit.cli.partial_deposit import partial_deposit
from ethstaker_deposit.cli.pq_registration import pq_registration
from ethstaker_deposit.cli.test_keystore import test_keystore
from ethstaker_deposit.exceptions import MultiLanguageError, ValidationError
from ethstaker_deposit.utils.click import (
    captive_prompt_callback,
    choice_prompt_func,
    first_sentence,
    jit_option,
    deactivate_prompts_callback
)
from ethstaker_deposit.utils import config
from ethstaker_deposit.utils.constants import INTL_LANG_OPTIONS
from ethstaker_deposit.utils.intl import (
    get_first_options,
    fuzzy_reverse_dict_lookup,
    load_text,
)
from ethstaker_deposit.settings import (
    DEPOSIT_CLI_VERSION,
)


def check_connectivity() -> None:
    '''
    Checks if there is an internet connection and warns the user if so.
    '''
    if '--help' in sys.argv:
        return None
    try:
        socket.setdefaulttimeout(2)
        socket.getaddrinfo('icann.org', 80)
        click.pause(load_text(['connectivity_warning']))
    except OSError:
        return None


# Define commands available to the user and their order
commands = [
    new_mnemonic,
    generate_mnemonic,
    existing_mnemonic,
    generate_bls_to_execution_change,
    generate_bls_to_execution_change_keystore,
    exit_transaction_keystore,
    exit_transaction_mnemonic,
    partial_deposit,
    test_keystore,
    builder,
    pq_registration,
]


class SortedGroup(click.Group):

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        # --help is processed before --language, and exits: set the language of the command list first
        language = self.make_parser(ctx).parse_args(args=list(args))[0].get('language')
        if language is not None:
            with contextlib.suppress(ValidationError):  # refused later, when --language is processed
                config.language = fuzzy_reverse_dict_lookup(language, INTL_LANG_OPTIONS)
        return super().parse_args(ctx, args)

    def list_commands(self, ctx: click.Context) -> list[str]:
        return [x.name for x in commands if x.name is not None]

    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        # click truncates each description to fit beside the longest command name, which leaves
        # about 31 characters here. Wrap the first sentence instead of cutting it off.
        rows = []
        for name in self.list_commands(ctx):
            command = self.get_command(ctx, name)
            if command is None or command.hidden:
                continue
            rows.append((name, command.short_help or first_sentence(command.help or '')))

        if rows:
            with formatter.section('Commands'):
                formatter.write_dl(rows)


# Every option, of the commands too, can be typed with hyphens as well: `--use-gpu` is `--use_gpu`. Help shows underscores
@click.group(cls=SortedGroup, context_settings={'token_normalize_func': lambda name: name.replace('-', '_')})
@click.pass_context
@jit_option(
    '--language',
    callback=captive_prompt_callback(
        lambda language, _: fuzzy_reverse_dict_lookup(language, INTL_LANG_OPTIONS),
        choice_prompt_func(lambda: 'Please choose your language', get_first_options(INTL_LANG_OPTIONS)),
        default='English',
    ),
    default='English',
    help='The language you wish to use the CLI in.',
    prompt=choice_prompt_func(lambda: 'Please choose your language', get_first_options(INTL_LANG_OPTIONS))(),
    type=str,
)
@click.option(
    '--non_interactive',
    callback=deactivate_prompts_callback(["language"]),
    default=False,
    is_eager=True,
    is_flag=True,
    help=(
        'Disables interactive prompts. Warning: With this flag, there will be no confirmation step(s) to verify the '
        'input value(s). This will also ignore the connectivity check. Please use it carefully.'
    ),
    hidden=False,
)
@click.option(
    '--ignore_connectivity',
    default=False,
    is_flag=True,
    help=(
        'Disables internet connectivity check. Warning: It is strongly recommended not to use this tool with internet '
        'access. Ignoring this check can further the risk of theft and compromise of your generated key material.'
    ),
    hidden=False,
)
@click.version_option(version=DEPOSIT_CLI_VERSION)
def cli(ctx: click.Context, language: str, non_interactive: bool, ignore_connectivity: bool) -> None:
    config.language = language
    config.non_interactive = non_interactive  # Remove interactive commands
    if not ignore_connectivity and not non_interactive:
        check_connectivity()


for command in commands:
    cli.add_command(command)


def _terminate(signum: int, frame: Any) -> None:
    signal.signal(signum, signal.SIG_IGN)  # a repeat would interrupt the cleanup
    sys.exit(128 + signum)


def run() -> None:
    freeze_support()  # Needed when running under Windows in a frozen bundle
    # Without a handler, SIGTERM would leave a leanXMSS key build running for hours, and `docker stop` would do nothing
    signal.signal(signal.SIGTERM, _terminate)

    try:
        cli()
    except (MultiLanguageError, ValueError, ValidationError) as e:
        click.echo(f"\nError: {e}\n", err=True)
        sys.exit(1)
    finally:
        # A terminal's Ctrl+C also reaches the PyInstaller bootloader, which forwards it again: a repeat during
        # shutdown, when Python has restored the default action, would kill the process instead of exiting 1
        signal.signal(signal.SIGINT, signal.SIG_IGN)


if __name__ == '__main__':
    run()
