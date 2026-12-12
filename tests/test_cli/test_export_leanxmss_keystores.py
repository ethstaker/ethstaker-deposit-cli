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


@pytest.mark.parametrize('avx512, hours', [(True, 32), (False, 48)])
def test_full_keygen_warns_hours(monkeypatch, capsys, exports, avx512: bool, hours: int) -> None:
    monkeypatch.setattr(generate_keys, 'physical_cores', lambda: [[0, 1], [2, 3]])
    monkeypatch.setattr(generate_keys, 'leanxmss_avx512', lambda: avx512)
    generate_keys.export_leanxmss_keystores(credential_list(3), 'password', 'folder', 0)
    output = capsys.readouterr().out
    # 3 keys on 2 cores is 2 rounds of 16 hours with AVX-512, of 24 with AVX2
    assert f'about {hours} hours for 3 key(s) on 2 CPU core(s)' in output
    # 2 keys at a time at 0.5 GB each
    assert 'up to about 1 GB of memory' in output
    assert '--devnet_leanxmss_leaves' in output
    assert exports == [True]


def test_devnet_keygen_warns_devnet_only(capsys, exports) -> None:
    generate_keys.export_leanxmss_keystores(credential_list(1, devnet_leanxmss_leaves=16), 'password', 'folder', 0)
    output = capsys.readouterr().out
    assert 'DEVNET ONLY' in output and 'hours' not in output
    assert exports == [True]


def test_unsupported_chain_skips(capsys, exports) -> None:
    generate_keys.export_leanxmss_keystores(credential_list(1, EphemerySetting), 'password', 'folder', 0)
    assert 'No leanXMSS keystores were created' in capsys.readouterr().out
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
    (0, (0, 1)), (-5, (0, 1)), (59, (0, 1)), (61, (0, 2)), (3600, (1, 0)), (3601, (1, 1)), (17 * 3600, (17, 0)),
])
def test_hours_minutes_rounds_up(seconds, expected) -> None:
    assert credentials_module.hours_minutes(seconds) == expected


def test_build_leanxmss_keystores_one_key_per_core(monkeypatch) -> None:
    # Threads stand in for the pinned processes, which would not see these patches
    pools = []

    def pool(workers, initializer, initargs):
        pools.append(workers)
        return ThreadPool(workers, initializer, initargs)
    pinned: list[list[int]] = []
    monkeypatch.setattr(credentials_module.multiprocessing, 'Pool', pool)
    monkeypatch.setattr(credentials_module.signal, 'signal', lambda *args: None)  # main thread only
    monkeypatch.setattr(credentials_module, 'physical_cores', lambda: [[0, 1], [2, 3], [4, 5]])
    monkeypatch.setattr(credentials_module, 'pin_to_cpus', pinned.append)
    monkeypatch.setattr(credentials_module, '_leanxmss_baseline', lambda: 0.001)
    monkeypatch.setattr(credentials_module, '_keystore_exporter', lambda kwargs: f"keystore-{kwargs['index']}")

    assert credentials_module.build_leanxmss_keystores([{'index': i} for i in range(5)]) == [
        f'keystore-{i}' for i in range(5)]
    assert pools == [3] and sorted(pinned) == [[0], [2], [4]]

    pinned.clear()
    assert credentials_module.build_leanxmss_keystores([{'index': 0}]) == ['keystore-0']
    assert pools == [3, 1] and pinned == [[0]]
