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

# ERC-8519 test vectors: https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8519.md
test_vector_password = '𝔱𝔢𝔰𝔱𝔭𝔞𝔰𝔰𝔴𝔬𝔯𝔡🔑'
# ERC-8517 test cases 0, a validator, and 2, a builder
test_vector_secrets = [
    bytes.fromhex('ee1d40066f53bd0d20a88ab57c1280de92664310e9d761cbbdaeca74a4f423ee'),
    bytes.fromhex('470b58a1f4c83393bb23a1624580572e97498ee71db90638020242ba5e32dfb8'),
]
test_vector_folder = os.path.join(os.getcwd(), 'tests', 'test_key_handling', 'leanxmss_keystore_test_vectors')
test_vector_files = sorted(f for f in next(os.walk(test_vector_folder))[2] if f.endswith('.json'))


@pytest.fixture(autouse=True)
def no_leanxmss_build(monkeypatch) -> None:
    '''
    Fails any leanXMSS key build: the checksum covers the pubkey, so neither decrypt nor these tests need the key,
    whose full build takes hours (see test_pq_tree.py).
    '''
    def build(*args):
        raise AssertionError('a leanXMSS key was built')
    monkeypatch.setattr(keystore_module, 'leanxmss_key', build)


@pytest.mark.parametrize('file_name', test_vector_files)
def test_decrypt_test_vector(file_name: str) -> None:
    keystore = LeanXmssKeystore.from_file(os.path.join(test_vector_folder, file_name))
    assert keystore.decrypt(test_vector_password) == test_vector_secrets[keystore.role]
    with pytest.raises(ValueError, match='Wrong password, or the keystore was modified'):
        keystore.decrypt('wrong password')


@pytest.mark.parametrize('file_name', test_vector_files)
def test_encrypt_reproduces_test_vector(file_name: str) -> None:
    with open(os.path.join(test_vector_folder, file_name), encoding='utf-8') as f:
        expected = json.load(f)
    is_pbkdf2 = expected['crypto']['kdf']['function'] == 'pbkdf2'
    keystore_cls = LeanXmssPbkdf2Keystore if is_pbkdf2 else LeanXmssScryptKeystore
    keystore = keystore_cls.encrypt(
        secret=test_vector_secrets[expected['role']],
        password=test_vector_password,
        path=expected['path'],
        kdf_salt=bytes.fromhex(expected['crypto']['kdf']['params']['salt']),
        aes_iv=bytes.fromhex(expected['crypto']['cipher']['params']['iv']),
        pubkey=expected['pubkey'],  # the full leanXMSS key takes hours to build: see test_pq_tree.py
        description=expected.get('description', ''),
        chain_id=expected['chain_id'],
        role=expected['role'],
        vrf_root=expected.get('vrf_root'),
    )
    generated = json.loads(keystore.as_json())
    assert {**generated, 'uuid': expected['uuid']} == {'description': '', **expected}
    # Round-trips through the ERC-8519 schema
    loaded = LeanXmssKeystore.from_json(generated)
    assert loaded.decrypt(test_vector_password) == test_vector_secrets[expected['role']]


def _vector(file_name: str) -> dict:
    with open(os.path.join(test_vector_folder, file_name), encoding='utf-8') as f:
        return json.load(f)


@pytest.mark.parametrize('field, value', [
    ('pubkey', '00' * 40), ('vrf_root', '00' * 40), ('chain_id', 560048), ('role', 1), ('iv', '00' * 16)])
def test_decrypt_refuses_modified_fields(field: str, value) -> None:
    # ERC-8519: the checksum covers these fields, so one changed without the password is refused
    keystore = {**_vector('pbkdf2.json'), 'path': ''}  # it would conflict with the chain id and role
    if field == 'iv':
        keystore['crypto']['cipher']['params']['iv'] = value
    else:
        keystore[field] = value
    if field == 'role':
        del keystore['vrf_root']
    with pytest.raises(ValueError, match='Wrong password, or the keystore was modified'):
        LeanXmssKeystore.from_json(keystore).decrypt(test_vector_password)


def test_path_may_be_unknown() -> None:
    keystore = LeanXmssKeystore.from_json({**_vector('pbkdf2.json'), 'path': ''})
    assert keystore.decrypt(test_vector_password) == test_vector_secrets[0]


@pytest.mark.parametrize('path', [
    'm/5326/3600/1/0/0',  # no generation
    'm/12381/3600/1/0/0/0',
    'm/5326/3600/560048/0/0/0',  # another network
    'm/5326/3600/1/1/0/0',  # a builder's
    'm/5326/3600/1/0/2147483648/0',
    'm/5326/3600/1/0/0/2147483648',
])
def test_conflicting_path_refused(path: str) -> None:
    with pytest.raises(JSValidationError):
        LeanXmssKeystore.from_json({**_vector('pbkdf2.json'), 'path': path})


@pytest.mark.parametrize('file_name, changes', [
    ('pbkdf2.json', {'vrf_root': None}),  # a validator needs one
    ('builder.json', {'vrf_root': '00' * 40}),  # a builder must not have one
    ('pbkdf2.json', {'chain_id': None}),
    ('pbkdf2.json', {'chain_id': 0}),
    ('pbkdf2.json', {'chain_id': 2**31}),
    ('pbkdf2.json', {'role': None}),
    ('pbkdf2.json', {'role': 2}),
    ('pbkdf2.json', {'role': False}),
])
def test_schema_refuses_fields(file_name: str, changes: dict) -> None:
    keystore = {**_vector(file_name), **changes}
    with pytest.raises(JSValidationError):
        LeanXmssKeystore.from_json({key: value for key, value in keystore.items() if value is not None})


def test_integers_written_as_floats() -> None:
    keystore = LeanXmssKeystore.from_json({**_vector('builder.json'), 'chain_id': 1.0, 'role': 1.0})
    assert keystore.decrypt(test_vector_password) == test_vector_secrets[1]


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
