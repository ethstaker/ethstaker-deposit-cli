from collections.abc import Sequence
import json
from typing import Any

from eth_utils import decode_hex

from ethstaker_deposit.credentials import Credential, build_and_compare
from ethstaker_deposit.exceptions import ValidationError
from ethstaker_deposit.key_handling.key_derivation.pq_tree import (
    HARDENED_OFFSET,
    derive_xmss_seed,
    leanxmss_available,
    leanxmss_key_from_cache,
    pruned_b,
    vrf_root,
)
from ethstaker_deposit.key_handling.keystore import LeanXmssKeystore
from ethstaker_deposit.settings import (
    ALL_CHAINS,
    DEPOSIT_CLI_VERSION,
    EPHEMERY,
    BaseChainSetting,
)
from ethstaker_deposit.signing_protection import (
    require_genesis_validators_root,
    signing_protection_path,
    use_pop_leaf,
)
from ethstaker_deposit.utils.crypto import keccak256

POP_DOMAINS: dict[str, bytes] = {
    'validator': keccak256(b'leanXMSS validator registration proof of possession v1'),
    'builder': keccak256(b'leanXMSS builder registration proof of possession v1'),
}
POP_MESSAGE_PADDING = bytes(8)

BLS_PUBKEY_LENGTH = 48
XMSS_PUBKEY_LENGTH = 40
VRF_ROOT_LENGTH = 40
XMSS_MESSAGE_LENGTH = 40
XMSS_SIGNATURE_LENGTH = 2264
SWEEP_THRESHOLD_LENGTH = 2
# Sweep threshold bounds, in whole ETH: MIN_ACTIVATION_BALANCE to Izar's 8192 ETH maximum effective balance.
# 0 sets no threshold. The fork raises one below the validator's effective balance to that balance
MIN_SWEEP_THRESHOLD = 32
MAX_SWEEP_THRESHOLD = 8192
# A consolidation's pq_data: 32 zero bytes, then the target's BLS public key
CONSOLIDATION_PREFIX = bytes(32)
# Effective balances a consolidation check takes, in whole ETH: above the 16 ETH ejection balance, to the 0x02 maximum
MIN_EFFECTIVE_BALANCE = 17
MAX_EFFECTIVE_BALANCE = 2048
# A validator whose effective balance is not given is taken to be a 0x01 one
ASSUMED_EFFECTIVE_BALANCE = 32
# Unswept rewards a validator can hold just before its sweep, as a share of its effective balance
REWARD_APR_PERCENT = 2.6  # above today's, to be conservative
SWEEP_DAYS = 6  # 5.5 days for 634,240 validators at 16 withdrawals a slot, in December 2026
UNSWEPT_REWARDS = REWARD_APR_PERCENT / 100 * SWEEP_DAYS / 365
# How far a balance can sit above an effective balance before it rises: 1.25 ETH, the upward hysteresis threshold
HYSTERESIS_UPWARD = 1.25
XMSS_MAX_LEAVES = 2**32

VALIDATOR_PQ_DATA_LENGTH = XMSS_PUBKEY_LENGTH + VRF_ROOT_LENGTH  # 80
BUILDER_PQ_DATA_LENGTH = XMSS_PUBKEY_LENGTH  # 40
VALIDATOR_CALLDATA_LENGTH = (
    BLS_PUBKEY_LENGTH + VALIDATOR_PQ_DATA_LENGTH + SWEEP_THRESHOLD_LENGTH + XMSS_SIGNATURE_LENGTH)  # 2394
BUILDER_CALLDATA_LENGTH = BLS_PUBKEY_LENGTH + BUILDER_PQ_DATA_LENGTH + XMSS_SIGNATURE_LENGTH  # 2352
CONSOLIDATION_CALLDATA_LENGTH = BLS_PUBKEY_LENGTH + len(CONSOLIDATION_PREFIX) + BLS_PUBKEY_LENGTH  # 128

ROLE_TO_INDEX: dict[str, int] = {
    'validator': 0,
    'builder': 1,
}


def _require_library() -> Any:
    if not leanxmss_available():
        raise ValidationError("`eth-xmss-vrf` is not available on this platform.")
    import eth_xmss_vrf
    return eth_xmss_vrf


def parse_role(value: str) -> str:
    normalized = value.strip().lower()
    if normalized in ROLE_TO_INDEX:
        return normalized
    raise ValidationError(f"Invalid PQ registration role: {value!r}. Expected 'validator' or 'builder'.")


