import concurrent.futures
import json
import re
import threading
import time
from multiprocessing.pool import ThreadPool
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from ethstaker_deposit import credentials as credentials_module
from ethstaker_deposit import pq_registration as pq_registration_module
from ethstaker_deposit.cli import generate_keys, new_mnemonic, pq_registration as pq_registration_command
from ethstaker_deposit.cli.generate_keys import PARANOID_QUOTE
from ethstaker_deposit.credentials import SECOND_BUILD_TEXT, Credential, CredentialList
from ethstaker_deposit.deposit import cli
from ethstaker_deposit.exceptions import KeysDifferError, ValidationError
from ethstaker_deposit.key_handling.key_derivation import pq_gpu
from ethstaker_deposit.settings import MainnetSetting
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
                        '--devnet_leanxmss_leaves', '16'],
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
    return {keystore['path']: keystore['pubkey'] for keystore in (
        json.loads(path.read_text(encoding='utf-8')) for path in folder.rglob('keystore-*.json'))}


@pytest.fixture
def threads(monkeypatch) -> None:
    # Threads stand in for the worker processes, which would not see a test's patches
    monkeypatch.setattr(credentials_module, '_keys_built', None)  # restores it: _init_key_worker sets it here
    monkeypatch.setattr(credentials_module.multiprocessing, 'Pool', ThreadPool)
    monkeypatch.setattr(credentials_module.signal, 'signal', lambda *args: None)  # main thread only
    monkeypatch.setattr(credentials_module, 'lower_priority', lambda: None)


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
    vrfs = flip_result(monkeypatch, pq_registration_module, 'vrf_root', 0)
    has_vrf = command == 'pq-registration'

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


@pytest.mark.parametrize('command, folder', [
    ('new-mnemonic', 'validator_keys'), ('existing-mnemonic', 'validator_keys'), ('builder', 'builder_keys'),
    ('pq-registration', 'validator_keys'),
])
def test_different_leanxmss_keys_delete_the_output(
        tmp_path: Path, monkeypatch, threads, command: str, folder: str) -> None:
    earlier = tmp_path / folder / 'keystore-m_5326_3600_560048_0_0-1.json'
    earlier.parent.mkdir()
    earlier.write_text('of an earlier run', encoding='utf-8')
    # The second build of the second key, with the files of the first written: --max-threads builds one at a time
    calls = flip_result(monkeypatch, credentials_module, 'leanxmss_key', 4)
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


def test_different_vrf_trees_delete_only_what_the_run_built(tmp_path: Path, monkeypatch, threads) -> None:
    built, reused = tmp_path / 'built', tmp_path / 'reused'
    built.mkdir()
    reused.mkdir()
    # The second build of the second validator's tree
    with monkeypatch.context() as patch:
        flip_result(patch, pq_registration_module, 'vrf_root', 4)
        result = run(built, 'pq-registration', '--build-twice', '--max-threads', '1')
    assert result.exit_code == 1 and ERROR in str(result.exception)
    assert files(built) == []

    assert run(reused, 'existing-mnemonic', '--chain', 'mainnet', '--devnet_chain_setting', DEVNET).exit_code == 0
    before = files(reused)
    flip_result(monkeypatch, pq_registration_module, 'vrf_root', 4)
    result = run(tmp_path, 'pq-registration', '--build-twice', '--max-threads', '1',
                 '--pq_keystores_folder', str(reused / 'validator_keys'))
    assert result.exit_code == 1 and ERROR in str(result.exception)
    assert 'Deleted' not in result.stderr
    assert set(before) <= set(files(reused))
    assert not list(tmp_path.rglob('pq_registration_data-*'))


def full_credentials(num_keys: int, build_twice: bool = True) -> CredentialList:
    return CredentialList([Credential(
        mnemonic=MNEMONIC, mnemonic_password='', index=index, amount=32 * ETH2GWEI, chain_setting=MainnetSetting,
        hex_withdrawal_address=WITHDRAWAL_ADDRESS, build_twice=build_twice) for index in range(num_keys)])


@pytest.mark.parametrize('flipped', [None, 'pubkey', 'cache'])
def test_gpu_keys_are_built_twice(tmp_path: Path, monkeypatch, capsys, flipped: str | None) -> None:
    builds: list[bytes] = []

    def leanxmss_key_gpu(account_seed, device, progress):
        builds.append(account_seed)
        progress(pq_gpu.LAYER_NODES)
        pubkey, cache = account_seed[:20] * 2, bytes([1, 32]) + bytes(20)
        if len(builds) == 4:
            pubkey, cache = (bytes(40) if flipped == 'pubkey' else pubkey), (b'' if flipped == 'cache' else cache)
        return pubkey, cache

    monkeypatch.setattr(pq_gpu, 'leanxmss_key_gpu', leanxmss_key_gpu)
    monkeypatch.setattr(credentials_module, 'leanxmss_key_from_cache', lambda *args: None)
    bls_file = tmp_path / 'keystore-m_12381.json'
    bls_file.touch()
    credentials, gpu = full_credentials(2), SimpleNamespace(name='GPU')

    def export():
        return generate_keys.export_leanxmss_keystores(
            credentials, 'password', str(tmp_path), 123, True, devices=[gpu], gpu_seconds=1800,
            run_files=[str(bls_file)])

    if flipped is None:
        assert len(export()) == 2
        assert len(files(tmp_path)) == 1 + 2 * 3
    else:
        with pytest.raises(ValidationError, match='gave different results'):
            export()
        assert files(tmp_path) == []
    assert builds == [credential.pq_seed for credential in credentials.credentials for _ in range(2)]
    output = capsys.readouterr().out
    assert 'takes about 1 h 0 min for 2 key(s)' in output  # 30 minutes if built once
    assert output.count(SECOND_BUILD_TEXT) == 2  # once for each key


