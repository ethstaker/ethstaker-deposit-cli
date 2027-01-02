import json
import os
import signal
import socket
import subprocess  # noqa: S404
import sys
import time
from multiprocessing.process import BaseProcess

import click
import pytest
from click.testing import CliRunner

from ethstaker_deposit.credentials import run_key_jobs
from ethstaker_deposit.deposit import check_connectivity, cli, commands, run
from ethstaker_deposit.utils import config
from ethstaker_deposit.utils.click import first_sentence
from ethstaker_deposit.utils.constants import INTL_LANG_OPTIONS
from ethstaker_deposit.utils.file_handling import resource_path
from tests.test_cli.helpers import clean_key_folder, temp_folder


def test_should_pause_if_connected(monkeypatch) -> None:
    pause_called = False

    def _mock_click_pause(text):
        nonlocal pause_called
        pause_called = True

    def _mock_socket_getaddrinfo(url, port):
        return True

    monkeypatch.setattr(click, 'pause', _mock_click_pause)
    monkeypatch.setattr(socket, 'getaddrinfo', _mock_socket_getaddrinfo)

    check_connectivity()
    assert pause_called is True


def test_connectivity_warning_uses_selected_language(monkeypatch) -> None:
    # The warning is emitted from the group callback, which must record the chosen
    # language before running the connectivity check, or load_text falls back to English.
    paused_text = None

    def _mock_click_pause(text):
        nonlocal paused_text
        paused_text = text

    def _mock_socket_getaddrinfo(url, port):
        return True

    monkeypatch.setattr(click, 'pause', _mock_click_pause)
    monkeypatch.setattr(socket, 'getaddrinfo', _mock_socket_getaddrinfo)
    # config.language is a module global that nothing else in the suite resets.
    monkeypatch.setattr(config, 'language', 'en')

    runner = CliRunner()
    arguments = [
        '--language', 'german',
        'generate-mnemonic',
    ]
    result = runner.invoke(cli, arguments, input='english\n')

    assert result.exit_code == 0
    assert paused_text is not None
    assert 'Internetverbindung erkannt' in paused_text


def test_should_not_pause_if_not_connected(monkeypatch) -> None:
    pause_called = False

    def _mock_click_pause(text):
        nonlocal pause_called
        pause_called = True

    def _mock_socket_getaddrinfo(url, port):
        raise OSError()

    monkeypatch.setattr(click, 'pause', _mock_click_pause)
    monkeypatch.setattr(socket, 'getaddrinfo', _mock_socket_getaddrinfo)

    check_connectivity()
    assert pause_called is False


def test_should_check_connectivity_by_default(monkeypatch) -> None:
    connectivity_called = False

    def _mock_socket_getaddrinfo(url, port):
        nonlocal connectivity_called
        connectivity_called = True
        raise OSError()

    monkeypatch.setattr(socket, 'getaddrinfo', _mock_socket_getaddrinfo)

    my_folder_path = temp_folder()
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)
    runner = CliRunner()
    withdrawal_address = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
    inputs = [
        withdrawal_address,
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        '0', '0', '1', 'hoodi', 'MyPasswordIs', 'MyPasswordIs', 'no', '']
    data = '\n'.join(inputs)
    arguments = [
        '--language', 'english',
        'existing-mnemonic',
        '--withdrawal_address', withdrawal_address,
        '--folder', my_folder_path,

    ]
    result = runner.invoke(cli, arguments, input=data)

    assert result.exit_code == 0
    assert connectivity_called is True

    clean_key_folder(my_folder_path)


def test_should_not_check_connectivity_with_ignore_connectivity(monkeypatch) -> None:
    connectivity_called = False

    def _mock_socket_getaddrinfo(url, port):
        nonlocal connectivity_called
        connectivity_called = True
        raise OSError()

    monkeypatch.setattr(socket, 'getaddrinfo', _mock_socket_getaddrinfo)
    my_folder_path = temp_folder()
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)
    runner = CliRunner()
    withdrawal_address = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
    inputs = [
        withdrawal_address,
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        '0', '0', '1', 'hoodi', 'MyPasswordIs', 'MyPasswordIs', 'no', '']
    data = '\n'.join(inputs)
    arguments = [
        '--language', 'english',
        '--ignore_connectivity',
        'existing-mnemonic',
        '--withdrawal_address', withdrawal_address,
        '--folder', my_folder_path,

    ]
    result = runner.invoke(cli, arguments, input=data)

    assert result.exit_code == 0
    assert connectivity_called is False

    clean_key_folder(my_folder_path)


