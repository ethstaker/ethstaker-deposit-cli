import json
import os
import stat
import time

import pytest
from jsonschema.exceptions import ValidationError as JSValidationError
from py_ecc.bls import G2ProofOfPossession as bls

from ethstaker_deposit import credentials as credentials_module
from ethstaker_deposit.credentials import (
    Credential,
    CredentialList,
    WithdrawalType,
    _keystore_exporter,
    _keystore_verifier,
)
from ethstaker_deposit.exceptions import KeystoreCheckError
from ethstaker_deposit.key_handling.key_derivation.pq_tree import check_vrf_cache
from ethstaker_deposit.key_handling.keystore import Keystore, LeanXmssKeystore, LeanXmssPbkdf2Keystore
from ethstaker_deposit.settings import (
    DEPOSIT_CLI_VERSION,
    EphemerySetting,
    GnosisSetting,
    HoodiSetting,
    MainnetSetting,
)
from ethstaker_deposit.utils.constants import (
    BUILDER_MIN_DEPOSIT,
    BUILDER_WITHDRAWAL_PREFIX,
    COMPOUNDING_WITHDRAWAL_PREFIX,
    EXECUTION_ADDRESS_WITHDRAWAL_PREFIX,
    ETH2GWEI,
    MAX_DEPOSIT_AMOUNT,
)
from ethstaker_deposit.utils.ssz import (
    SignedVoluntaryExit,
    VoluntaryExit,
    compute_builder_deposit_domain,
    compute_deposit_domain,
    compute_signing_root,
    compute_voluntary_exit_domain,
)
from ethstaker_deposit.utils.validation import (
    validate_builder_deposit,
    validate_deposit,
    verify_builder_deposit_data_json,
)
from ethstaker_deposit.exceptions import ValidationError


MNEMONIC = 'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about'
WITHDRAWAL_ADDRESS = '0x00000000219ab540356cBB839Cbe05303d7705Fa'


def make_credential(*, address: str = WITHDRAWAL_ADDRESS, compounding: bool = False) -> Credential:
    return Credential(
        mnemonic=MNEMONIC,
        mnemonic_password='',
        index=0,
        amount=32 * ETH2GWEI,
        chain_setting=MainnetSetting,
        hex_withdrawal_address=address,
        compounding=compounding,
    )


def make_builder_credential(
    *, address: str = WITHDRAWAL_ADDRESS, amount: int = BUILDER_MIN_DEPOSIT
) -> Credential:
    return Credential(
        mnemonic=MNEMONIC,
        mnemonic_password='',
        index=0,
        amount=amount,
        chain_setting=MainnetSetting,
        hex_withdrawal_address=address,
        is_builder=True,
    )


def test_from_mnemonic() -> None:
    with pytest.raises(ValueError):
        CredentialList.from_mnemonic(
            mnemonic='',
            mnemonic_password='',
            num_keys=1,
            amounts=[32, 32],
            chain_setting=MainnetSetting,
            start_index=1,
            hex_withdrawal_address=WITHDRAWAL_ADDRESS,
            compounding=False,
        )


def test_from_mnemonic_indices() -> None:
    def from_mnemonic(**kwargs) -> list[Credential]:
        return CredentialList.from_mnemonic(
            mnemonic=MNEMONIC, mnemonic_password='', amounts=[0] * kwargs['num_keys'], chain_setting=HoodiSetting,
            hex_withdrawal_address=None, **kwargs).credentials

    chosen = from_mnemonic(num_keys=2, start_index=0, indices=[5, 2])
    singles = [*from_mnemonic(num_keys=1, start_index=5), *from_mnemonic(num_keys=1, start_index=2)]
    assert [(c.signing_pk, c.pq_seed) for c in chosen] == [(c.signing_pk, c.pq_seed) for c in singles]
    with pytest.raises(ValueError):
        from_mnemonic(num_keys=1, start_index=0, indices=[5, 2])


