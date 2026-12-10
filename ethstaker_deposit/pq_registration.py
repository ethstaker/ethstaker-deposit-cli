from collections.abc import Sequence
import json
from typing import Any

from eth_utils import decode_hex

from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.key_handling.key_derivation.path import mnemonic_and_path_to_pq_seed
from ethstaker_deposit.key_handling.key_derivation.pq_tree import (
    HARDENED_OFFSET,
    derive_vrf_seed,
    derive_xmss_seed,
    leanxmss_available,
    leanxmss_cpu_supported,
)
from ethstaker_deposit.settings import (
    ALL_CHAINS,
    DEPOSIT_CLI_VERSION,
    BaseChainSetting,
)
from ethstaker_deposit.utils.crypto import keccak256

POP_DOMAIN = keccak256(b'leanXMSS registration proof of possession v1')
POP_MESSAGE_PADDING = b'\x00\x00\x00\x00'
POP_LEAF_INDEX = 0

BLS_PUBKEY_LENGTH = 48
XMSS_PUBKEY_LENGTH = 36
VRF_ROOT_LENGTH = 36
XMSS_MESSAGE_LENGTH = 36
XMSS_SIGNATURE_LENGTH = 1894
XMSS_LEAF_INDEX_LENGTH = 4
XMSS_MAX_LEAVES = 2**32

VALIDATOR_PQ_DATA_LENGTH = XMSS_PUBKEY_LENGTH + VRF_ROOT_LENGTH  # 72
BUILDER_PQ_DATA_LENGTH = XMSS_PUBKEY_LENGTH  # 36
VALIDATOR_CALLDATA_LENGTH = BLS_PUBKEY_LENGTH + VALIDATOR_PQ_DATA_LENGTH + XMSS_SIGNATURE_LENGTH  # 2014
BUILDER_CALLDATA_LENGTH = BLS_PUBKEY_LENGTH + BUILDER_PQ_DATA_LENGTH + XMSS_SIGNATURE_LENGTH  # 1978

ROLE_TO_INDEX: dict[str, int] = {
    'validator': 0,
    'builder': 1,
}


def _require_lean_pq() -> Any:
    if not leanxmss_available():
        raise ValidationError("`py-lean-pq` is not available on this platform.")
    if not leanxmss_cpu_supported():
        raise ValidationError("`py-lean-pq` requires a CPU with AVX2 and PCLMULQDQ support.")
    import py_lean_pq
    return py_lean_pq


def parse_role(value: str) -> str:
    normalized = value.strip().lower()
    if normalized in ROLE_TO_INDEX:
        return normalized
    raise ValidationError(f"Invalid PQ registration role: {value!r}. Expected 'validator' or 'builder'.")


def extract_xmss_leaf_index(signature: bytes) -> int:
    if len(signature) != XMSS_SIGNATURE_LENGTH:
        raise ValueError(f"leanXMSS signature must be {XMSS_SIGNATURE_LENGTH} bytes. Got {len(signature)}.")
    return int.from_bytes(signature[:XMSS_LEAF_INDEX_LENGTH], 'little')


def compute_pop_message(*, chain_id: int, bls_pubkey: bytes, xmss_pubkey: bytes) -> bytes:
    """
    Compute the 36-byte EIP-8483 proof-of-possession message:
    keccak256(POP_DOMAIN || uint256(chain_id).to_bytes(32, 'big') || bls_pubkey || xmss_pubkey) || 0x00000000.
    """
    if isinstance(chain_id, bool) or not isinstance(chain_id, int) or not (1 <= chain_id < 2**256):
        raise ValueError(f"`chain_id` must satisfy 1 <= chain_id < 2**256. Got {chain_id!r}.")
    if len(bls_pubkey) != BLS_PUBKEY_LENGTH:
        raise ValueError(f"`bls_pubkey` must be {BLS_PUBKEY_LENGTH} bytes. Got {len(bls_pubkey)}.")
    if len(xmss_pubkey) != XMSS_PUBKEY_LENGTH:
        raise ValueError(f"`xmss_pubkey` must be {XMSS_PUBKEY_LENGTH} bytes. Got {len(xmss_pubkey)}.")
    return keccak256(POP_DOMAIN + chain_id.to_bytes(32, 'big') + bls_pubkey + xmss_pubkey) + POP_MESSAGE_PADDING


