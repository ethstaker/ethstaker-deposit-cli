import click
import re
from typing import Any
from collections.abc import Callable, Sequence

from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.settings import (
    ALL_CHAIN_KEYS,
    MAINNET,
    MainnetSetting,
    BaseChainSetting,
    get_chain_setting,
)
from ethstaker_deposit.utils import config
# To work around an issue with disabling language prompt and CLIRunner() isolation
from ethstaker_deposit.utils.constants import CONTEXT_REQUIRING_PROMPTS, INTL_LANG_OPTIONS
from ethstaker_deposit.utils.intl import (
    closest_match,
    get_first_options,
    load_text,
)
from ethstaker_deposit.utils.validation import validate_devnet_chain_setting


def _value_of(f: Callable[[], Any] | Any) -> Any:
    '''
    If the input, f, is a function, return f(), else return f.
    '''
    return (f() if callable(f) else f)


def first_sentence(text: str) -> str:
    '''
    Returns the first sentence of a help string, collapsed onto a single line.
    '''
    paragraph = text.split('\n\n')[0]
    collapsed = ' '.join(paragraph.split())
    match = re.search(r'\.(?=\s|$)', collapsed)
    return collapsed[:match.end()] if match else collapsed


class JITOption(click.Option):
    '''
    A click.Option, except certain values are recomputed before they are used.
    '''
    def __init__(
        self,
        param_decls: str | Sequence[str],
        default: Callable[[], Any] | None | Any = None,
        help: Callable[[], str] | str | None = None,
        prompt: Callable[[], str] | str | None = None,
        **kwargs: Any,
    ):

        self.callable_default = default
        self.callable_help = help
        self.callable_prompt = prompt

        # `click.Option.Argument.param_decls` takes a list of flags or argument names.
        if isinstance(param_decls, str):
            param_decls = [_value_of(param_decls)]

        super().__init__(
            param_decls=param_decls,
            default=_value_of(default),
            help=_value_of(help),
            prompt=_value_of(prompt),
            **kwargs,
        )

    def prompt_for_value(self, ctx: click.Context) -> Any:
        self.prompt = _value_of(self.callable_prompt)
        return super().prompt_for_value(ctx)

    def get_help_record(self, ctx: click.Context) -> tuple[str, str] | None:
        self.help = _value_of(self.callable_help)
        return super().get_help_record(ctx)

    def get_default(self, ctx: click.Context, call: bool = True) -> Any:
        self.default = _value_of(self.callable_default)
        if self.name == "amount":
            chain_setting = ctx.params.get('chain_setting') or MainnetSetting
            self.default = chain_setting.MIN_ACTIVATION_AMOUNT
        return super().get_default(ctx, call)


def jit_option(*args: Any, **kwargs: Any) -> Callable[[Any], Any]:
    """Attaches a :class:`JITOption` to the command.  This is
    :func:`click.option` with ``cls`` fixed to :class:`JITOption`; all arguments
    are forwarded unchanged.

    :param param_decls: the parameter declarations, either as positional
                        arguments or as a ``str``/sequence of ``str`` passed by
                        keyword.
    """

    param_decls = kwargs.pop('param_decls', ())
    if isinstance(param_decls, str):
        param_decls = (param_decls,)

    return click.option(*args, *param_decls, cls=JITOption, **kwargs)