@pytest.mark.parametrize('chain_setting, allowed', [
    (MainnetSetting, False),
    (MainnetSetting._replace(NETWORK_NAME='custom'), False),  # a custom chain with chain ID 1 is still mainnet
    (GnosisSetting, True),
    (HoodiSetting, True),
])
def test_from_mnemonic_devnet_leanxmss_leaves_not_on_mainnet(chain_setting, allowed: bool) -> None:
    def from_mnemonic() -> CredentialList:
        return CredentialList.from_mnemonic(
            mnemonic=MNEMONIC,
            mnemonic_password='',
            num_keys=1,
            amounts=[32 * ETH2GWEI],
            chain_setting=chain_setting,
            start_index=0,
            hex_withdrawal_address=WITHDRAWAL_ADDRESS,
            devnet_leanxmss_leaves=2**16,
        )
    if allowed:
        assert from_mnemonic().credentials[0].devnet_leanxmss_leaves == 2**16
    else:
        with pytest.raises(ValidationError, match='mainnet'):
            from_mnemonic()


@pytest.mark.parametrize('use_pbkdf2', [False, True])
def test_verify_keystore_passwords_and_get_key(tmp_path, use_pbkdf2: bool) -> None:
    credential = Credential(
        mnemonic=MNEMONIC,
        mnemonic_password='',
        index=0,
        amount=32 * ETH2GWEI,
        chain_setting=MainnetSetting,
        hex_withdrawal_address=WITHDRAWAL_ADDRESS,
        use_pbkdf2=use_pbkdf2,
    )
    password = 'correct-password'
    filepath = credential.save_signing_keystore(password, str(tmp_path), 123)

    assert credential.verify_keystore(filepath, password)
    with pytest.raises(ValueError):
        credential.verify_keystore(filepath, 'incorrect-password')

    decryption_key, kdf_salt = credential._get_keystore_key(filepath, password)
    keystore = Keystore.from_file(filepath)
    assert len(decryption_key) == 32
    assert kdf_salt == keystore.crypto.kdf.params['salt']
    assert keystore.decrypt(password, kdf_salt, decryption_key) == credential.signing_sk.to_bytes(32, 'big')


@pytest.mark.parametrize('pq', [False, True])
@pytest.mark.parametrize('use_pbkdf2', [False, True])
def test_credential_list_export_and_verify_keystores(tmp_path, use_pbkdf2: bool, pq: bool) -> None:
    credentials = CredentialList([
        Credential(
            mnemonic=MNEMONIC,
            mnemonic_password='',
            index=index,
            amount=32 * ETH2GWEI,
            chain_setting=MainnetSetting,
            hex_withdrawal_address=WITHDRAWAL_ADDRESS,
            use_pbkdf2=use_pbkdf2,
            devnet_leanxmss_leaves=2**16,
        )
        for index in range(2)
    ])
    password = 'correct-password'
    filepaths = credentials.export_keystores(password, str(tmp_path), 123, pq=pq)

    assert len(filepaths) == 2
    assert all(os.path.basename(f).startswith('keystore-m_5326_' if pq else 'keystore-m_12381_')
               for f in filepaths)
    assert credentials.verify_keystores(filepaths, password, pq=pq)
    assert not credentials.verify_keystores(filepaths, 'incorrect-password', pq=pq)
    if pq:
        with pytest.raises(JSValidationError):
            credentials.verify_keystores(filepaths, password)
    else:
        assert not credentials.verify_keystores(filepaths, password, pq=True)

    with open(filepaths[0], encoding='utf-8') as file:
        tampered = json.load(file)
    ciphertext = tampered['crypto']['cipher']['message']
    tampered['crypto']['cipher']['message'] = ciphertext[:-2] + ('00' if ciphertext[-2:] != '00' else 'ff')
    os.chmod(filepaths[0], stat.S_IRUSR | stat.S_IWUSR)
    with open(filepaths[0], 'w', encoding='utf-8') as file:
        json.dump(tampered, file)

    assert not credentials.verify_keystores(filepaths, password, pq=pq)

    if pq:
        # Pruned devnet keys have no tree cache: an ERC-8519 tree cache holds a whole level of the full tree
        assert not any(os.path.exists(LeanXmssKeystore.cache_path(f)) for f in filepaths)
        second = CredentialList(credentials.credentials[1:])

        # ERC-8519: a pubkey swapped in without the password is refused
        with open(filepaths[1], encoding='utf-8') as file:
            tampered = json.load(file)
        tampered['pubkey'] = '00' * 40
        os.chmod(filepaths[1], stat.S_IRUSR | stat.S_IWUSR)
        with open(filepaths[1], 'w', encoding='utf-8') as file:
            json.dump(tampered, file)
        assert not second.verify_keystores(filepaths[1:], password, pq=pq)


