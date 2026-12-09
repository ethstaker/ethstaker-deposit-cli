import json
import os

import pytest
from jsonschema.exceptions import ValidationError as JSValidationError

from ethstaker_deposit.key_handling.keystore import (
    Keystore,
    LeanXmssKeystore,
    LeanXmssPbkdf2Keystore,
    LeanXmssScryptKeystore,
)

# ERC-8519 test vectors
test_vector_password = '𝔱𝔢𝔰𝔱𝔭𝔞𝔰𝔰𝔴𝔬𝔯𝔡🔑'
test_vector_secret = bytes.fromhex('78897286a417216b2c8fed7023496767bff03e25ce194c3c8123ab1a93feaed1')
test_vector_folder = os.path.join(os.getcwd(), 'tests', 'test_key_handling', 'leanxmss_keystore_test_vectors')
test_vector_files = sorted(next(os.walk(test_vector_folder))[2])
# strict: these start failing loudly once the vector files carry 36-byte pubkeys, so the marks get removed
pending_36_byte_vectors = pytest.mark.xfail(
    strict=True,
    reason='py-lean-pq 0.23 leanXMSS pubkeys are 36 bytes: new test vectors have to come from the ERC, '
           'https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8519.md',
)


@pending_36_byte_vectors
@pytest.mark.parametrize('file_name', test_vector_files)
def test_decrypt_test_vector(file_name: str) -> None:
    keystore = LeanXmssKeystore.from_file(os.path.join(test_vector_folder, file_name))
    assert keystore.decrypt(test_vector_password) == test_vector_secret
    with pytest.raises(ValueError):
        keystore.decrypt('wrong password')


@pending_36_byte_vectors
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
    assert LeanXmssKeystore.from_json(generated).decrypt(test_vector_password) == test_vector_secret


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