def chain_arguments_decorator_list(
    func: str = 'generate_keys_arguments_decorator', file_path: str = '',
        chain_text_key: str = 'chain') -> list[Callable[[Any], Any]]:
    chain_prompt_callback = captive_prompt_callback(
        lambda value, _: get_chain_setting(closest_match(value, ALL_CHAIN_KEYS)),
        choice_prompt_func(
            lambda: load_text(['dynamic', chain_text_key, 'prompt'], file_path=file_path, func=func),
            ALL_CHAIN_KEYS,
        ),
        prompt_if=prompt_if_other_is_none('devnet_chain_setting'),
        default=MAINNET,
    )

    def resolve_chain(ctx: click.Context, param: Any, value: str | BaseChainSetting) -> BaseChainSetting:
        # Click may pass the typed default directly instead of a chain name.
        named_chain = value if isinstance(value, BaseChainSetting) else chain_prompt_callback(ctx, param, value)
        return ctx.params.get('devnet_chain_setting') or named_chain

    return [
        jit_option(
            callback=validate_devnet_chain_setting,
            default=None,
            help=lambda: load_text(['dynamic', 'arg_devnet_chain_setting', 'help'], file_path=file_path, func=func),
            param_decls='--devnet_chain_setting',
            is_eager=True,
        ),
        jit_option(
            callback=resolve_chain,
            default=MAINNET,
            help=lambda: load_text(['dynamic', chain_text_key, 'help'], file_path=file_path, func=func),
            param_decls=['chain_setting', '--chain'],
            prompt=False,
        ),
    ]


def chain_arguments_decorator(
        func: str = 'generate_keys_arguments_decorator', file_path: str = '',
        chain_text_key: str = 'chain') -> Callable[[Any], Any]:
    '''
    Adds the options used to select a chain and normalizes them to one setting.

    A custom devnet setting is eager so it is available while the named-chain
    option decides whether it needs to prompt. The named-chain callback also
    resolves its value, leaving command functions with one chain_setting.
    '''
    def decorator(function: Callable[..., Any]) -> Callable[..., Any]:
        for option_decorator in reversed(chain_arguments_decorator_list(func, file_path, chain_text_key)):
            function = option_decorator(function)
        return function
    return decorator


def prompt_if_none(ctx: click.Context, param: Any, user_input: str) -> bool:
    '''
    Returns true if the param prompt is none. To be used with the prompt_if argument from captive_prompt_callback.
    '''

    return param.prompt is None


def prompt_if_other_is_none(other: str) -> Callable[[click.Context, Any, str], bool]:
    '''
    Returns true if the other param is none. To be used with the prompt_if argument from captive_prompt_callback.
    '''

    def callback(ctx: click.Context, param: Any, user_input: str) -> bool:
        return ctx.params.get(other, None) is None

    return callback


def prompt_if_no_chain_id(ctx: click.Context, param: Any, user_input: str) -> bool:
    '''
    Returns true if the selected chain has no built-in chain id. To be used with the prompt_if argument from
    captive_prompt_callback, after the chain options.
    '''
    chain_setting = (ctx.params.get('devnet_chain_setting') or ctx.params.get('chain_setting')
                     or get_chain_setting(ctx.params.get('chain', MAINNET)))
    return chain_setting.CHAIN_ID is None


def prompt_if_other_exists(other: str) -> Callable[[click.Context, Any, str], bool]:
    '''
    Returns true if the other param exists. To be used with the prompt_if argument from captive_prompt_callback.
    '''

    def callback(ctx: click.Context, param: Any, user_input: str) -> bool:
        return ctx.params.get(other, None) is not None

    return callback


def prompt_if_other_value(other: str, value: Any) -> Callable[[click.Context, Any, str], bool]:
    '''
    Returns true if the other param's value equal the passed value. To be used with the prompt_if argument
    from captive_prompt_callback.
    '''

    def callback(ctx: click.Context, param: Any, user_input: str) -> bool:
        return ctx.params.get(other, None) == value

    return callback


def regular_withdrawal_alias(ctx: click.Context, param: Any, value: Any) -> Any:
    '''
    Hidden backwards-compatibility alias for --regular_withdrawal.
    '''
    if value is False:
        ctx.params['compounding'] = False
    return value


def process_with_optional_context(ctx: click.Context, processing_func: Callable[..., Any],
                                user_input: str, prompt_marker: str) -> Any:
    '''
    Processes the user's input with the optional context if the prompt requires it.
    '''
    if prompt_marker in CONTEXT_REQUIRING_PROMPTS:
        return processing_func(user_input, params=ctx.params)
    return processing_func(user_input, {})