def test_verify_keystores_uses_the_kdf_parameters_of_each_leanxmss_keystore(tmp_path) -> None:
    credentials = CredentialList([
        Credential(
            mnemonic=MNEMONIC,
            mnemonic_password='',
            index=index,
            amount=32 * ETH2GWEI,
            chain_setting=HoodiSetting,
            hex_withdrawal_address=WITHDRAWAL_ADDRESS,
            use_pbkdf2=True,
            devnet_leanxmss_leaves=2**16,
        )
        for index in range(2)
    ])
    salt = bytes(range(32))
    decryption_key = LeanXmssPbkdf2Keystore()._get_decryption_key('password', salt)
    filepaths = [credential.save_signing_keystore('password', str(tmp_path), 123, salt, decryption_key, pq=True)
                 for credential in credentials.credentials]
    assert credentials.verify_keystores(filepaths, 'password', pq=True)

    # The same salt, but a validator client derives another key from these parameters, and cannot decrypt it
    with open(filepaths[1], encoding='utf-8') as file:
        keystore = json.load(file)
    keystore['crypto']['kdf']['params']['c'] *= 2
    os.chmod(filepaths[1], stat.S_IRUSR | stat.S_IWUSR)
    with open(filepaths[1], 'w', encoding='utf-8') as file:
        json.dump(keystore, file)
    assert not credentials.verify_keystores(filepaths, 'password', pq=True)


def test_full_leanxmss_keystore_writes_and_checks_tree_cache(tmp_path, monkeypatch) -> None:
    # A full leanXMSS key takes hours to build: eth-xmss-vrf is stood in for, to test what is written and checked
    pubkey, cache = bytes(range(40)), bytes([1, 32]) + bytes(20)
    monkeypatch.setattr(credentials_module, 'leanxmss_key', lambda *args: (pubkey, cache))
    root, vrf_cache = bytes(range(40, 80)), bytes([1, 32]) + bytes(40)
    monkeypatch.setattr(credentials_module, 'vrf_tree', lambda *args: (root, vrf_cache))
    checked = []
    monkeypatch.setattr(credentials_module, 'leanxmss_key_from_cache', lambda *args: checked.append(args))
    monkeypatch.setattr(credentials_module, 'check_vrf_cache', lambda *args: checked.append(args))
    credential = Credential(
        mnemonic=MNEMONIC,
        mnemonic_password='',
        index=0,
        amount=32 * ETH2GWEI,
        chain_setting=MainnetSetting,
        hex_withdrawal_address=WITHDRAWAL_ADDRESS,
    )
    filepath = credential.save_signing_keystore('password', str(tmp_path), 123, pq=True)
    cache_path = LeanXmssKeystore.cache_path(filepath)
    assert cache_path == filepath[:-len('.json')] + '.xmsscache'
    with open(cache_path, 'rb') as file:
        assert file.read() == cache
    vrf_cache_path = LeanXmssKeystore.vrf_cache_path(filepath)
    assert vrf_cache_path == filepath[:-len('.json')] + '.vrfcache'
    with open(vrf_cache_path, 'rb') as file:
        assert file.read() == vrf_cache
    keystore = LeanXmssKeystore.from_file(filepath)
    assert (keystore.pubkey, keystore.vrf_root) == (pubkey.hex(), root.hex())
    assert (keystore.chain_id, keystore.role) == (1, 0)

    assert credential.verify_keystore(filepath, 'password', pq=True)
    assert checked == [(credential.pq_seed, pubkey, cache), (credential.pq_seed, root, vrf_cache)]
    # A registration does without the VRF cache, but not with a wrong one
    with monkeypatch.context() as patch:
        patch.setattr(credentials_module, 'check_vrf_cache', check_vrf_cache)
        assert not _keystore_verifier({'credential': credential, 'keystore_filefolder': filepath,
                                       'password': 'password', 'pq': True})
    os.chmod(vrf_cache_path, stat.S_IRUSR | stat.S_IWUSR)
    os.remove(vrf_cache_path)
    assert credential.verify_keystore(filepath, 'password', pq=True)
    os.chmod(cache_path, stat.S_IRUSR | stat.S_IWUSR)
    os.remove(cache_path)
    assert not _keystore_verifier({'credential': credential, 'keystore_filefolder': filepath,
                                   'password': 'password', 'pq': True})


