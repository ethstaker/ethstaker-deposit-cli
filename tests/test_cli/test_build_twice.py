import concurrent.futures
import json
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from ethstaker_deposit import credentials as credentials_module
from ethstaker_deposit.cli import generate_keys, new_mnemonic
from ethstaker_deposit.cli.generate_keys import PARANOID_QUOTE
from ethstaker_deposit.credentials import SECOND_BUILD_TEXT, Credential, CredentialList
from ethstaker_deposit.deposit import cli
from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.settings import MainnetSetting
from ethstaker_deposit.utils import config
from ethstaker_deposit.utils.constants import ETH2GWEI

MNEMONIC = 'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about'
WITHDRAWAL_ADDRESS = '0x00000000219ab540356cBB839Cbe05303d7705Fa'
DEVNET = json.dumps({
    'network_name': 'devnet', 'genesis_fork_version': '20000910', 'exit_fork_version': '40000910',
    'genesis_validator_root': '21' * 32, 'chain_id': 31337})
BLS_OPTIONS = ['--chain', 'hoodi', '--withdrawal_address', WITHDRAWAL_ADDRESS]
COMMANDS = {
    'new-mnemonic': ['--mnemonic_language', 'english', *BLS_OPTIONS, '--num_validators', '2'],
    'existing-mnemonic': ['--mnemonic', MNEMONIC, *BLS_OPTIONS, '--num_validators', '2'],
    'builder': ['--mnemonic', MNEMONIC, *BLS_OPTIONS, '--num_builders', '2'],
    'pq-registration': ['--mnemonic', MNEMONIC, '--devnet_chain_setting', DEVNET, '--num_keys', '2',
                        '--devnet_leanxmss_leaves', '65536'],
}
NOTICE = 'Your keys will be built twice and compared'
SAME = 'Both builds of your keys gave the same public keys'
ERROR = 'The two builds of your keys gave different results. This means that this computer has bad hardware'


def run(folder: Path, command: str, *options: str, language: str = 'english'):
    return CliRunner().invoke(cli, [
        '--language', language, '--non_interactive', command, *COMMANDS[command], '--folder', str(folder),
        '--keystore_password', 'MyPasswordIs', *options], input=MNEMONIC)  # new-mnemonic has it typed back


@pytest.fixture(autouse=True)
def known_new_mnemonic(monkeypatch) -> None:
    monkeypatch.setattr(new_mnemonic, 'get_mnemonic', lambda **kwargs: MNEMONIC)
    monkeypatch.setattr(new_mnemonic.pyperclip, 'copy', lambda text: None)


def files(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.rglob('*') if path.is_file())


def pubkeys(folder: Path) -> dict[str, str]:
    return {keystore['path']: keystore['pubkey'] + keystore.get('vrf_root', '') for keystore in (
        json.loads(path.read_text(encoding='utf-8')) for path in folder.rglob('keystore-*.json'))}


def flip_result(monkeypatch, module, name: str, number: int) -> list[None]:
    '''
    A bit flips in the result of call `number` of `module.name`. Returns a list with an item for each call.
    '''
    real, calls = getattr(module, name), []

    def flipped(*args):
        result = real(*args)
        calls.append(None)
        if len(calls) != number:
            return result
        if isinstance(result, tuple):
            return bytes([result[0][0] ^ 1]) + result[0][1:], *result[1:]
        return bytes([result[0] ^ 1]) + result[1:]

    monkeypatch.setattr(module, name, flipped)
    return calls


