import json
from pathlib import Path
from typing import Any

import pytest

from ethstaker_deposit import credentials as credentials_module
from ethstaker_deposit import pq_registration as pq_registration_module
from ethstaker_deposit.credentials import Credential
from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.key_handling.key_derivation.pq_tree import derive_xmss_seed
from ethstaker_deposit.pq_registration import (
    BUILDER_CALLDATA_LENGTH,
    POP_DOMAINS,
    VALIDATOR_CALLDATA_LENGTH,
    VRF_ROOT_LENGTH,
    XMSS_MESSAGE_LENGTH,
    XMSS_PUBKEY_LENGTH,
    XMSS_SIGNATURE_LENGTH,
    CONSOLIDATION_CALLDATA_LENGTH,
    build_pq_consolidation_calldata,
    build_pq_registration_calldata,
    compute_pop_message,
    max_consolidated_balance,
    pq_consolidation_entry,
    pq_registration_entry,
    validate_pq_registration_setting,
    validate_sweep_threshold,
    verify_pq_registration_data_json,
    verify_pq_registration_entry,
    verify_xmss_signature,
)
from ethstaker_deposit.settings import (
    ALL_CHAINS,
    DEPOSIT_CLI_VERSION,
    BaseChainSetting,
    get_chain_setting,
    get_devnet_chain_setting,
)
from ethstaker_deposit.utils.crypto import keccak256
from ethstaker_deposit.utils.export_data import export_pq_registration_data_json

TREZOR_MNEMONIC = (
    'abandon abandon abandon abandon abandon abandon '
    'abandon abandon abandon abandon abandon about'
)
SAMPLE_BLS_PUBKEY = bytes.fromhex(
    '739e40c752e9f0dcf5771f5725dc63db87b606c4de2a37459c06555419eef177'
    '20e5722c178002f0ae7b22a8afe8389f'
)
# From execution-specs#4256 (hegota-devnet-2) at a489a7ff, tests/bogota/eip8483_pq_material_registration/
VECTOR_FILE = Path(__file__).parent / 'test_pq_registration_vectors' / 'leanxmss_pop_chain_2.json'


def _make_devnet(chain_id: int | None = 31337) -> BaseChainSetting:
    return get_devnet_chain_setting(
        network_name='hegota-devnet-0',
        genesis_fork_version='20000910',
        exit_fork_version='40000910',
        genesis_validator_root='21' * 32,
    )._replace(CHAIN_ID=chain_id)


def test_pop_domains_match_eip() -> None:
    assert {role: domain.hex() for role, domain in POP_DOMAINS.items()} == {
        'validator': 'b9052fef9c1d7bf181bb4b7cc035611927d16315c98efa9cb0ab1b20d9ce5333',
        'builder': '5654fdebb59ef4357514dda715e61c6b234b1eb45090e015c2c2b3d0d7bac873',
    }


@pytest.mark.parametrize('role', ['validator', 'builder'])
def test_pop_message_layout(role: str) -> None:
    xmss_pk = b'\x11' * XMSS_PUBKEY_LENGTH
    msg = compute_pop_message(role=role, chain_id=560048, bls_pubkey=SAMPLE_BLS_PUBKEY, xmss_pubkey=xmss_pk)
    assert len(msg) == XMSS_MESSAGE_LENGTH == 40
    assert msg == keccak256(POP_DOMAINS[role] + (560048).to_bytes(32, 'big') + SAMPLE_BLS_PUBKEY + xmss_pk) + bytes(8)
    with pytest.raises(ValidationError, match='Invalid PQ registration role'):
        compute_pop_message(role='other', chain_id=1, bls_pubkey=SAMPLE_BLS_PUBKEY, xmss_pubkey=xmss_pk)