def build_pq_registration_calldata(
    *,
    role: str,
    bls_pubkey: bytes,
    xmss_pubkey: bytes,
    signature: bytes,
    vrf_root: bytes | None = None,
) -> tuple[bytes, bytes]:
    """
    Build `(pq_data, calldata)` for an EIP-8483 validator or builder registration.
    """
    role = parse_role(role)
    if len(bls_pubkey) != BLS_PUBKEY_LENGTH:
        raise ValueError(f"`bls_pubkey` must be {BLS_PUBKEY_LENGTH} bytes. Got {len(bls_pubkey)}.")
    if len(xmss_pubkey) != XMSS_PUBKEY_LENGTH:
        raise ValueError(f"`xmss_pubkey` must be {XMSS_PUBKEY_LENGTH} bytes. Got {len(xmss_pubkey)}.")
    if extract_xmss_leaf_index(signature) != POP_LEAF_INDEX:
        raise ValueError(f"EIP-8483 proof of possession must be signed at leaf {POP_LEAF_INDEX}.")

    if role == 'validator':
        if vrf_root is None or len(vrf_root) != VRF_ROOT_LENGTH:
            raise ValueError(f"Validator registration requires a {VRF_ROOT_LENGTH}-byte `vrf_root`.")
        pq_data = xmss_pubkey + vrf_root
        return pq_data, bls_pubkey + pq_data + signature

    if vrf_root is not None:
        raise ValueError("Builder registration does not accept a `vrf_root`.")
    return xmss_pubkey, bls_pubkey + xmss_pubkey + signature


def verify_xmss_signature(public_key: bytes, message: bytes, signature: bytes) -> bool:
    if (
        len(public_key) != XMSS_PUBKEY_LENGTH
        or len(message) != XMSS_MESSAGE_LENGTH
        or len(signature) != XMSS_SIGNATURE_LENGTH
    ):
        return False
    lpq = _require_lean_pq()
    try:
        lpq.xmss_verify(public_key, message, signature)
        return True
    except (lpq.LeanPqError, ValueError):
        return False