def compute_pop_message(*, role: str, chain_id: int, bls_pubkey: bytes, xmss_pubkey: bytes) -> bytes:
    """
    Compute the 40-byte EIP-8483 proof-of-possession message, with the `role`'s own POP_DOMAIN:
    keccak256(POP_DOMAIN || uint256(chain_id).to_bytes(32, 'big') || bls_pubkey || xmss_pubkey) || 0x0000000000000000.
    """
    if isinstance(chain_id, bool) or not isinstance(chain_id, int) or not (1 <= chain_id < 2**256):
        raise ValueError(f"`chain_id` must satisfy 1 <= chain_id < 2**256. Got {chain_id!r}.")
    if len(bls_pubkey) != BLS_PUBKEY_LENGTH:
        raise ValueError(f"`bls_pubkey` must be {BLS_PUBKEY_LENGTH} bytes. Got {len(bls_pubkey)}.")
    if len(xmss_pubkey) != XMSS_PUBKEY_LENGTH:
        raise ValueError(f"`xmss_pubkey` must be {XMSS_PUBKEY_LENGTH} bytes. Got {len(xmss_pubkey)}.")
    domain = POP_DOMAINS[parse_role(role)]
    return keccak256(domain + chain_id.to_bytes(32, 'big') + bls_pubkey + xmss_pubkey) + POP_MESSAGE_PADDING


def max_consolidated_balance(effective_balances: Sequence[int]) -> float:
    """
    The most balance validators with `effective_balances`, in whole ETH, can hold. One at its maximum effective
    balance holds up to a sweep's rewards above it; one below is not swept and holds up to the hysteresis threshold.
    """
    # shortcut: 32 is taken as a swept 0x01 validator, though a 0x02 one at 32 holds up to 1.25 ETH more; upgrade if
    # `eb` ever comes with the credential type
    return sum(eb * (1 + UNSWEPT_REWARDS) if eb in (ASSUMED_EFFECTIVE_BALANCE, MAX_EFFECTIVE_BALANCE)
               else eb + HYSTERESIS_UPWARD for eb in effective_balances)


def validate_sweep_threshold(sweep_threshold: int) -> int:
    """
    Raise ValueError unless `sweep_threshold` is 0, for none, or whole ETH within the sweep threshold bounds.
    """
    if isinstance(sweep_threshold, bool) or not isinstance(sweep_threshold, int) or not (
            sweep_threshold == 0 or MIN_SWEEP_THRESHOLD <= sweep_threshold <= MAX_SWEEP_THRESHOLD):
        raise ValueError(f"A sweep threshold must be 0 (none) or between {MIN_SWEEP_THRESHOLD} and "
                         f"{MAX_SWEEP_THRESHOLD} ETH. Got {sweep_threshold!r}.")
    return sweep_threshold


def build_pq_registration_calldata(
    *,
    role: str,
    bls_pubkey: bytes,
    xmss_pubkey: bytes,
    signature: bytes,
    vrf_root: bytes | None = None,
    sweep_threshold: int = 0,
) -> tuple[bytes, bytes]:
    """
    Build `(pq_data, calldata)` for an EIP-8483 validator or builder registration. A validator's `sweep_threshold`,
    in ETH, goes before the signature, big-endian; 0 sets none.
    """
    role = parse_role(role)
    if len(bls_pubkey) != BLS_PUBKEY_LENGTH:
        raise ValueError(f"`bls_pubkey` must be {BLS_PUBKEY_LENGTH} bytes. Got {len(bls_pubkey)}.")
    if len(xmss_pubkey) != XMSS_PUBKEY_LENGTH:
        raise ValueError(f"`xmss_pubkey` must be {XMSS_PUBKEY_LENGTH} bytes. Got {len(xmss_pubkey)}.")
    if len(signature) != XMSS_SIGNATURE_LENGTH:
        raise ValueError(f"leanXMSS signature must be {XMSS_SIGNATURE_LENGTH} bytes. Got {len(signature)}.")

    if role == 'validator':
        if vrf_root is None or len(vrf_root) != VRF_ROOT_LENGTH:
            raise ValueError(f"Validator registration requires a {VRF_ROOT_LENGTH}-byte `vrf_root`.")
        pq_data = xmss_pubkey + vrf_root
        threshold = validate_sweep_threshold(sweep_threshold).to_bytes(SWEEP_THRESHOLD_LENGTH, 'big')
        return pq_data, bls_pubkey + pq_data + threshold + signature

    if vrf_root is not None:
        raise ValueError("Builder registration does not accept a `vrf_root`.")
    if sweep_threshold != 0:
        raise ValueError("Builder registration does not accept a `sweep_threshold`.")
    return xmss_pubkey, bls_pubkey + xmss_pubkey + signature