def test_should_not_check_connectivity_with_non_interactive(monkeypatch) -> None:
    connectivity_called = False

    def _mock_socket_getaddrinfo(url, port):
        nonlocal connectivity_called
        connectivity_called = True
        raise OSError()

    monkeypatch.setattr(socket, 'getaddrinfo', _mock_socket_getaddrinfo)

    my_folder_path = temp_folder()
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)
    runner = CliRunner()
    arguments = [
        '--language', 'english',
        '--non_interactive',
        'existing-mnemonic',
        '--num_validators', '1',
        '--mnemonic', 'aban aban aban aban aban aban aban aban aban aban aban abou',
        '--validator_start_index', '0',
        '--chain', 'hoodi',
        '--keystore_password', 'MyPasswordIs',
        '--withdrawal_address', '0x00000000219ab540356cBB839Cbe05303d7705Fa',
        '--folder', my_folder_path,
    ]
    result = runner.invoke(cli, arguments)

    assert result.exit_code == 0
    assert connectivity_called is False

    clean_key_folder(my_folder_path)


class _RecordingStderr:
    '''
    A stderr stand-in that records what is written to it and can raise a second
    KeyboardInterrupt from isatty(), simulating a Ctrl+C that lands while click
    is reporting the abort for the first one.

    click's echo() calls should_strip_ansi() -> isatty() before writing, and
    click._compat.isatty() only catches Exception, so a KeyboardInterrupt raised
    there escapes Command.main() entirely. That is where the traceback in
    https://github.com/pallets/click/issues/3802 ended.

    Counting only starts once arm() is called, so `interrupt_at` is relative to
    the abort sequence rather than to any earlier stderr output from the CLI.
    '''

    def __init__(self, interrupt_at: int | None = None):
        self.text = ''
        self.interrupt_at = interrupt_at
        self.isatty_calls = 0
        self.armed = False

    def arm(self) -> None:
        self.armed = True

    def isatty(self) -> bool:
        if self.armed:
            self.isatty_calls += 1
            if self.isatty_calls == self.interrupt_at:
                raise KeyboardInterrupt()
        return False

    def write(self, value: str) -> int:
        self.text += value
        return len(value)

    def flush(self) -> None:
        pass


@pytest.mark.parametrize('interrupt_at', [None, 1])
def test_run_handles_keyboard_interrupt_at_prompt(monkeypatch, interrupt_at) -> None:
    '''
    Ctrl+C at the mnemonic language prompt must exit 1, even if a second
    interrupt arrives while click writes "Aborted!". The message is best effort
    once that happens, but the exit code is not.

    This drives the real `cli` through `run()`: the interrupt is injected where a
    real one lands (click's input function), not by replacing `cli` itself, so
    click's own Abort handling is what is under test.
    '''
    stderr = _RecordingStderr(interrupt_at=interrupt_at)

    def _interrupt_prompt(text: str) -> str:
        stderr.arm()
        raise KeyboardInterrupt()

    monkeypatch.setattr('click.termui.visible_prompt_func', _interrupt_prompt)
    monkeypatch.setattr(sys, 'stderr', stderr)
    monkeypatch.setattr(sys, 'argv', [
        'deposit', '--language', 'english', '--ignore_connectivity', 'generate-mnemonic',
    ])

    try:
        run()
    except SystemExit as e:
        exit_code = e.code
    except KeyboardInterrupt:
        pytest.fail('KeyboardInterrupt escaped click Command.main(); see pallets/click#3802')
    else:
        pytest.fail('run() returned without exiting')

    assert exit_code == 1
    if interrupt_at is None:
        assert 'Aborted!' in stderr.text


@pytest.fixture(autouse=True)
def _restore_signals():
    # run() handles SIGTERM, and ignores SIGINT once it exits; keep both working for the rest of the test session
    handlers = {signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)}
    yield
    for signum, handler in handlers.items():
        signal.signal(signum, handler)


