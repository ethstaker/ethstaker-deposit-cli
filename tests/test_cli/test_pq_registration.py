import json
import math
import os
import sys
import time
from pathlib import Path

from click.testing import CliRunner
from py_ecc.bls import G2ProofOfPossession as bls
import pytest

from ethstaker_deposit.cli.pq_registration import _list_items
from ethstaker_deposit.credentials import Credential
from ethstaker_deposit.deposit import cli
from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.pq_registration import (
    BUILDER_CALLDATA_LENGTH,
    CONSOLIDATION_CALLDATA_LENGTH,
    VALIDATOR_CALLDATA_LENGTH,
    verify_pq_registration_entry,
)
from ethstaker_deposit.settings import get_devnet_chain_setting
from ethstaker_deposit.signing_protection import signing_protection_path
from ethstaker_deposit.utils.constants import (
    DEFAULT_BUILDER_KEYS_FOLDER_NAME,
    DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME,
    DEFAULT_VALIDATOR_KEYS_FOLDER_NAME,
)
from tests.shared_helpers import assert_leanxmss_keystores

MNEMONIC_24 = (
    'abandon abandon abandon abandon abandon abandon abandon abandon '
    'abandon abandon abandon abandon abandon abandon abandon abandon '
    'abandon abandon abandon abandon abandon abandon abandon art'
)
DEVNET_JSON = json.dumps({
    'network_name': 'hegota-devnet-0',
    'genesis_fork_version': '20000910',
    'chain_id': 31337,
    'exit_fork_version': '40000910',
    'genesis_validator_root': '21' * 32,
})


def _bls_pubkey(secret: int) -> str:
    return '0x' + bls.SkToPk(secret).hex()


SAMPLE_BLS_PUBKEY = _bls_pubkey(1001)


def _devnet_setting(chain_id: int = 31337):
    return get_devnet_chain_setting(
        network_name='hegota-devnet-0',
        genesis_fork_version='20000910',
        exit_fork_version='40000910',
        genesis_validator_root='21' * 32,
    )._replace(CHAIN_ID=chain_id)


SECOND_BLS_PUBKEY = _bls_pubkey(1002)
PASSWORD = 'testpassword'


def _invoke(*args: str):
    return CliRunner().invoke(cli, [
        '--language', 'english',
        '--non_interactive',
        'pq-registration',
        '--devnet_chain_setting', DEVNET_JSON,
        '--mnemonic', MNEMONIC_24,
        '--keystore_password', PASSWORD,
        *args,
    ])


def _entries(registrations_folder: Path) -> list[dict]:
    files = list((registrations_folder / DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME).glob('pq_registration_data-*.json'))
    assert len(files) == 1
    return json.loads(files[0].read_text(encoding='utf-8'))


def _keystore_pubkeys(keystore_folder: Path) -> list[str]:
    return ['0x' + json.loads(f.read_text(encoding='utf-8'))['pubkey']
            for f in sorted(keystore_folder.glob('keystore-*.json'))]


def _used_leaf_ranges(keystore: Path) -> list[dict]:
    interchange = json.loads(Path(signing_protection_path(str(keystore))).read_text(encoding='utf-8'))
    assert interchange['metadata'] == {'interchange_format_version': '6', 'genesis_validators_root': '0x' + '21' * 32}
    [item] = interchange['data']
    assert item['pubkey'] == '0x' + json.loads(keystore.read_text(encoding='utf-8'))['pubkey']
    return item['used_leaf_ranges']


def _signed_leaf(entry: dict) -> int:
    return int.from_bytes(bytes.fromhex(entry['signature'][2:10]), 'big')


def _build_validators(tmp_path: Path) -> tuple[Path, Path]:
    keys, regs = tmp_path / 'keys', tmp_path / 'regs'
    keys.mkdir()
    regs.mkdir()
    res = _invoke('--num_keys', '2', '--devnet_leanxmss_leaves', '16',
                  '--folder', str(keys), '--pq_registrations_folder', str(regs))
    assert res.exit_code == 0, res.output
    return keys / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME, regs


def test_validator_build_writes_keystores_and_registrations(tmp_path: Path) -> None:
    keystores, regs = _build_validators(tmp_path)
    # Each signing protection file has its lock file next to it, from recording the leaf
    assert [f.name.rsplit('-', 1)[0] + f.suffix for f in sorted(keystores.iterdir())] == [
        'keystore-m_5326_3600_31337_0_0.json', 'keystore-m_5326_3600_31337_0_1.json',
        'signing_protection-m_5326_3600_31337_0_0.json', 'signing_protection-m_5326_3600_31337_0_0.lock',
        'signing_protection-m_5326_3600_31337_0_1.json', 'signing_protection-m_5326_3600_31337_0_1.lock']
    entries = _entries(regs)
    # A 16-leaf key, smaller than the reserved region, signs its proof of possession at any of its leaves
    for keystore, entry in zip(sorted(keystores.glob('keystore-*.json')), entries):
        leaf = _signed_leaf(entry)
        assert 0 <= leaf <= 15
        assert _used_leaf_ranges(keystore) == [{'first': str(leaf), 'last': str(leaf)}]
    assert [entry['xmss_pubkey'] for entry in entries] == _keystore_pubkeys(keystores)
    for index, entry in enumerate(entries):
        assert entry['role'] == 'validator'
        assert entry['bls_pubkey'] == '0x' + Credential(
            mnemonic=MNEMONIC_24, mnemonic_password='', index=index, amount=0,
            chain_setting=_devnet_setting(), hex_withdrawal_address=None,
        ).signing_pk.hex()
        assert len(bytes.fromhex(entry['calldata'][2:])) == VALIDATOR_CALLDATA_LENGTH
        assert verify_pq_registration_entry(entry, _devnet_setting(31337)) is True


def test_build_ends_with_used_leaf_warning(tmp_path: Path) -> None:
    keys, regs = tmp_path / 'keys', tmp_path / 'regs'
    keys.mkdir()
    regs.mkdir()
    res = _invoke('--num_keys', '1', '--devnet_leanxmss_leaves', '16',
                  '--folder', str(keys), '--pq_registrations_folder', str(regs))
    assert res.exit_code == 0, res.output
    warning = res.output.rsplit('Success!', 1)[1]
    assert 'unused leaf' in warning
    [keystore] = (keys / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME).glob('keystore-*.json')
    assert signing_protection_path(str(keystore)) in warning.replace('\n', '')
    assert res.output.rstrip().endswith('!' * 72)