@pytest.mark.parametrize('failing, seen', [
    (None, ['build 0', 'check 0', 'build 1', 'check 1', 'build 2', 'check 2']),
    (1, ['build 0', 'check 0', 'build 1', 'check 1']),  # does not go on to build the next key for hours
])
def test_full_leanxmss_keys_are_checked_before_the_next(tmp_path, monkeypatch, threads, failing, seen) -> None:
    credentials, events = CredentialList([Credential(
        mnemonic=MNEMONIC, mnemonic_password='', index=index, amount=32 * ETH2GWEI, chain_setting=MainnetSetting,
        hex_withdrawal_address=WITHDRAWAL_ADDRESS) for index in range(3)]), []
    seeds = [credential.pq_seed for credential in credentials.credentials]

    def leanxmss_key(account_seed, *args):
        if failing is not None and account_seed == seeds[2]:
            time.sleep(3)  # run_key_jobs looks for a failure every second
        events.append(f'build {seeds.index(account_seed)}')
        return account_seed[:20] * 2, bytes([1, 32]) + bytes(20)

    def leanxmss_key_from_cache(account_seed, pubkey, cache):
        # What is on the disk
        assert (pubkey, cache) == (account_seed[:20] * 2, bytes([1, 32]) + bytes(20))
        events.append(f'check {seeds.index(account_seed)}')
        if seeds.index(account_seed) == failing:
            raise ValueError('Not the tree cache of this key')

    monkeypatch.setattr(credentials_module, 'leanxmss_key', leanxmss_key)
    monkeypatch.setattr(credentials_module, 'vrf_tree', lambda *args: (bytes(40), None))
    monkeypatch.setattr(credentials_module, 'leanxmss_key_from_cache', leanxmss_key_from_cache)
    if failing is None:
        assert len(credentials.export_keystores('password', str(tmp_path), 123, pq=True, leanxmss_seconds=1)) == 3
    else:
        with pytest.raises(KeystoreCheckError, match='keystore-m_5326_3600_1_0_1_0-123.json'):
            credentials.export_keystores('password', str(tmp_path), 123, pq=True, leanxmss_seconds=1)
    assert events == seen


@pytest.mark.parametrize('leaves, derived', [(None, True), (2**16, False)])
def test_leanxmss_keystore_is_checked_with_its_password(tmp_path, monkeypatch, leaves, derived) -> None:
    # A full key from the password alone, as its signer will; pruned keys share the key derived once
    credential = Credential(
        mnemonic=MNEMONIC, mnemonic_password='', index=0, amount=32 * ETH2GWEI, chain_setting=HoodiSetting,
        hex_withdrawal_address=WITHDRAWAL_ADDRESS, devnet_leanxmss_leaves=leaves)
    checks = []
    monkeypatch.setattr(credentials_module, 'leanxmss_key', lambda *args: (bytes(40), None))
    monkeypatch.setattr(credentials_module, 'vrf_tree', lambda *args: (bytes(40), None))
    monkeypatch.setattr(credentials_module, '_keystore_verifier', lambda kwargs: checks.append(kwargs) or True)
    path = _keystore_exporter({
        'credential': credential, 'password': 'password', 'folder': str(tmp_path), 'timestamp': 1, 'pq': True,
        'kdf_salt': bytes(32), 'decryption_key': bytes(64)})
    assert checks == [{
        'credential': credential, 'keystore_filefolder': path, 'password': 'password', 'pq': True,
        **({} if derived else {'kdf_salt': bytes(32), 'decryption_key': bytes(64)})}]


@pytest.mark.parametrize('chain_id, role, vrf_root, valid', [
    (560048, 0, '00' * 40, True), (1, 0, '00' * 40, False), (560048, 1, None, False)])