def test_build_calldata_layouts_at_any_leaf() -> None:
    xmss_pk = b'\x11' * XMSS_PUBKEY_LENGTH
    vrf_root = b'\x22' * VRF_ROOT_LENGTH
    leaf0_sig = b'\x00\x00\x00\x00' + b'\xaa' * (XMSS_SIGNATURE_LENGTH - 4)
    leaf7_sig = (7).to_bytes(4, 'big') + b'\xaa' * (XMSS_SIGNATURE_LENGTH - 4)

    val_pq_data, val_calldata = build_pq_registration_calldata(
        role='validator',
        bls_pubkey=SAMPLE_BLS_PUBKEY,
        xmss_pubkey=xmss_pk,
        vrf_root=vrf_root,
        signature=leaf0_sig,
    )
    assert len(val_pq_data) == 80
    assert len(val_calldata) == VALIDATOR_CALLDATA_LENGTH == 2394
    # No threshold: two zero bytes before the signature
    assert val_calldata == SAMPLE_BLS_PUBKEY + xmss_pk + vrf_root + bytes(2) + leaf0_sig

    _, val_calldata = build_pq_registration_calldata(
        role='validator',
        bls_pubkey=SAMPLE_BLS_PUBKEY,
        xmss_pubkey=xmss_pk,
        vrf_root=vrf_root,
        signature=leaf0_sig,
        sweep_threshold=1000,
    )
    # EIPs#12998: the threshold at 128:130, big-endian ETH
    assert val_calldata[128:130] == b'\x03\xe8'
    assert val_calldata[130:] == leaf0_sig

    bldr_pq_data, bldr_calldata = build_pq_registration_calldata(
        role='builder',
        bls_pubkey=SAMPLE_BLS_PUBKEY,
        xmss_pubkey=xmss_pk,
        signature=leaf0_sig,
    )
    assert len(bldr_pq_data) == 40
    assert len(bldr_calldata) == BUILDER_CALLDATA_LENGTH == 2352
    assert bldr_calldata == SAMPLE_BLS_PUBKEY + xmss_pk + leaf0_sig

    # EIPs#12923: any leaf
    _, val_calldata = build_pq_registration_calldata(
        role='validator',
        bls_pubkey=SAMPLE_BLS_PUBKEY,
        xmss_pubkey=xmss_pk,
        vrf_root=vrf_root,
        signature=leaf7_sig,
    )
    assert val_calldata[130:] == leaf7_sig
    with pytest.raises(ValueError, match='signature must be'):
        build_pq_registration_calldata(
            role='builder',
            bls_pubkey=SAMPLE_BLS_PUBKEY,
            xmss_pubkey=xmss_pk,
            signature=leaf7_sig[:-1],
        )
    with pytest.raises(ValueError, match='vrf_root'):
        build_pq_registration_calldata(
            role='validator',
            bls_pubkey=SAMPLE_BLS_PUBKEY,
            xmss_pubkey=xmss_pk,
            signature=leaf0_sig,
        )
    with pytest.raises(ValueError, match='vrf_root'):
        build_pq_registration_calldata(
            role='builder',
            bls_pubkey=SAMPLE_BLS_PUBKEY,
            xmss_pubkey=xmss_pk,
            vrf_root=vrf_root,
            signature=leaf0_sig,
        )
    with pytest.raises(ValueError, match='sweep_threshold'):
        build_pq_registration_calldata(
            role='builder',
            bls_pubkey=SAMPLE_BLS_PUBKEY,
            xmss_pubkey=xmss_pk,
            signature=leaf0_sig,
            sweep_threshold=64,
        )


@pytest.mark.parametrize('effective_balances, expected', [
    ([2048] * 4, 8192 * (1 + 0.026 * 6 / 365)),  # all at their maximum: a sweep's rewards
    ([32] * 256, 8192 * (1 + 0.026 * 6 / 365)),
    ([33, 2047, 17], 33 + 2047 + 17 + 3 * 1.25),  # below their maximum: unswept, up to the hysteresis threshold
    ([2048, 2000], 2048 * (1 + 0.026 * 6 / 365) + 2001.25),
])
def test_max_consolidated_balance(effective_balances: list[int], expected: float) -> None:
    assert max_consolidated_balance(effective_balances) == pytest.approx(expected)


@pytest.mark.parametrize('threshold, valid', [
    (0, True), (32, True), (2048, True), (100, True), (1, False), (31, False),
    (8191, True), (8192, True), (8193, False),
    (-1, False), (True, False), (32.0, False),
])
def test_sweep_threshold_bounds(threshold, valid: bool) -> None:
    if valid:
        assert validate_sweep_threshold(threshold) == threshold
    else:
        with pytest.raises(ValueError):
            validate_sweep_threshold(threshold)


