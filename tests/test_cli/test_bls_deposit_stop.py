from datetime import date
import errno
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from ethstaker_deposit.cli import generate_keys
from ethstaker_deposit.deposit import cli
from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.key_handling.keystore import Pbkdf2Keystore
from ethstaker_deposit.settings import ALL_CHAINS, HOODI, MAINNET
from ethstaker_deposit.utils import bls_deposit_stop

STOP_DATE = date(2027, 1, 1)  # today in the tests, see conftest.py
PASSWORD = 'MyPasswordIs'
ADDRESS = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
MNEMONIC = 'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about'
LATE = '--unsafe-create-bls-deposit-late'
NO_ROOT = json.dumps({
    'network_name': 'devnet', 'genesis_fork_version': '20000910', 'exit_fork_version': '40000910', 'chain_id': 31337})


@pytest.fixture
def hoodi_stopped(monkeypatch) -> None:
    # Not mainnet, which refuses the pruned leanXMSS keys of the tests
    monkeypatch.setitem(ALL_CHAINS, HOODI, ALL_CHAINS[HOODI]._replace(BLS_DEPOSIT_STOP_DATE=STOP_DATE))


def _invoke(command: str, folder: Path, *args: str, inputs: list[str] | None = None, chain: str = 'hoodi'):
    top = ['--language', 'english', '--ignore_connectivity'] + (['--non_interactive'] if inputs is None else [])
    count = '--num_builders' if command == 'builder' else '--num_validators'
    return CliRunner().invoke(cli, [
        *top, command, '--folder', str(folder), '--chain', chain, count, '1', '--keystore_password', PASSWORD, *args,
    ], input=None if inputs is None else '\n'.join(inputs))


def _kinds(folder: Path) -> tuple[int, int, int]:
    names = [path.name for path in folder.rglob('*.json')]
    return (sum(name.startswith('keystore-m_12381') for name in names),
            sum(name.startswith('keystore-m_5326') for name in names),
            sum('deposit_data' in name for name in names))


def _mock_mnemonic(monkeypatch) -> None:
    for module in ('new_mnemonic', 'builder'):
        monkeypatch.setattr(f'ethstaker_deposit.cli.{module}.get_mnemonic', lambda **kwargs: MNEMONIC)


def test_only_mainnet_has_a_stop_date() -> None:
    assert [name for name, setting in ALL_CHAINS.items() if setting.BLS_DEPOSIT_STOP_DATE] == [MAINNET]


@pytest.mark.parametrize('today, create_late, stopped', [
    (date(2027, 1, 6), False, False),
    (date(2027, 1, 7), False, True),
    (date(2028, 1, 1), False, True),
    (date(2028, 1, 1), True, False),
])
def test_stop_date(monkeypatch, today: date, create_late: bool, stopped: bool) -> None:
    monkeypatch.setattr(bls_deposit_stop, '_today', lambda: today)
    assert bls_deposit_stop.bls_deposits_stopped(ALL_CHAINS[MAINNET], create_late) == stopped
    assert not bls_deposit_stop.bls_deposits_stopped(ALL_CHAINS[HOODI], create_late)


@pytest.mark.parametrize('command', ['new-mnemonic', 'builder'])
def test_new_mnemonic_only_gets_leanxmss_keystores(tmp_path, monkeypatch, hoodi_stopped, command: str) -> None:
    _mock_mnemonic(monkeypatch)
    language = ['--mnemonic_language', 'english']
    # The password again, for builder no existing mnemonic, then the mnemonic: no withdrawal address or amount
    inputs = [PASSWORD, '', MNEMONIC, '', ''] if command == 'new-mnemonic' else ['no', PASSWORD, '', MNEMONIC, '', '']
    result = _invoke(command, tmp_path, *language, inputs=inputs)
    assert result.exit_code == 0, result.output
    assert _kinds(tmp_path) == (0, 1, 0)
    assert 'Only leanXMSS keystores are created for hoodi' in result.output
    assert 'on 2027-01-01' in result.output
    assert 'withdrawal address' not in result.output and 'amount' not in result.output
    assert LATE not in result.output


@pytest.mark.parametrize('command, args', [
    ('existing-mnemonic', []),
    ('existing-mnemonic', ['--withdrawal_address', ADDRESS, '--compounding', '--amount', '40']),
    ('builder', []),
])
def test_existing_mnemonic_gets_keystores_only(tmp_path, hoodi_stopped, command: str, args: list[str]) -> None:
    # Not interactive: the withdrawal address is not required either
    result = _invoke(command, tmp_path, '--mnemonic', MNEMONIC, *args)
    assert result.exit_code == 0, result.output
    assert _kinds(tmp_path) == (1, 1, 0)
    assert 'Only keystores are created for hoodi, no deposit data file' in result.output
    assert 'deposit data are already written' not in result.output