@pytest.mark.parametrize('command', COMMANDS)
def test_builds_twice(tmp_path: Path, monkeypatch, threads, command: str) -> None:
    once, twice = tmp_path / 'once', tmp_path / 'twice'
    once.mkdir()
    twice.mkdir()
    keys = flip_result(monkeypatch, credentials_module, 'leanxmss_key', 0)
    vrfs = flip_result(monkeypatch, credentials_module, 'vrf_tree', 0)
    has_vrf = command != 'builder'

    result = run(once, command)
    assert result.exit_code == 0, result.output
    assert NOTICE not in result.output and PARANOID_QUOTE not in result.output
    assert SAME not in result.output
    assert (len(keys), len(vrfs)) == (2, 2 if has_vrf else 0)

    result = run(twice, command, '--build-twice')
    assert result.exit_code == 0, result.output
    assert result.output.count(NOTICE) == 1 and result.output.count(PARANOID_QUOTE) == 1
    assert result.output.count(SAME) == 1
    assert (len(keys), len(vrfs)) == (2 + 4, 2 + 4 if has_vrf else 0)
    assert pubkeys(twice) == pubkeys(once)
    assert len(files(twice)) == len(files(once))


def test_notice_is_translated_but_not_the_quote(tmp_path: Path) -> None:
    result = run(tmp_path, 'existing-mnemonic', '--build-twice', language='Deutsch')
    assert result.exit_code == 0, result.output
    assert 'Ihre Schlüssel werden zweimal erzeugt und verglichen' in result.output
    assert PARANOID_QUOTE in result.output
    assert 'Beide Durchläufe haben dieselben öffentlichen Schlüssel ergeben' in result.output


@pytest.mark.parametrize('command, folder, tree', [
    ('new-mnemonic', 'validator_keys', 'leanxmss_key'), ('existing-mnemonic', 'validator_keys', 'leanxmss_key'),
    ('builder', 'builder_keys', 'leanxmss_key'), ('pq-registration', 'validator_keys', 'leanxmss_key'),
    ('existing-mnemonic', 'validator_keys', 'vrf_tree'),
])
def test_different_leanxmss_keys_delete_the_output(
        tmp_path: Path, monkeypatch, threads, command: str, folder: str, tree: str) -> None:
    earlier = tmp_path / folder / 'keystore-m_5326_3600_560048_0_0_0-1.json'
    earlier.parent.mkdir()
    earlier.write_text('of an earlier run', encoding='utf-8')
    # The second build of the second key, with the files of the first written: --max-threads builds one at a time
    calls = flip_result(monkeypatch, credentials_module, tree, 4)
    result = run(tmp_path, command, '--build-twice', '--max-threads', '1')
    assert result.exit_code == 1 and len(calls) == 4
    assert isinstance(result.exception, ValidationError) and ERROR in str(result.exception)
    assert files(tmp_path) == [earlier.name]
    assert SAME not in result.output
    # The first leanXMSS key's keystore and signing protection file, and all BLS files
    assert result.stderr.count('Deleted, because') == (2 if command == 'pq-registration' else 5)


def test_different_bls_keys_write_nothing(tmp_path: Path, monkeypatch, threads) -> None:
    derive, calls = credentials_module.mnemonic_and_path_to_key, []

    def flipped(**kwargs):
        calls.append(None)
        return derive(**kwargs) ^ (len(calls) == 3)  # the withdrawal key, derived again

    monkeypatch.setattr(credentials_module.concurrent.futures, 'ProcessPoolExecutor',
                        lambda: concurrent.futures.ThreadPoolExecutor(1))
    monkeypatch.setattr(credentials_module, 'mnemonic_and_path_to_key', flipped)
    result = run(tmp_path, 'existing-mnemonic', '--build-twice')
    assert result.exit_code == 1 and ERROR in str(result.exception)
    assert files(tmp_path) == []


def test_existing_keystores_are_not_built_again(tmp_path: Path, monkeypatch, threads) -> None:
    assert run(tmp_path, 'existing-mnemonic', '--chain', 'mainnet', '--devnet_chain_setting', DEVNET).exit_code == 0
    keys, vrfs = (flip_result(monkeypatch, credentials_module, name, 0) for name in ('leanxmss_key', 'vrf_tree'))
    result = run(tmp_path, 'pq-registration', '--build-twice', '--pq_keystores_folder',
                 str(tmp_path / 'validator_keys'))
    assert result.exit_code == 0, result.output
    assert (len(keys), len(vrfs)) == (0, 0)
    [registrations] = tmp_path.rglob('pq_registration_data-*')
    assert [entry['pq_data'][2:] for entry in json.loads(registrations.read_text(encoding='utf-8'))] == [
        pubkeys(tmp_path)[f'm/5326/3600/31337/0/{index}/0'] for index in range(2)]