def test_consolidation_calldata_and_entry() -> None:
    target = b'\x33' * 48
    calldata = build_pq_consolidation_calldata(SAMPLE_BLS_PUBKEY, target)
    assert len(calldata) == CONSOLIDATION_CALLDATA_LENGTH == 128
    assert calldata == SAMPLE_BLS_PUBKEY + bytes(32) + target
    with pytest.raises(ValueError, match='itself'):
        build_pq_consolidation_calldata(SAMPLE_BLS_PUBKEY, SAMPLE_BLS_PUBKEY)
    with pytest.raises(ValueError):
        build_pq_consolidation_calldata(SAMPLE_BLS_PUBKEY, target[:47])

    devnet = _make_devnet()
    entry = pq_consolidation_entry(SAMPLE_BLS_PUBKEY, target, devnet)
    assert entry['target_pubkey'] == '0x' + target.hex() and entry['calldata'] == '0x' + calldata.hex()
    assert verify_pq_registration_entry(entry, devnet) is True
    for key, value in (('target_pubkey', '0x' + '44' * 48), ('calldata', '0x' + (calldata[:-1] + b'\x00').hex()),
                       ('role', 'builder'), ('chain_id', 1)):
        assert verify_pq_registration_entry({**entry, key: value}, devnet) is False


def test_pruned_leaves_forbidden_on_all_builtin_chains() -> None:
    for name in ALL_CHAINS:
        chain_setting = get_chain_setting(name)
        if chain_setting.CHAIN_ID is None or chain_setting.CHAIN_ID >= 2**31:
            continue
        validate_pq_registration_setting(chain_setting, None)
        with pytest.raises(ValidationError, match='forbidden'):
            validate_pq_registration_setting(chain_setting, 16)
        # A custom devnet name reusing a built-in chain ID is still that built-in chain
        renamed = chain_setting._replace(NETWORK_NAME=f'custom-{name}')
        validate_pq_registration_setting(renamed, None)
        with pytest.raises(ValidationError, match='forbidden'):
            validate_pq_registration_setting(renamed, 16)


def test_pruned_leaves_allowed_on_ephemery() -> None:
    ephemery = get_chain_setting('ephemery')._replace(CHAIN_ID=39438168, GENESIS_VALIDATORS_ROOT=b'\x11' * 32)
    assert validate_pq_registration_setting(ephemery, 2**21) == 39438168
    entry = pq_consolidation_entry(SAMPLE_BLS_PUBKEY, b'\x22' * 48, ephemery)
    assert verify_pq_registration_entry({**entry, 'pruned_range': {'first': 0, 'last': 15}}, ephemery) is True
    # Another built-in chain by that name is still that chain
    with pytest.raises(ValidationError, match="forbidden on built-in chain 'hoodi'"):
        validate_pq_registration_setting(ephemery._replace(CHAIN_ID=560048), 2**21)


def test_verify_pruned_entry_rejected_for_renamed_builtin_chain_id() -> None:
    for name, chain_setting in ALL_CHAINS.items():
        if chain_setting.CHAIN_ID is None:
            continue
        renamed = chain_setting._replace(NETWORK_NAME=f'custom-{name}')
        entry = pq_consolidation_entry(SAMPLE_BLS_PUBKEY, b'\x22' * 48, renamed)
        assert verify_pq_registration_entry(entry, renamed) is True
        assert verify_pq_registration_entry({**entry, 'pruned_range': {'first': 0, 'last': 15}}, renamed) is False


@pytest.mark.parametrize('chain_id', [None, 0, 2**31])
def test_chain_id_outside_erc_8517_range_rejected(chain_id: int | None) -> None:
    with pytest.raises(ValidationError, match='chain_id'):
        validate_pq_registration_setting(_make_devnet(chain_id=chain_id), None)


def _credential(role: str, devnet_leanxmss_leaves: int | None = 16) -> Credential:
    return Credential(
        mnemonic=TREZOR_MNEMONIC,
        mnemonic_password='',
        index=0,
        amount=0,
        chain_setting=_make_devnet(),
        hex_withdrawal_address=None,
        is_builder=role == 'builder',
        devnet_leanxmss_leaves=devnet_leanxmss_leaves,
    )


def _official_entry(role: str, proof: dict[str, str], devnet: BaseChainSetting) -> dict[str, Any]:
    bls_pk, xmss_pk, sig = (bytes.fromhex(proof[key][2:]) for key in ('blsPubkey', 'xmssPubkey', 'signature'))
    # Neither the VRF root nor the sweep threshold is signed
    vrf = b'\x22' * VRF_ROOT_LENGTH if role == 'validator' else None
    pq_data, calldata = build_pq_registration_calldata(
        role=role, bls_pubkey=bls_pk, xmss_pubkey=xmss_pk, vrf_root=vrf, signature=sig)
    entry: dict[str, Any] = {
        'role': role,
        'bls_pubkey': '0x' + bls_pk.hex(),
        'xmss_pubkey': '0x' + xmss_pk.hex(),
        'pq_data': '0x' + pq_data.hex(),
        'signature': '0x' + sig.hex(),
        'calldata': '0x' + calldata.hex(),
        'chain_id': devnet.CHAIN_ID,
        'network_name': devnet.NETWORK_NAME,
        'deposit_cli_version': DEPOSIT_CLI_VERSION,
    }
    if vrf is not None:
        entry.update({'vrf_root': '0x' + vrf.hex(), 'sweep_threshold': 0})
    return entry


