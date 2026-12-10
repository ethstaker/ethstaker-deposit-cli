import json
import os

import pytest
from jsonschema.exceptions import ValidationError as JSValidationError

from ethstaker_deposit.key_handling import keystore as keystore_module
from ethstaker_deposit.key_handling.keystore import (
    Keystore,
    LeanXmssKeystore,
    LeanXmssPbkdf2Keystore,
    LeanXmssScryptKeystore,
)

# ERC-8519 test vectors, except the pubkey: ERC-8519 has no 36-byte pubkey yet, so the vector files carry one from a
# py-lean-pq 0.23.0b2 test run (see test_pq_tree.py), not from the ERC,
# https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8519.md
test_vector_password = '𝔱𝔢𝔰𝔱𝔭𝔞𝔰𝔰𝔴𝔬𝔯𝔡🔑'
test_vector_secret = bytes.fromhex('78897286a417216b2c8fed7023496767bff03e25ce194c3c8123ab1a93feaed1')
test_vector_folder = os.path.join(os.getcwd(), 'tests', 'test_key_handling', 'leanxmss_keystore_test_vectors')
test_vector_files = sorted(next(os.walk(test_vector_folder))[2])


@pytest.mark.parametrize('file_name', test_vector_files)
def test_decrypt_test_vector(file_name: str) -> None:
    keystore = LeanXmssKeystore.from_file(os.path.join(test_vector_folder, file_name))
    # Passing the keystore's own pubkey disables the pubkey check, which only a test may do: it stands in for the
    # full key, which takes hours to build (see test_pq_tree.py). test_decrypt_refuses_wrong_pubkey tests the check.
    assert keystore.decrypt(test_vector_password, built_pubkey=keystore.pubkey) == test_vector_secret
    with pytest.raises(ValueError):
        keystore.decrypt('wrong password', built_pubkey=keystore.pubkey)


@pytest.mark.parametrize('file_name', test_vector_files)
def test_encrypt_reproduces_test_vector(file_name: str) -> None:
    with open(os.path.join(test_vector_folder, file_name), encoding='utf-8') as f:
        expected = json.load(f)
    is_pbkdf2 = expected['crypto']['kdf']['function'] == 'pbkdf2'
    keystore_cls = LeanXmssPbkdf2Keystore if is_pbkdf2 else LeanXmssScryptKeystore
    keystore = keystore_cls.encrypt(
        secret=test_vector_secret,
        password=test_vector_password,
        path=expected['path'],
        kdf_salt=bytes.fromhex(expected['crypto']['kdf']['params']['salt']),
        aes_iv=bytes.fromhex(expected['crypto']['cipher']['params']['iv']),
        pubkey=expected['pubkey'],  # the full leanXMSS key takes hours to build: see test_pq_tree.py
    )
    generated = json.loads(keystore.as_json())
    assert generated['crypto'] == expected['crypto']
    assert generated['pubkey'] == expected['pubkey']
    assert (generated['version'], generated['scheme'], generated['path']) == (5, 'leanxmss', 'm/5326/3600/1/0/0')
    # Round-trips through the ERC-8519 schema
    loaded = LeanXmssKeystore.from_json(generated)
    assert loaded.decrypt(test_vector_password, built_pubkey=expected['pubkey']) == test_vector_secret


@pytest.mark.parametrize('file_name', test_vector_files)
def test_decrypt_refuses_wrong_pubkey(file_name: str, monkeypatch) -> None:
    keystore = LeanXmssKeystore.from_file(os.path.join(test_vector_folder, file_name))
    with pytest.raises(ValueError, match='pubkey'):
        keystore.decrypt(test_vector_password, built_pubkey='00' * 36)
    # Without a pubkey, decrypt rebuilds it from the decrypted secret
    built = []
    monkeypatch.setattr(keystore_module, 'leanxmss_pubkey',
                        lambda secret: built.append(secret) or bytes.fromhex(keystore.pubkey))
    assert keystore.decrypt(test_vector_password) == test_vector_secret
    assert built == [test_vector_secret]
    monkeypatch.setattr(keystore_module, 'leanxmss_pubkey', lambda secret: bytes(36))
    with pytest.raises(ValueError, match='pubkey'):
        keystore.decrypt(test_vector_password)


def test_schemas_do_not_cross_load() -> None:
    with open(os.path.join(test_vector_folder, test_vector_files[0]), encoding='utf-8') as f:
        leanxmss_json = json.load(f)
    with pytest.raises(JSValidationError):
        Keystore.from_json(leanxmss_json)

    bls_folder = os.path.join(os.getcwd(), 'tests', 'test_key_handling', 'keystore_test_vectors')
    with open(os.path.join(bls_folder, 'test0.json'), encoding='utf-8') as f:
        bls_json = json.load(f)
    with pytest.raises(JSValidationError):
        LeanXmssKeystore.from_json(bls_json)


def test_unknown_scheme_refused() -> None:
    with open(os.path.join(test_vector_folder, test_vector_files[0]), encoding='utf-8') as f:
        leanxmss_json = json.load(f)
    leanxmss_json['scheme'] = 'unknown'
    with pytest.raises(JSValidationError):
        LeanXmssKeystore.from_json(leanxmss_json)