def test_different_keys_on_one_gpu_go_before_the_error_of_another() -> None:
    both = threading.Barrier(2)

    def work(item, device, progress):
        both.wait(10)
        raise pq_gpu.GpuError('failed') if device == 'first' else KeysDifferError

    with pytest.raises(KeysDifferError):
        credentials_module._run_gpu_jobs(work, [0, 1], 1, 'label', ['first', 'second'])


@pytest.mark.parametrize('differ', [False, True])
def test_gpu_vrf_trees_are_built_twice(tmp_path: Path, monkeypatch, differ: bool) -> None:
    builds, kept = [], tmp_path / 'keystore-1.json'
    gpu = SimpleNamespace(name='GPU', close=lambda: None)
    monkeypatch.setattr(pq_registration_command, 'open_gpu_devices', lambda limit, *timers: ([gpu], [60.0, 600.0]))
    kept.touch()
    monkeypatch.setattr(pq_registration_command, 'export_leanxmss_keystores', lambda *args: [str(kept)] * 2)

    def vrf_root_gpu(account_seed, device, progress):
        builds.append(account_seed)
        progress(pq_gpu.VRF_LAYER_NODES)
        return bytes([differ and len(builds) == 4]) * 40

    monkeypatch.setattr(pq_gpu, 'vrf_root_gpu', vrf_root_gpu)
    monkeypatch.setattr(pq_registration_command, 'run_key_jobs', lambda *args, **kwargs: [])
    monkeypatch.setattr(pq_registration_command, 'validate_devnet_leanxmss_leaves', lambda num: None)  # full keys
    result = run(tmp_path, 'pq-registration', '--build-twice', '--use-gpu')
    assert len(builds) == 4 and builds[0] == builds[1] != builds[2] == builds[3]
    assert SECOND_BUILD_TEXT not in result.output  # only for leanXMSS keys
    assert 'about 20 min' in result.output  # 10 minutes if built once
    assert result.exit_code == int(differ)
    assert kept.exists() != differ
    assert (SAME in result.output) != differ
    if differ:
        assert ERROR in str(result.exception)


@pytest.mark.parametrize('build_twice, time_shown', [(False, '3 h 0 min'), (True, '6 h 0 min')])
def test_cpu_time_is_for_both_builds(monkeypatch, capsys, build_twice: bool, time_shown: str) -> None:
    runs = []
    monkeypatch.setattr(generate_keys, 'leanxmss_key_seconds', lambda max_threads: 3600)
    monkeypatch.setattr(generate_keys, 'idle_gpus_seconds', lambda num_keys: 600 * num_keys)
    monkeypatch.setattr(credentials_module, 'run_key_jobs',
                        lambda job, kwargs, label, key_seconds, **options: runs.append((key_seconds, options)) or [])
    generate_keys.export_leanxmss_keystores(full_credentials(3, build_twice), 'password', 'folder', 0)
    output = capsys.readouterr().out
    assert f'about {time_shown} for 3 key(s)' in output
    assert f'CPU: {time_shown}\nGPU: {"1 h 0 min" if build_twice else "30 min"}' in output
    assert runs == [(7200 if build_twice else 3600, {'workers': None, 'build_twice': build_twice})]


def test_both_builds_are_shown_as_one_key(monkeypatch, capsys, threads) -> None:
    shown = []

    def job(index):
        def build(on_progress):
            for done in range(5):
                on_progress(done, 4)
                shown.append(credentials_module._keys_built.value)
                time.sleep(0.02)
            return index
        return credentials_module.build_and_compare(build, twice=True)

    real_sleep = time.sleep
    monkeypatch.setattr(credentials_module, 'time', SimpleNamespace(
        sleep=lambda seconds: real_sleep(0.001), monotonic=time.monotonic))
    assert credentials_module.run_key_jobs(job, [0, 1], 'label', 3600, build_twice=True) == [0, 1]
    half = [0, 0.125, 0.25, 0.375, 0.5]
    assert shown == [key + built + second for key in (0, 1) for second in (0, 0.5) for built in half]
    # The text is once for each key, when its second build starts
    percents = [[int(percent) for percent in re.findall(r'(\d+)%', part)]
                for part in capsys.readouterr().out.split(SECOND_BUILD_TEXT)]
    assert len(percents) == 3
    assert max(percents[0]) < 25 <= min(percents[1]) and max(percents[1]) < 75 <= min(percents[2])