@pytest.mark.parametrize('role, other_role', [('validator', 'builder'), ('builder', 'validator')])
def test_official_leanxmss_pop_vector_with_real_backend(role: str, other_role: str) -> None:
    vector = json.loads(VECTOR_FILE.read_text(encoding='utf-8'))
    proof = vector[f'{role}Proof']
    devnet = _make_devnet(chain_id=int(vector['chainId'], 16))
    assert verify_pq_registration_entry(_official_entry(role, proof, devnet), devnet) is True

    # A proof made for one role's contract is rejected by the other's
    assert verify_pq_registration_entry(_official_entry(other_role, proof, devnet), devnet) is False

    bad_proof = {**proof, 'signature': proof['signature'][:-1] + ('0' if proof['signature'][-1] != '0' else '1')}
    assert verify_pq_registration_entry(_official_entry(role, bad_proof, devnet), devnet) is False


@pytest.mark.parametrize('role', ['validator', 'builder'])
def test_build_export_and_verify_pruned_roundtrip(role: str, tmp_path: Path) -> None:
    devnet = _make_devnet(chain_id=31337)
    credential = _credential(role)
    keystore = credential.save_signing_keystore('password', str(tmp_path), 0, pq=True)
    threshold = 64 if role == 'validator' else 0
    entry = pq_registration_entry(credential, keystore, SAMPLE_BLS_PUBKEY, threshold)
    assert entry['role'] == role
    assert entry.get('sweep_threshold') == (64 if role == 'validator' else None)
    assert entry['xmss_pubkey'] == '0x' + json.loads(Path(keystore).read_text(encoding='utf-8'))['pubkey']
    assert entry['pruned_range'] == {'first': 0, 'last': 15}
    assert ('vrf_root' in entry) == (role == 'validator')

    reg_file = export_pq_registration_data_json(str(tmp_path), 1700000000.0, [entry])
    assert verify_pq_registration_data_json(reg_file, [entry], devnet) is True
    if role == 'validator':  # the threshold is not signed: only the calldata ties it to the entry
        assert verify_pq_registration_entry({**entry, 'sweep_threshold': 65}, devnet) is False


def test_verify_xmss_signature_refuses_a_wrong_one() -> None:
    from eth_xmss_vrf import XmssSecretKey

    key, message = XmssSecretKey.from_seed(bytes(32), 4), bytes(40)
    signature = key.sign(message, 0)
    assert verify_xmss_signature(key.public_key, message, signature) is True
    assert verify_xmss_signature(key.public_key, message, signature[:-1] + bytes([signature[-1] ^ 1])) is False
    assert verify_xmss_signature(key.public_key, b'\x01' + message[1:], signature) is False


def test_pruned_keystore_with_other_leaf_count_rejected(tmp_path: Path) -> None:
    keystore = _credential('validator', 16).save_signing_keystore('password', str(tmp_path), 0, pq=True)
    with pytest.raises(ValidationError, match='does not match the keystore'):
        pq_registration_entry(_credential('validator', 32), keystore, SAMPLE_BLS_PUBKEY)


