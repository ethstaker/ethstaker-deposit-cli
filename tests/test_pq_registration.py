import copy
import json
from pathlib import Path

import pytest

from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.key_handling.key_derivation.pq_tree import leanxmss_available
from ethstaker_deposit.pq_registration import (
    BUILDER_CALLDATA_LENGTH,
    POP_DOMAIN,
    VALIDATOR_CALLDATA_LENGTH,
    VRF_ROOT_LENGTH,
    XMSS_MESSAGE_LENGTH,
    XMSS_PUBKEY_LENGTH,
    XMSS_SIGNATURE_LENGTH,
    build_pq_registration_calldata,
    build_pq_registration_entry,
    compute_pop_message,
    extract_xmss_leaf_index,
    verify_pq_registration_data_json,
    verify_pq_registration_entry,
)
from ethstaker_deposit.settings import (
    ALL_CHAINS,
    DEPOSIT_CLI_VERSION,
    BaseChainSetting,
    get_chain_setting,
    get_devnet_chain_setting,
)
from ethstaker_deposit.utils.export_data import export_pq_registration_data_json

TREZOR_MNEMONIC = (
    'abandon abandon abandon abandon abandon abandon '
    'abandon abandon abandon abandon abandon about'
)
SAMPLE_BLS_PUBKEY = bytes.fromhex(
    '739e40c752e9f0dcf5771f5725dc63db87b606c4de2a37459c06555419eef177'
    '20e5722c178002f0ae7b22a8afe8389f'
)
VECTOR_FILE = Path(__file__).parent / 'test_pq_registration_vectors' / 'leanxmss_pop_vector.json'
WAITING_FOR_VECTOR = pytest.mark.skip(reason='the EIP-8483 vector is for py-lean-pq 0.23 (36 bytes): '
                                             'waiting for its 0.24 vector')


def _make_devnet(chain_id: int | None = 31337) -> BaseChainSetting:
    return get_devnet_chain_setting(
        network_name='hegota-devnet-0',
        genesis_fork_version='20000910',
        exit_fork_version='40000910',
        genesis_validator_root='21' * 32,
    )._replace(CHAIN_ID=chain_id)


@WAITING_FOR_VECTOR
def test_pop_domain_and_message_match_official_vector() -> None:
    vector = json.loads(VECTOR_FILE.read_text(encoding='utf-8'))
    assert POP_DOMAIN == bytes.fromhex(vector['popDomain'][2:])

    proof = vector['proof']
    msg = compute_pop_message(
        chain_id=int(vector['chainId'], 16),
        bls_pubkey=bytes.fromhex(proof['blsPubkey'][2:]),
        xmss_pubkey=bytes.fromhex(proof['xmssPubkey'][2:]),
    )
    assert len(msg) == XMSS_MESSAGE_LENGTH == 40
    assert msg.endswith(bytes(8))
    assert msg == bytes.fromhex(proof['message'][2:])