def build_pq_consolidation_calldata(bls_pubkey: bytes, target_pubkey: bytes) -> bytes:
    """
    Build the calldata of an EIP-8483 consolidation of the validator with `bls_pubkey` into another validator,
    `target_pubkey`. It carries no PQ material and no sweep threshold, and needs no proof of possession.
    """
    if len(bls_pubkey) != BLS_PUBKEY_LENGTH or len(target_pubkey) != BLS_PUBKEY_LENGTH:
        raise ValueError(f"Both BLS public keys must be {BLS_PUBKEY_LENGTH} bytes.")
    if target_pubkey == bls_pubkey:
        raise ValueError("A validator cannot consolidate into itself: register it instead.")
    return bls_pubkey + CONSOLIDATION_PREFIX + target_pubkey


def verify_xmss_signature(public_key: bytes, message: bytes, signature: bytes) -> bool:
    if (
        len(public_key) != XMSS_PUBKEY_LENGTH
        or len(message) != XMSS_MESSAGE_LENGTH
        or len(signature) != XMSS_SIGNATURE_LENGTH
    ):
        return False
    exv = _require_library()
    try:
        return bool(exv.xmss_verify(public_key, message, signature))
    except (exv.EthXmssVrfError, ValueError):
        return False


_BUILTIN_CHAIN_NAMES_BY_ID: dict[int, str] = {
    setting.CHAIN_ID: name
    for name, setting in ALL_CHAINS.items()
    if setting.CHAIN_ID is not None
}


def _builtin_chain_name(chain_setting: BaseChainSetting) -> str | None:
    """
    The built-in chain name matching `chain_setting` by network name or EIP-155 chain ID, or None for custom devnets and
    for Ephemery: its reset every 28 days needs new keys, which only pruned ones make practical.
    """
    if chain_setting.NETWORK_NAME in ALL_CHAINS and chain_setting.NETWORK_NAME != EPHEMERY:
        return chain_setting.NETWORK_NAME
    if chain_setting.CHAIN_ID is not None:
        return _BUILTIN_CHAIN_NAMES_BY_ID.get(chain_setting.CHAIN_ID)
    return None


def validate_pq_registration_setting(chain_setting: BaseChainSetting, devnet_leanxmss_leaves: int | None) -> int:
    """
    The chain id of `chain_setting`. Raise ValidationError unless ERC-8517 can derive keys for this chain, and pruned
    keys stay off built-in chains other than Ephemery.
    """
    chain_id = chain_setting.CHAIN_ID
    if chain_id is None or not (1 <= chain_id < HARDENED_OFFSET):
        raise ValidationError(
            f"ERC-8517 requires a chain_id between 1 and {HARDENED_OFFSET - 1}. Got {chain_id!r}."
        )
    if devnet_leanxmss_leaves is not None:
        builtin_name = _builtin_chain_name(chain_setting)
        if builtin_name is not None:
            raise ValidationError(
                f"--devnet_leanxmss_leaves is forbidden on built-in chain '{builtin_name}'."
            )
        try:
            pruned_b(devnet_leanxmss_leaves)
        except ValueError as e:
            raise ValidationError(f"--devnet_leanxmss_leaves: {e}") from e
    require_genesis_validators_root(chain_setting)
    return chain_id