def test_full_key_signs_from_tree_cache(tmp_path: Path, monkeypatch) -> None:
    # A full key and VRF tree take hours and minutes: a pruned key stands in, loaded "from the cache"
    from eth_xmss_vrf import XmssSecretKey

    credential = _credential('validator', None)
    assert credential.pq_seed is not None
    key = XmssSecretKey.from_seed(derive_xmss_seed(credential.pq_seed), 4)
    pubkey, cache, vrf = bytes(key.public_key), b'tree cache', bytes(range(VRF_ROOT_LENGTH))
    monkeypatch.setattr(credentials_module, 'leanxmss_key', lambda *args: (pubkey, cache))
    loads, vrfs = [], []
    monkeypatch.setattr(pq_registration_module, 'leanxmss_key_from_cache',
                        lambda *args: loads.append(args) or key)
    monkeypatch.setattr(pq_registration_module, 'vrf_root', lambda *args: vrfs.append(args) or vrf)
    # A full key's leaf can be any of 0 to 2^20 - 1, beyond the stand-in's 16: sign at leaf 5
    leaf_calls: list[tuple] = []
    monkeypatch.setattr(pq_registration_module, 'use_pop_leaf', lambda *args: leaf_calls.append(args) or 5)

    keystore = credential.save_signing_keystore('password', str(tmp_path), 0, pq=True)
    entry = pq_registration_entry(credential, keystore, SAMPLE_BLS_PUBKEY)
    assert loads == [(credential.pq_seed, pubkey, cache)]
    assert vrfs == [(credential.pq_seed, None, None, credentials_module.report_progress)]
    assert [call[-1] for call in leaf_calls] == [2**32 - 1]  # the full key's last leaf
    assert entry['xmss_pubkey'] == '0x' + pubkey.hex() and entry['vrf_root'] == '0x' + vrf.hex()
    assert 'pruned_range' not in entry
    assert verify_pq_registration_entry(entry, _make_devnet()) is True


def test_pq_registration_entry_uses_precomputed_vrf_and_validates_it(tmp_path: Path, monkeypatch) -> None:
    from eth_xmss_vrf import XmssSecretKey
    from ethstaker_deposit.signing_protection import signing_protection_path

    precomputed = bytes(range(VRF_ROOT_LENGTH))
    # Build real pruned validator and builder keystores before patching leanxmss_key for the full-key stand-in
    pruned = _credential('validator', 16)
    pruned_ks = pruned.save_signing_keystore('password', str(tmp_path), 1, pq=True)
    builder = _credential('builder', 16)
    builder_ks = builder.save_signing_keystore('password', str(tmp_path), 2, pq=True)

    validator = _credential('validator', None)
    assert validator.pq_seed is not None
    key = XmssSecretKey.from_seed(derive_xmss_seed(validator.pq_seed), 4)
    pubkey, cache = bytes(key.public_key), b'tree cache'
    monkeypatch.setattr(credentials_module, 'leanxmss_key', lambda *args: (pubkey, cache))
    monkeypatch.setattr(pq_registration_module, 'leanxmss_key_from_cache', lambda *args: key)
    monkeypatch.setattr(pq_registration_module, 'vrf_root', lambda *args: pytest.fail('CPU vrf_root was called'))

    keystore = validator.save_signing_keystore('password', str(tmp_path), 0, pq=True)
    sp_path = Path(signing_protection_path(keystore))
    before_sp = sp_path.read_text(encoding='utf-8')

    # Malformed precomputed VRF roots must fail before reserving any leaf in signing_protection
    for bad_vrf in ('a' * VRF_ROOT_LENGTH, b'\x00' * (VRF_ROOT_LENGTH - 1)):
        with pytest.raises(ValueError, match='vrf_root'):
            pq_registration_entry(validator, keystore, SAMPLE_BLS_PUBKEY, vrf=bad_vrf)  # type: ignore[arg-type]
    assert sp_path.read_text(encoding='utf-8') == before_sp

    # Pruned devnet credentials refuse precomputed VRF without consuming a leaf
    pruned_sp = Path(signing_protection_path(pruned_ks))
    pruned_before = pruned_sp.read_text(encoding='utf-8')
    with pytest.raises(ValueError, match='full keys'):
        pq_registration_entry(pruned, pruned_ks, SAMPLE_BLS_PUBKEY, vrf=precomputed)
    assert pruned_sp.read_text(encoding='utf-8') == pruned_before

    # Builder credentials refuse precomputed VRF without consuming a leaf
    builder_sp = Path(signing_protection_path(builder_ks))
    builder_before = builder_sp.read_text(encoding='utf-8')
    with pytest.raises(ValueError, match='vrf_root'):
        pq_registration_entry(builder, builder_ks, SAMPLE_BLS_PUBKEY, vrf=precomputed)
    assert builder_sp.read_text(encoding='utf-8') == builder_before

    # Valid precomputed VRF on a full key skips CPU vrf_root
    monkeypatch.setattr(pq_registration_module, 'use_pop_leaf', lambda *args: 5)
    entry = pq_registration_entry(validator, keystore, SAMPLE_BLS_PUBKEY, vrf=precomputed)
    assert entry['vrf_root'] == '0x' + precomputed.hex()
    assert verify_pq_registration_entry(entry, _make_devnet()) is True
