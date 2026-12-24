from multiprocessing.pool import ThreadPool

import pytest

from ethstaker_deposit import credentials as credentials_module
from ethstaker_deposit.cli import generate_keys
from ethstaker_deposit.credentials import Credential, CredentialList
from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.settings import EphemerySetting, MainnetSetting
from ethstaker_deposit.utils.constants import ETH2GWEI

MNEMONIC = 'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about'


def credential_list(num_keys: int, chain_setting=MainnetSetting, devnet_leanxmss_leaves=None) -> CredentialList:
    return CredentialList([
        Credential(
            mnemonic=MNEMONIC,
            mnemonic_password='',
            index=index,
            amount=32 * ETH2GWEI,
            chain_setting=chain_setting,
            hex_withdrawal_address='0x00000000219ab540356cBB839Cbe05303d7705Fa',
            devnet_leanxmss_leaves=devnet_leanxmss_leaves,
        )
        for index in range(num_keys)
    ])


@pytest.fixture
def exports(monkeypatch) -> list[bool]:
    '''
    Records leanXMSS exports instead of building keys, which takes hours for a full key.
    '''
    calls: list[bool] = []
    monkeypatch.setattr(generate_keys, 'leanxmss_available', lambda: True)
    monkeypatch.setattr(generate_keys, 'leanxmss_cpu_supported', lambda: True)
    monkeypatch.setattr(CredentialList, 'export_keystores', lambda self, **kwargs: calls.append(kwargs['pq']) or [])
    monkeypatch.setattr(CredentialList, 'verify_keystores', lambda self, **kwargs: True)
    return calls


def test_full_keygen_warns_measured_time(monkeypatch, capsys, exports) -> None:
    monkeypatch.setattr(generate_keys, 'physical_cores', lambda: [[0, 1], [2, 3]])
    monkeypatch.setattr(generate_keys, 'leanxmss_key_seconds', lambda: 15 * 3600 + 20 * 60)
    generate_keys.export_leanxmss_keystores(credential_list(3), 'password', 'folder', 0)
    output = capsys.readouterr().out
    # 3 keys on 2 cores is 2 rounds of the 15 h 20 min this machine measured
    assert 'about 30 h 40 min for 3 key(s) on 2 CPU core(s)' in output
    # 2 keys at a time at 0.5 GB each
    assert 'up to about 1 GB of memory' in output
    assert '--devnet_leanxmss_leaves' in output
    assert exports == [True]


class FakeGpu:
    def __init__(self, name: str, seconds: float):
        self.name, self.seconds, self.closed = name, seconds, False

    def close(self) -> None:
        self.closed = True


def test_gpu_keygen_warns_measured_time(monkeypatch, capsys, exports) -> None:
    gpus = [FakeGpu('cuda:0 (Fast GPU)', 5 * 60), FakeGpu('cuda:1 (Slow GPU)', 10 * 60)]

    def open_devices(limit, waiting):
        assert limit == 3  # no more GPUs than keys
        waiting('cuda:1')
        return gpus

    monkeypatch.setattr(generate_keys, 'leanxmss_key_seconds', None)  # the CPU is not timed
    monkeypatch.setattr(generate_keys, 'open_devices', open_devices)
    monkeypatch.setattr(generate_keys, 'leanxmss_key_gpu_seconds', lambda device: device.seconds)
    monkeypatch.setattr(CredentialList, 'export_keystores',
                        lambda self, **kwargs: exports.append(kwargs['gpu_devices']) or [])
    generate_keys.export_leanxmss_keystores(credential_list(3), 'password', 'folder', 0, use_gpu=True)
    output = capsys.readouterr().out
    assert 'Waiting for another run that is using cuda:1 to finish.' in output
    # The fast GPU builds keys 1 and 3 while the slow one builds key 2
    assert 'on cuda:0 (Fast GPU), cuda:1 (Slow GPU) takes about 10 min for 3 key(s)' in output
    assert 'up to about 2.5 GB of RAM' in output
    assert exports == [gpus]
    assert all(gpu.closed for gpu in gpus)


def test_gpu_keygen_without_gpu_stops_before_building(monkeypatch, exports) -> None:
    def no_gpu(limit, waiting):
        raise generate_keys.GpuError('No usable GPU.')

    monkeypatch.setattr(generate_keys, 'open_devices', no_gpu)
    with pytest.raises(ValidationError, match='No usable GPU'):
        generate_keys.export_leanxmss_keystores(credential_list(1), 'password', 'folder', 0, use_gpu=True)
    assert exports == []


def test_gpu_keygen_reuses_caller_devices_without_closing(monkeypatch, exports) -> None:
    gpus = [FakeGpu('cuda:0 (Fast GPU)', 5 * 60)]
    monkeypatch.setattr(generate_keys, 'open_devices', lambda *args: pytest.fail('reopened GPU'))
    monkeypatch.setattr(generate_keys, 'leanxmss_key_gpu_seconds', lambda device: device.seconds)
    monkeypatch.setattr(CredentialList, 'export_keystores',
                        lambda self, **kwargs: exports.append(kwargs['gpu_devices']) or [])
    generate_keys.export_leanxmss_keystores(credential_list(1), 'password', 'folder', 0, use_gpu=True, devices=gpus)
    assert exports == [gpus]
    assert not gpus[0].closed


