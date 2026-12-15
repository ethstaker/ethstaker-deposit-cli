# pq-registration

{{#include ./snippet/warning_message.md}}

## Description

Generates [EIP-8483](https://eips.ethereum.org/EIPS/eip-8483) post-quantum registration calldata offline for validators or builders. Account seeds are derived from your mnemonic per [ERC-8517](https://eips.ethereum.org/EIPS/eip-8517) (`m/5326/3600/<chain_id>/<role>/<account>`).

The command works in one of two modes:

- **Build** (default): builds each account's leanXMSS key, writes its [ERC-8519](https://eips.ethereum.org/EIPS/eip-8519) keystore and tree cache, then signs the registration. A full key takes hours: the command measures this machine first, warns how long it will take, builds one key per CPU core at a time, and shows the time remaining. These are the same keystores `new-mnemonic` and `existing-mnemonic` write.
- **Reuse** (`--pq_keystores_folder`): signs with keystores and tree caches written earlier by `new-mnemonic`, `existing-mnemonic` or this command, instead of building the keys again. Each key loads from its tree cache in seconds.

In both modes, a validator's VRF tree is then built, which takes minutes for a full tree. It runs one per core, with a time remaining.

The command does not connect to a node or broadcast transactions. Submit the generated `calldata` online from the validator's withdrawal address (the validator must have `0x02` compounding credentials on the consensus layer) or the builder's execution address (`0xb0`).

Requires `py-lean-pq`, which ships wheels for Linux (`x86_64`, `aarch64`), macOS (`arm64`), and Windows (`amd64`, `arm64`).

## Options

- `--role`: `validator` (default, 80-byte `pq_data` with VRF root, 2392-byte `calldata`) or `builder` (40-byte `pq_data`, 2352-byte `calldata`).
- `--chain` / `--devnet_chain_setting`: target network (`--devnet_chain_setting` overrides `--chain`). A `--devnet_chain_setting` must include `chain_id`, the EIP-155 chain ID, between `1` and `2^31 - 1` for ERC-8517 derivation. `ephemery` has no built-in chain ID and is not supported.
- `--mnemonic` / `--mnemonic_language` / `--mnemonic_password`: existing BIP-39 mnemonic. ERC-8517 PQ seeds are always derived from it; the matching `m/12381/3600/<index>/0/0` BLS pubkeys are too, unless `--bls_pubkeys` is given.
- `--bls_pubkeys`: comma- or space-separated list of 48-byte hex BLS public keys to bind to, for validators or builders whose BLS keys were not derived from `--mnemonic` (another mnemonic, DVT, imported keystores). No BLS signature is needed: the calldata is authorised by sending it from the withdrawal or execution address. One registration is generated per pubkey.
- `--start_index` / `--num_keys`: starting account index (default `0`) and number of keys (default `1`, ignored when `--bls_pubkeys` is passed). The index always selects the ERC-8517 PQ account, and also the ERC-2334 BLS key when BLS pubkeys are derived.
- `--devnet_leanxmss_leaves`: devnet-only option (requires `--devnet_chain_setting`, rejected on built-in chains) that builds pruned XMSS and VRF trees over leaves `0` to `N - 1` in seconds instead of hours.
- `--keystore_password`: password of the keystores. In build mode it encrypts the new keystores; in reuse mode it decrypts the existing ones.
- `--folder`: parent directory where `validator_keys/` (or `builder_keys/`) is created for the keystores and tree caches, in build mode.
- `--pq_registrations_folder`: parent directory where `pq_registrations/` is created. Defaults to `--folder`.
- `--pq_keystores_folder`: turns on reuse mode. A folder holding one `keystore-m_5326_3600_<chain_id>_<role>_<index>-*.json` keystore, with its `.treecache`, for each account to register, such as the `validator_keys` folder of `new-mnemonic`. The keystores are checked against `--mnemonic` before use. Devnet keystores need the same `--devnet_leanxmss_leaves` they were built with.

## Output files

In build mode, writes `<folder>/validator_keys/` (or `builder_keys/`): a `keystore-m_5326_3600_<chain_id>_<role>_<index>-<timestamp>.json` keystore and, for full keys, its `.treecache` for each account. Keep both: a validator client needs them to sign.

Writes `<pq_registrations_folder>/pq_registrations/pq_registration_data-<timestamp>.json` containing an array of entries. Each entry includes `role`, `bls_pubkey`, `xmss_pubkey` (40 bytes), `vrf_root` (40 bytes, validators only), `pq_data`, `signature` (2264-byte leaf-0 proof of possession), `calldata`, `chain_id`, `network_name`, and `deposit_cli_version` (plus `pruned_range` for devnet pruned keys).

## Devnet example

Generate pruned registration calldata on a devnet:

```sh
./deposit.sh --non_interactive pq-registration \
  --role validator \
  --devnet_chain_setting '{"network_name":"hegota-devnet-0","genesis_fork_version":"<FORK_VER>","exit_fork_version":"<EXIT_VER>","chain_id":<CHAIN_ID>}' \
  --mnemonic "<MNEMONIC>" \
  --start_index 0 \
  --num_keys 1 \
  --devnet_leanxmss_leaves 16 \
  --keystore_password "<PASSWORD>"
```

To sign again later with the keystores this wrote, without building them again, add `--pq_keystores_folder validator_keys`.

Then submit `calldata` online to the EIP-8483 validator (or builder) predeploy contract, checking the current fee with an empty call first:

```sh
FEE=$(cast call --rpc-url "$RPC_URL" "$CONTRACT" | cast to-dec)
CALLDATA=$(jq -r '.[0].calldata' pq_registrations/pq_registration_data-*.json)
cast send --rpc-url "$RPC_URL" --private-key "$WITHDRAWAL_KEY" --value "${FEE}wei" "$CONTRACT" "$CALLDATA"
```

## Notes

- Building a full `2^32` leanXMSS tree takes hours per key, and a validator's `2^32` VRF tree minutes. Use `--devnet_leanxmss_leaves` for devnet testing.
- **Leaf 0 is used.** Each registration is signed with leaf `0` of its leanXMSS key, and the command ends with a warning about it. Your validator client or other signer must never sign with leaf `0` of these keys again: leanXMSS is stateful, and signing two different messages with one leaf can expose the key. Never register the same key for two different BLS public keys either, for the same reason.