def build_pq_registration_entry(
    *,
    mnemonic: str,
    mnemonic_password: str,
    account_index: int,
    role: str,
    bls_pubkey: bytes,
    chain_setting: BaseChainSetting,
    devnet_leanxmss_leaves: int | None = None,
) -> dict[str, Any]:
    role = parse_role(role)
    chain_id = chain_setting.CHAIN_ID
    if chain_id is None or not (1 <= chain_id < HARDENED_OFFSET):
        raise ValidationError(
            f"ERC-8517 requires a chain_id between 1 and {HARDENED_OFFSET - 1}. Got {chain_id!r}."
        )
    if not (0 <= account_index < HARDENED_OFFSET):
        raise ValidationError(f"`account_index` must satisfy 0 <= index < {HARDENED_OFFSET}. Got {account_index}.")
    if devnet_leanxmss_leaves is not None:
        if chain_setting.NETWORK_NAME in ALL_CHAINS:
            raise ValidationError(
                f"--devnet_leanxmss_leaves is forbidden on built-in chain '{chain_setting.NETWORK_NAME}'."
            )
        if not (1 <= devnet_leanxmss_leaves <= XMSS_MAX_LEAVES):
            raise ValidationError(f"--devnet_leanxmss_leaves must be between 1 and {XMSS_MAX_LEAVES}.")

    lpq = _require_lean_pq()
    path = f'm/5326/3600/{chain_id}/{ROLE_TO_INDEX[role]}/{account_index}'
    account_seed = mnemonic_and_path_to_pq_seed(mnemonic=mnemonic, path=path, password=mnemonic_password)
    xmss_seed = derive_xmss_seed(account_seed)

    if devnet_leanxmss_leaves is not None:
        xmss_key = lpq.XmssSecretKey.from_seed_pruned(xmss_seed, 0, devnet_leanxmss_leaves - 1)
    else:
        xmss_key = lpq.XmssSecretKey.from_seed(xmss_seed)
    xmss_pubkey = bytes(xmss_key.public_key)

    vrf_root: bytes | None = None
    if role == 'validator':
        vrf_seed = derive_vrf_seed(account_seed)
        if devnet_leanxmss_leaves is not None:
            vrf_key = lpq.VrfKey.from_seed_pruned(vrf_seed, 0, devnet_leanxmss_leaves - 1)
        else:
            vrf_key = lpq.VrfKey.from_seed(vrf_seed)
        vrf_root = bytes(vrf_key.root())

    pop_message = compute_pop_message(chain_id=chain_id, bls_pubkey=bls_pubkey, xmss_pubkey=xmss_pubkey)
    signature = bytes(xmss_key.sign(pop_message, POP_LEAF_INDEX))
    if not verify_xmss_signature(xmss_pubkey, pop_message, signature):
        raise ValidationError("Generated EIP-8483 leanXMSS proof of possession failed verification.")

    pq_data, calldata = build_pq_registration_calldata(
        role=role,
        bls_pubkey=bls_pubkey,
        xmss_pubkey=xmss_pubkey,
        signature=signature,
        vrf_root=vrf_root,
    )

    entry: dict[str, Any] = {
        'role': role,
        'bls_pubkey': '0x' + bls_pubkey.hex(),
        'xmss_pubkey': '0x' + xmss_pubkey.hex(),
    }
    if vrf_root is not None:
        entry['vrf_root'] = '0x' + vrf_root.hex()
    entry.update({
        'pq_data': '0x' + pq_data.hex(),
        'signature': '0x' + signature.hex(),
        'calldata': '0x' + calldata.hex(),
        'chain_id': chain_id,
        'network_name': chain_setting.NETWORK_NAME,
        'deposit_cli_version': DEPOSIT_CLI_VERSION,
    })
    if devnet_leanxmss_leaves is not None:
        entry['pruned_range'] = {'first': 0, 'last': devnet_leanxmss_leaves - 1}
    return entry


def verify_pq_registration_entry(entry: dict[str, Any], chain_setting: BaseChainSetting) -> bool:
    try:
        role = parse_role(entry['role'])
        if chain_setting.CHAIN_ID is None or entry['chain_id'] != chain_setting.CHAIN_ID:
            return False
        if entry['network_name'] != chain_setting.NETWORK_NAME:
            return False
        if 'pruned_range' in entry and chain_setting.NETWORK_NAME in ALL_CHAINS:
            return False

        bls_pubkey = decode_hex(entry['bls_pubkey'])
        xmss_pubkey = decode_hex(entry['xmss_pubkey'])
        pq_data = decode_hex(entry['pq_data'])
        signature = decode_hex(entry['signature'])
        calldata = decode_hex(entry['calldata'])
        vrf_root = decode_hex(entry['vrf_root']) if 'vrf_root' in entry else None

        expected_pq_data, expected_calldata = build_pq_registration_calldata(
            role=role,
            bls_pubkey=bls_pubkey,
            xmss_pubkey=xmss_pubkey,
            signature=signature,
            vrf_root=vrf_root,
        )
        if pq_data != expected_pq_data or calldata != expected_calldata:
            return False
        pop_message = compute_pop_message(
            chain_id=entry['chain_id'],
            bls_pubkey=bls_pubkey,
            xmss_pubkey=xmss_pubkey,
        )
        return verify_xmss_signature(xmss_pubkey, pop_message, signature)
    except (KeyError, TypeError, ValueError, ValidationError):
        return False


def verify_pq_registration_data_json(
    filefolder: str,
    expected_entries: Sequence[dict[str, Any]],
    chain_setting: BaseChainSetting,
) -> bool:
    with open(filefolder, encoding='utf-8') as f:
        loaded = json.load(f)
    if not isinstance(loaded, list) or len(loaded) != len(expected_entries):
        return False
    return all(
        entry == expected and verify_pq_registration_entry(entry, chain_setting)
        for entry, expected in zip(loaded, expected_entries)
    )