def full_credentials(num_keys: int, build_twice: bool = True, use_gpu: bool = False) -> CredentialList:
    return CredentialList([Credential(
        mnemonic=MNEMONIC, mnemonic_password='', index=index, amount=32 * ETH2GWEI, chain_setting=MainnetSetting,
        hex_withdrawal_address=WITHDRAWAL_ADDRESS, build_twice=build_twice, use_gpu=use_gpu)
        for index in range(num_keys)])


@pytest.mark.parametrize('flipped', [None, 'pubkey', 'cache', 'vrf_root', 'vrf_cache'])
def test_gpu_keys_are_built_twice(tmp_path: Path, monkeypatch, capsys, threads, flipped: str | None) -> None:
    builds: list[bytes] = []

    def leanxmss_key(account_seed, devnet_leaves, max_threads, on_progress, use_gpu):
        assert use_gpu
        builds.append(account_seed)
        on_progress(1, 1)
        pubkey, cache = account_seed[:20] * 2, bytes([1, 32]) + bytes(20)
        if len(builds) == 4:
            pubkey, cache = (bytes(40) if flipped == 'pubkey' else pubkey), (b'' if flipped == 'cache' else cache)
        return pubkey, cache

    def vrf_tree(account_seed, devnet_leaves, max_threads, on_progress, use_gpu):
        assert use_gpu and account_seed == builds[-1]
        on_progress(1, 1)
        time.sleep(1.5 if len(builds) == 1 else 0)  # run_key_jobs looks every second
        root, cache = account_seed[:20] * 2, bytes([1, 32]) + bytes(40)
        if len(builds) == 4:
            root, cache = (bytes(40) if flipped == 'vrf_root' else root), (b'' if flipped == 'vrf_cache' else cache)
        return root, cache

    monkeypatch.setattr(credentials_module, 'leanxmss_key', leanxmss_key)
    monkeypatch.setattr(credentials_module, 'vrf_tree', vrf_tree)
    monkeypatch.setattr(credentials_module, 'leanxmss_key_from_cache', lambda *args: None)
    monkeypatch.setattr(credentials_module, 'check_vrf_cache', lambda *args: None)
    monkeypatch.setattr(generate_keys, 'time_required_gpu', lambda *timers: ('GPU', [1800]))
    bls_file = tmp_path / 'keystore-m_12381.json'
    bls_file.touch()
    credentials = full_credentials(2, use_gpu=True)

    def export():
        return generate_keys.export_leanxmss_keystores(
            credentials, 'password', str(tmp_path), 123, True, run_files=[str(bls_file)])

    if flipped is None:
        assert len(export()) == 2
        assert len(files(tmp_path)) == 1 + 2 * 4
    else:
        with pytest.raises(ValidationError, match='gave different results'):
            export()
        assert files(tmp_path) == []
    assert builds == [credential.pq_seed for credential in credentials.credentials for _ in range(2)]
    output = capsys.readouterr().out
    assert 'takes about 2 h 0 min for 2 key(s)' in output  # 1 hour if built once
    assert output.count(SECOND_BUILD_TEXT) == 1  # for the first key only


