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
    ('pubkey', '00' * 40), ('vrf_root', '00' * 40), ('chain_id', 560048), ('role', 1), ('iv', '00' * 16),
    ('xmss_log_lifetime', 31), ('vrf_log_lifetime', 0)])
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
    ('builder.json', {'vrf_log_lifetime': 32}),  # a builder has no VRF tree
    *(('pbkdf2.json', {name: value}) for name in ('xmss_log_lifetime', 'vrf_log_lifetime')
      for value in (-1, 33, 1.5, True, '32')),
])
def test_schema_refuses_fields(file_name: str, changes: dict) -> None:
    keystore = {**_vector(file_name), **changes}
    with pytest.raises(JSValidationError):
        LeanXmssKeystore.from_json({key: value for key, value in keystore.items() if value is not None})


def test_integers_written_as_floats() -> None:
    keystore = LeanXmssKeystore.from_json({**_vector('builder.json'), 'chain_id': 1.0, 'role': 1.0})
    assert keystore.decrypt(test_vector_password) == test_vector_secrets[1]


@pytest.mark.parametrize('name', ['xmss_log_lifetime', 'vrf_log_lifetime'])
@pytest.mark.parametrize('number, valid', [
    ('32', True), ('32.0', True), ('3.2e1', True),
    ('31.9999999999999999', False), ('1e99999999999999999999', False), ('1e-99999999999999999999', False)])
def test_exact_log_lifetimes(tmp_path, name: str, number: str, valid: bool) -> None:
    # ERC-8519: an explicit 32 is the same as none, however it is written, but not what a float rounds to it
    path = tmp_path / 'keystore.json'
    path.write_text(json.dumps({**_vector('pbkdf2.json'), name: 0}).replace(f'"{name}": 0', f'"{name}": {number}'))
    if valid:
        assert LeanXmssKeystore.from_file(str(path)).decrypt(test_vector_password) == test_vector_secrets[0]
    else:
        with pytest.raises(JSValidationError):
            LeanXmssKeystore.from_file(str(path))


# ERC-8519's pruned keys: its PBKDF2 keystores with these changes
@pytest.mark.parametrize('file_name, fields, salt, iv, message, checksum, secret', [
    ('pbkdf2.json', {
        'xmss_log_lifetime': 2, 'vrf_log_lifetime': 3,
        'pubkey': 'e286c0b665d14c236e86e5bb44eecb2d059c40fb31264802dba2ecbe51cb73385e36bc95a8d91b54',
        'vrf_root': '365fafdde7525be731d78ac0bfdafb8cb593515d31a6052319eda46c5613efdb41fd9cb5c8cf4654',
    }, '12' * 32, '13' * 16, '07bd9f1d5e28ee0b3bc1ec6865b5ef2e6320361067cfdeab6e332c20cdf03ff2',
     '68769b65992a311387fa0bc46feba4349910523be351662223691c6e280974b1', bytes([0x11] * 32)),
    ('builder.json', {
        'xmss_log_lifetime': 0,
        'pubkey': 'd96d94d22b79eb7a912ac4a314495a0e1e27800e7d421b3b5c20c4cff0c6dbcdac4ecc0907c54180',
    }, '23' * 32, '24' * 16, '72010aeaf8bdf023d464fb08fe87db25225381b7ac198ce564b00f21bb3375dd',
     '61e58cf2fa46719562c9c353a4ce280d6ef065231f5683a29050d31bea1a7012', bytes([0x22] * 32)),
    ('pbkdf2.json', {
        'vrf_log_lifetime': 0,
        'vrf_root': '382188edb4f959de81718ddfd64528126d5283799071f4ea6ed4f7bab0c5593969cc997906c03978',
    }, None, None, None, 'b861fe008358583660b41aea10c51285759e6b6149ff4a5a7cb7be8f8f61ab1e', test_vector_secrets[0]),
])
def test_pruned_vectors(file_name: str, fields: dict, salt, iv, message, checksum: str, secret: bytes) -> None:
    keystore = {**_vector(file_name), 'chain_id': 12345, 'path': '', **fields}
    crypto = keystore['crypto']
    if salt is not None:
        crypto['kdf']['params']['salt'], crypto['cipher']['params']['iv'] = salt, iv
        crypto['cipher']['message'] = message
    crypto['checksum']['message'] = checksum
    loaded = LeanXmssKeystore.from_json(keystore)
    assert loaded.decrypt(test_vector_password) == secret
    assert json.loads(loaded.as_json()).items() >= fields.items()
    loaded.vrf_log_lifetime = None  # written as it was read, and covered by the checksum
    loaded.xmss_log_lifetime = None
    with pytest.raises(ValueError, match='Wrong password, or the keystore was modified'):
        loaded.decrypt(test_vector_password)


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