def pq_registration_entry(credential: Credential, keystore_filefolder: str, bls_pubkey: bytes,
                          sweep_threshold: int = 0, vrf: bytes | None = None) -> dict[str, Any]:
    """
    The EIP-8483 registration of `credential`'s leanXMSS key, saved at `keystore_filefolder`, for `bls_pubkey`, with
    a validator's `sweep_threshold` in ETH, 0 for none, and its full-key `vrf` root when already built and checked for
    this credential (as on a GPU). The keystore must have been verified: its pubkey is trusted, and a caller-supplied
    `vrf` is trusted as well. A full key is loaded from its tree cache in seconds; a validator's VRF tree is built when
    `vrf` is not given, which takes minutes for a full one.
    """
    exv = _require_library()
    chain_setting = credential.chain_setting
    devnet_leanxmss_leaves = credential.devnet_leanxmss_leaves
    chain_id = validate_pq_registration_setting(chain_setting, devnet_leanxmss_leaves)
    if credential.pq_seed is None:
        raise ValidationError("No ERC-8517 seed: chain id or index out of its range.")
    role = 'builder' if credential.is_builder else 'validator'

    xmss_pubkey = bytes.fromhex(LeanXmssKeystore.from_file(keystore_filefolder).pubkey)
    if devnet_leanxmss_leaves is not None:
        xmss_key = exv.XmssSecretKey.from_seed(
            derive_xmss_seed(credential.pq_seed), pruned_b(devnet_leanxmss_leaves), threads=credential.max_threads)
        if bytes(xmss_key.public_key) != xmss_pubkey:
            raise ValidationError(
                f"--devnet_leanxmss_leaves {devnet_leanxmss_leaves} does not match the keystore {keystore_filefolder}."
            )
    else:
        with open(LeanXmssKeystore.cache_path(keystore_filefolder), 'rb') as f:
            xmss_key = leanxmss_key_from_cache(credential.pq_seed, xmss_pubkey, f.read())

    if role == 'validator':
        if vrf is not None:
            if devnet_leanxmss_leaves is not None:
                raise ValueError("Precomputed `vrf` is only supported for full keys.")
            if not isinstance(vrf, bytes) or len(vrf) != VRF_ROOT_LENGTH:
                raise ValueError(f"Validator registration requires a {VRF_ROOT_LENGTH}-byte `vrf_root`.")
        else:
            seed = credential.pq_seed
            vrf = build_and_compare(
                lambda on_progress: vrf_root(seed, devnet_leanxmss_leaves, credential.max_threads, on_progress),
                credential.build_twice)
    elif vrf is not None:
        raise ValueError("Builder registration does not accept a `vrf_root`.")

    pop_message = compute_pop_message(role=role, chain_id=chain_id, bls_pubkey=bls_pubkey, xmss_pubkey=xmss_pubkey)
    # EIP-8483 accepts any leaf: one of the leaves reserved for occasional signers, from the message (ERC-8570)
    last_leaf = XMSS_MAX_LEAVES - 1 if devnet_leanxmss_leaves is None else devnet_leanxmss_leaves - 1
    leaf = use_pop_leaf(signing_protection_path(keystore_filefolder), require_genesis_validators_root(chain_setting),
                        xmss_pubkey, pop_message, last_leaf)
    signature = bytes(xmss_key.sign(pop_message, leaf))
    if not verify_xmss_signature(xmss_pubkey, pop_message, signature):
        raise ValidationError("Generated EIP-8483 leanXMSS proof of possession failed verification.")

    pq_data, calldata = build_pq_registration_calldata(
        role=role,
        bls_pubkey=bls_pubkey,
        xmss_pubkey=xmss_pubkey,
        signature=signature,
        vrf_root=vrf,
        sweep_threshold=sweep_threshold,
    )

    entry: dict[str, Any] = {
        'role': role,
        'bls_pubkey': '0x' + bls_pubkey.hex(),
        'xmss_pubkey': '0x' + xmss_pubkey.hex(),
    }
    if vrf is not None:
        entry['vrf_root'] = '0x' + vrf.hex()
        entry['sweep_threshold'] = sweep_threshold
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


def _pq_registration_builder(kwargs: dict[str, Any]) -> dict[str, Any]:
    return pq_registration_entry(**kwargs)


def pq_consolidation_entry(bls_pubkey: bytes, target_pubkey: bytes, chain_setting: BaseChainSetting) -> dict[str, Any]:
    """
    The EIP-8483 consolidation of the validator with `bls_pubkey` into the one with `target_pubkey`.
    """
    return {
        'role': 'validator',
        'bls_pubkey': '0x' + bls_pubkey.hex(),
        'target_pubkey': '0x' + target_pubkey.hex(),
        'calldata': '0x' + build_pq_consolidation_calldata(bls_pubkey, target_pubkey).hex(),
        'chain_id': chain_setting.CHAIN_ID,
        'network_name': chain_setting.NETWORK_NAME,
        'deposit_cli_version': DEPOSIT_CLI_VERSION,
    }


def verify_pq_registration_entry(entry: dict[str, Any], chain_setting: BaseChainSetting) -> bool:
    try:
        role = parse_role(entry['role'])
        if chain_setting.CHAIN_ID is None or entry['chain_id'] != chain_setting.CHAIN_ID:
            return False
        if entry['network_name'] != chain_setting.NETWORK_NAME:
            return False
        if 'pruned_range' in entry and _builtin_chain_name(chain_setting) is not None:
            return False

        bls_pubkey = decode_hex(entry['bls_pubkey'])
        if 'target_pubkey' in entry:
            return role == 'validator' and decode_hex(entry['calldata']) == build_pq_consolidation_calldata(
                bls_pubkey, decode_hex(entry['target_pubkey']))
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
            sweep_threshold=entry['sweep_threshold'] if role == 'validator' else 0,
        )
        if pq_data != expected_pq_data or calldata != expected_calldata:
            return False
        pop_message = compute_pop_message(
            role=role,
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