def _sigterm_is_default(_) -> bool:
    return signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


def test_workers_do_not_inherit_the_sigterm_handler() -> None:
    # With Python's handler, a worker can miss the SIGTERM of its Pool, which then waits for it forever
    signal.signal(signal.SIGTERM, lambda *args: sys.exit(1))
    assert run_key_jobs(_sigterm_is_default, [{}, {}], 'label') == [True, True]


def test_workers_end_without_sigterm(monkeypatch) -> None:
    # A worker that is still starting can miss it
    terminated = []
    terminate = BaseProcess.terminate
    monkeypatch.setattr(BaseProcess, 'terminate', lambda self: terminated.append(self) or terminate(self))
    assert run_key_jobs(_sigterm_is_default, [{}, {}], 'label') == [True, True]
    assert terminated == []


# Builds a full key, which takes hours, in the worker of run_key_jobs, and names the worker's process id
BUILD_FULL_KEY = '''
import multiprocessing
from ethstaker_deposit import credentials, deposit
from ethstaker_deposit.key_handling.key_derivation.pq_tree import leanxmss_key

def build():
    pool = credentials._key_pool
    def key_pool(built):
        workers = pool(built)
        print('worker', multiprocessing.active_children()[0].pid, flush=True)
        return workers
    credentials._key_pool = key_pool
    credentials.run_key_jobs(leanxmss_key, [bytes(32)], 'label', 3600)

if __name__ == '__main__':
    deposit.cli = build
    deposit.run()
'''


@pytest.mark.skipif(sys.platform == 'win32', reason='Windows has no SIGTERM to handle')
def test_sigterm_stops_a_key_build() -> None:
    with subprocess.Popen([sys.executable, '-c', BUILD_FULL_KEY],  # noqa: S603
                          stdout=subprocess.PIPE, text=True) as process:
        assert process.stdout is not None
        worker = int(process.stdout.readline().split()[1])
        assert process.stdout.readline() == 'label\n'
        time.sleep(2)  # the worker builds
        os.kill(worker, 0)
        process.send_signal(signal.SIGTERM)
        exit_code = process.wait(10)
    try:
        os.kill(worker, signal.SIGKILL)  # if it still runs, it would build for hours
        pytest.fail('The worker outlived the command')
    except ProcessLookupError:
        assert exit_code == 128 + signal.SIGTERM


def test_run_ignores_sigint_once_exiting(monkeypatch) -> None:
    monkeypatch.setattr(sys, 'argv', ['deposit', '--help'])

    with pytest.raises(SystemExit) as exc_info:
        run()

    assert exc_info.value.code == 0
    assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN


def test_should_not_check_connectivity_with_both_non_interactive_or_ignore_connectivity(monkeypatch) -> None:
    connectivity_called = False

    def _mock_socket_getaddrinfo(url, port):
        nonlocal connectivity_called
        connectivity_called = True
        raise OSError()

    monkeypatch.setattr(socket, 'getaddrinfo', _mock_socket_getaddrinfo)

    my_folder_path = temp_folder()
    clean_key_folder(my_folder_path)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)
    runner = CliRunner()
    arguments = [
        '--language', 'english',
        '--non_interactive',
        '--ignore_connectivity',
        'existing-mnemonic',
        '--num_validators', '1',
        '--mnemonic', 'aban aban aban aban aban aban aban aban aban aban aban abou',
        '--mnemonic_password', 'TREZOR',
        '--validator_start_index', '0',
        '--chain', 'hoodi',
        '--keystore_password', 'MyPasswordIs',
        '--withdrawal_address', '0x00000000219ab540356cBB839Cbe05303d7705Fa',
        '--folder', my_folder_path,
    ]
    result = runner.invoke(cli, arguments)

    assert result.exit_code == 0
    assert connectivity_called is False

    clean_key_folder(my_folder_path)