def test_gpu_failure_names_the_keys_built_before(tmp_path: Path, monkeypatch, threads) -> None:
    credentials = full_credentials(2, build_twice=False, use_gpu=True)

    def leanxmss_key(account_seed, *args):
        if account_seed in failing:
            raise generate_keys.GpuError('cross-check failed')
        return account_seed[:20] * 2, bytes([1, 32]) + bytes(20)

    monkeypatch.setattr(credentials_module, 'leanxmss_key', leanxmss_key)
    monkeypatch.setattr(credentials_module, 'vrf_tree', lambda *args: (bytes(40), bytes([1, 32]) + bytes(40)))
    monkeypatch.setattr(credentials_module, 'leanxmss_key_from_cache', lambda *args: None)
    monkeypatch.setattr(credentials_module, 'check_vrf_cache', lambda *args: None)
    monkeypatch.setattr(generate_keys, 'time_required_gpu', lambda *timers: ('GPU', [1800]))

    failing = [credential.pq_seed for credential in credentials.credentials]
    with pytest.raises(ValidationError) as error:
        generate_keys.export_leanxmss_keystores(credentials, 'password', str(tmp_path), 123)
    assert str(error.value) == 'cross-check failed' and files(tmp_path) == []

    del failing[0]
    with pytest.raises(ValidationError, match='cross-check failed\nThe same GPU built these files') as error:
        generate_keys.export_leanxmss_keystores(credentials, 'password', str(tmp_path), 123)
    assert len(files(tmp_path)) == 4
    assert sorted(str(error.value).splitlines()[2:]) == [str(tmp_path / name) for name in files(tmp_path)]


@pytest.mark.parametrize('build_twice, time_shown', [(False, '3 h 0 min'), (True, '6 h 0 min')])
def test_cpu_time_is_for_both_builds(monkeypatch, capsys, build_twice: bool, time_shown: str) -> None:
    runs = []
    monkeypatch.setattr(config, 'language', 'en')  # an earlier test's run may have set another
    monkeypatch.setattr(generate_keys, 'leanxmss_key_seconds', lambda max_threads: 3600)
    monkeypatch.setattr(generate_keys, 'idle_gpu_seconds', lambda: 600)
    monkeypatch.setattr(credentials_module, 'run_key_jobs', lambda job, kwargs, label, key_seconds, **options:
                        runs.append((label, key_seconds, options)) or [])
    generate_keys.export_leanxmss_keystores(full_credentials(3, build_twice), 'password', 'folder', 0)
    output = capsys.readouterr().out
    assert f'about {time_shown} for 3 key(s)' in output
    assert f'CPU: {time_shown}\nGPU: {"1 h 0 min" if build_twice else "30 min"}' in output
    label = 'keystore(s), both builds' if build_twice else 'keystore-*.json file(s)'
    assert runs == [(f'Creating your {label}:\t', 7200 if build_twice else 3600,
                     {'workers': None, 'build_twice': build_twice})]


def test_both_builds_are_shown_as_one_key(monkeypatch, capsys, threads) -> None:
    shown, loop_turn = [], threading.Event()

    def job(index):
        def build(on_progress):
            for done in range(5):
                on_progress(done, 4)
                shown.append(credentials_module._keys_built.value)
                for _ in range(2):  # a whole turn of the progress loop, however slow, shows this step
                    loop_turn.clear()
                    assert loop_turn.wait(30)
            return index
        return credentials_module.build_and_compare(build, twice=True)

    monkeypatch.setattr(credentials_module, 'time', SimpleNamespace(
        sleep=lambda seconds: loop_turn.set(), monotonic=time.monotonic))
    assert credentials_module.run_key_jobs(job, [0, 1], 'label', 3600, build_twice=True) == [0, 1]
    half = [0, 0.125, 0.25, 0.375, 0.5]
    assert shown == [key + built + second for key in (0, 1) for second in (0, 0.5) for built in half]
    # The text is shown once, when the second build of the first key starts
    percents = [[int(percent) for percent in re.findall(r'(\d+)%', part)]
                for part in capsys.readouterr().out.split(SECOND_BUILD_TEXT)]
    assert len(percents) == 2
    assert max(percents[0]) < 25 <= min(percents[1])
