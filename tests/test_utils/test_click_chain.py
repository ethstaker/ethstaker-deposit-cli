import json
import os

import click
import pytest
from click.testing import CliRunner

from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.settings import HoodiSetting, MainnetSetting
from ethstaker_deposit.utils import config
from ethstaker_deposit.utils.click import (
    captive_prompt_callback,
    chain_arguments_decorator,
    first_sentence,
    jit_option,
)
from ethstaker_deposit.utils.validation import validate_deposit_amount


CHAIN_SOURCE_FILE = os.path.join(
    os.path.dirname(__file__),
    '..', '..', 'ethstaker_deposit', 'cli', 'generate_keys.py',
)


def make_chain_command():
    @click.command()
    @chain_arguments_decorator('generate_keys_arguments_decorator', CHAIN_SOURCE_FILE)
    @click.pass_context
    def command(ctx: click.Context, chain_setting, **kwargs) -> None:
        click.echo(chain_setting.NETWORK_NAME)

    return command


def make_amount_command():
    @click.command()
    @chain_arguments_decorator('generate_keys_arguments_decorator', CHAIN_SOURCE_FILE)
    @jit_option(default='32', param_decls='--amount', prompt=False)
    @click.pass_context
    def command(ctx: click.Context, chain_setting, amount, **kwargs) -> None:
        click.echo(str(amount))

    return command


def make_unconfigured_amount_command():
    @click.command()
    @jit_option(default='32', param_decls='--amount', prompt=False)
    @click.pass_context
    def command(ctx: click.Context, amount, **kwargs) -> None:
        click.echo(str(amount))

    return command


def test_named_chain_is_normalized_to_chain_setting() -> None:
    result = CliRunner().invoke(make_chain_command(), ['--chain', 'hoodi'])

    assert result.exit_code == 0
    assert result.output.strip() == 'hoodi'


@pytest.mark.parametrize('name, closest', [
    ('gnosis-mainnet', 'mainnet'),  # another network than either word names
    ('gnosis-chiado', 'gnosis'),  # a testnet name that is closest to the real network
    ('genesis', 'gnosis'),
    ('chicago', 'chiado'),
    ('mainet', 'mainnet'),
])
def test_chain_name_close_to_a_chain_is_refused(monkeypatch, name: str, closest: str) -> None:
    monkeypatch.setattr(config, 'non_interactive', True)
    result = CliRunner().invoke(make_chain_command(), ['--chain', name])

    assert result.exit_code != 0
    assert isinstance(result.exception, ValidationError)
    assert f'Did you mean {closest}?' in str(result.exception)


def test_chain_name_in_another_case_is_accepted() -> None:
    result = CliRunner().invoke(make_chain_command(), ['--chain', 'Gnosis'])

    assert result.exit_code == 0
    assert result.output.strip() == 'gnosis'


def test_default_chain_is_normalized_to_mainnet_setting(monkeypatch) -> None:
    monkeypatch.setattr(config, 'non_interactive', True)
    result = CliRunner().invoke(make_chain_command(), [], input='\n')

    assert result.exit_code == 0
    assert result.output.splitlines()[-1] == MainnetSetting.NETWORK_NAME


def test_custom_chain_takes_precedence_without_prompt() -> None:
    custom_chain = {
        'network_name': 'custom',
        'genesis_fork_version': '20000910',
        'exit_fork_version': '04017000',
        'genesis_validator_root': '212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f',
    }

    result = CliRunner().invoke(
        make_chain_command(),
        ['--chain', 'hoodi', '--devnet_chain_setting', json.dumps(custom_chain)],
    )

    assert result.exit_code == 0
    assert result.output.splitlines()[-1] == 'custom'
    assert 'Please choose' not in result.output


def test_chain_is_prompted_when_omitted(monkeypatch) -> None:
    monkeypatch.setattr(config, 'non_interactive', False)
    result = CliRunner().invoke(make_chain_command(), input='hoodi\n')

    assert result.exit_code == 0
    assert result.output.splitlines()[-1] == 'hoodi'


def test_invalid_custom_chain_fails_before_command_execution() -> None:
    result = CliRunner().invoke(make_chain_command(), ['--devnet_chain_setting', 'not-json'])

    assert result.exit_code != 0
    assert result.exception is not None
    assert isinstance(result.exception, Exception)


def test_named_chain_setting_matches_builtin_setting() -> None:
    result = CliRunner().invoke(make_chain_command(), ['--chain', 'hoodi'])

    assert result.exit_code == 0
    assert result.output.strip() == HoodiSetting.NETWORK_NAME