def test_builder_with_bls_pubkeys_ignores_num_keys(tmp_path: Path) -> None:
    # Without --pq_registrations_folder, the registrations go under --folder too
    res = _invoke('--role', 'builder', '--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SECOND_BLS_PUBKEY}', '--num_keys', '5',
                  '--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path))
    assert res.exit_code == 0, res.output
    assert not (tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME).exists()
    entries = _entries(tmp_path)
    assert [entry['bls_pubkey'] for entry in entries] == [SAMPLE_BLS_PUBKEY, SECOND_BLS_PUBKEY]
    assert [entry['xmss_pubkey'] for entry in entries] == _keystore_pubkeys(tmp_path / DEFAULT_BUILDER_KEYS_FOLDER_NAME)
    for entry in entries:
        assert 'vrf_root' not in entry
        assert len(bytes.fromhex(entry['calldata'][2:])) == BUILDER_CALLDATA_LENGTH
        assert verify_pq_registration_entry(entry, _devnet_setting(31337)) is True


def test_reuse_existing_keystores(tmp_path: Path) -> None:
    keystores, regs = _build_validators(tmp_path)
    before = sorted(keystores.iterdir())
    regs2 = tmp_path / 'regs2'
    regs2.mkdir()
    res = _invoke('--num_keys', '2', '--devnet_leanxmss_leaves', '16',
                  '--pq_keystores_folder', str(keystores), '--pq_registrations_folder', str(regs2))
    assert res.exit_code == 0, res.output
    assert 'leanXMSS keystores and tree caches can be found' not in res.output
    assert sorted(keystores.iterdir()) == before
    reused, built = _entries(regs2), _entries(regs)
    for key in ('bls_pubkey', 'xmss_pubkey', 'vrf_root'):
        assert [entry[key] for entry in reused] == [entry[key] for entry in built]
    # The message's leaf is used, so never signed at again: the next run signs at the next one up, wrapping in 0 to 15
    for keystore, entry_reused, entry_built in zip(sorted(keystores.glob('keystore-*.json')), reused, built):
        leaf, next_leaf = _signed_leaf(entry_built), _signed_leaf(entry_reused)
        assert next_leaf == (leaf + 1) % 16
        assert entry_reused['signature'] != entry_built['signature']
        assert _used_leaf_ranges(keystore) == [{'first': str(leaf), 'last': str(leaf)},
                                               {'first': str(next_leaf), 'last': str(next_leaf)}]
    assert all(verify_pq_registration_entry(entry, _devnet_setting(31337)) for entry in reused)


# The leaves are checked against the keystore while building, after the output folder is made and checked
@pytest.mark.parametrize('args, error, folder_made', [
    (['--start_index', '5'], 'No leanXMSS keystore found', False),
    (['--keystore_password', 'wrongpassword'], 'Failed to verify the leanXMSS keystores', False),
    (['--devnet_leanxmss_leaves', '32'], 'does not match the keystore', True),
])
def test_reuse_errors(tmp_path: Path, args: list[str], error: str, folder_made: bool) -> None:
    keystores, _ = _build_validators(tmp_path)
    res = _invoke('--num_keys', '1', '--devnet_leanxmss_leaves', '16', '--pq_keystores_folder', str(keystores),
                  '--pq_registrations_folder', str(tmp_path), *args)
    assert res.exit_code != 0
    assert error in str(res.exception) + res.output
    assert (tmp_path / DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME).exists() == folder_made


def test_reuse_keeps_and_creates_signing_protection(tmp_path: Path) -> None:
    keystores, _ = _build_validators(tmp_path)
    first, second = sorted(keystores.glob('keystore-*.json'))
    # A signer used more leaves of the first key; the second key's file is missing
    path = Path(signing_protection_path(str(first)))
    interchange = json.loads(path.read_text(encoding='utf-8'))
    interchange['data'][0]['used_leaf_ranges'] = [{'first': '0', 'last': '14'}]
    path.write_text(json.dumps(interchange), encoding='utf-8')
    Path(signing_protection_path(str(second))).unlink()
    res = _invoke('--num_keys', '2', '--devnet_leanxmss_leaves', '16', '--pq_keystores_folder', str(keystores),
                  '--pq_registrations_folder', str(tmp_path))
    assert res.exit_code == 0, res.output
    # Of the first key's leaves 0 to 15, only 15 is unused
    assert _used_leaf_ranges(first) == [{'first': '0', 'last': '14'}, {'first': '15', 'last': '15'}]
    [created] = _used_leaf_ranges(second)
    assert created['first'] == created['last'] and 0 <= int(created['first']) <= 15


def test_reuse_refuses_a_key_with_no_unused_leaf(tmp_path: Path) -> None:
    keystores, _ = _build_validators(tmp_path)
    [keystore, _] = sorted(keystores.glob('keystore-*.json'))
    path = Path(signing_protection_path(str(keystore)))
    interchange = json.loads(path.read_text(encoding='utf-8'))
    interchange['data'][0]['used_leaf_ranges'] = [{'first': '0', 'last': '15'}]
    path.write_text(json.dumps(interchange), encoding='utf-8')
    res = _invoke('--num_keys', '1', '--devnet_leanxmss_leaves', '16', '--pq_keystores_folder', str(keystores),
                  '--pq_registrations_folder', str(tmp_path))
    assert res.exit_code != 0
    assert 'No unused leaf left' in str(res.exception) + res.output
    assert json.loads(path.read_text(encoding='utf-8')) == interchange


def test_reuse_refuses_another_chains_signing_protection(tmp_path: Path) -> None:
    keystores, _ = _build_validators(tmp_path)
    path = Path(signing_protection_path(str(sorted(keystores.glob('keystore-*.json'))[0])))
    interchange = json.loads(path.read_text(encoding='utf-8'))
    interchange['metadata']['genesis_validators_root'] = '0x' + '22' * 32
    path.write_text(json.dumps(interchange), encoding='utf-8')
    res = _invoke('--num_keys', '1', '--devnet_leanxmss_leaves', '16', '--pq_keystores_folder', str(keystores),
                  '--pq_registrations_folder', str(tmp_path))
    assert res.exit_code != 0
    assert 'not the EIP-8559 signing protection file of this key' in str(res.exception) + res.output


@pytest.mark.parametrize('content, error', [
    ('{', 'not a valid EIP-8559 signing protection file'),
    (None, 'No unused leaf left'),
])
def test_reuse_checks_every_signing_protection_file_first(tmp_path: Path, content: str | None, error: str) -> None:
    keystores, _ = _build_validators(tmp_path)
    first, second = (Path(signing_protection_path(str(path))) for path in sorted(keystores.glob('keystore-*.json')))
    if content is None:
        interchange = json.loads(second.read_text(encoding='utf-8'))
        interchange['data'][0]['used_leaf_ranges'] = [{'first': '0', 'last': '15'}]
        content = json.dumps(interchange)
    second.write_text(content, encoding='utf-8')
    before = first.read_text(encoding='utf-8')
    res = _invoke('--num_keys', '2', '--devnet_leanxmss_leaves', '16', '--pq_keystores_folder', str(keystores),
                  '--pq_registrations_folder', str(tmp_path))
    assert isinstance(res.exception, ValidationError)
    assert error in str(res.exception)
    assert 'Signing your PQ registrations' not in res.output
    assert (first.read_text(encoding='utf-8'), second.read_text(encoding='utf-8')) == (before, content)


@pytest.mark.parametrize('position', [0, 1])
@pytest.mark.parametrize('change, error', [
    (lambda keystore: json.dumps({**keystore, 'version': 4}), 'not the correct keystore file format'),
    (lambda keystore: '{', 'unexpected error trying to parse'),
])
def test_reuse_refuses_a_malformed_keystore(tmp_path: Path, position: int, change, error: str) -> None:
    keystores, _ = _build_validators(tmp_path)
    keystore = sorted(keystores.glob('keystore-*.json'))[position]
    keystore.chmod(0o600)
    keystore.write_text(change(json.loads(keystore.read_text(encoding='utf-8'))), encoding='utf-8')
    res = _invoke('--num_keys', '2', '--devnet_leanxmss_leaves', '16', '--pq_keystores_folder', str(keystores),
                  '--pq_registrations_folder', str(tmp_path / 'regs'))
    assert isinstance(res.exception, ValidationError)
    assert str(keystore) in str(res.exception)
    assert error in str(res.exception)


@pytest.mark.skipif(sys.version_info < (3, 12), reason='Python 3.11 crashes, as py_ecc raises the recursion limit')
def test_from_json_refuses_deeply_nested_json(tmp_path: Path) -> None:
    path = tmp_path / 'nested.json'
    path.write_text('[' * 100_000, encoding='utf-8')
    res = _invoke('--from_json', str(path))
    assert isinstance(res.exception, ValidationError)
    assert 'Cannot read the --from_json file' in str(res.exception)


def test_devnet_without_genesis_validators_root_is_refused(tmp_path: Path) -> None:
    no_gvr = json.dumps({k: v for k, v in json.loads(DEVNET_JSON).items() if k != 'genesis_validator_root'})
    res = _invoke('--devnet_chain_setting', no_gvr, '--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path))
    assert res.exit_code != 0
    assert 'genesis_validator_root' in str(res.exception) + res.output
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('role, folder', [
    ('validator', DEFAULT_VALIDATOR_KEYS_FOLDER_NAME), ('builder', DEFAULT_BUILDER_KEYS_FOLDER_NAME)])
def test_later_run_must_use_another_account(tmp_path: Path, role: str, folder: str) -> None:
    def run(pubkey: str, *args: str):
        return _invoke('--role', role, '--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path), *args,
                       *(['--bls_pubkeys', pubkey] if '--from_json' not in args else []))

    assert run(SAMPLE_BLS_PUBKEY).exit_code == 0
    before = sorted(tmp_path.rglob('*'))
    document = {'role': role, 'chain_id': 31337, 'data': [{'pubkey': SECOND_BLS_PUBKEY, 'index': 0}]}
    json_file = tmp_path.parent / f'{tmp_path.name}.json'
    json_file.write_text(json.dumps(document))
    for res in (run(SECOND_BLS_PUBKEY), run('', '--from_json', str(json_file))):
        assert res.exit_code == 1
        assert 'already a leanXMSS keystore for account index 0' in str(res.exception)
    assert sorted(tmp_path.rglob('*')) == before

    time.sleep(1)  # file names have the time in seconds
    assert run(SECOND_BLS_PUBKEY, '--start_index', '1').exit_code == 0
    pubkeys = {json.loads(f.read_text())['pubkey'] for f in (tmp_path / folder).glob('keystore-*.json')}
    assert len(pubkeys) == 2


@pytest.mark.parametrize('first_args', [['--bls_pubkeys', SAMPLE_BLS_PUBKEY], []])
@pytest.mark.parametrize('target', ['none', 'own'])
def test_mnemonics_own_validator_must_use_another_account(tmp_path: Path, first_args: list[str], target: str) -> None:
    args = ['--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path)]
    assert _invoke(*args, *first_args).exit_code == 0
    before = sorted(tmp_path.rglob('*'))
    own = ['--consolidation_targets', _pubkey(0) if target == 'own' else 'none']  # its own pubkey: it registers
    res = _invoke(*args, *own)
    assert res.exit_code == 1
    assert 'already a leanXMSS keystore for account index 0' in str(res.exception)
    assert sorted(tmp_path.rglob('*')) == before
    time.sleep(1)  # file names have the time in seconds
    # A validator that consolidates builds no key, so its account does not matter
    assert _invoke(*args, '--num_keys', '2', '--consolidation_targets', f'{EXTERNAL_TARGET},none').exit_code == 0


def test_existing_account_is_refused_before_a_new_mnemonic(tmp_path: Path, monkeypatch) -> None:
    keystores = tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME
    keystores.mkdir()
    (keystores / 'keystore-m_5326_3600_31337_0_0-1.json').touch()
    res = _invoke_prompted(tmp_path, monkeypatch, ['--bls_pubkeys', SAMPLE_BLS_PUBKEY, '--sweep_thresholds', 'none',
                                                   '--consolidation_targets', 'none'], [])
    assert res.exit_code == 1
    assert 'already a leanXMSS keystore for account index 0' in str(res.exception)
    assert 'generate a new one' not in res.output


def test_reuse_ambiguous_keystore(tmp_path: Path) -> None:
    keystores, _ = _build_validators(tmp_path)
    first = sorted(keystores.glob('keystore-*.json'))[0]
    (keystores / first.name.replace(first.name.rsplit('-', 1)[1], '1.json')).write_bytes(first.read_bytes())
    res = _invoke('--num_keys', '1', '--devnet_leanxmss_leaves', '16', '--pq_keystores_folder', str(keystores),
                  '--pq_registrations_folder', str(tmp_path))
    assert res.exit_code != 0
    assert 'More than one leanXMSS keystore found' in str(res.exception) + res.output


@pytest.mark.parametrize(
    'extra_args',
    [
        ['--chain', 'mainnet', '--mnemonic', MNEMONIC_24, '--devnet_leanxmss_leaves', '16'],
        [  # no chain_id
            '--devnet_chain_setting', json.dumps({k: v for k, v in json.loads(DEVNET_JSON).items() if k != 'chain_id'}),
            '--mnemonic', MNEMONIC_24, '--devnet_leanxmss_leaves', '16',
        ],
        ['--devnet_chain_setting', DEVNET_JSON],
        [
            '--devnet_chain_setting', DEVNET_JSON,
            '--mnemonic', MNEMONIC_24, '--bls_pubkeys', '0x1234',
        ],
    ],
)
def test_pq_registration_rejects_invalid_args(tmp_path: Path, extra_args: list[str]) -> None:
    runner = CliRunner()
    res = runner.invoke(
        cli,
        [
            '--language', 'english',
            '--non_interactive',
            'pq-registration',
            '--folder', str(tmp_path),
            *extra_args,
        ],
    )
    assert res.exit_code != 0


def test_pq_registration_help() -> None:
    res = CliRunner().invoke(cli, ['--language', 'english', 'pq-registration', '--help'])
    assert res.exit_code == 0
    for opt in ('--role', '--bls_pubkeys', '--devnet_leanxmss_leaves', '--pq_registrations_folder',
                '--pq_keystores_folder', '--keystore_password'):
        assert opt in res.output


@pytest.mark.parametrize('max_threads', [None, 1])
@pytest.mark.parametrize('role, key_seconds', [('validator', 900.0), ('builder', None)])
def test_full_keys_time_vrf_jobs(
        tmp_path: Path, monkeypatch, role: str, key_seconds: float | None, max_threads: int | None) -> None:
    # Full keys take hours: the keystores and signing jobs are stood in for, to test how the jobs are run
    from ethstaker_deposit.cli import pq_registration as command

    exported, timed, runs = [], [], []
    monkeypatch.setattr(command, 'export_leanxmss_keystores',
                        lambda credentials, *args: exported.append(len(credentials.credentials)) or ['a', 'b'])
    monkeypatch.setattr(command, 'leanxmss_key_seconds', lambda threads, vrf: timed.append((threads, vrf)) or 900.0)
    monkeypatch.setattr(command, 'run_key_jobs', lambda job, kwargs, label, seconds, workers: runs.append(
        ([(k['keystore_filefolder'], k['credential'].max_threads) for k in kwargs], seconds, workers)) or [{}, {}])
    monkeypatch.setattr(command, 'export_pq_registration_data_json', lambda *args: 'file')
    monkeypatch.setattr(command, 'verify_pq_registration_data_json', lambda *args: True)

    res = _invoke('--role', role, '--num_keys', '2', '--folder', str(tmp_path),
                  '--pq_registrations_folder', str(tmp_path),
                  *([] if max_threads is None else ['--max-threads', str(max_threads)]))
    assert res.exit_code == 0, res.output
    assert exported == [2]
    assert timed == ([(max_threads, True)] if role == 'validator' else [])
    # One key at a time, for its memory
    assert runs == [([('a', max_threads), ('b', max_threads)], key_seconds, 1)]


class _FakeGpu:
    def __init__(self, name: str, seconds: float):
        self.name, self.seconds, self.closed = name, seconds, False

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize('role', ['validator', 'builder'])
def test_full_keys_use_gpu_for_xmss_and_validator_vrf(tmp_path: Path, monkeypatch, role: str) -> None:
    from ethstaker_deposit.cli import pq_registration as command

    gpus = [_FakeGpu('cuda:0 (Fast GPU)', 20.0), _FakeGpu('cuda:1 (Slow GPU)', 40.0)]
    opened, exported, vrf_calls, runs, closed_before_sign = [], [], [], [], []
    fake_vrfs = [bytes([1]) * 40, bytes([2]) * 40]

    monkeypatch.setattr(command, 'open_gpu_devices', lambda limit, *timers: (
        opened.append((limit, len(timers))) or gpus, [60.0, 120.0][-len(timers):]))
    monkeypatch.setattr(
        command, 'export_leanxmss_keystores',
        lambda credentials, pwd, folder, ts, use_gpu, bls_written=False, devices=None, gpu_seconds=0: (
            exported.append((len(credentials.credentials), use_gpu, devices, gpu_seconds)) or ['a', 'b']))
    monkeypatch.setattr(command, 'vrf_roots_on_gpu',
                        lambda seeds, label, devices, build_twice: vrf_calls.append((len(seeds), devices)) or fake_vrfs)
    monkeypatch.setattr(command, 'leanxmss_key_seconds',
                        lambda *args, **kwargs: pytest.fail('CPU timing should not run with --use-gpu'))

    def fake_run_key_jobs(job, kwargs, label, seconds, workers):
        closed_before_sign.append(all(gpu.closed for gpu in gpus))
        runs.append(([(k['keystore_filefolder'], k.get('vrf')) for k in kwargs], seconds))
        return [{}, {}]

    monkeypatch.setattr(command, 'run_key_jobs', fake_run_key_jobs)
    monkeypatch.setattr(command, 'export_pq_registration_data_json', lambda *args: 'file')
    monkeypatch.setattr(command, 'verify_pq_registration_data_json', lambda *args: True)

    res = _invoke('--role', role, '--num_keys', '2', '--use-gpu', '--folder', str(tmp_path),
                  '--pq_registrations_folder', str(tmp_path))
    assert res.exit_code == 0, res.output
    # A validator's keys and VRF trees are timed, a builder's keys only
    assert opened == [(2, 2 if role == 'validator' else 1)]
    assert exported == [(2, True, gpus, 60.0 if role == 'validator' else 120.0)]
    assert closed_before_sign == [True]
    assert all(gpu.closed for gpu in gpus)
    if role == 'validator':
        assert vrf_calls == [(2, gpus)]
        assert ('Building the VRF tree of each validator on cuda:0 (Fast GPU), cuda:1 (Slow GPU) takes about 2 min'
                in res.output)
        assert runs == [([('a', fake_vrfs[0]), ('b', fake_vrfs[1])], None)]
    else:
        assert vrf_calls == []
        assert runs == [([('a', None), ('b', None)], None)]


@pytest.mark.parametrize('role', ['validator', 'builder'])
def test_reuse_mode_use_gpu_hashes_validator_vrf_only(tmp_path: Path, monkeypatch, role: str) -> None:
    from ethstaker_deposit.cli import pq_registration as command
    from ethstaker_deposit.credentials import CredentialList

    gpus = [_FakeGpu('cuda:0 (Test GPU)', 15.0)]
    opened, vrf_calls, runs, closed_before_sign = [], [], [], []
    fake_vrfs = [bytes([7]) * 40]
    keystores_dir = tmp_path / 'existing_keys'
    keystores_dir.mkdir()

    monkeypatch.setattr(command, '_find_pq_keystores', lambda folder, creds: ['ks0'])
    monkeypatch.setattr(CredentialList, 'verify_keystores', lambda self, *args, **kwargs: True)
    monkeypatch.setattr(command, 'open_gpu_devices', lambda limit, *timers: (
        opened.append((limit, len(timers))) or gpus, [60.0, 120.0][-len(timers):]))
    monkeypatch.setattr(command, 'vrf_roots_on_gpu',
                        lambda seeds, label, devices, build_twice: vrf_calls.append((len(seeds), devices)) or fake_vrfs)
    monkeypatch.setattr(command, 'leanxmss_key_seconds',
                        lambda *args, **kwargs: pytest.fail('CPU timing should not run with --use-gpu'))

    def fake_run_key_jobs(job, kwargs, label, seconds, workers):
        closed_before_sign.append(all(gpu.closed for gpu in gpus))
        runs.append(([(k['keystore_filefolder'], k.get('vrf')) for k in kwargs], seconds))
        return [{}]

    monkeypatch.setattr(command, 'run_key_jobs', fake_run_key_jobs)
    monkeypatch.setattr(command, 'export_pq_registration_data_json', lambda *args: 'file')
    monkeypatch.setattr(command, 'verify_pq_registration_data_json', lambda *args: True)

    res = _invoke('--role', role, '--num_keys', '1', '--use-gpu',
                  '--pq_keystores_folder', str(keystores_dir), '--pq_registrations_folder', str(tmp_path))
    assert res.exit_code == 0, res.output
    if role == 'validator':
        assert opened == [(1, 1)]
        assert vrf_calls == [(1, gpus)]
        assert closed_before_sign == [True]
        assert runs == [([('ks0', fake_vrfs[0])], None)]
    else:
        assert opened == []
        assert vrf_calls == []
        assert runs == [([('ks0', None)], None)]


def test_use_gpu_bypasses_pruned_and_consolidation_only(tmp_path: Path, monkeypatch) -> None:
    from ethstaker_deposit.cli import pq_registration as command

    monkeypatch.setattr(command, 'open_gpu_devices', lambda *args: pytest.fail('GPU should not be opened'))
    res = _invoke('--num_keys', '1', '--devnet_leanxmss_leaves', '16', '--use-gpu', '--folder', str(tmp_path))
    assert res.exit_code == 0, res.output
    cons_dir = tmp_path / 'cons'
    cons_dir.mkdir()
    res = _invoke('--num_keys', '1', '--consolidation_targets', EXTERNAL_TARGET, '--use-gpu', '--folder', str(cons_dir))
    assert res.exit_code == 0, res.output


def test_use_gpu_mixed_registration_and_consolidation(tmp_path: Path, monkeypatch) -> None:
    from ethstaker_deposit.cli import pq_registration as command

    gpus = [_FakeGpu('cuda:0 (Test GPU)', 10.0)]
    fake_vrf = bytes([9]) * 40
    runs, exported_entries = [], []

    monkeypatch.setattr(command, 'open_gpu_devices', lambda limit, *timers: (
        (gpus, [60.0, 60.0]) if limit == 1 else pytest.fail('wrong limit')))
    monkeypatch.setattr(command, 'export_leanxmss_keystores', lambda credentials, *args: ['ks0'])
    monkeypatch.setattr(command, 'vrf_roots_on_gpu', lambda seeds, label, devices, build_twice: [fake_vrf])
    monkeypatch.setattr(command, 'run_key_jobs', lambda job, kwargs, label, seconds, workers: (
        runs.append([(k['bls_pubkey'], k.get('vrf')) for k in kwargs]) or [{'role': 'validator', 'reg': True}]))
    monkeypatch.setattr(command, 'export_pq_registration_data_json',
                        lambda folder, ts, entries: exported_entries.extend(entries) or 'file')
    monkeypatch.setattr(command, 'verify_pq_registration_data_json', lambda *args: True)

    res = _invoke('--num_keys', '2', '--consolidation_targets', f'{EXTERNAL_TARGET},none', '--use-gpu',
                  '--folder', str(tmp_path))
    assert res.exit_code == 0, res.output
    assert runs == [[(bytes.fromhex(_pubkey(1)[2:]), fake_vrf)]]
    assert len(exported_entries) == 2 and exported_entries[0].get('reg') is True
    assert exported_entries[1]['target_pubkey'] == EXTERNAL_TARGET
    assert all(gpu.closed for gpu in gpus)


def test_use_gpu_vrf_timing_error_closes_devices_and_skips_signing(
        tmp_path: Path, monkeypatch, gpu_test_inline) -> None:
    from ethstaker_deposit.cli import generate_keys, pq_registration as command
    from ethstaker_deposit.credentials import CredentialList

    gpus = [_FakeGpu('cuda:0 (Test GPU)', 10.0)]
    keystores_dir = tmp_path / 'ks'
    keystores_dir.mkdir()
    monkeypatch.setattr(command, '_find_pq_keystores', lambda folder, creds: ['ks0'])
    monkeypatch.setattr(CredentialList, 'verify_keystores', lambda self, *args, **kwargs: True)
    monkeypatch.setattr(generate_keys, 'open_devices', lambda limit, waiting: gpus)
    monkeypatch.setattr(command, 'vrf_root_gpu_seconds',
                        lambda device: (_ for _ in ()).throw(generate_keys.GpuError('timing failed')))
    monkeypatch.setattr(command, 'run_key_jobs', lambda *args, **kwargs: pytest.fail('signing should not run'))

    res = _invoke('--num_keys', '1', '--use-gpu', '--pq_keystores_folder', str(keystores_dir),
                  '--pq_registrations_folder', str(tmp_path))
    assert res.exit_code != 0
    assert 'timing failed' in str(res.exception) + res.output
    assert all(gpu.closed for gpu in gpus)


EXTERNAL_TARGET = _bls_pubkey(1003)


def _pubkey(index: int) -> str:
    return '0x' + Credential(
        mnemonic=MNEMONIC_24, mnemonic_password='', index=index, amount=0,
        chain_setting=_devnet_setting(), hex_withdrawal_address=None,
    ).signing_pk.hex()


def _calldata(entry: dict) -> bytes:
    return bytes.fromhex(entry['calldata'][2:])


@pytest.mark.parametrize('thresholds, expected', [('32,none,8191', [32, 0, 8191]), ('100', [100, 100, 100]),
                                                  ('NONE', [0, 0, 0]), ('0 64 0', [0, 64, 0])])
def test_sweep_thresholds_per_validator(tmp_path: Path, thresholds: str, expected: list[int]) -> None:
    res = _invoke('--num_keys', '3', '--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path),
                  '--sweep_thresholds', thresholds)
    assert res.exit_code == 0, res.output
    entries = _entries(tmp_path)
    assert [entry['sweep_threshold'] for entry in entries] == expected
    for entry, threshold in zip(entries, expected):
        calldata = _calldata(entry)
        assert len(calldata) == VALIDATOR_CALLDATA_LENGTH
        assert calldata[128:130] == threshold.to_bytes(2, 'big')
        assert verify_pq_registration_entry(entry, _devnet_setting()) is True


def test_one_target_for_all_registers_the_target(tmp_path: Path) -> None:
    target = _pubkey(0)
    res = _invoke('--num_keys', '3', '--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path),
                  '--consolidation_targets', target, '--sweep_thresholds', '96')
    assert res.exit_code == 0, res.output
    assert [f.name.rsplit('-', 1)[0] for f in (tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME).glob('keystore-*')] == [
        'keystore-m_5326_3600_31337_0_0']
    registration, *consolidations = _entries(tmp_path)
    assert registration['bls_pubkey'] == target and registration['sweep_threshold'] == 96
    assert [entry['bls_pubkey'] for entry in consolidations] == [_pubkey(1), _pubkey(2)]
    for entry in consolidations:
        assert entry['target_pubkey'] == target and 'sweep_threshold' not in entry
        assert _calldata(entry) == bytes.fromhex(entry['bls_pubkey'][2:]) + bytes(32) + bytes.fromhex(target[2:])
        assert verify_pq_registration_entry(entry, _devnet_setting()) is True
    assert 'Submit the registrations before the consolidations' in res.output
    assert 'unused leaf' in res.output


def test_targets_list_mixes_self_none_and_external(tmp_path: Path) -> None:
    res = _invoke('--num_keys', '3', '--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path),
                  '--consolidation_targets', f'{EXTERNAL_TARGET}, SELF, none')
    assert res.exit_code == 0, res.output
    entries = _entries(tmp_path)
    # Registrations first, then consolidations
    assert [(entry['bls_pubkey'], entry.get('target_pubkey')) for entry in entries] == [
        (_pubkey(1), None), (_pubkey(2), None), (_pubkey(0), EXTERNAL_TARGET)]
    assert len(_keystore_pubkeys(tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)) == 2


def test_consolidation_only_run_builds_nothing(tmp_path: Path) -> None:
    res = _invoke('--num_keys', '2', '--folder', str(tmp_path), '--consolidation_targets', EXTERNAL_TARGET)
    assert res.exit_code == 0, res.output
    assert not (tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME).exists()
    entries = _entries(tmp_path)
    assert [entry['target_pubkey'] for entry in entries] == [EXTERNAL_TARGET] * 2
    assert all(len(_calldata(entry)) == CONSOLIDATION_CALLDATA_LENGTH for entry in entries)
    assert 'unused leaf' not in res.output and 'leanXMSS keystores' not in res.output


def _sources(count: int) -> list[str]:
    return [_bls_pubkey(i + 1) for i in range(count)]


@pytest.mark.parametrize('count, warned', [(254, False), (255, True)])
def test_external_target_capacity(tmp_path: Path, count: int, warned: bool) -> None:
    res = _invoke('--bls_pubkeys', ','.join(_sources(count)), '--folder', str(tmp_path),
                  '--consolidation_targets', EXTERNAL_TARGET)
    assert res.exit_code == 0, res.output
    assert len(_entries(tmp_path)) == count
    total = min(math.ceil(32 * (count + 1) * 1.000427), 8192)  # with 2.6% APR over 6 days
    assert f'{EXTERNAL_TARGET} does not register in this run' in res.output and f'about {total} ETH' in res.output
    assert f'{count + 1} validators have no effective balance (eb) given' in res.output
    assert 'whole balance moves into its target' in res.output
    assert ('about 8195.50 ETH with unswept rewards' in res.output) is warned
    assert ('up to 3.5 ETH stay on it and are swept to its withdrawal address' in res.output) is warned


@pytest.mark.parametrize('raw', ['1,2', ' [1, 2] ', '1 , 2', '1;2', '1  2', '1\n2'])
def test_list_separators(raw: str) -> None:
    assert _list_items(raw) == ['1', '2']


def test_more_than_one_target_holds_warns(tmp_path: Path) -> None:
    # 257 validators of 32 ETH: the one that does not fit keeps its balance, swept with the dust over the limit
    res = _invoke('--bls_pubkeys', ','.join(_sources(256)), '--folder', str(tmp_path),
                  '--consolidation_targets', EXTERNAL_TARGET)
    assert res.exit_code == 0, res.output
    assert len(_entries(tmp_path)) == 256
    assert f'{EXTERNAL_TARGET} does not register in this run' in res.output and 'about 8192 ETH' in res.output
    assert 'Its own pre-registration MUST be submitted and included first' in res.output
    assert 'ignored, and the source validator(s) will be exited instead' in res.output
    assert 'have 8224 ETH of effective balance, 32 ETH more than the 8192 ETH it takes at the switchover' in res.output
    assert '32 ETH of effective balance, and up to about 35.5 ETH in all with unswept rewards' in res.output
    assert 'above the 8192 ETH it takes at the switchover' not in res.output


TYPO = SAMPLE_BLS_PUBKEY[:-1] + ('0' if SAMPLE_BLS_PUBKEY[-1] != '0' else '1')


@pytest.mark.parametrize('args, error', [
    (['--num_keys', '3', '--sweep_thresholds', '32,64'], '--sweep_thresholds has 2 values'),
    (['--num_keys', '3', '--consolidation_targets', f'{EXTERNAL_TARGET},none'], '--consolidation_targets has 2'),
    (['--num_keys', '2', '--consolidation_targets', f'self,{EXTERNAL_TARGET}', '--sweep_thresholds', 'none,64'],
     'Validator 1 consolidates into another validator'),
    (['--sweep_thresholds', '31'], 'Invalid sweep threshold 31'),
    (['--sweep_thresholds', '8193'], 'Invalid sweep threshold 8193'),
    (['--sweep_thresholds', 'lots'], 'Invalid sweep threshold lots'),
    (['--num_keys', '2', '--sweep_thresholds', ',64'], 'Invalid sweep threshold :'),
    (['--num_keys', '2', '--consolidation_targets', f',{EXTERNAL_TARGET}'], 'Invalid consolidation target'),
    (['--num_keys', '2', '--consolidation_targets', f'{EXTERNAL_TARGET},'], 'Invalid consolidation target'),
    (['--consolidation_targets', ''], 'Invalid consolidation target'),
    (['--bls_pubkeys', ''], 'Invalid BLS public key'),
    (['--consolidation_targets', '0x1234'], 'Invalid consolidation target'),
    (['--consolidation_targets', TYPO], 'Invalid consolidation target'),
    (['--bls_pubkeys', TYPO], 'Invalid BLS public key'),
    (['--bls_pubkeys', '0xc0' + '00' * 47], 'Invalid BLS public key'),
    (['--role', 'builder', '--sweep_thresholds', '64'], 'for validators only'),
    (['--role', 'builder', '--consolidation_targets', EXTERNAL_TARGET], 'for validators only'),
])
def test_threshold_and_target_errors(tmp_path: Path, args: list[str], error: str) -> None:
    res = _invoke('--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path), *args)
    assert res.exit_code != 0
    assert error in str(res.exception) + res.output
    assert not (tmp_path / DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME).exists()


THIRD_BLS_PUBKEY = _bls_pubkey(1004)


@pytest.mark.parametrize('args, error', [
    (['--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SAMPLE_BLS_PUBKEY}'],
     'Duplicate BLS public key at index 1: the same public key as index 0'),
    (['--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SAMPLE_BLS_PUBKEY.upper().replace("0X", "0x")}', '--start_index', '5'],
     'Duplicate BLS public key at index 6: the same public key as index 5'),
    (['--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SAMPLE_BLS_PUBKEY}',
      '--consolidation_targets', f'none,{EXTERNAL_TARGET}'],
     'Duplicate BLS public key at index 1: the same public key as index 0'),
    (['--role', 'builder', '--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SAMPLE_BLS_PUBKEY}'],
     'Duplicate BLS public key at index 1: the same public key as index 0'),
    (['--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SECOND_BLS_PUBKEY},{THIRD_BLS_PUBKEY}',
      '--consolidation_targets', f'{SECOND_BLS_PUBKEY},{THIRD_BLS_PUBKEY},none'],
     'Validator 0 consolidates into a target that consolidates into another validator'),
    (['--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SECOND_BLS_PUBKEY}',
      '--consolidation_targets', f'{SECOND_BLS_PUBKEY},{SAMPLE_BLS_PUBKEY}'],
     'Validator 0 consolidates into a target that consolidates into another validator'),
])
def test_cli_duplicate_and_chained_target_errors(tmp_path: Path, args: list[str], error: str) -> None:
    res = _invoke('--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path), *args)
    assert res.exit_code != 0
    assert error in str(res.exception) + res.output
    assert not (tmp_path / DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME).exists()


@pytest.mark.parametrize('num_keys, target_indices', [
    (3, (1, 2, None)),  # chained: pk0 -> pk1 -> pk2
    (2, (1, 0)),        # circular: pk0 <-> pk1
])
def test_cli_derived_chained_and_circular_targets_rejected(
        tmp_path: Path, num_keys: int, target_indices: tuple[int | None, ...]) -> None:
    targets = ','.join('none' if idx is None else _pubkey(idx) for idx in target_indices)
    res = _invoke('--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path),
                  '--num_keys', str(num_keys), '--consolidation_targets', targets)
    assert res.exit_code != 0
    assert 'Validator 0 consolidates into a target that consolidates into another validator' in (
        str(res.exception) + res.output)
    assert not (tmp_path / DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME).exists()


def test_reuse_with_thresholds(tmp_path: Path) -> None:
    keystores, _ = _build_validators(tmp_path)
    regs = tmp_path / 'reuse'
    regs.mkdir()
    res = _invoke('--num_keys', '2', '--devnet_leanxmss_leaves', '16', '--pq_keystores_folder', str(keystores),
                  '--pq_registrations_folder', str(regs), '--sweep_thresholds', '32 8191')
    assert res.exit_code == 0, res.output
    assert [entry['sweep_threshold'] for entry in _entries(regs)] == [32, 8191]


def _json_file(tmp_path: Path, document) -> str:
    path = tmp_path / 'batch.json'
    path.write_text(document if isinstance(document, str) else json.dumps(document), encoding='utf-8')
    return str(path)


def _validators(*data: dict) -> dict:
    return {'role': 'validator', 'chain_id': 31337, 'data': list(data)}


CONSOLIDATION_ONLY = _validators({'pubkey': SAMPLE_BLS_PUBKEY, 'consolidation_target': EXTERNAL_TARGET})
BAD_THRESHOLD = 'at $.data[0].sweep_threshold: expected an integer from 32 to 8192'
BAD_EB = 'at $.data[0].eb: expected an integer from 17 to 2048'
BAD_INDEX = 'at $.data[0].index: expected an integer from 0 to 2147483647'


@pytest.mark.parametrize('document, args, error', [
    ('{"role": "validator", "data": [', [], 'Cannot read the --from_json file'),
    ('{"role": "validator", "role": "builder", "data": []}', [], "duplicate key 'role'"),
    ('{"role": "validator", "data": [{"pubkey": "0x", "sweep_threshold": NaN}]}', [], 'NaN is not a number'),
    ([], [], 'at $: expected a JSON object'),
    ({'role': 'validator', 'chain_id': 31337}, [], 'at $.data: missing required key'),
    ({'role': 'validator', 'data': [{'pubkey': SAMPLE_BLS_PUBKEY}]}, [], 'at $.chain_id: missing required key'),
    ({**CONSOLIDATION_ONLY, 'extra': 1}, [], 'at $.extra: unexpected key. Allowed keys: role, chain_id, data'),
    *[({**CONSOLIDATION_ONLY, 'chain_id': chain_id}, [], 'at $.chain_id: expected a positive integer')
      for chain_id in ('31337', 31337.0, True, 0, -1, None)],
    ({**CONSOLIDATION_ONLY, 'chain_id': 560048}, [],
     'The --from_json file is for chain ID 560048, but the selected network hegota-devnet-0 has chain ID 31337'),
    ({'role': 'Validator', 'chain_id': 31337, 'data': [{'pubkey': SAMPLE_BLS_PUBKEY}]}, [],
     'at $.role: expected "validator" or'),
    (_validators(), [], 'at $.data: expected a non-empty array'),
    ({'role': 'validator', 'chain_id': 31337, 'data': {}}, [], 'at $.data: expected a non-empty array'),
    (_validators('x'), [], 'at $.data[0]: expected a JSON object'),
    (_validators({'validator_pubkey': SAMPLE_BLS_PUBKEY}), [], 'at $.data[0].validator_pubkey: unexpected key'),
    (_validators({}), [], 'at $.data[0].pubkey: missing required key'),
    (_validators({'pubkey': '0x1234'}), [], 'at $.data[0].pubkey: expected a 48-byte BLS public key'),
    (_validators({'pubkey': TYPO}), [], 'at $.data[0].pubkey: expected a 48-byte BLS public key'),
    (_validators({'pubkey': 1234}), [], 'at $.data[0].pubkey: expected a 48-byte BLS public key'),
    (_validators({'pubkey': SAMPLE_BLS_PUBKEY, 'consolidation_target': None}), [],
     'at $.data[0].consolidation_target: expected a 48-byte BLS public key'),
    ({'role': 'builder', 'chain_id': 31337, 'data': [{'pubkey': SAMPLE_BLS_PUBKEY, 'sweep_threshold': 64}]}, [],
     'at $.data[0].sweep_threshold: unexpected key. Allowed keys: pubkey, index'),
    ({'role': 'builder', 'chain_id': 31337,
      'data': [{'pubkey': SAMPLE_BLS_PUBKEY, 'consolidation_target': EXTERNAL_TARGET}]}, [],
     'at $.data[0].consolidation_target: unexpected key'),
    *[(_validators({'pubkey': SAMPLE_BLS_PUBKEY, 'sweep_threshold': threshold}), [], BAD_THRESHOLD)
      for threshold in ('64', 64.0, True, 0, 31, 8193, None)],
    *[(_validators({'pubkey': SAMPLE_BLS_PUBKEY, 'eb': eb}), [], BAD_EB) for eb in ('32', 32.0, True, 16, 2049, None)],
    ({'role': 'builder', 'chain_id': 31337, 'data': [{'pubkey': SAMPLE_BLS_PUBKEY, 'eb': 32}]}, [],
     'at $.data[0].eb: unexpected key. Allowed keys: pubkey, index'),
    *[(_validators({'pubkey': SAMPLE_BLS_PUBKEY, 'index': index}), [], BAD_INDEX)
      for index in (-1, 2**31, '1', 1.0, False)],
    (_validators({'pubkey': SAMPLE_BLS_PUBKEY, 'index': 0, 'consolidation_target': EXTERNAL_TARGET}), [],
     'at $.data[0].index: not allowed together with consolidation_target'),
    (_validators({'pubkey': SAMPLE_BLS_PUBKEY, 'sweep_threshold': 64, 'consolidation_target': EXTERNAL_TARGET}), [],
     'at $.data[0].sweep_threshold: not allowed together with consolidation_target'),
    (_validators({'pubkey': SAMPLE_BLS_PUBKEY, 'consolidation_target': SAMPLE_BLS_PUBKEY}), [],
     'at $.data[0].consolidation_target: a validator cannot consolidate into itself'),
    (_validators({'pubkey': SAMPLE_BLS_PUBKEY, 'consolidation_target': SECOND_BLS_PUBKEY},
                 {'pubkey': SECOND_BLS_PUBKEY, 'consolidation_target': EXTERNAL_TARGET}), [],
     'at $.data[0].consolidation_target: this target consolidates into another validator'),
    (_validators({'pubkey': SAMPLE_BLS_PUBKEY}, {'pubkey': SAMPLE_BLS_PUBKEY.upper().replace('0X', '0x')}), [],
     'at $.data[1].pubkey: the same public key as $.data[0]'),
    (_validators({'pubkey': SAMPLE_BLS_PUBKEY, 'index': 1}, {'pubkey': SECOND_BLS_PUBKEY, 'index': 1}), [],
     'at $.data[1].index: the same index as $.data[0]'),
    (_validators({'pubkey': SAMPLE_BLS_PUBKEY, 'index': 1}, {'pubkey': SECOND_BLS_PUBKEY}), [],
     'at $.data[1].index: missing index'),
    (_validators({'pubkey': SAMPLE_BLS_PUBKEY}, {'pubkey': SECOND_BLS_PUBKEY, 'index': 1}), [],
     'at $.data[0].index: missing index'),
    (CONSOLIDATION_ONLY, ['--role', 'builder'], '--role builder conflicts with the role "validator"'),
    (CONSOLIDATION_ONLY, ['--bls_pubkeys', SECOND_BLS_PUBKEY], '--bls_pubkeys cannot be combined with --from_json'),
    (CONSOLIDATION_ONLY, ['--num_keys', '1'], '--num_keys cannot be combined with --from_json'),
    (CONSOLIDATION_ONLY, ['--sweep_thresholds', '64'], '--sweep_thresholds cannot be combined with --from_json'),
    (CONSOLIDATION_ONLY, ['--consolidation_targets', 'none'], '--consolidation_targets cannot be combined'),
    (_validators({'pubkey': SAMPLE_BLS_PUBKEY, 'index': 0}), ['--start_index', '0'],
     '--start_index cannot be combined with a --from_json file that gives an index'),
])
def test_from_json_errors(tmp_path: Path, document, args: list[str], error: str) -> None:
    res = _invoke('--folder', str(tmp_path), '--from_json', _json_file(tmp_path, document), *args)
    assert res.exit_code != 0
    assert error in str(res.exception) + res.output
    assert not (tmp_path / DEFAULT_PQ_REGISTRATIONS_FOLDER_NAME).exists()


def test_from_json_consolidations_match_options(tmp_path: Path) -> None:
    by_options, by_json = tmp_path / 'options', tmp_path / 'json'
    by_options.mkdir()
    by_json.mkdir()
    res = _invoke('--folder', str(by_options), '--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SECOND_BLS_PUBKEY}',
                  '--consolidation_targets', EXTERNAL_TARGET)
    assert res.exit_code == 0, res.output
    # The same role as the file's is no conflict
    res = _invoke('--folder', str(by_json), '--role', 'validator', '--from_json', _json_file(tmp_path, _validators(
        {'pubkey': SAMPLE_BLS_PUBKEY, 'consolidation_target': EXTERNAL_TARGET},
        {'pubkey': SECOND_BLS_PUBKEY, 'consolidation_target': EXTERNAL_TARGET})))
    assert res.exit_code == 0, res.output
    assert _entries(by_json) == _entries(by_options)


def _stubbed_run(monkeypatch, tmp_path: Path, *args: str) -> tuple[list[tuple[str, str, int]], str]:
    # Stands in for the keys and signatures: which PQ account, BLS key and threshold each registration gets, and the
    # output
    from ethstaker_deposit.cli import pq_registration as command

    jobs: list[dict] = []
    monkeypatch.setattr(command, 'export_leanxmss_keystores',
                        lambda credentials, *rest: [f'k{i}' for i in range(len(credentials.credentials))])
    monkeypatch.setattr(command, 'run_key_jobs',
                        lambda job, kwargs, label, seconds, workers: jobs.extend(kwargs) or [{}] * len(kwargs))
    monkeypatch.setattr(command, 'export_pq_registration_data_json', lambda *rest: 'file')
    monkeypatch.setattr(command, 'verify_pq_registration_data_json', lambda *rest: True)
    res = _invoke('--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path), *args)
    assert res.exit_code == 0, res.output
    return [(job['credential'].pq_seed_path, '0x' + job['bls_pubkey'].hex(), job['sweep_threshold'])
            for job in jobs], res.output


def _registration_jobs(monkeypatch, tmp_path: Path, *args: str) -> list[tuple[str, str, int]]:
    return _stubbed_run(monkeypatch, tmp_path, *args)[0]


def test_consolidation_exact_total(tmp_path: Path, monkeypatch) -> None:
    document = _validators({'pubkey': SAMPLE_BLS_PUBKEY, 'index': 0, 'sweep_threshold': 4096, 'eb': 2048},
                           {'pubkey': SECOND_BLS_PUBKEY, 'consolidation_target': SAMPLE_BLS_PUBKEY, 'eb': 2000})
    _, output = _stubbed_run(monkeypatch, tmp_path, '--from_json', _json_file(tmp_path, document))
    assert f'Consolidating into {SAMPLE_BLS_PUBKEY}: 4048 ETH in total, sweep threshold 4096 ETH.' in output
    assert 'whole balance moves into its target' in output
    assert 'no effective balance (eb) given' not in output and 'WARNING' not in output


def test_consolidation_assumed_total(tmp_path: Path, monkeypatch) -> None:
    document = _validators({'pubkey': SAMPLE_BLS_PUBKEY, 'index': 0, 'sweep_threshold': 64},
                           {'pubkey': SECOND_BLS_PUBKEY, 'consolidation_target': SAMPLE_BLS_PUBKEY})
    _, output = _stubbed_run(monkeypatch, tmp_path, '--from_json', _json_file(tmp_path, document))
    assert '2 validators have no effective balance (eb) given' in output
    assert 'type 1 (0x01) validators of 32 ETH' in output
    assert 'Consolidating into' not in output


def test_consolidation_full_target_warns(tmp_path: Path, monkeypatch) -> None:
    # Four 2048 ETH validators: 8192 ETH, and about 3.50 ETH of unswept rewards over the 8192 ETH a target takes
    document = _validators({'pubkey': SAMPLE_BLS_PUBKEY, 'index': 0, 'sweep_threshold': 8192, 'eb': 2048},
                           *[{'pubkey': source, 'consolidation_target': SAMPLE_BLS_PUBKEY, 'eb': 2048}
                             for source in _sources(3)])
    _, output = _stubbed_run(monkeypatch, tmp_path, '--from_json', _json_file(tmp_path, document))
    assert f'Consolidating into {SAMPLE_BLS_PUBKEY}: 8192 ETH in total, sweep threshold 8192 ETH.' in output
    assert 'WARNING' in output
    assert 'up to about 8195.50 ETH with unswept rewards (2.6% APR over a 6-day sweep, and up to 1.25 ETH' in output
    assert 'above the 8192 ETH it takes at the switchover, its sweep threshold' in output
    assert 'up to 3.5 ETH stay on it and are swept to its withdrawal address' in output
    assert 'more than the 8192 ETH it takes' not in output


def test_consolidation_over_maximum_in_run(tmp_path: Path, monkeypatch) -> None:
    # Six 2048 ETH validators: 4096 ETH of effective balance does not fit, and is swept with its dust
    document = _validators({'pubkey': SAMPLE_BLS_PUBKEY, 'index': 0, 'sweep_threshold': 8192, 'eb': 2048},
                           *[{'pubkey': source, 'consolidation_target': SAMPLE_BLS_PUBKEY, 'eb': 2048}
                             for source in _sources(5)])
    _, output = _stubbed_run(monkeypatch, tmp_path, '--from_json', _json_file(tmp_path, document))
    assert f'Consolidating into {SAMPLE_BLS_PUBKEY}: 12288 ETH in total, sweep threshold 8192 ETH.' in output
    assert 'have 12288 ETH of effective balance, 4096 ETH more than the 8192 ETH it takes at the switchover' in output
    assert '4096 ETH of effective balance, and up to about 4101.2 ETH in all with unswept rewards' in output


def test_no_threshold_keeps_type_1_default(tmp_path: Path, monkeypatch) -> None:
    # Without --from_json every validator is taken as 0x01: a target without a threshold takes 32 ETH
    _, output = _stubbed_run(monkeypatch, tmp_path, '--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SECOND_BLS_PUBKEY}',
                             '--consolidation_targets', f'self,{SAMPLE_BLS_PUBKEY}')
    assert f'{SAMPLE_BLS_PUBKEY} has no sweep threshold, so it keeps the default of a 0x01 validator, 32 ETH' in output
    assert 'give it a sweep threshold of at least 65 ETH, at most 8192.' in output
    assert 'have 64 ETH of effective balance, 32 ETH more than the 32 ETH it takes at the switchover' in output
    assert '32 ETH of effective balance, and up to about 32.0 ETH in all with unswept rewards' in output


def test_no_threshold_keeps_type_2_default(tmp_path: Path, monkeypatch) -> None:
    # An eb above 32 ETH makes the target 0x02: without a threshold it takes 2048 ETH
    document = _validators({'pubkey': SAMPLE_BLS_PUBKEY, 'index': 0, 'eb': 2000},
                           {'pubkey': SECOND_BLS_PUBKEY, 'consolidation_target': SAMPLE_BLS_PUBKEY, 'eb': 100})
    _, output = _stubbed_run(monkeypatch, tmp_path, '--from_json', _json_file(tmp_path, document))
    assert 'keeps the default of a 0x02 validator, 2048 ETH' in output
    assert 'give it a sweep threshold of at least 2103 ETH' in output
    assert 'have 2100 ETH of effective balance, 52 ETH more than the 2048 ETH it takes at the switchover' in output
    assert '52 ETH of effective balance, and up to about 54.5 ETH in all with unswept rewards' in output
    assert 'Consolidating into' not in output


def test_advised_threshold_gives_no_warning(tmp_path: Path, monkeypatch) -> None:
    _, output = _stubbed_run(monkeypatch, tmp_path, '--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SECOND_BLS_PUBKEY}',
                             '--consolidation_targets', f'self,{SAMPLE_BLS_PUBKEY}', '--sweep_thresholds', '65,none')
    assert 'WARNING' not in output


def test_consolidation_over_threshold_warns(tmp_path: Path, monkeypatch) -> None:
    # A threshold below the total is no error: the target takes up to its threshold, and the rest is swept
    document = _validators({'pubkey': SAMPLE_BLS_PUBKEY, 'index': 0, 'sweep_threshold': 2048, 'eb': 2048},
                           {'pubkey': SECOND_BLS_PUBKEY, 'consolidation_target': SAMPLE_BLS_PUBKEY, 'eb': 17})
    _, output = _stubbed_run(monkeypatch, tmp_path, '--from_json', _json_file(tmp_path, document))
    assert f'Consolidating into {SAMPLE_BLS_PUBKEY}: 2065 ETH in total, sweep threshold 2048 ETH.' in output
    assert 'have 2065 ETH of effective balance, 17 ETH more than the 2048 ETH it takes at the switchover' in output
    assert '17 ETH of effective balance, and up to about 19.1 ETH in all with unswept rewards' in output


def test_threshold_below_target_eb_fills_to_eb(tmp_path: Path, monkeypatch) -> None:
    # The fork raises a threshold of 64 to the target's own 2000 ETH: only the source's 100 ETH does not fit
    document = _validators({'pubkey': SAMPLE_BLS_PUBKEY, 'index': 0, 'sweep_threshold': 64, 'eb': 2000},
                           {'pubkey': SECOND_BLS_PUBKEY, 'consolidation_target': SAMPLE_BLS_PUBKEY, 'eb': 100})
    _, output = _stubbed_run(monkeypatch, tmp_path, '--from_json', _json_file(tmp_path, document))
    assert 'have 2100 ETH of effective balance, 100 ETH more than the 2000 ETH it takes at the switchover' in output
    assert '100 ETH of effective balance, and up to about 102.5 ETH in all with unswept rewards' in output


def test_consolidation_below_maximum_warns(tmp_path: Path, monkeypatch) -> None:
    # 248 0x02 validators of 33 ETH: 8184 ETH, under the limit with rewards alone, but each is never swept and can hold
    # 1.25 ETH more, 8494 ETH
    document = _validators({'pubkey': SAMPLE_BLS_PUBKEY, 'index': 0, 'sweep_threshold': 8184, 'eb': 33},
                           *[{'pubkey': source, 'consolidation_target': SAMPLE_BLS_PUBKEY, 'eb': 33}
                             for source in _sources(247)])
    _, output = _stubbed_run(monkeypatch, tmp_path, '--from_json', _json_file(tmp_path, document))
    assert f'Consolidating into {SAMPLE_BLS_PUBKEY}: 8184 ETH in total' in output
    assert 'up to about 8494.00 ETH' in output
    assert 'up to 310.0 ETH stay on it and are swept to its withdrawal address' in output


@pytest.mark.parametrize('first, reordered', [(True, False), (False, True)])
def test_consolidation_reorder_notice(tmp_path: Path, monkeypatch, first: bool, reordered: bool) -> None:
    target = {'pubkey': SAMPLE_BLS_PUBKEY, 'sweep_threshold': 64}
    source = {'pubkey': SECOND_BLS_PUBKEY, 'consolidation_target': SAMPLE_BLS_PUBKEY}
    document = _validators(*((target, source) if first else (source, target)))
    _, output = _stubbed_run(monkeypatch, tmp_path, '--from_json', _json_file(tmp_path, document))
    assert ('not in the order of your input' in output) is reordered


def test_from_json_positional_indices_skip_consolidations(tmp_path: Path, monkeypatch) -> None:
    document = _validators({'pubkey': SAMPLE_BLS_PUBKEY},
                           {'pubkey': SECOND_BLS_PUBKEY, 'consolidation_target': EXTERNAL_TARGET},
                           {'pubkey': THIRD_BLS_PUBKEY, 'sweep_threshold': 8191})
    expected = [('m/5326/3600/31337/0/5', SAMPLE_BLS_PUBKEY, 0), ('m/5326/3600/31337/0/7', THIRD_BLS_PUBKEY, 8191)]
    assert _registration_jobs(monkeypatch, tmp_path, '--start_index', '5',
                              '--from_json', _json_file(tmp_path, document)) == expected
    # The same as the options
    assert _registration_jobs(monkeypatch, tmp_path, '--start_index', '5',
                              '--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SECOND_BLS_PUBKEY},{THIRD_BLS_PUBKEY}',
                              '--consolidation_targets', f'none,{EXTERNAL_TARGET},none',
                              '--sweep_thresholds', '0,0,8191') == expected


def test_from_json_explicit_indices_in_any_order(tmp_path: Path, monkeypatch) -> None:
    document = _validators({'pubkey': THIRD_BLS_PUBKEY, 'index': 7, 'sweep_threshold': 8191},
                           {'pubkey': SECOND_BLS_PUBKEY, 'consolidation_target': EXTERNAL_TARGET},
                           {'pubkey': SAMPLE_BLS_PUBKEY, 'index': 5})
    assert _registration_jobs(monkeypatch, tmp_path, '--from_json', _json_file(tmp_path, document)) == [
        ('m/5326/3600/31337/0/7', THIRD_BLS_PUBKEY, 8191), ('m/5326/3600/31337/0/5', SAMPLE_BLS_PUBKEY, 0)]


@pytest.mark.parametrize('data, path', [
    ([{'pubkey': SAMPLE_BLS_PUBKEY, 'index': 3}], 'm/5326/3600/31337/1/3'),
    ([{'pubkey': SAMPLE_BLS_PUBKEY}], 'm/5326/3600/31337/1/0'),
])
def test_from_json_builder(tmp_path: Path, monkeypatch, data: list[dict], path: str) -> None:
    document = {'role': 'builder', 'chain_id': 31337, 'data': data}
    assert _registration_jobs(monkeypatch, tmp_path, '--from_json', _json_file(tmp_path, document)) == [
        (path, SAMPLE_BLS_PUBKEY, 0)]


def test_from_json_signs_registrations_and_consolidations(tmp_path: Path) -> None:
    document = _validators({'pubkey': SECOND_BLS_PUBKEY, 'consolidation_target': _pubkey(3)},
                           {'pubkey': _pubkey(3), 'index': 3, 'sweep_threshold': 8191})
    res = _invoke('--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path),
                  '--from_json', _json_file(tmp_path, document))
    assert res.exit_code == 0, res.output
    assert [f.name.rsplit('-', 1)[0] for f in (tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME).glob('keystore-*')] == [
        'keystore-m_5326_3600_31337_0_3']
    registration, consolidation = _entries(tmp_path)
    assert registration['bls_pubkey'] == _pubkey(3) and registration['sweep_threshold'] == 8191
    assert _calldata(registration)[128:130] == (8191).to_bytes(2, 'big')
    assert (consolidation['bls_pubkey'], consolidation['target_pubkey']) == (SECOND_BLS_PUBKEY, _pubkey(3))
    for entry in (registration, consolidation):
        assert verify_pq_registration_entry(entry, _devnet_setting()) is True


def _invoke_interactive(*args: str, answer: str):
    # Empty answers take each prompt's default; the symlink warning's default is to abort. The keystore password is
    # confirmed after the start index, sweep threshold and consolidation target questions
    return CliRunner().invoke(cli, [
        '--language', 'english',
        'pq-registration',
        '--devnet_chain_setting', DEVNET_JSON,
        '--mnemonic', MNEMONIC_24,
        '--keystore_password', PASSWORD,
        '--devnet_leanxmss_leaves', '16',
        '--role', 'validator',
        *args,
    ], input=answer)


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
def test_symlinked_registrations_folder_warns_before_building(tmp_path: Path, monkeypatch) -> None:
    from ethstaker_deposit.cli import pq_registration as command
    monkeypatch.setattr(command, 'export_leanxmss_keystores', lambda *rest: pytest.fail('keys were built'))
    target = tmp_path / 'target'
    target.mkdir()
    link = tmp_path / 'link'
    link.symlink_to(target, target_is_directory=True)
    keys = tmp_path / 'keys'
    keys.mkdir()

    res = _invoke_interactive('--num_keys', '1', '--folder', str(keys), '--pq_registrations_folder', str(link),
                              answer='\n' * 3 + PASSWORD + '\n' * 10)

    assert res.exit_code == 1
    assert 'WARNING: Output directory contains a symbolic link' in res.stderr
    assert not (keys / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME).exists()


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
def test_symlinked_keystores_folder_warns(tmp_path: Path, monkeypatch) -> None:
    from ethstaker_deposit.cli import pq_registration as command
    monkeypatch.setattr(command, '_find_pq_keystores', lambda *rest: pytest.fail('keystores were read'))
    target = tmp_path / 'target'
    target.mkdir()
    link = tmp_path / 'link'
    link.symlink_to(target, target_is_directory=True)
    regs = tmp_path / 'regs'
    regs.mkdir()

    res = _invoke_interactive('--num_keys', '1', '--pq_keystores_folder', str(link),
                              '--pq_registrations_folder', str(regs), answer='\n' * 3 + PASSWORD + '\n' * 10)

    assert res.exit_code == 1
    assert 'WARNING: Output directory contains a symbolic link' in res.stderr


NEW_MNEMONIC = (
    'legal winner thank year wave sausage worth useful legal winner thank year '
    'wave sausage worth useful legal winner thank year wave sausage worth title'
)


def _invoke_prompted(tmp_path: Path, monkeypatch, args: list[str], inputs: list[str]):
    monkeypatch.setattr('ethstaker_deposit.cli.new_mnemonic.get_mnemonic',
                        lambda language, words_path, entropy=None: NEW_MNEMONIC)
    return CliRunner().invoke(cli, [
        '--language', 'english',
        'pq-registration',
        '--devnet_chain_setting', DEVNET_JSON,
        '--keystore_password', PASSWORD,
        '--devnet_leanxmss_leaves', '16',
        '--role', 'validator',
        '--start_index', '0',
        '--folder', str(tmp_path),
        *args,
    ], input='\n'.join([PASSWORD, *inputs]) + '\n')


@pytest.mark.parametrize('pubkeys', [
    ['--bls_pubkeys', SAMPLE_BLS_PUBKEY, '--sweep_thresholds', 'none', '--consolidation_targets', 'none'],
    None,  # --from_json
])
def test_new_mnemonic_seeds_the_pq_keys(tmp_path: Path, monkeypatch, pubkeys: list[str] | None) -> None:
    if pubkeys is None:
        json_file = tmp_path / 'batch.json'
        json_file.write_text(json.dumps(_validators({'pubkey': SAMPLE_BLS_PUBKEY})))
        pubkeys = ['--from_json', str(json_file)]
    # Not "new" at first, the language by default, a mistyped mnemonic, then the right one
    res = _invoke_prompted(tmp_path, monkeypatch, pubkeys,
                           ['maybe', 'new', '', '', 'abandon ' * 23 + 'art', '', NEW_MNEMONIC, '', ''])
    assert res.exit_code == 0, res.output
    assert 'Please answer existing or new.' in res.output
    assert 'derives the post-quantum keys of these registrations' in res.output
    assert 'ONLY way to retrieve your deposit' not in res.output
    [entry] = _entries(tmp_path)
    assert entry['bls_pubkey'] == SAMPLE_BLS_PUBKEY
    assert verify_pq_registration_entry(entry, _devnet_setting(31337)) is True
    assert_leanxmss_keystores(str(tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME), NEW_MNEMONIC, PASSWORD,
                              ['m/5326/3600/31337/0/0'])


def test_new_mnemonic_refuses_a_mnemonic_password(tmp_path: Path, monkeypatch) -> None:
    res = _invoke_prompted(tmp_path, monkeypatch, [
        '--bls_pubkeys', SAMPLE_BLS_PUBKEY, '--sweep_thresholds', 'none', '--consolidation_targets', 'none',
        '--mnemonic_password', 'TREZOR'], ['new'])
    assert res.exit_code == 1
    assert 'not allowed when generating a new mnemonic' in str(res.exception)
    assert 'This is your new mnemonic' not in res.output


@pytest.mark.parametrize('pubkeys', [False, True])
def test_mnemonic_source_asked_only_when_pubkeys_given(tmp_path: Path, monkeypatch, pubkeys: bool) -> None:
    args = ['--sweep_thresholds', 'none', '--consolidation_targets', 'none']
    args += ['--bls_pubkeys', SAMPLE_BLS_PUBKEY] if pubkeys else ['--num_keys', '1']
    inputs = (['existing'] if pubkeys else []) + [MNEMONIC_24, MNEMONIC_24, '']
    res = _invoke_prompted(tmp_path, monkeypatch, args, inputs)
    assert res.exit_code == 0, res.output
    assert ('generate a new one' in res.output) == pubkeys
    assert ('To generate a new mnemonic' in res.output) != pubkeys
    # The banner, which clears the screen, comes before the keys are derived, so their progress stays visible
    assert res.output.index('Creating your post-quantum registration files') < res.output.index('Creating your keys')
    assert_leanxmss_keystores(str(tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME), MNEMONIC_24, PASSWORD,
                              ['m/5326/3600/31337/0/0'])


def test_existing_mnemonic_is_typed_twice(tmp_path: Path, monkeypatch) -> None:
    abbreviated = ' '.join(word[:4] for word in MNEMONIC_24.split())
    # A typo, then another valid mnemonic the second time, then the right one twice, abbreviated once
    res = _invoke_prompted(
        tmp_path, monkeypatch,
        ['--bls_pubkeys', SAMPLE_BLS_PUBKEY, '--sweep_thresholds', 'none', '--consolidation_targets', 'none'],
        ['existing', MNEMONIC_24 + ' typo', NEW_MNEMONIC, MNEMONIC_24, MNEMONIC_24, abbreviated, ''])
    assert res.exit_code == 0, res.output
    assert 'That is not a valid mnemonic' in res.output
    assert 'The two mnemonics you entered do not match' in res.output
    assert_leanxmss_keystores(str(tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME), MNEMONIC_24, PASSWORD,
                              ['m/5326/3600/31337/0/0'])


@pytest.mark.parametrize('args, error', [
    (['--sweep_thresholds', '64,64,64', '--consolidation_targets', 'none'], '--sweep_thresholds has 3 values'),
    (['--sweep_thresholds', '64,64', '--consolidation_targets', f'none,{SAMPLE_BLS_PUBKEY}'],
     'cannot have a sweep threshold'),
    (['--sweep_thresholds', 'none', '--consolidation_targets', f'{SECOND_BLS_PUBKEY},{EXTERNAL_TARGET}'],
     'consolidates into a target that consolidates into another validator'),
    (['--sweep_thresholds', 'none', '--consolidation_targets', f'{SECOND_BLS_PUBKEY},{SAMPLE_BLS_PUBKEY}'],
     'consolidates into a target that consolidates into another validator'),
])
def test_input_errors_come_before_the_mnemonic(tmp_path: Path, monkeypatch, args: list[str], error: str) -> None:
    # No input for the mnemonic question: the run must fail before it
    res = _invoke_prompted(tmp_path, monkeypatch,
                           ['--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SECOND_BLS_PUBKEY}', *args], [])
    assert res.exit_code == 1
    assert error in str(res.exception)
    assert 'generate a new one' not in res.output
    assert not list(tmp_path.iterdir())


def test_consolidations_only_need_no_mnemonic_or_password(tmp_path: Path) -> None:
    res = CliRunner().invoke(cli, [
        '--language', 'english', '--non_interactive', 'pq-registration',
        '--devnet_chain_setting', DEVNET_JSON,
        '--bls_pubkeys', SECOND_BLS_PUBKEY, '--consolidation_targets', SAMPLE_BLS_PUBKEY,
        '--folder', str(tmp_path),
    ])
    assert res.exit_code == 0, res.output
    [entry] = _entries(tmp_path)
    assert entry['target_pubkey'] == SAMPLE_BLS_PUBKEY
    assert not (tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME).exists()


def test_reuse_asks_for_the_existing_mnemonic(tmp_path: Path, monkeypatch) -> None:
    keystores, _ = _build_validators(tmp_path)
    res = _invoke_prompted(tmp_path, monkeypatch, [
        '--bls_pubkeys', f'{SAMPLE_BLS_PUBKEY},{SECOND_BLS_PUBKEY}', '--sweep_thresholds', 'none',
        '--consolidation_targets', 'none', '--pq_keystores_folder', str(keystores),
        '--pq_registrations_folder', str(tmp_path)], [MNEMONIC_24, ''])
    assert res.exit_code == 0, res.output
    assert 'generate a new one' not in res.output
    # The keystores are checked against the mnemonic: no need to type it twice
    assert 'Repeat your mnemonic' not in res.output


def test_consolidations_only_ask_nothing(tmp_path: Path) -> None:
    res = CliRunner().invoke(cli, [
        '--language', 'english', 'pq-registration', '--devnet_chain_setting', DEVNET_JSON, '--role', 'validator',
        '--bls_pubkeys', SECOND_BLS_PUBKEY, '--sweep_thresholds', 'none', '--consolidation_targets', SAMPLE_BLS_PUBKEY,
        '--folder', str(tmp_path),
    ], input='\n')  # the final pause
    assert res.exit_code == 0, res.output
    assert 'password' not in res.output and 'mnemonic' not in res.output
    [entry] = _entries(tmp_path)
    assert entry['target_pubkey'] == SAMPLE_BLS_PUBKEY


def test_registration_needs_a_password_in_non_interactive_mode(tmp_path: Path) -> None:
    res = CliRunner().invoke(cli, [
        '--language', 'english', '--non_interactive', 'pq-registration', '--devnet_chain_setting', DEVNET_JSON,
        '--mnemonic', MNEMONIC_24, '--bls_pubkeys', SAMPLE_BLS_PUBKEY, '--devnet_leanxmss_leaves', '16',
        '--folder', str(tmp_path),
    ])
    assert res.exit_code == 1
    assert '--keystore_password is required' in str(res.exception)
    assert not list(tmp_path.iterdir())


def test_password_is_asked_before_the_mnemonic(tmp_path: Path, monkeypatch) -> None:
    res = CliRunner().invoke(cli, [
        '--language', 'english', 'pq-registration', '--devnet_chain_setting', DEVNET_JSON, '--role', 'validator',
        '--num_keys', '1', '--start_index', '0', '--sweep_thresholds', 'none', '--consolidation_targets', 'none',
        '--devnet_leanxmss_leaves', '16', '--folder', str(tmp_path),
    ], input='\n'.join(['short', PASSWORD, 'mismatch-password', PASSWORD, PASSWORD,
                        MNEMONIC_24, MNEMONIC_24, '']) + '\n')
    assert res.exit_code == 0, res.output
    assert 'The password length should be at least 12' in res.output
    assert 'do not match' in res.output
    assert res.output.index('Repeat your keystore password') < res.output.index('Please enter your mnemonic')
    assert_leanxmss_keystores(str(tmp_path / DEFAULT_VALIDATOR_KEYS_FOLDER_NAME), MNEMONIC_24, PASSWORD,
                              ['m/5326/3600/31337/0/0'])


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='Symbolic links are not supported')
def test_folder_warning_comes_before_a_new_mnemonic(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / 'target'
    target.mkdir()
    link = tmp_path / 'link'
    link.symlink_to(target, target_is_directory=True)
    # The password confirmation, then no to the warning: the run stops before the mnemonic question
    res = _invoke_prompted(tmp_path, monkeypatch, [
        '--bls_pubkeys', SAMPLE_BLS_PUBKEY, '--sweep_thresholds', 'none', '--consolidation_targets', 'none',
        '--pq_registrations_folder', str(link)], ['n'])
    assert res.exit_code == 1
    assert 'WARNING: Output directory contains a symbolic link' in res.stderr
    assert 'generate a new one' not in res.output


@pytest.mark.parametrize('chain_id, builtin_name', [(1, 'mainnet'), (100, 'gnosis'), (560048, 'hoodi')])
def test_devnet_setting_with_builtin_chain_id_rejects_pruned_leaves(
    tmp_path: Path, chain_id: int, builtin_name: str
) -> None:
    custom_setting = json.dumps({
        'network_name': f'custom-{builtin_name}',
        'genesis_fork_version': '10000138',
        'exit_fork_version': '40000138',
        'genesis_validator_root': '11' * 32,
        'chain_id': chain_id,
    })
    res = CliRunner().invoke(cli, [
        '--language', 'english', '--non_interactive', 'pq-registration',
        '--devnet_chain_setting', custom_setting,
        '--mnemonic', MNEMONIC_24,
        '--keystore_password', PASSWORD,
        '--num_keys', '1',
        '--devnet_leanxmss_leaves', '16',
        '--folder', str(tmp_path),
    ])
    assert res.exit_code == 1
    assert f"forbidden on built-in chain '{builtin_name}'" in str(res.exception)
    assert not list(tmp_path.iterdir())
