from pathlib import Path

import pytest
from click.testing import CliRunner

from ethstaker_deposit import credentials as credentials_module
from ethstaker_deposit.cli import generate_builder_keys, generate_keys
from ethstaker_deposit.deposit import cli

MNEMONIC = 'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about'
# With an option that asks a question when it is processed: to repeat the password, or for a valid number
COMMANDS = {
    'new-mnemonic': ['--keystore_password', 'MyPasswordIs'],
    'existing-mnemonic': ['--keystore_password', 'MyPasswordIs'],
    'builder': ['--keystore_password', 'MyPasswordIs'],
    'pq-registration': ['--num_keys', '0'],
}


@pytest.mark.parametrize('command', COMMANDS)
@pytest.mark.parametrize('options', [['--max_threads', '2', '--use_gpu'], ['--use_gpu', '--max_threads', '2']])
def test_refused_with_use_gpu_before_any_question(command: str, options: list[str]) -> None:
    result = CliRunner().invoke(cli, ['--language', 'english', '--ignore_connectivity', command, *COMMANDS[command],
                                      *options])
    assert result.exit_code == 1
    assert str(result.exception) == '--max_threads limits the CPU: it cannot be used with --use_gpu.'
    assert result.output == ''


@pytest.mark.parametrize('value', ['0', '-1', 'all'])
def test_refuses_no_threads(value: str) -> None:
    result = CliRunner().invoke(cli, ['--language', 'english', '--ignore_connectivity', 'new-mnemonic',
                                      '--max_threads', value])
    assert result.exit_code == 2
    assert "Invalid value for '--max_threads'" in result.output


@pytest.mark.parametrize('command, module', [('existing-mnemonic', generate_keys), ('builder', generate_builder_keys)])
@pytest.mark.parametrize('options, expected', [
    ([], None), (['--max_threads', '3'], 3), (['--max_threads', '4'], 4), (['--max_threads', '1000'], 4),
])
def test_limits_leanxmss_keys_only(
        tmp_path: Path, monkeypatch, command: str, module, options: list[str], expected: int | None) -> None:
    runs = []

    def run_key_jobs(job, executor_kwargs, label, key_seconds, workers, build_twice):
        runs.append((executor_kwargs[0]['pq'], executor_kwargs[0]['credential'].max_threads, workers))
        return ['file']

    monkeypatch.setattr(generate_keys.os, 'cpu_count', lambda: 4)
    monkeypatch.setattr(credentials_module, 'run_key_jobs', run_key_jobs)
    monkeypatch.setattr(credentials_module.CredentialList, 'verify_keystores', lambda self, **kwargs: True)
    result = CliRunner().invoke(cli, [
        '--language', 'english', '--ignore_connectivity', '--non_interactive', command, '--mnemonic', MNEMONIC,
        '--chain', 'hoodi', '--folder', str(tmp_path), '--keystore_password', 'MyPasswordIs',
        '--withdrawal_address', '0x00000000219ab540356cBB839Cbe05303d7705Fa', '--devnet_leanxmss_leaves', '65536',
        '--num_builders' if command == 'builder' else '--num_validators', '1', *options])
    assert result.exit_code == 0, result.output
    # A leanXMSS key uses the threads itself, so one at a time; the BLS keystores still use every CPU
    assert runs == [(False, expected, None), (True, expected, 1 if expected else None)]