@pytest.mark.parametrize('command', ['existing-mnemonic', 'builder'])
@pytest.mark.parametrize('late', [True, False])
def test_deposit_is_created_late_or_before_the_stop_date(tmp_path, monkeypatch, command: str, late: bool) -> None:
    if late:
        monkeypatch.setitem(ALL_CHAINS, HOODI, ALL_CHAINS[HOODI]._replace(BLS_DEPOSIT_STOP_DATE=STOP_DATE))
    result = _invoke(command, tmp_path, '--mnemonic', MNEMONIC, '--withdrawal_address', ADDRESS,
                     *([LATE] if late else []))
    assert result.exit_code == 0, result.output
    assert _kinds(tmp_path) == (1, 1, 1)
    assert ('WARNING: You are creating a BLS deposit for hoodi after 2027-01-01' in result.output) == late


def test_new_mnemonic_creates_a_deposit_late(tmp_path, monkeypatch, hoodi_stopped) -> None:
    _mock_mnemonic(monkeypatch)
    result = _invoke('new-mnemonic', tmp_path, '--mnemonic_language', 'english', LATE,
                     inputs=[PASSWORD, ADDRESS, ADDRESS, 'yes', '32', '', MNEMONIC, '', ''])
    assert result.exit_code == 0, result.output
    assert _kinds(tmp_path) == (1, 1, 1)


@pytest.mark.parametrize('command', ['new-mnemonic', 'builder'])
def test_no_mnemonic_is_shown_when_nothing_can_be_created(tmp_path, monkeypatch, hoodi_stopped, command: str) -> None:
    _mock_mnemonic(monkeypatch)
    monkeypatch.setattr('ethstaker_deposit.cli.generate_keys.leanxmss_available', lambda: False)
    inputs = [PASSWORD] if command == 'new-mnemonic' else ['no', PASSWORD]
    result = _invoke(command, tmp_path, '--mnemonic_language', 'english', inputs=[*inputs, '', ''])
    assert result.exit_code == 1
    assert isinstance(result.exception, ValidationError)
    assert 'No leanXMSS keystores were created' in str(result.exception)
    assert MNEMONIC not in result.output
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('late', [True, False])
def test_partial_deposit_on_mainnet(tmp_path, monkeypatch, late: bool) -> None:
    monkeypatch.setattr(bls_deposit_stop, '_today', lambda: date(2027, 1, 7))
    keystore = tmp_path / 'keystore.json'
    Pbkdf2Keystore.encrypt(secret=(1).to_bytes(32, 'big'), password=PASSWORD, path='m/12381/3600/0/0/0').save(
        str(keystore))
    result = CliRunner().invoke(cli, [
        '--language', 'english', '--non_interactive', 'partial-deposit', '--keystore', str(keystore),
        '--keystore_password', PASSWORD, '--amount', '32', '--withdrawal_address', ADDRESS,
        '--output_folder', str(tmp_path), *([LATE] if late else []),
    ])
    assert _kinds(tmp_path)[2] == late
    if late:
        assert result.exit_code == 0, result.output
        assert 'WARNING: You are creating a BLS deposit for mainnet after 2027-01-07' in result.output
    else:
        assert result.exit_code == 1
        assert 'No deposit data file can be created for mainnet.' in str(result.exception)
        assert bls_deposit_stop.RELEASES_URL in str(result.exception)
        assert [path.name for path in tmp_path.iterdir()] == ['keystore.json']


@pytest.mark.parametrize('command', ['new-mnemonic', 'builder'])
@pytest.mark.parametrize('options, error', [
    (['--devnet_leanxmss_leaves', '65536', '--devnet_chain_setting', NO_ROOT], 'add genesis_validator_root'),
    (['--devnet_leanxmss_leaves', '65536', '--chain', 'mainnet'], 'mainnet'),
    (['--use-gpu'], 'No usable GPU'),
])
def test_impossible_options_are_refused_before_a_new_mnemonic_is_shown(
        tmp_path, monkeypatch, command: str, options: list[str], error: str) -> None:
    def no_gpu(*args):
        raise ValidationError('No usable GPU.')

    monkeypatch.delenv('DEVNET_LEANXMSS_LEAVES', raising=False)  # --use-gpu only builds full keys
    monkeypatch.setattr(generate_keys, 'time_required_gpu', no_gpu)
    for module in ('new_mnemonic', 'builder'):
        monkeypatch.setattr(f'ethstaker_deposit.cli.{module}.get_mnemonic', lambda **kwargs: pytest.fail('too late'))
    result = _invoke(command, tmp_path, '--mnemonic_language', 'english', '--withdrawal_address', ADDRESS, *options)
    assert result.exit_code == 1
    assert isinstance(result.exception, ValidationError) and error in str(result.exception)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('command', ['new-mnemonic', 'builder'])
def test_unwritable_folder_is_refused_before_a_new_mnemonic_is_shown(tmp_path, monkeypatch, command: str) -> None:
    def denied(dir: str) -> None:
        raise PermissionError(errno.EACCES, 'Permission denied', dir)

    monkeypatch.setattr(generate_keys.tempfile, 'TemporaryFile', denied)
    for module in ('new_mnemonic', 'builder'):
        monkeypatch.setattr(f'ethstaker_deposit.cli.{module}.get_mnemonic', lambda **kwargs: pytest.fail('too late'))
    result = _invoke(command, tmp_path, '--mnemonic_language', 'english', '--withdrawal_address', ADDRESS)
    assert isinstance(result.exception, ValidationError)
    assert str(result.exception) == f'Cannot write to {tmp_path}: Permission denied'
