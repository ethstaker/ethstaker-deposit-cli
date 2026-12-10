import pytest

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


def test_full_keygen_warns_hours(monkeypatch, capsys, exports) -> None:
    monkeypatch.setattr(generate_keys.os, 'cpu_count', lambda: 2)
    generate_keys.export_leanxmss_keystores(credential_list(3), 'password', 'folder', 0)
    output = capsys.readouterr().out
    # 3 keys on 2 cores is 2 rounds of 17 hours
    assert 'about 34 hours for 3 key(s) on 2 CPU core(s)' in output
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
