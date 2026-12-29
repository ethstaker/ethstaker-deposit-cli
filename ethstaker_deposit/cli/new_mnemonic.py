import click
import pyperclip
from typing import (
    Any,
)

from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.key_handling.key_derivation.mnemonic import (
    get_mnemonic,
    reconstruct_mnemonic,
)
from ethstaker_deposit.utils.bls_deposit_stop import bls_deposits_stopped
from ethstaker_deposit.utils.click import (
    JITCommand,
    captive_prompt_callback,
    choice_prompt_func,
    jit_option,
)
from ethstaker_deposit.utils.constants import (
    MNEMONIC_LANG_OPTIONS,
    WORD_LISTS_PATH,
)
from ethstaker_deposit.utils.intl import (
    fuzzy_reverse_dict_lookup,
    load_text,
    get_first_options,
)
from ethstaker_deposit.utils.terminal import clear_terminal

from .generate_keys import (
    generate_keys,
    generate_keys_arguments_decorator,
    leanxmss_unavailable,
)

languages = get_first_options(MNEMONIC_LANG_OPTIONS)


def present_new_mnemonic(mnemonic_language: str, presentation: str | None = None) -> str:
    '''
    Generates a new mnemonic in `mnemonic_language`, shows it under `presentation`, by default new-mnemonic's, until
    it is typed back, then clears the clipboard.
    '''
    if presentation is None:
        presentation = load_text(['msg_mnemonic_presentation'], func='new_mnemonic')
    mnemonic = get_mnemonic(language=mnemonic_language, words_path=WORD_LISTS_PATH)
    test_mnemonic = ''
    while mnemonic != reconstruct_mnemonic(test_mnemonic, WORD_LISTS_PATH, mnemonic_language):
        clear_terminal()
        click.echo(
            presentation
            + '\n\n********************\n'
            + load_text(['msg_mnemonic_clipboard_warning'], func='new_mnemonic')
            + '\n********************'
        )
        click.echo(f'\n\n{mnemonic}\n\n')
        click.pause(load_text(['msg_press_any_key'], func='new_mnemonic'))

        clear_terminal()
        test_mnemonic = click.prompt(
            load_text(['msg_mnemonic_retype_prompt'], func='new_mnemonic')
            + '\n\n********************\n'
            + load_text(['msg_mnemonic_clipboard_warning'], func='new_mnemonic')
            + '\n********************\n\n'
        )
    clear_terminal()
    # Clear clipboard
    try:  # Failing this on headless Linux is expected
        click.pause(load_text(['msg_confirm_clipboard_clearing'], func='new_mnemonic'))
        pyperclip.copy(' ')
    except Exception:  # noqa: S110
        pass
    return mnemonic


@click.command(
    cls=JITCommand,
    help=lambda: load_text(['arg_new_mnemonic', 'help'], func='new_mnemonic'),
)
@click.pass_context
@jit_option(
    callback=captive_prompt_callback(
        lambda mnemonic_language, _: fuzzy_reverse_dict_lookup(mnemonic_language, MNEMONIC_LANG_OPTIONS),
        choice_prompt_func(lambda: load_text(['arg_mnemonic_language', 'prompt'], func='new_mnemonic'), languages),
        default=lambda: load_text(['arg_mnemonic_language', 'default'], func='new_mnemonic'),
    ),
    default=lambda: load_text(['arg_mnemonic_language', 'default'], func='new_mnemonic'),
    help=lambda: load_text(['arg_mnemonic_language', 'help'], func='new_mnemonic'),
    param_decls='--mnemonic_language',
    prompt=choice_prompt_func(lambda: load_text(['arg_mnemonic_language', 'prompt'], func='new_mnemonic'), languages),
)
@generate_keys_arguments_decorator
def new_mnemonic(ctx: click.Context, mnemonic_language: str, **kwargs: Any) -> None:
    if bls_deposits_stopped(kwargs['chain_setting'], kwargs['unsafe_create_bls_deposit_late']):
        unavailable = leanxmss_unavailable()
        if unavailable is not None:  # nothing could be created from the new mnemonic
            raise ValidationError(unavailable.strip())
    mnemonic = present_new_mnemonic(mnemonic_language)
    # Do NOT use mnemonic_password.
    ctx.obj = {'mnemonic': mnemonic, 'mnemonic_password': '', 'new_mnemonic': True}
    ctx.params['validator_start_index'] = 0
    ctx.forward(generate_keys)
