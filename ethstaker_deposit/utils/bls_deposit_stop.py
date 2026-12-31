'''
The Izar upgrade ends BLS deposits: ETH deposited with a BLS key after it does not reach a validator or builder. This
version stops creating them on the BLS_DEPOSIT_STOP_DATE of a chain, some weeks before the earliest Izar, as its users
may never get a newer version.
'''
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

import click

from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.settings import ALL_CHAINS, BaseChainSetting
from ethstaker_deposit.utils.click import jit_option
from ethstaker_deposit.utils.intl import load_text

RELEASES_URL = 'https://github.com/ethstaker/ethstaker-deposit-cli/releases'


def _today() -> date:
    return datetime.now(UTC).date()


def _stop_date_reached(chain_setting: BaseChainSetting) -> bool:
    return chain_setting.BLS_DEPOSIT_STOP_DATE is not None and _today() >= chain_setting.BLS_DEPOSIT_STOP_DATE


def bls_deposits_stopped(chain_setting: BaseChainSetting, create_late: bool) -> bool:
    return _stop_date_reached(chain_setting) and not create_late


def _message(key: str, chain_setting: BaseChainSetting) -> str:
    return load_text([key], func='bls_deposit_stop').format(
        chain=chain_setting.NETWORK_NAME, date=chain_setting.BLS_DEPOSIT_STOP_DATE, url=RELEASES_URL)


def explain_bls_deposit_stop(chain_setting: BaseChainSetting, create_late: bool, pq_only: bool = False) -> None:
    '''
    From the stop date, says what is left out, or warns when `create_late` leaves out nothing.
    '''
    if not _stop_date_reached(chain_setting):
        return
    if create_late:
        click.echo(_message('msg_late', chain_setting))
    else:
        click.echo(_message('msg_pq_only' if pq_only else 'msg_no_deposit', chain_setting))
        click.echo(_message('msg_reason', chain_setting))


def refuse_stopped_bls_deposit(ctx: click.Context, chain_setting: BaseChainSetting) -> None:
    '''
    For a command that only creates a deposit.
    '''
    create_late = ctx.params['unsafe_create_bls_deposit_late']
    if bls_deposits_stopped(chain_setting, create_late):
        raise ValidationError(_message('err_refused', chain_setting) + '\n' + _message('msg_reason', chain_setting))
    explain_bls_deposit_stop(chain_setting, create_late)


def only_for_bls_deposit(
        callback: Callable[[click.Context, Any, Any], Any]) -> Callable[[click.Context, Any, Any], Any]:
    '''
    Wraps the callback of an option that only a deposit uses: it is neither asked for nor required without one.
    '''
    def wrapped(ctx: click.Context, param: Any, value: Any) -> Any:
        chain_setting = (ctx.params.get('chain_setting') or ctx.params.get('devnet_chain_setting')
                         or ALL_CHAINS.get(ctx.params.get('chain', '')))
        if chain_setting is not None and bls_deposits_stopped(
                chain_setting, ctx.params['unsafe_create_bls_deposit_late']):
            return None
        return callback(ctx, param, value)
    return wrapped


# Eager, as the options above depend on it
late_bls_deposit_option = jit_option(
    default=False,
    help=lambda: load_text(['help'], func='bls_deposit_stop'),
    is_eager=True,
    is_flag=True,
    param_decls='--unsafe-create-bls-deposit-late',
)