def test_keystore_of_another_network_or_role_is_refused(tmp_path, chain_id, role, vrf_root, valid) -> None:
    # Its path is not known, and its secret is that of the credential
    credential = Credential(
        mnemonic=MNEMONIC, mnemonic_password='', index=0, amount=32 * ETH2GWEI, chain_setting=HoodiSetting,
        hex_withdrawal_address=WITHDRAWAL_ADDRESS, devnet_leanxmss_leaves=2**16)
    path = str(tmp_path / 'keystore.json')
    LeanXmssPbkdf2Keystore.encrypt(secret=credential.pq_seed, password='password', pubkey='00' * 40,
                                   chain_id=chain_id, role=role, vrf_root=vrf_root, xmss_log_lifetime=16,
                                   vrf_log_lifetime=None if role else 16).save(path)
    assert credential.verify_keystore(path, 'password', pq=True) == valid


@pytest.mark.parametrize('leaves, lifetimes, error', [
    (2**16, {'xmss_log_lifetime': 16, 'vrf_log_lifetime': 16}, None),
    (2**17, {'xmss_log_lifetime': 16, 'vrf_log_lifetime': 16}, 'its xmss_log_lifetime is 16'),
    (2**16, {'xmss_log_lifetime': 16}, 'its vrf_log_lifetime is 32'),
    (2**16, {}, 'its xmss_log_lifetime is 32'),
    (None, {'xmss_log_lifetime': 16, 'vrf_log_lifetime': 16}, 'its xmss_log_lifetime is 16'),
    (None, {'vrf_log_lifetime': 0}, 'its vrf_log_lifetime is 0'),
])
def test_keystore_of_other_lifetimes_is_refused(tmp_path, leaves, lifetimes: dict[str, int], error) -> None:
    # ERC-8519: a pruned key only when the user asks for one
    credential = Credential(
        mnemonic=MNEMONIC, mnemonic_password='', index=0, amount=32 * ETH2GWEI, chain_setting=HoodiSetting,
        hex_withdrawal_address=WITHDRAWAL_ADDRESS, devnet_leanxmss_leaves=leaves)
    path = str(tmp_path / 'keystore.json')
    LeanXmssPbkdf2Keystore.encrypt(secret=credential.pq_seed, password='password', pubkey='00' * 40,
                                   chain_id=560048, role=0, vrf_root='00' * 40, **lifetimes).save(path)
    if error is None:
        assert credential.verify_keystore(path, 'password', pq=True)
    else:
        with pytest.raises(ValidationError, match=error):
            credential.verify_keystore(path, 'password', pq=True)


@pytest.mark.parametrize('pq, salts', [(False, 1), (True, 2)])
def test_salt_is_shared_by_bls_keystores_only(tmp_path, pq: bool, salts: int) -> None:
    credentials = CredentialList([Credential(
        mnemonic=MNEMONIC, mnemonic_password='', index=index, amount=32 * ETH2GWEI, chain_setting=HoodiSetting,
        hex_withdrawal_address=WITHDRAWAL_ADDRESS, devnet_leanxmss_leaves=2**16) for index in range(2)])
    cryptos = []
    for path in credentials.export_keystores('password', str(tmp_path), 1, pq=pq):
        with open(path, encoding='utf-8') as file:
            cryptos.append(json.load(file)['crypto'])
    assert len({crypto['kdf']['params']['salt'] for crypto in cryptos}) == salts
    assert len({crypto['cipher']['params']['iv'] for crypto in cryptos}) == 2


@pytest.mark.parametrize('chain_setting, index, is_builder, path, seed', [
    (MainnetSetting, 1, False, 'm/5326/3600/1/0/1/0',
     '608358cb660b25413ae950b20d1b48a247e48b4639cb367d9d7e0864949217ac'),
    (MainnetSetting, 0, True, 'm/5326/3600/1/1/0/0',
     '470b58a1f4c83393bb23a1624580572e97498ee71db90638020242ba5e32dfb8'),
    (HoodiSetting, 0, False, 'm/5326/3600/560048/0/0/0',
     '18a45e80de0890e3fd960d7c292d99d1f1e47c2f718ca3519a3882765a58374e'),
    (EphemerySetting, 0, False, None, None),
    (MainnetSetting, 2**31, False, None, None),
])
def test_credential_pq_seed(chain_setting, index: int, is_builder: bool, path: str | None, seed: str | None) -> None:
    # ERC-8517 test vectors
    credential = Credential(
        mnemonic='abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about',
        mnemonic_password='TREZOR',
        index=index,
        amount=32 * ETH2GWEI,
        chain_setting=chain_setting,
        hex_withdrawal_address=WITHDRAWAL_ADDRESS,
        is_builder=is_builder,
    )
    assert credential.pq_seed_path == path
    assert (credential.pq_seed.hex() if credential.pq_seed else None) == seed
    if seed is None:
        with pytest.raises(ValueError):
            credential.signing_keystore('password', pq=True)