def captive_prompt_callback(
    processing_func: Callable[[str, dict[str, Any]], Any],
    prompt: Callable[[], str],
    confirmation_prompt: Callable[[], str] | None = None,
    confirmation_mismatch_msg: Callable[[], str] = lambda: '',
    hide_input: bool = False,
    default: Callable[[], str | None] | str | None = None,
    prompt_if: Callable[[click.Context, Any, str], bool] | None = None,
    prompt_marker: str = '',
) -> Callable[[click.Context, str, str], Any]:
    '''
    Traps the user in a prompt until the value chosen is acceptable
    as defined by `processing_func` not returning a ValidationError
    :param processing_func: A function to process the user's input that possibly raises a ValidationError
    :param prompt: the text to prompt the user with, should their input raise an error when passed to processing_func()
    :param confirmation_prompt: the optional prompt for confirming user input (the user must repeat their input)
    :param confirmation_mismatch_msg: the message displayed to the user should their input and confirmation not match
    :param hide_input: bool, hides the input as the user types
    :param default: the optional callable that returns a str or a str to be used as the default value if nothing is
    entered by the user
    :param prompt_if: the optional callable, prompt if the source of the parameter is from the default value and this
    call returns true
    :param prompt_marker: the optional marker to indicate the type of prompt, for example "amount"
    '''
    def callback(ctx: click.Context, param: Any, user_input: str) -> Any:
        # the callback is called twice, once for the option prompt and once to verify the input
        # To avoid showing confirmation prompt twice, we introduce a flag to prompt inside
        # the callback
        # See https://github.com/pallets/click/discussions/2673
        default_value = _value_of(default) if default is not None else param.default
        if (not config.non_interactive
                and prompt_if is not None
                and ctx.get_parameter_source(param.name) == click.ParameterSource.DEFAULT
                and prompt_if(ctx, param, user_input)):
            user_input = click.prompt(prompt(), hide_input=hide_input, default=default_value)
        if config.non_interactive:
            return process_with_optional_context(ctx, processing_func, user_input, prompt_marker)
        while True:
            try:
                processed_input = process_with_optional_context(ctx, processing_func, user_input,
                                                                prompt_marker)
                # Logic for confirming user input:
                if confirmation_prompt is not None and processed_input not in ('', None):
                    confirmation_input = click.prompt(confirmation_prompt(), hide_input=hide_input)
                    processed_value = process_with_optional_context(ctx, processing_func, confirmation_input,
                                                                    prompt_marker)
                    if processed_value != processed_input:
                        raise ValidationError(confirmation_mismatch_msg())
                return processed_input
            except ValidationError as e:
                click.echo('\n[Error] ' + str(e))
                user_input = click.prompt(prompt(), hide_input=hide_input, default=_value_of(default))
    return callback


def choice_prompt_func(prompt_func: Callable[[], str],
                       choices: Sequence[str],
                       add_colon: bool = True) -> Callable[[], str]:
    '''
    Formats the prompt and choices in a printable manner.
    '''
    # A join with unconditional embedded LTR can add non-printing characters on some Terminals
    # Iterate over choices instead and use LTR embedding if the string has RTL embedding
    output = '['
    for i in range(len(choices)):
        output = output + choices[i]
        if i < len(choices) - 1:
            if '\u202b' in choices[i]:
                output = output + '\u202a \u202c, '
            else:
                output = output + ', '
    output = output + ']'
    return lambda: f'{prompt_func()} {output}{": " if add_colon else ""}'


def deactivate_prompts_callback(param_names: list[str]) -> Callable[[click.Context, str, str], Any]:
    def callback(ctx: click.Context, param: Any, value: str) -> Any:
        if ctx.resilient_parsing:
            return value
        config.non_interactive = bool(value)
        if value:
            for p in ctx.command.params:
                if isinstance(p, click.Option) and p.name in param_names and p.prompt is not None:
                    p.prompt = None
        else:  # CLIRunner() is not as isolated as it should be. Restore the language prompt during tests
            for p in ctx.command.params:
                if isinstance(p, click.Option) and p.prompt is None:
                    if p.name == 'language':
                        p.prompt = choice_prompt_func(lambda: 'Please choose your language',
                                                      get_first_options(INTL_LANG_OPTIONS))()
        return value
    return callback