def test_help_does_not_truncate_command_descriptions() -> None:
    runner = CliRunner()
    result = runner.invoke(cli, ['--help'])

    assert result.exit_code == 0
    commands_section = result.output.split('Commands:')[1]
    assert '...' not in commands_section
    assert 'Generate a new mnemonic and keys' in commands_section
    assert 'Generating the SignedBLSToExecutionChange data to enable withdrawals' in ' '.join(
        commands_section.split()
    )


def test_help_lists_every_command() -> None:
    runner = CliRunner()
    result = runner.invoke(cli, ['--help'])

    assert result.exit_code == 0
    commands_section = result.output.split('Commands:')[1]
    for command in commands:
        assert command.name is not None
        assert command.name in commands_section


def test_option_names_have_underscores() -> None:
    for command in [cli, *commands]:
        for param in command.params:
            assert not [name for name in param.opts + param.secondary_opts if '-' in name.lstrip('-')]


def test_options_have_hidden_hyphen_aliases(monkeypatch) -> None:
    monkeypatch.setattr(config, 'language', 'en')
    parent = click.Context(cli, **cli.context_settings)
    for command in [cli, *commands]:
        ctx = parent if command is cli else click.Context(command, parent=parent)
        help_text = command.get_help(ctx)
        for param in command.params:
            for name in param.opts + param.secondary_opts:
                alias = '--' + name.removeprefix('--').replace('_', '-')
                for typed in (name, alias):
                    assert command.make_parser(ctx).parse_args([typed, 'value'])[2] == [param]
                assert alias == name or alias not in help_text


def test_hyphen_aliases_run_a_command(monkeypatch) -> None:
    monkeypatch.setattr(config, 'language', 'en')
    result = CliRunner().invoke(cli, ['--non-interactive', 'generate-mnemonic', '--mnemonic-language=english'])
    assert result.exit_code == 0, result.output
    result = CliRunner().invoke(cli, ['--non-interactive', 'new-mnemonic', '--use-gpus'])
    assert result.exit_code == 2
    assert "Did you mean '--use_gpu'?" in result.output


def _without_spaces(text: str) -> str:
    return ''.join(text.split())  # the help is wrapped, in some languages within a word


@pytest.mark.parametrize('language', INTL_LANG_OPTIONS)
def test_help_is_in_the_chosen_language(monkeypatch, language: str) -> None:
    helps = {}
    for command in commands:
        name = command.name.replace('-', '_')
        with open(resource_path(f'ethstaker_deposit/intl/{language}/cli/{name}.json'), encoding='utf-8') as f:
            texts = json.load(f)[name]
        helps[command.name] = texts.get(f'arg_{name}', texts.get('arg_generate_bls_to_execution_change'))['help']
    for arguments in (['--language', language, '--help'], ['--help', '--language', language]):
        monkeypatch.setattr(config, 'language', 'en')
        result = CliRunner().invoke(cli, arguments)
        assert result.exit_code == 0
        for text in helps.values():
            assert _without_spaces(first_sentence(text)) in _without_spaces(result.output)
    for name, text in helps.items():
        monkeypatch.setattr(config, 'language', 'en')
        result = CliRunner().invoke(cli, ['--language', language, '--non_interactive', name, '--help'])
        assert result.exit_code == 0
        assert _without_spaces(text) in _without_spaces(result.output)


def test_command_help_follows_the_language(monkeypatch) -> None:
    new_mnemonic = commands[0]
    monkeypatch.setattr(config, 'language', 'en')
    assert new_mnemonic.help == 'Generate a new mnemonic and keys'
    monkeypatch.setattr(config, 'language', 'de')
    assert new_mnemonic.help == 'Eine neue Mnemonik und Schlüssel erzeugen'


def test_help_does_not_ask_for_a_language(monkeypatch) -> None:
    monkeypatch.setattr(config, 'language', 'en')
    result = CliRunner().invoke(cli, ['--help'])
    assert result.exit_code == 0
    assert 'Please choose your language' not in result.output
    assert 'Generate a new mnemonic and keys' in result.output


def test_help_with_an_unknown_language_is_in_english(monkeypatch) -> None:
    monkeypatch.setattr(config, 'language', 'en')
    result = CliRunner().invoke(cli, ['--language', 'xyzxyz', '--help'])
    assert result.exit_code == 0
    assert 'Generate a new mnemonic and keys' in result.output