def test_empty_credential_list_workflows(tmp_path) -> None:
    credentials = CredentialList([])

    assert credentials.export_keystores('password', str(tmp_path), 123) == []
    assert credentials.verify_keystores([], 'password')
    assert credentials.export_deposit_data_json(str(tmp_path), 123)


def test_export_bls_to_execution_change_rejects_mismatched_indices(tmp_path) -> None:
    credential = Credential(
        mnemonic=MNEMONIC,
        mnemonic_password='',
        index=0,
        amount=32 * ETH2GWEI,
        chain_setting=MainnetSetting,
        hex_withdrawal_address=WITHDRAWAL_ADDRESS,
    )

    with pytest.raises(IndexError):
        CredentialList([credential]).export_bls_to_execution_change_json(str(tmp_path), [])


def test_credential_withdrawal_credentials_variants() -> None:
    execution_credential = make_credential()
    compounding_credential = make_credential(compounding=True)

    assert execution_credential.withdrawal_prefix == EXECUTION_ADDRESS_WITHDRAWAL_PREFIX
    assert execution_credential.withdrawal_type is WithdrawalType.EXECUTION_ADDRESS_WITHDRAWAL
    assert execution_credential.withdrawal_credentials == (
        EXECUTION_ADDRESS_WITHDRAWAL_PREFIX + b'\x00' * 11 + execution_credential.withdrawal_address
    )
    assert compounding_credential.withdrawal_prefix == COMPOUNDING_WITHDRAWAL_PREFIX
    assert compounding_credential.withdrawal_type is WithdrawalType.COMPOUNDING_WITHDRAWAL
    assert compounding_credential.withdrawal_credentials == (
        COMPOUNDING_WITHDRAWAL_PREFIX + b'\x00' * 11 + compounding_credential.withdrawal_address
    )


def test_credential_public_keys_are_stable_and_valid() -> None:
    credential = make_credential()

    assert credential.signing_pk == make_credential().signing_pk
    assert credential.withdrawal_pk == make_credential().withdrawal_pk
    assert len(credential.signing_pk) == 48
    assert len(credential.withdrawal_pk) == 48
    assert bls.KeyValidate(credential.signing_pk)
    assert bls.KeyValidate(credential.withdrawal_pk)


def test_withdrawal_address_is_canonical_bytes() -> None:
    credential = make_credential()

    assert credential.withdrawal_address == bytes.fromhex(WITHDRAWAL_ADDRESS[2:].lower())
    assert len(credential.withdrawal_address) == 20


def test_signed_deposit_and_datum_validate() -> None:
    credential = make_credential()
    signed_deposit = credential.signed_deposit
    domain = compute_deposit_domain(MainnetSetting.GENESIS_FORK_VERSION)
    assert bls.Verify(
        credential.signing_pk,
        compute_signing_root(credential.deposit_message, domain),
        signed_deposit.signature,
    )

    datum = credential.deposit_datum_dict
    assert datum['deposit_message_root'] == credential.deposit_message.hash_tree_root
    assert datum['deposit_data_root'] == signed_deposit.hash_tree_root
    assert datum['fork_version'] == MainnetSetting.GENESIS_FORK_VERSION
    assert datum['network_name'] == MainnetSetting.NETWORK_NAME
    assert datum['deposit_cli_version'] == DEPOSIT_CLI_VERSION

    json_datum = json.loads(json.dumps(datum, default=lambda value: value.hex()))
    assert validate_deposit(json_datum, MainnetSetting, credential)