def test_amount_default_uses_named_chain_setting() -> None:
    result = CliRunner().invoke(make_amount_command(), ['--chain', 'hoodi'])

    assert result.exit_code == 0
    assert result.output.strip() == str(HoodiSetting.MIN_ACTIVATION_AMOUNT)


def test_amount_default_uses_custom_devnet_chain_setting() -> None:
    custom_chain = {
        'network_name': 'custom',
        'genesis_fork_version': '20000910',
        'exit_fork_version': '04017000',
        'genesis_validator_root': '212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f',
        'min_activation_amount': 1,
    }

    result = CliRunner().invoke(
        make_amount_command(),
        ['--devnet_chain_setting', json.dumps(custom_chain)],
    )

    assert result.exit_code == 0
    assert result.output.splitlines()[-1] == '1'


def make_validated_amount_command():
    @click.command()
    @chain_arguments_decorator('generate_keys_arguments_decorator', CHAIN_SOURCE_FILE)
    @jit_option(
        callback=captive_prompt_callback(validate_deposit_amount, lambda: 'Amount', prompt_marker='amount'),
        param_decls='--amount', prompt=False)
    @click.pass_context
    def command(ctx: click.Context, chain_setting, amount, **kwargs) -> None:
        click.echo(f'{chain_setting.NETWORK_NAME} {amount}')

    return command


LOW_MINIMUM_CHAIN = json.dumps({
    'network_name': 'custom',
    'genesis_fork_version': '20000910',
    'exit_fork_version': '04017000',
    'genesis_validator_root': '212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f',
    'multiplier': 32,
    'min_activation_amount': 1,
    'min_deposit_amount': 0.03125,
})


@pytest.mark.parametrize('chain', [['--chain', 'gnosis'], ['--devnet_chain_setting', LOW_MINIMUM_CHAIN]])
@pytest.mark.parametrize('amount, error', [
    ('0.5', None),  # below the minimum of mainnet
    ('100', 'The max deposit amount is'),  # below the maximum of mainnet
])
@pytest.mark.parametrize('amount_first', [True, False])
def test_amount_is_checked_against_the_chain_in_any_order(monkeypatch, chain: list[str], amount: str,
                                                          error: str | None, amount_first: bool) -> None:
    monkeypatch.setattr(config, 'non_interactive', True)
    options = ['--amount', amount]
    result = CliRunner().invoke(make_validated_amount_command(), options + chain if amount_first else chain + options)

    if error is None:
        assert result.exit_code == 0, result.exception
        assert result.output.split()[-1] == '500000000'
    else:
        assert isinstance(result.exception, ValidationError)
        assert error in str(result.exception)


def test_amount_waits_for_the_chain_prompt(monkeypatch) -> None:
    monkeypatch.setattr(config, 'non_interactive', False)
    # Asked for again once, as the maximum of Gnosis is 64
    result = CliRunner().invoke(make_validated_amount_command(), ['--amount', '100'], input='gnosis\n0.5\n')

    assert result.exit_code == 0, result.exception
    assert result.output.count('The max deposit amount is') == 1
    assert result.output.splitlines()[-1] == 'gnosis 500000000'


def test_amount_default_falls_back_to_mainnet_without_chain_setting() -> None:
    result = CliRunner().invoke(make_unconfigured_amount_command(), [])

    assert result.exit_code == 0
    assert result.output.strip() == str(MainnetSetting.MIN_ACTIVATION_AMOUNT)


def test_first_sentence_stops_at_the_first_sentence() -> None:
    assert first_sentence(
        'Generate a new random mnemonic. If you also want to create your validator keystore.'
    ) == 'Generate a new random mnemonic.'


def test_first_sentence_stops_at_a_cjk_full_stop() -> None:
    assert first_sentence('生成新的助记词。如果还需要密钥。') == '生成新的助记词。'


def test_first_sentence_keeps_text_without_a_sentence_end() -> None:
    assert first_sentence('Generate a new mnemonic and keys') == 'Generate a new mnemonic and keys'


def test_first_sentence_ignores_a_period_mid_word() -> None:
    assert first_sentence('Deposit at least 1.5 ETH to the validator') == 'Deposit at least 1.5 ETH to the validator'


def test_first_sentence_only_considers_the_first_paragraph() -> None:
    assert first_sentence('First paragraph\n\nSecond paragraph.') == 'First paragraph'


def test_first_sentence_collapses_whitespace() -> None:
    assert first_sentence('Generate a\n    new mnemonic\tand keys') == 'Generate a new mnemonic and keys'


def test_first_sentence_handles_empty_text() -> None:
    assert first_sentence('') == ''
