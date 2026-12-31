import json
import os
import time

import pytest
from click.testing import CliRunner

from ethstaker_deposit.credentials import Credential
from ethstaker_deposit.deposit import cli
from ethstaker_deposit.key_handling.keystore import LeanXmssPbkdf2Keystore, LeanXmssScryptKeystore
from ethstaker_deposit.settings import get_chain_setting
from ethstaker_deposit.utils.constants import DEFAULT_VALIDATOR_KEYS_FOLDER_NAME
from tests.test_cli.helpers import clean_key_folder, temp_folder


def test_exit_transaction_keystore() -> None:
    # Prepare folder
    my_folder_path = temp_folder()
    clean_key_folder(my_folder_path)
    keys_folder_path = os.path.join(my_folder_path, DEFAULT_VALIDATOR_KEYS_FOLDER_NAME)
    if not os.path.exists(my_folder_path):
        os.mkdir(my_folder_path)
    if not os.path.exists(keys_folder_path):
        os.mkdir(keys_folder_path)

    # Shared parameters
    keystore_password = 'solo-stakers'

    # Prepare credential
    credential = Credential(
        mnemonic='aban aban aban aban aban aban aban aban aban aban aban abou',
        mnemonic_password='',
        index=0,
        amount=0,
        chain_setting=get_chain_setting('mainnet'),
        hex_withdrawal_address=None,
        compounding=False,
    )

    # Save keystore file
    keystore_filepath = credential.save_signing_keystore(keystore_password, keys_folder_path, time.time())

    # Test invalid password
    runner = CliRunner()
    arguments = [
        '--language', 'english',
        '--non_interactive',
        'test-keystore',
        '--keystore', keystore_filepath,
        '--keystore_password', 'very_wrong_password',
    ]
    result = runner.invoke(cli, arguments)

    assert result.exit_code == 1

    # Test correct password
    arguments = [
        '--language', 'english',
        '--non_interactive',
        'test-keystore',
        '--keystore', keystore_filepath,
        '--keystore_password', keystore_password,
    ]
    result = runner.invoke(cli, arguments)

    assert result.exit_code == 0

    clean_key_folder(my_folder_path)


@pytest.mark.parametrize('keystore_cls', [LeanXmssScryptKeystore, LeanXmssPbkdf2Keystore])
def test_test_keystore_leanxmss_v5(tmp_path, keystore_cls) -> None:
    keystore_password = 'solo-stakers'
    secret = bytes.fromhex('ee1d40066f53bd0d20a88ab57c1280de92664310e9d761cbbdaeca74a4f423ee')
    pubkey = 'a0269a5e0a6e89aa7d01e5b71fa2d2b1796734a007d57ef201f937965ddd48441e9ab761923d6b4f'
    keystore = keystore_cls.encrypt(
        secret=secret,
        password=keystore_password,
        path='m/5326/3600/1/0/0/0',
        pubkey=pubkey,
        chain_id=1,
        role=0,
        vrf_root='00' * 40,
    )
    keystore_path = tmp_path / 'keystore-leanxmss.json'
    keystore.save(str(keystore_path))

    runner = CliRunner()

    # Correct password succeeds
    res_ok = runner.invoke(cli, [
        '--language', 'english',
        '--non_interactive',
        'test-keystore',
        '--keystore', str(keystore_path),
        '--keystore_password', keystore_password,
    ])
    assert res_ok.exit_code == 0

    # Wrong password fails
    res_wrong = runner.invoke(cli, [
        '--language', 'english',
        '--non_interactive',
        'test-keystore',
        '--keystore', str(keystore_path),
        '--keystore_password', 'very_wrong_password',
    ])
    assert res_wrong.exit_code == 1
    assert 'unable to decrypt' in res_wrong.stderr

    # Tampered pubkey with correct password fails (ERC-8519 checksum covers pubkey)
    tampered = json.loads(keystore_path.read_text(encoding='utf-8'))
    tampered['pubkey'] = ('00' if pubkey[:2] != '00' else 'ff') + pubkey[2:]
    tampered_path = tmp_path / 'keystore-leanxmss-tampered.json'
    tampered_path.write_text(json.dumps(tampered), encoding='utf-8')
    res_tampered = runner.invoke(cli, [
        '--language', 'english',
        '--non_interactive',
        'test-keystore',
        '--keystore', str(tampered_path),
        '--keystore_password', keystore_password,
    ])
    assert res_tampered.exit_code == 1
    assert 'unable to decrypt' in res_tampered.stderr