def test_full_keygen_warns_cores_used(monkeypatch, capsys, exports) -> None:
    monkeypatch.setattr(generate_keys, 'physical_cores', lambda: [[0, 1], [2, 3], [4, 5], [6, 7]])
    monkeypatch.setattr(generate_keys, 'leanxmss_key_seconds', lambda: 15 * 3600 + 20 * 60)
    generate_keys.export_leanxmss_keystores(credential_list(1), 'password', 'folder', 0)
    # One key builds on one core, whatever the others do
    assert 'about 15 h 20 min for 1 key(s) on 1 CPU core(s)' in capsys.readouterr().out


def test_devnet_keygen_warns_devnet_only(capsys, exports) -> None:
    generate_keys.export_leanxmss_keystores(credential_list(1, devnet_leanxmss_leaves=16), 'password', 'folder', 0)
    output = capsys.readouterr().out
    assert 'DEVNET ONLY' in output and 'hours' not in output
    assert exports == [True]


def test_unsupported_chain_skips(capsys, exports) -> None:
    generate_keys.export_leanxmss_keystores(credential_list(1, EphemerySetting), 'password', 'folder', 0)
    assert 'No leanXMSS keystores were created' in capsys.readouterr().out
    assert exports == []


def test_devnet_without_genesis_validators_root_is_refused(exports) -> None:
    setting = MainnetSetting._replace(NETWORK_NAME='devnet', GENESIS_VALIDATORS_ROOT=None)
    with pytest.raises(ValidationError, match='genesis_validator_root'):
        generate_keys.export_leanxmss_keystores(credential_list(1, setting, 16), 'password', 'folder', 0)
    assert exports == []


def test_unavailable_library_skips(monkeypatch, capsys, exports) -> None:
    monkeypatch.setattr(generate_keys, 'leanxmss_available', lambda: False)
    generate_keys.export_leanxmss_keystores(credential_list(1), 'password', 'folder', 0)
    assert 'py-lean-pq' in capsys.readouterr().out
    assert exports == []


def test_cpu_without_avx2_skips(monkeypatch, capsys, exports) -> None:
    monkeypatch.setattr(generate_keys, 'leanxmss_cpu_supported', lambda: False)
    generate_keys.export_leanxmss_keystores(credential_list(1), 'password', 'folder', 0)
    output = capsys.readouterr().out
    assert 'AVX2' in output
    assert 'takes hours' not in output
    assert exports == []


def test_failed_verification_raises(monkeypatch, exports) -> None:
    monkeypatch.setattr(CredentialList, 'verify_keystores', lambda self, **kwargs: False)
    with pytest.raises(ValidationError):
        generate_keys.export_leanxmss_keystores(credential_list(1, devnet_leanxmss_leaves=16), 'password', 'f', 0)


@pytest.mark.parametrize('seconds, expected', [
    (0, '1 min'), (-5, '1 min'), (59, '1 min'), (61, '2 min'), (3600, '1 h 0 min'), (3601, '1 h 1 min'),
    (17 * 3600, '17 h 0 min'),
])
def test_format_duration_rounds_up(seconds, expected) -> None:
    assert credentials_module.format_duration(seconds) == expected


def test_run_key_jobs_one_key_per_core(monkeypatch) -> None:
    # Threads stand in for the pinned processes, which would not see these patches
    pools = []

    def pool(workers=None, initializer=None, initargs=()):
        pools.append(workers)
        return ThreadPool(workers, initializer, initargs)
    pinned: list[list[int]] = []
    monkeypatch.setattr(credentials_module.multiprocessing, 'Pool', pool)
    monkeypatch.setattr(credentials_module.signal, 'signal', lambda *args: None)  # main thread only
    monkeypatch.setattr(credentials_module, 'physical_cores', lambda: [[0, 1], [2, 3], [4, 5]])
    monkeypatch.setattr(credentials_module, 'pin_to_cpus', pinned.append)
    lowered: list[None] = []
    monkeypatch.setattr(credentials_module, 'lower_priority', lambda: lowered.append(None))
    monkeypatch.setattr(credentials_module, '_leanxmss_baseline', lambda: 0.001)
    monkeypatch.setattr(credentials_module, '_vrf_baseline', lambda: 0.002)

    def job(kwargs):
        return f"keystore-{kwargs['index']}"

    assert credentials_module.run_key_jobs(job, [{'index': i} for i in range(5)], 'label', 60) == [
        f'keystore-{i}' for i in range(5)]
    assert pools == [3] and sorted(pinned) == [[0], [2], [4]] and len(lowered) == 3

    pinned.clear()
    assert credentials_module.run_key_jobs(job, [{'index': 0}], 'label', 60) == ['keystore-0']
    assert pools == [3, 1] and pinned == [[0]]

    # The baseline runs on one thread of the first core, scaled from its 2^22 leaves to 2^32
    pinned.clear()
    assert credentials_module.leanxmss_key_seconds() == pytest.approx(0.001 * 1024)
    assert pools == [3, 1, 1] and pinned == [[0]]
    pinned.clear()
    assert credentials_module.leanxmss_key_seconds(vrf=True) == pytest.approx(0.002 * 1024)
    assert pools == [3, 1, 1, 1] and pinned == [[0]] and len(lowered) == 6

    # Without a time per job, jobs are counted, not pinned
    pinned.clear()
    assert credentials_module.run_key_jobs(job, [{'index': i} for i in range(3)], 'label') == [
        f'keystore-{i}' for i in range(3)]
    assert pools == [3, 1, 1, 1, None] and pinned == []