@pytest.mark.parametrize('root', ['deposit_message_root', 'deposit_data_root'])
def test_validate_deposit_rejects_wrong_root(root: str) -> None:
    credential = make_credential()
    json_datum = json.loads(json.dumps(credential.deposit_datum_dict, default=lambda value: value.hex()))
    json_datum[root] = '00' * 32
    assert not validate_deposit(json_datum, MainnetSetting, credential)


@pytest.mark.parametrize('amount', [0, MAX_DEPOSIT_AMOUNT + 1])
def test_deposit_message_rejects_invalid_amount(amount: int) -> None:
    credential = make_credential()
    credential.amount = amount
    with pytest.raises(ValidationError, match='deposits are not within the bounds'):
        _ = credential.deposit_message


def test_builder_credential_withdrawal_credentials_variant() -> None:
    credential = make_builder_credential()

    assert credential.withdrawal_prefix == BUILDER_WITHDRAWAL_PREFIX
    assert credential.withdrawal_type is WithdrawalType.BUILDER_WITHDRAWAL
    assert credential.withdrawal_credentials == (
        BUILDER_WITHDRAWAL_PREFIX + b'\x00' * 11 + credential.withdrawal_address
    )


def test_builder_deposit_message_requires_is_builder_credential() -> None:
    credential = make_credential()  # is_builder defaults to False

    with pytest.raises(ValueError, match='only valid for builder credentials'):
        _ = credential.builder_deposit_message


@pytest.mark.parametrize('amount', [0, BUILDER_MIN_DEPOSIT - 1])
def test_builder_deposit_message_rejects_amount_below_minimum(amount: int) -> None:
    credential = make_builder_credential(amount=amount)

    with pytest.raises(ValidationError, match='builder minimum'):
        _ = credential.builder_deposit_message


@pytest.mark.parametrize('amount', [BUILDER_MIN_DEPOSIT, 1_000_000 * ETH2GWEI])
def test_signed_builder_deposit_and_datum_validate(amount: int) -> None:
    # Unlike validator deposits, builder deposits have no protocol-defined maximum amount.
    credential = make_builder_credential(amount=amount)
    signed_builder_deposit = credential.signed_builder_deposit
    domain = compute_builder_deposit_domain(MainnetSetting.GENESIS_FORK_VERSION)
    assert bls.Verify(
        credential.signing_pk,
        compute_signing_root(credential.builder_deposit_message, domain),
        signed_builder_deposit.signature,
    )

    datum = credential.builder_deposit_datum_dict
    assert datum['deposit_message_root'] == credential.builder_deposit_message.hash_tree_root
    assert datum['deposit_data_root'] == signed_builder_deposit.hash_tree_root
    assert datum['amount'] == amount
    assert datum['fork_version'] == MainnetSetting.GENESIS_FORK_VERSION
    assert datum['network_name'] == MainnetSetting.NETWORK_NAME
    assert datum['deposit_cli_version'] == DEPOSIT_CLI_VERSION

    json_datum = json.loads(json.dumps(datum, default=lambda value: value.hex()))
    assert validate_builder_deposit(json_datum, credential)


def test_builder_deposit_amount_is_not_scaled_by_chain_multiplier() -> None:
    # The CLI does not apply a chain's MULTIPLIER to builder deposits, since builder deposit
    # handling by chains other than mainnet is not yet defined.
    credential = Credential(
        mnemonic=MNEMONIC,
        mnemonic_password='',
        index=0,
        amount=BUILDER_MIN_DEPOSIT,
        chain_setting=GnosisSetting,
        hex_withdrawal_address=WITHDRAWAL_ADDRESS,
        is_builder=True,
    )
    assert credential.builder_deposit_datum_dict['amount'] == BUILDER_MIN_DEPOSIT