def test_build_calldata_layouts_and_leaf_zero_check() -> None:
    xmss_pk = b'\x11' * XMSS_PUBKEY_LENGTH
    vrf_root = b'\x22' * VRF_ROOT_LENGTH
    leaf0_sig = b'\x00\x00\x00\x00' + b'\xaa' * (XMSS_SIGNATURE_LENGTH - 4)
    leaf7_sig = (7).to_bytes(4, 'little') + b'\xaa' * (XMSS_SIGNATURE_LENGTH - 4)

    assert extract_xmss_leaf_index(leaf0_sig) == 0
    assert extract_xmss_leaf_index(leaf7_sig) == 7

    val_pq_data, val_calldata = build_pq_registration_calldata(
        role='validator',
        bls_pubkey=SAMPLE_BLS_PUBKEY,
        xmss_pubkey=xmss_pk,
        vrf_root=vrf_root,
        signature=leaf0_sig,
    )
    assert len(val_pq_data) == 80
    assert len(val_calldata) == VALIDATOR_CALLDATA_LENGTH == 2392
    assert val_calldata == SAMPLE_BLS_PUBKEY + xmss_pk + vrf_root + leaf0_sig

    bldr_pq_data, bldr_calldata = build_pq_registration_calldata(
        role='builder',
        bls_pubkey=SAMPLE_BLS_PUBKEY,
        xmss_pubkey=xmss_pk,
        signature=leaf0_sig,
    )
    assert len(bldr_pq_data) == 40
    assert len(bldr_calldata) == BUILDER_CALLDATA_LENGTH == 2352
    assert bldr_calldata == SAMPLE_BLS_PUBKEY + xmss_pk + leaf0_sig

    with pytest.raises(ValueError, match='leaf 0'):
        build_pq_registration_calldata(
            role='validator',
            bls_pubkey=SAMPLE_BLS_PUBKEY,
            xmss_pubkey=xmss_pk,
            vrf_root=vrf_root,
            signature=leaf7_sig,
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


def test_pruned_leaves_forbidden_on_all_builtin_chains() -> None:
    for name in ALL_CHAINS:
        chain_setting = get_chain_setting(name)
        if chain_setting.CHAIN_ID is None or chain_setting.CHAIN_ID >= 2**31:
            continue
        with pytest.raises(ValidationError, match='forbidden'):
            build_pq_registration_entry(
                mnemonic=TREZOR_MNEMONIC,
                mnemonic_password='',
                account_index=0,
                role='validator',
                bls_pubkey=SAMPLE_BLS_PUBKEY,
                chain_setting=chain_setting,
                devnet_leanxmss_leaves=16,
            )


@WAITING_FOR_VECTOR
@pytest.mark.skipif(not leanxmss_available(), reason='py-lean-pq is not available on this platform')
def test_official_leanxmss_pop_vector_with_real_backend() -> None:
    vector = json.loads(VECTOR_FILE.read_text(encoding='utf-8'))
    proof = vector['proof']
    chain_id = int(vector['chainId'], 16)
    bls_pk = bytes.fromhex(proof['blsPubkey'][2:])
    xmss_pk = bytes.fromhex(proof['xmssPubkey'][2:])
    vrf_data = bytes.fromhex(proof['pqData'][2:])
    sig = bytes.fromhex(proof['signature'][2:])
    devnet = _make_devnet(chain_id=chain_id)

    val_pq_data, val_calldata = build_pq_registration_calldata(
        role='validator',
        bls_pubkey=bls_pk,
        xmss_pubkey=xmss_pk,
        vrf_root=vrf_data,
        signature=sig,
    )
    val_entry = {
        'role': 'validator',
        'bls_pubkey': '0x' + bls_pk.hex(),
        'xmss_pubkey': '0x' + xmss_pk.hex(),
        'vrf_root': '0x' + vrf_data.hex(),
        'pq_data': '0x' + val_pq_data.hex(),
        'signature': '0x' + sig.hex(),
        'calldata': '0x' + val_calldata.hex(),
        'chain_id': chain_id,
        'network_name': devnet.NETWORK_NAME,
        'deposit_cli_version': DEPOSIT_CLI_VERSION,
    }
    assert verify_pq_registration_entry(val_entry, devnet) is True

    bldr_pq_data, bldr_calldata = build_pq_registration_calldata(
        role='builder',
        bls_pubkey=bls_pk,
        xmss_pubkey=xmss_pk,
        signature=sig,
    )
    bldr_entry = {
        'role': 'builder',
        'bls_pubkey': '0x' + bls_pk.hex(),
        'xmss_pubkey': '0x' + xmss_pk.hex(),
        'pq_data': '0x' + bldr_pq_data.hex(),
        'signature': '0x' + sig.hex(),
        'calldata': '0x' + bldr_calldata.hex(),
        'chain_id': chain_id,
        'network_name': devnet.NETWORK_NAME,
        'deposit_cli_version': DEPOSIT_CLI_VERSION,
    }
    assert verify_pq_registration_entry(bldr_entry, devnet) is True

    bad_sig = bytearray(sig)
    bad_sig[-1] ^= 0x01
    bad_entry = copy.deepcopy(val_entry)
    bad_entry['signature'] = '0x' + bytes(bad_sig).hex()
    bad_entry['calldata'] = '0x' + (bls_pk + val_pq_data + bytes(bad_sig)).hex()
    assert verify_pq_registration_entry(bad_entry, devnet) is False


@pytest.mark.skipif(not leanxmss_available(), reason='py-lean-pq is not available on this platform')
@pytest.mark.parametrize('role', ['validator', 'builder'])
def test_build_export_and_verify_pruned_roundtrip(role: str, tmp_path: Path) -> None:
    devnet = _make_devnet(chain_id=31337)
    entry = build_pq_registration_entry(
        mnemonic=TREZOR_MNEMONIC,
        mnemonic_password='',
        account_index=0,
        role=role,
        bls_pubkey=SAMPLE_BLS_PUBKEY,
        chain_setting=devnet,
        devnet_leanxmss_leaves=16,
    )
    assert entry['role'] == role
    assert entry['pruned_range'] == {'first': 0, 'last': 15}
    assert ('vrf_root' in entry) == (role == 'validator')

    reg_file = export_pq_registration_data_json(str(tmp_path), 1700000000.0, [entry])
    assert verify_pq_registration_data_json(reg_file, [entry], devnet) is True
