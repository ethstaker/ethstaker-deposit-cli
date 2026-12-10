# pq-registration

{{#include ./snippet/warning_message.md}}

## Description

Generates [EIP-8483](https://eips.ethereum.org/EIPS/eip-8483) post-quantum registration calldata offline for validators or builders. Account seeds are derived from your mnemonic per [ERC-8517](https://eips.ethereum.org/EIPS/eip-8517) (`m/5326/3600/<chain_id>/<role>/<account>`).

The command only writes the registration JSON file; it does not connect to a node or broadcast transactions. Submit the generated `calldata` online from the validator's withdrawal address (the validator must have `0x02` compounding credentials on the consensus layer) or the builder's execution address (`0xb0`).

Requires `py-lean-pq`, which ships wheels for Linux (`x86_64`, `aarch64`), macOS (`arm64`), and Windows (`amd64`, `arm64`).

## Options

- `--role`: `validator` (default, 72-byte `pq_data` with VRF root, 2014-byte `calldata`) or `builder` (36-byte `pq_data`, 1978-byte `calldata`).
- `--chain` / `--devnet_chain_setting`: target network (`--devnet_chain_setting` overrides `--chain`).
- `--chain_id`: EIP-155 chain ID, required when using `--devnet_chain_setting` or a network without a built-in chain ID such as `ephemery`. Must be between `1` and `2^31 - 1` for ERC-8517 derivation.
- `--mnemonic` / `--mnemonic_language` / `--mnemonic_password`: existing BIP-39 mnemonic used to derive ERC-8517 PQ seeds (and matching `m/12381/3600/<index>/0/0` BLS pubkeys unless `--bls_pubkeys` is given).
- `--bls_pubkeys`: comma- or space-separated list of 48-byte hex BLS public keys to bind instead of deriving them from the mnemonic.
- `--start_index` / `--num_keys`: starting account index (default `0`) and number of keys (default `1`, ignored when `--bls_pubkeys` is passed).
- `--devnet_leanxmss_leaves`: devnet-only option (requires `--devnet_chain_setting`, rejected on built-in chains) that builds pruned XMSS and VRF trees over leaves `0` to `N - 1` in seconds instead of hours.
- `--folder`: parent directory where `pq_registrations/` is created.

## Output file

Writes `<folder>/pq_registrations/pq_registration_data-<timestamp>.json` containing an array of entries. Each entry includes `role`, `bls_pubkey`, `xmss_pubkey` (36 bytes), `vrf_root` (36 bytes, validators only), `pq_data`, `signature` (1894-byte leaf-0 proof of possession), `calldata`, `chain_id`, `network_name`, and `deposit_cli_version` (plus `pruned_range` for devnet pruned keys).

## Devnet example

Generate pruned registration calldata on a devnet:

```sh
./deposit.sh --non_interactive pq-registration \
  --role validator \
  --devnet_chain_setting '{"network_name":"hegota-devnet-0","genesis_fork_version":"<FORK_VER>","exit_fork_version":"<EXIT_VER>"}' \
  --chain_id <CHAIN_ID> \
  --mnemonic "<MNEMONIC>" \
  --start_index 0 \
  --num_keys 1 \
  --devnet_leanxmss_leaves 16
```

Then submit `calldata` online to the EIP-8483 validator (or builder) predeploy contract, checking the current fee with an empty call first:

```sh
FEE=$(cast call --rpc-url "$RPC_URL" "$CONTRACT" | cast to-dec)
CALLDATA=$(jq -r '.[0].calldata' pq_registrations/pq_registration_data-*.json)
cast send --rpc-url "$RPC_URL" --private-key "$WITHDRAWAL_KEY" --value "${FEE}wei" "$CONTRACT" "$CALLDATA"
```

## Notes

- Building a full `2^32` leanXMSS tree (and `2^32` VRF tree for validators) takes hours per key on one core. Use `--devnet_leanxmss_leaves` for devnet testing.
- leanXMSS is stateful. Never register the same derived XMSS key against two different BLS public keys, since signing two distinct messages at leaf `0` compromises that leaf.