def test_credential_list_export_and_verify_builder_deposit_data(tmp_path) -> None:
    credentials = CredentialList([
        Credential(
            mnemonic=MNEMONIC,
            mnemonic_password='',
            index=index,
            amount=BUILDER_MIN_DEPOSIT,
            chain_setting=MainnetSetting,
            hex_withdrawal_address=WITHDRAWAL_ADDRESS,
            is_builder=True,
        )
        for index in range(2)
    ])
    deposit_file = credentials.export_builder_deposit_data_json(str(tmp_path), 123)

    assert verify_builder_deposit_data_json(deposit_file, credentials.credentials)

    with open(deposit_file, encoding='utf-8') as file:
        tampered = json.load(file)
    tampered[0]['amount'] += 1
    os.chmod(deposit_file, stat.S_IRUSR | stat.S_IWUSR)
    with open(deposit_file, 'w', encoding='utf-8') as file:
        json.dump(tampered, file)

    assert not verify_builder_deposit_data_json(deposit_file, credentials.credentials)


def test_save_exit_transaction_writes_signed_json(tmp_path) -> None:
    credential = make_credential()
    filepath = credential.save_exit_transaction(
        validator_index=7,
        epoch=42,
        folder=str(tmp_path),
        timestamp=1234567890,
    )

    assert filepath == os.path.join(str(tmp_path), 'signed_exit_transaction-7-1234567890.json')
    with open(filepath, encoding='utf-8') as file:
        result = json.load(file)
    assert result['message'] == {'epoch': '42', 'validator_index': '7'}
    assert result['signature'].startswith('0x')
    assert len(result['signature']) == 2 + 96 * 2

    message = VoluntaryExit(epoch=42, validator_index=7)
    domain = compute_voluntary_exit_domain(
        MainnetSetting.EXIT_FORK_VERSION,
        MainnetSetting.GENESIS_VALIDATORS_ROOT,
    )
    signed_exit = SignedVoluntaryExit(message=message, signature=bytes.fromhex(result['signature'][2:]))
    assert bls.Verify(credential.signing_pk, compute_signing_root(message, domain), signed_exit.signature)


def test_save_exit_transaction_uses_non_mainnet_domain_and_restrictive_permissions(tmp_path) -> None:
    credential = Credential(
        mnemonic=MNEMONIC,
        mnemonic_password='',
        index=0,
        amount=32 * ETH2GWEI,
        chain_setting=HoodiSetting,
        hex_withdrawal_address=WITHDRAWAL_ADDRESS,
    )
    filepath = credential.save_exit_transaction(
        validator_index=7,
        epoch=42,
        folder=str(tmp_path),
        timestamp=1234567890,
    )

    if os.name == 'posix':
        assert stat.S_IMODE(os.stat(filepath).st_mode) == 0o400
    with open(filepath, encoding='utf-8') as file:
        result = json.load(file)

    message = VoluntaryExit(epoch=42, validator_index=7)
    domain = compute_voluntary_exit_domain(
        HoodiSetting.EXIT_FORK_VERSION,
        HoodiSetting.GENESIS_VALIDATORS_ROOT,
    )
    signature = bytes.fromhex(result['signature'][2:])
    assert bls.Verify(credential.signing_pk, compute_signing_root(message, domain), signature)


def _signed_by_same_key(*, is_builder: bool, **changes) -> dict:
    # A validly signed deposit from the same key, but for another amount or network
    kwargs = dict(mnemonic=MNEMONIC, mnemonic_password='', index=0, chain_setting=MainnetSetting,
                  hex_withdrawal_address=WITHDRAWAL_ADDRESS, is_builder=is_builder,
                  amount=BUILDER_MIN_DEPOSIT if is_builder else 32 * ETH2GWEI)
    kwargs.update(changes)
    other = Credential(**kwargs)
    datum = other.builder_deposit_datum_dict if is_builder else other.deposit_datum_dict
    return json.loads(json.dumps(datum, default=lambda value: value.hex()))


@pytest.mark.parametrize('changes', [{'amount': 64 * ETH2GWEI}, {'chain_setting': HoodiSetting}])
def test_validate_deposit_rejects_other_amount_or_network(changes) -> None:
    json_datum = _signed_by_same_key(is_builder=False, **changes)
    assert not validate_deposit(json_datum, MainnetSetting, make_credential())


@pytest.mark.parametrize('changes', [{'amount': 2 * BUILDER_MIN_DEPOSIT}, {'chain_setting': HoodiSetting}])
def test_validate_builder_deposit_rejects_other_amount_or_network(changes) -> None:
    json_datum = _signed_by_same_key(is_builder=True, **changes)
    assert not validate_builder_deposit(json_datum, make_builder_credential())
