# pq-registration

{{#include ./snippet/warning_message.md}}

## Description

Generates [EIP-8483](https://eips.ethereum.org/EIPS/eip-8483) post-quantum registration calldata offline for validators or builders. Account seeds are derived from your mnemonic per [ERC-8517](https://eips.ethereum.org/EIPS/eip-8517) (`m/5326/3600/<chain_id>/<role>/<account>/0`).

**Only for validators and builders that already exist, and only before the Izar upgrade.** This command links a new post-quantum key to an existing validator or builder. It does not create one: a new validator has to be deposited first, and can register once it is in the beacon state. Registrations are expected to close about 4 days before Izar, the post-quantum switchover; the exact time is not set yet. Validators and builders that have not registered by then are exited at Izar.

The command works in one of two modes:

- **Build** (default): builds each account's leanXMSS key, writes its [ERC-8519](https://eips.ethereum.org/EIPS/eip-8519) keystore and tree cache, then signs the registration. A full key takes hours: the command measures this machine first, warns how long it will take, builds one key at a time on all CPU cores, and shows the time remaining. These are the same keystores `new-mnemonic` and `existing-mnemonic` write.
- **Reuse** (`--pq_keystores_folder`): signs with keystores and tree caches written earlier by `new-mnemonic`, `existing-mnemonic` or this command, instead of building the keys again. Each key loads from its tree cache in seconds. Only for keys not yet imported into a validator client or signer: see [the only safeguard](signing_protection_file.md#the-only-safeguard).

In both modes, the public key and a validator's VRF root come from the keystore, once its password is checked. The VRF tree is not built again, and neither is the tree of a full leanXMSS key.

The command does not connect to a node or broadcast transactions. Submit the generated `calldata` online from the validator's withdrawal address (the validator must have `0x01` or `0x02` execution withdrawal credentials; a `0x00` validator first needs a BLS-to-execution change) or the builder's execution address (`0xb0`). A registration does not switch a `0x01` validator to compounding `0x02`: that is a separate [EIP-7251](https://eips.ethereum.org/EIPS/eip-7251) consolidation request into itself. A sweep threshold takes effect at the post-quantum switchover, for `0x01` and `0x02` validators alike.

The calldata follows the `hegota-devnet-2` version of [EIP-8483](https://eips.ethereum.org/EIPS/eip-8483). The contracts of `hegota-devnet-1` reject its registrations, and registrations made by an earlier build of this tool are rejected on `hegota-devnet-2`: make new ones, with new keys if the old ones are already imported into a validator client or signer.

Requires `eth-xmss-vrf`, which ships wheels for Linux (`x86_64`, `aarch64`), macOS (`arm64`, `x86_64`), and Windows (`amd64`, `arm64`).

## Options

- `--role`: `validator` (default, 80-byte `pq_data` with VRF root, 2394-byte `calldata`) or `builder` (40-byte `pq_data`, 2352-byte `calldata`). With `--from_json`, the role comes from the file, and a different `--role` is an error.
- `--from_json`: a JSON file that describes the whole batch, instead of `--bls_pubkeys`, `--num_keys`, `--sweep_thresholds` and `--consolidation_targets`. Its `chain_id` selects the network, so `--chain` is not needed. See [Batch file](#batch-file---from_json).
- `--chain` / `--devnet_chain_setting`: target network (`--devnet_chain_setting` overrides `--chain`). A `--devnet_chain_setting` must include `chain_id`, the EIP-155 chain ID, between `1` and `2^31 - 1` for ERC-8517 derivation, and `genesis_validator_root` for the signing protection files. `--chain ephemery` does not work, as its chain ID changes with each reset: use `--devnet_chain_setting`, as shown in [Ephemery](leanxmss_keystores.md#ephemery).
- `--mnemonic` / `--mnemonic_language` / `--mnemonic_password`: BIP-39 mnemonic. ERC-8517 PQ seeds are always derived from it; the matching `m/12381/3600/<index>/0/0` BLS pubkeys are too, unless `--bls_pubkeys` or `--from_json` is given. In that case any valid mnemonic can be used, including a [new one](#using-a-new-mnemonic). Best left out, so that the command asks for the mnemonic and it stays out of your shell history. In build mode it is asked for twice, as a typing error can go unnoticed otherwise.
- `--bls_pubkeys`: comma- or space-separated list of 48-byte hex BLS public keys to bind to, for validators or builders whose BLS keys were not derived from `--mnemonic` (another mnemonic, DVT, imported keystores). No BLS signature is needed: the calldata is authorised by sending it from the withdrawal or execution address. One registration is generated per pubkey, and a pubkey given twice is refused.
- `--start_index` / `--num_keys`: starting account index (default `0`) and number of keys (default `1`, ignored when `--bls_pubkeys` is passed). The index always selects the ERC-8517 PQ account, and also the ERC-2334 BLS key when BLS pubkeys are derived. With `--bls_pubkeys` or `--from_json`, see [Later runs](#later-runs).
- `--sweep_thresholds` (validators only): custom sweep threshold of each validator in whole ETH, from `32` to `8192`, comma- or space-separated in validator order. `0` or `none` (any case) sets no custom threshold, which keeps the default. A single value applies to every validator that registers. At the switchover, a threshold below the validator's effective balance is raised to that balance.
- `--consolidation_targets` (validators only): the BLS public key of the validator each validator consolidates into at the post-quantum switchover, comma- or space-separated in validator order. `none`, `self` (any case) or the validator's own public key means the validator registers its PQ key. A target that itself consolidates into another validator in this run is refused, as it never registers and the consolidation would be ignored. A single value applies to every validator: with `--num_keys 10 --consolidation_targets <pubkey of index 0>`, index `0` registers and indices `1` to `9` consolidate into it; give index `0` a sweep threshold of at least `321` to hold them and their rewards, see [Consolidation capacity](#consolidation-capacity).
- `--devnet_leanxmss_leaves`: devnet-only option (requires `--devnet_chain_setting`, rejected on built-in chains other than [Ephemery](leanxmss_keystores.md#ephemery)) that builds pruned XMSS and VRF trees over leaves `0` to `N - 1`, with `N` a power of two of at least `65536` (`2^16`), in seconds instead of hours.
- `--use_gpu`: in build mode, hashes full leanXMSS keys and validator VRF trees on the GPU, in minutes per key instead of hours. It changes nothing in reuse mode, which builds no full keys. Only samples of the GPU's work are cross-checked against building on your CPU: `--build_twice` also catches random faults in the rest. Does not work in WSL2 or Docker. See [leanXMSS keystores](leanxmss_keystores.md#gpu-keygen).
- `--max_threads`: uses at most this many CPU threads to build leanXMSS keys and VRF trees. Cannot be used with `--use_gpu`. See [leanXMSS keystores](leanxmss_keystores.md#time-and-memory).
- `--build_twice`: builds each leanXMSS key and VRF tree twice, on the CPU or with `--use_gpu` on the GPU, and compares the two, to safeguard against hardware failure. This takes twice as long. If the two differ, nothing is registered and the keystores the run built are deleted. Keystores of `--pq_keystores_folder` are neither built again nor deleted: for them, only the keys derived from the mnemonic are compared. See [leanXMSS keystores](leanxmss_keystores.md#building-keys-twice).
- `--keystore_password`: password of the keystores. In build mode it encrypts the new keystores; in reuse mode it decrypts the existing ones. It is asked for only when a validator or builder registers: a run of consolidations writes no keystore and needs neither it nor `--mnemonic`.
- `--folder`: parent directory where `validator_keys/` (or `builder_keys/`) is created for the keystores and tree caches, in build mode.
- `--pq_registrations_folder`: parent directory where `pq_registrations/` is created. Defaults to `--folder`.
- `--pq_keystores_folder`: turns on reuse mode. A folder holding one `keystore-m_5326_3600_<chain_id>_<role>_<index>_0-*.json` keystore, with its `.xmsscache`, for each account to register, such as the `validator_keys` folder of `new-mnemonic`. The keystores are checked against `--mnemonic` before use, and a run in which no validator registers is refused, as it would not check them. A link to a keystore stands for the keystore itself: the signing protection file next to that one is used. Each keystore must have its signing protection file, or the command stops. Devnet keystores need the same `--devnet_leanxmss_leaves` they were built with.

## Using a new mnemonic

The PQ keys do not have to come from the mnemonic of your BLS keys. To have the command generate a new one, give the BLS public keys of your validators or builders with `--bls_pubkeys` or `--from_json`, and leave out `--mnemonic`:

```sh
./deposit.sh pq-registration --chain hoodi --bls_pubkeys 0x<pubkey 1>,0x<pubkey 2>
```

The command then asks whether to use an existing mnemonic or generate a new one: answer `new`, write the new mnemonic down, and type it back when asked. It is a second mnemonic to keep safe: it derives the PQ keys only, not your BLS keys.

Without the BLS public keys, the command derives them from the mnemonic, so it asks for the existing one. It offers no new mnemonic with `--non_interactive`, nor in reuse mode, whose keystores already have one.

## Later runs

With `--bls_pubkeys` or `--from_json`, a later run for other validators or builders must continue at the next unused account index. The same mnemonic and index always give the same PQ key, and the consensus layer ignores a registration of a PQ key that another validator or builder has registered, although its transaction succeeds. After a run with three BLS public keys from index `0`, continue at `3`:

```sh
./deposit.sh pq-registration --chain hoodi --start_index 3 --bls_pubkeys 0x<pubkey 4>
```

In build mode, the command refuses an account index whose keystore is already in `validator_keys/` (or `builder_keys/`) of `--folder`. In both modes, it refuses a key that a file in `pq_registrations/` of `--pq_registrations_folder` already registers for another validator or builder. In build mode, it also refuses one already registered for the same validator or builder. It only knows that once the keys are built, and then names the new files to delete: their signing protection file lacks the leaves the key has used. In reuse mode, it refuses a keystore whose signing protection file is missing, or that has another signing protection file of the same key next to that file: the key could sign again with a leaf it has used. It cannot see keystores and registrations in other folders or on other computers, so note which indices you have used. For another mnemonic, use another `--folder`.

## Batch file (`--from_json`)

`--from_json <file>` describes every validator or builder of a run in one file, instead of the parallel lists of `--bls_pubkeys`, `--sweep_thresholds` and `--consolidation_targets`. The command checks the whole file before it asks for anything, and refuses a file that breaks any rule below, naming the place (such as `$.data[2].sweep_threshold`) and the reason. It never guesses what a file means.

```json
{
  "role": "validator",
  "chain_id": 560048,
  "data": [
    {"pubkey": "0x<BLS public key>", "index": 0},
    {"pubkey": "0x<BLS public key>", "index": 1, "sweep_threshold": 64},
    {"pubkey": "0x<BLS public key>", "consolidation_target": "0x<BLS public key>", "eb": 32}
  ]
}
```

### Structure

The file is one JSON object with these keys:

| Key | Type | Constraint |
| --- | --- | --- |
| `role` | string | Required. `"validator"` or `"builder"`, exactly (lower case). |
| `chain_id` | integer | Required. The EIP-155 chain ID of the network the file is for, such as `560048` for Hoodi or `1` for mainnet. It selects the built-in network, without a prompt. For any other network, give `--devnet_chain_setting`. If `--chain` or `--devnet_chain_setting` is given and has a different chain ID, the command refuses the file. |
| `data` | array | Required. At least one entry. |

Each entry of `data` is an object with these keys:

| Key | Type | Role | Constraint |
| --- | --- | --- | --- |
| `pubkey` | string | both | Required. The 48-byte BLS public key to register or consolidate, in hex, with or without `0x`. |
| `index` | integer | both | Optional, see [Indices](#indices). The account index of the entry's PQ key: `m/5326/3600/<chain_id>/<role>/<index>/0`. `0` to `2147483647`. |
| `sweep_threshold` | integer | validator | Optional. Custom sweep threshold in whole ETH, `32` to `8192`. Leave the key out for no custom threshold. A target of consolidations needs one, see [Consolidation capacity](#consolidation-capacity). |
| `eb` | integer | validator | Optional. The validator's effective balance in whole ETH, `17` to `2048`, on a registering or consolidating entry. Only used to check [consolidation capacity](#consolidation-capacity), and otherwise ignored. Leave it out to assume a `0x01` validator of `32` ETH. |
| `consolidation_target` | string | validator | Optional. The 48-byte BLS public key, in hex, of the validator this one consolidates into. |

A validator entry either registers (it may have `index` and `sweep_threshold`) or consolidates (it has `consolidation_target`, and neither `index` nor `sweep_threshold`: a consolidation uses no PQ key and has no sweep threshold). Either may have `eb`. A builder entry has only `pubkey`, and `index` when indices are given.

The command refuses a file when:

- it is not valid JSON, has a key twice in one object, or contains `NaN` or `Infinity`;
- an object has a key not listed above for its role, or misses a required key;
- a number is a string (`"64"`), a decimal (`64.0`), a boolean, or out of range. `0` is not a sweep threshold: leave the key out. An `eb` of `16` or less is refused, since a validator at the 16 ETH ejection balance is exited;
- a public key is not 48 bytes of hex;
- two entries have the same `pubkey`, or the same `index`;
- a validator's `consolidation_target` is its own `pubkey` (to register it, leave `consolidation_target` out);
- a `consolidation_target` is the `pubkey` of an entry that itself consolidates: that target never registers, so the consolidation would be ignored;
- `--bls_pubkeys`, `--num_keys`, `--sweep_thresholds` or `--consolidation_targets` is also given, or `--role` names a different role.

A sweep threshold below the validator's effective balance is not an error: it is raised to that balance at the switchover.

### Indices

As with `--bls_pubkeys`, the BLS public key of an entry is bound to the PQ key of the account index the entry gets, whether or not the BLS key was derived from `--mnemonic` at that index. Every registering entry gets its index in one of two ways, never a mix:

- **No entry has `index`**: entry `n` of `data` (counting from `0`) gets `--start_index` + `n`, as with the options. `--start_index` is asked for, with default `0`, when not given. A consolidating entry keeps its place, so a file can list the validators of a `new-mnemonic` run in order. Reordering the file changes which PQ key each BLS key gets.
- **Every registering entry has `index`**: each entry gets its own `index`, and the order of the file does not matter. `--start_index` cannot be given as well.

A file in which some registering entries have `index` and others do not is refused.

When the BLS keys come from `--mnemonic` as well, give each entry the index of its BLS key, `m/12381/3600/<index>/0/0`, so that the PQ and BLS keys of a validator share one account index. With `--pq_keystores_folder`, the folder must hold the keystore of each index.

### Examples

Validators `0` to `3` of a mnemonic: `0`, `1` and `3` register, `0` with a 64 ETH sweep threshold to hold `2`, which consolidates into it, and `3` with a 2048 ETH sweep threshold. Without `index`, this is run with `--start_index 0`:

```json
{
  "role": "validator",
  "chain_id": 560048,
  "data": [
    {"pubkey": "0x<pubkey 0>", "sweep_threshold": 64},
    {"pubkey": "0x<pubkey 1>"},
    {"pubkey": "0x<pubkey 2>", "consolidation_target": "0x<pubkey 0>"},
    {"pubkey": "0x<pubkey 3>", "sweep_threshold": 2048}
  ]
}
```

Three `0x02` validators of PQ accounts `0` to `2` merge into account `0`. The `eb` of each lets the command check the exact total, 2048 + 2000 + 1500 = 5548 ETH, against the sweep threshold of the target, which must hold it:

```json
{
  "role": "validator",
  "chain_id": 560048,
  "data": [
    {"pubkey": "0x<pubkey 0>", "index": 0, "sweep_threshold": 6000, "eb": 2048},
    {"pubkey": "0x<pubkey 1>", "consolidation_target": "0x<pubkey 0>", "eb": 2000},
    {"pubkey": "0x<pubkey 2>", "consolidation_target": "0x<pubkey 0>", "eb": 1500}
  ]
}
```

Two builders bound to PQ accounts `7` and `4`:

```json
{
  "role": "builder",
  "chain_id": 560048,
  "data": [
    {"pubkey": "0x<builder pubkey A>", "index": 7},
    {"pubkey": "0x<builder pubkey B>", "index": 4}
  ]
}
```

```sh
./deposit.sh pq-registration --from_json batch.json
```

## Registrations and consolidations

Each validator gets one of two requests:

- **Registration** (2394 bytes): its BLS public key, its 80-byte `pq_data`, its 2-byte sweep threshold (big-endian ETH, `0` for none), and a leanXMSS proof of possession. This is what a validator with no consolidation target, or with itself as target, gets.
- **Consolidation** (128 bytes): its BLS public key, 32 zero bytes, and the target's BLS public key. It carries no PQ material and no sweep threshold, so the command builds no key, keystore or VRF tree for it and needs no signature. A run in which every validator consolidates takes seconds.

Consolidations are applied all at once at the post-quantum switchover fork; they do not go through the consolidation queue. The consensus layer ignores a consolidation unless its target is active and already registered for itself when the request is processed, and its source validator is then exited at the switchover instead. Submit the registrations first and wait until they are included; the file lists registrations before consolidations, so every target comes before the validators consolidating into it, and the command reminds you. When this changes the order of your input, the command says so. The fork also ignores a consolidation whose source validator has not activated by the switchover, is slashed, or has already initiated an exit, or whose target has initiated an exit. A source that has not initiated an exit is then exited at the switchover. The capacity of a target is checked within one run only: consolidations into the same target from other runs, or already pending in the ordinary [EIP-7251](https://eips.ethereum.org/EIPS/eip-7251) queue, also take from its sweep threshold. The fork applies the pending ones first, in queue order, and then these.

A registration or consolidation counts only if it is finalized at the switchover. A later request for the same validator replaces the earlier one, even a finalized one, so a request sent too close to the switchover can leave the validator with neither. The contracts also stop accepting requests at a fixed time, at the latest at the switchover, which is not set yet ([EIP-8588](https://eips.ethereum.org/EIPS/eip-8588), a draft): requests sent later fail, and those still queued in the contract at that time are lost. Submit as soon as you can, as others can fill the queue and delay your request, and do not send another one shortly before the switchover.

**Do not consolidate a validator that others consolidate into**, also not in a later run. Its consolidation replaces its registration, so theirs are ignored, and they exit at the switchover. Consolidate them into the new target as well. The command refuses this within one run, but it does not know the requests of earlier runs.

### Consolidation capacity

At the switchover, a target takes the validators consolidating into it up to its sweep threshold, which is at most 8192 ETH. The threshold is set before the consolidations, and they do not raise it; the fork only raises it to the target's own effective balance when it is below that. A target without one keeps the default of its type: 32 ETH for `0x01`, 2048 ETH for `0x02`. Give each target a sweep threshold high enough to hold itself and every validator consolidating into it, or `8192` when they hold more.

For each target, the command adds up the effective balances of the target and of the validators consolidating into it: the `eb` of each `--from_json` entry, and `32` ETH, a full `0x01` validator, for any validator without one, and for every validator when run without `--from_json`. It then:

- takes a target that registers in it with no sweep threshold to keep the default of its type, and says so. The command cannot see the type: an `eb` above 32 ETH makes the target `0x02`, and anything else, no `eb` and every run without `--from_json` included, `0x01`;
- warns when the total is above the target's sweep threshold, or that default, or 8192 ETH for a target that is not registered in the run: it says how much effective balance does not fit, and would stay on the validators and be swept, and how much in all with unswept rewards;
- shows the total and the sweep threshold when it knows every effective balance, and says how many validators it assumed to be `0x01` with `32` ETH otherwise. If you consolidate `0x02` validators without giving their `eb`, make sure no target goes above 8192 ETH;
- warns, for a target that is not registered in the run, that its own pre-registration must be submitted and included before the consolidations into it, or they are ignored and the source validators are exited instead, and to set its sweep threshold to at least the total with unswept rewards, at most 8192.

With more than 5 targets, it prints these only for a target that leaves some effective balance, or more than 4 ETH in all, to be swept. Unswept rewards alone are at most about 3.5 ETH for a target. Of all targets, it then says how many will likely have some ETH swept, and how many are not registered in the run.

The fork moves the whole balance of a consolidating validator into its target, not only its whole-ETH effective balance. The fork fills a target up to its sweep threshold, at most 8192 ETH, by balance: first from the ordinary pending consolidations, then from the pre-registered ones. Do not rely on the order among the pre-registered ones. If the target's own balance is already at its sweep threshold, nothing moves into it. Balance reserved for a validator's pending partial withdrawals does not move either. Every consolidating validator exits at the switchover, and what of its balance does not move stays on it and is swept to its withdrawal address. Every validator holds more than its effective balance. One at its maximum, `32` ETH for `0x01` or `2048` ETH for `0x02`, holds the rewards that the next sweep has not yet withdrawn: at 2.6% APR and a 6-day sweep cycle, up to about 0.043% of its effective balance, or about 3.50 ETH on 8192 ETH. Both are set above today's values to be conservative: in December 2026 a sweep of 634,240 validators takes 5.5 days. One below its maximum is not swept, and holds up to 1.25 ETH more before its effective balance rises. The command estimates the target's balance this way, taking an `eb` of `32` as a `0x01` validator, and warns when it is at least 0.1 ETH above the target's sweep threshold (its default without one, and 8192 ETH for a target that is not registered in the run): the validator whose consolidation into that target is included last will likely not fit in full, with the estimate above the threshold, rounded down to 0.1 ETH, as the most that likely stays on it and is swept. With a sweep threshold of `8192`, 256 validators of 32 ETH (8192 ETH) get the warning, with up to 3.5 ETH swept; 255 (8160 ETH, about 8163.5 ETH with rewards) do not. 248 `0x02` validators of 33 ETH (8184 ETH) with a sweep threshold of `8184` get it as well: they can hold up to about 8494 ETH, so up to 310.0 ETH would be swept.

## Output files

In build mode, writes `<folder>/validator_keys/` (or `builder_keys/`): a `keystore-m_5326_3600_<chain_id>_<role>_<index>_0-<timestamp>.json` keystore, for full keys its `.xmsscache` and a validator's `.vrfcache`, and its `signing_protection-m_5326_3600_<chain_id>_<role>_<index>_0-<timestamp>.json` for each account. Keep all of them: a validator client needs them to sign. Import them only after this command has signed, and follow [the only safeguard](signing_protection_file.md#the-only-safeguard) for every key.

In both modes, before signing, the command records the leaf it signs at in each key's [EIP-8559](https://eips.ethereum.org/EIPS/eip-8559) [signing protection file](signing_protection_file.md) next to its keystore. That leaf is the SHA-256 hash of the signed message modulo `2^15 - 2^10`, in leaves `0` to `2^15 - 2^10 - 1`, the `OCCASIONAL` range that [ERC-8570](https://github.com/ethereum/ERCs/pull/2401) reserves for occasional signers. A leaf the file records as used is never signed at again: the hash is hashed again until it gives an unused leaf of the range, and the command stops if all of them are used. Other records in the file are kept. The file must be for the same key and chain, or the command stops.

Writes `<pq_registrations_folder>/pq_registrations/pq_registration_data-<timestamp>.json` containing an array of entries. Each entry includes `role`, `bls_pubkey`, `xmss_pubkey` (40 bytes), `vrf_root` (40 bytes, validators only), `pq_data`, `signature` (2264-byte proof of possession), `sweep_threshold` (validators only, `0` for none), `calldata`, `chain_id`, `network_name`, and `deposit_cli_version` (plus `pruned_range` for devnet pruned keys). A consolidation entry has `role`, `bls_pubkey`, `target_pubkey`, `calldata`, `chain_id`, `network_name`, and `deposit_cli_version`.

## Devnet example

Generate pruned registration calldata on a devnet:

```sh
./deposit.sh --non_interactive pq-registration \
  --role validator \
  --devnet_chain_setting '{"network_name":"hegota-devnet-2","genesis_fork_version":"<FORK_VER>","exit_fork_version":"<EXIT_VER>","chain_id":<CHAIN_ID>,"genesis_validator_root":"<GENESIS_VALIDATORS_ROOT>"}' \
  --mnemonic "<MNEMONIC>" \
  --start_index 0 \
  --num_keys 1 \
  --devnet_leanxmss_leaves 65536 \
  --keystore_password "<PASSWORD>"
```

To sign again with the keystores this wrote, without building them again, add `--pq_keystores_folder validator_keys`: only while the keys are not yet imported into a validator client. Once a key is imported, never sign with this command again; see [the only safeguard](signing_protection_file.md#the-only-safeguard).

Then submit each `calldata` online to the EIP-8483 contract for its role, registrations first. The addresses below are **tentative-final, pending audits**. They are the ones in [EIP-8483](https://eips.ethereum.org/EIPS/eip-8483), for the contracts in [sys-asm](https://github.com/ethereum/sys-asm/tree/6eedcea154707b6e8405cd4eb0863e3fe9f7f1ba). New, final addresses are expected once the audits are complete, so check this page again, and which addresses your network uses, before you submit:

- Validators, registrations and consolidations: `0x8b60B223EedAaffD3d87794C0233a8cB540a8483`
- Builders: `0xfdA7E1f25B9142e1E4E3e2B01cF8Be40620b8483`

These addresses are the same on every network. Check that the contract is deployed first: `cast code --rpc-url "$RPC_URL" "$CONTRACT"` must not print `0x`. A transaction to an address without code can succeed without registering anything.

There is no fee besides gas. Send no ETH with the call: the contract reverts if you do.

Check that the file is the one this command wrote before you send anything from it. Your withdrawal address signs whatever calldata it is given, and a consolidation needs no proof from your keys. Someone who can change the file on its way to the online computer, such as on a USB drive, could replace a registration with a consolidation that moves your stake into their validator.

1. On the offline computer, write down the SHA-256 hash of the file, which the command prints last. Above the hash, unless you used `--from_json`, it prints what each entry does: check that this is what you meant. For more than 5 entries, it prints only how many registrations and consolidations there are.
2. On the online computer, compute the hash again:
   - Linux: `sha256sum pq_registrations/pq_registration_data-*.json`
   - macOS: `shasum -a 256 pq_registrations/pq_registration_data-*.json`
   - Windows PowerShell: `Get-FileHash pq_registrations\pq_registration_data-*.json`
3. Compare it with the hash you wrote down, not with one that came with the file. Upper and lower case do not matter. If they differ, send nothing.
4. Look at what each entry does: `jq -r '.[] | [.role, .bls_pubkey, .target_pubkey // "registers", (.calldata | length / 2 - 1)] | @tsv' pq_registrations/pq_registration_data-*.json`. An entry with a target is a consolidation into that validator. The last number is the length of the calldata in bytes: 2394 for the registration of a validator, 2352 for that of a builder, and 128 for a consolidation.

Before you send, also check that the validator or builder:

- is in the beacon state; a validator whose deposit is still pending is not. Send the request later, once it is.
- has not started to exit. A validator or builder that has can no longer register. A registration that a validator made before it started to exit is kept.

The consensus layer ignores the request otherwise: the transaction still succeeds and emits its log, but the request is not retried.

Afterwards, verify on the consensus layer that the registration was recorded: a successful transaction does not prove it.

```sh
CONTRACT=0x8b60B223EedAaffD3d87794C0233a8cB540a8483
cast code --rpc-url "$RPC_URL" "$CONTRACT"
CALLDATA=$(jq -r '.[0].calldata' pq_registrations/pq_registration_data-*.json)
cast send --rpc-url "$RPC_URL" --private-key "$WITHDRAWAL_KEY" "$CONTRACT" "$CALLDATA"
```

## Notes

- Building a full `2^32` leanXMSS tree takes hours per key on the CPU (or minutes on a GPU with `--use_gpu`). A validator's `2^32` VRF tree, built with it, adds 1 to 2% to that. Use `--devnet_leanxmss_leaves` for devnet testing.
- **A leaf is used.** [EIP-8483](https://eips.ethereum.org/EIPS/eip-8483) accepts a proof of possession at any leaf. Each registration is signed with an unused leaf of its leanXMSS key, one of leaves `0` to `2^15 - 2^10 - 1`, and the command prints a warning about it at the end, before the hash of the file. Your validator client or other signer must never sign with a used leaf of these keys again: leanXMSS is stateful, and signing twice with one leaf lets others forge signatures at that leaf, on messages you never signed (see [leanXMSS leaf reuse](leanxmss_leaf_reuse.md)). The warning names each key's signing protection file, which records the used leaves, or only their folder for more than 5 keys. That file is the only safeguard: import it, as the command left it, together with its key into your validator client or signer, and never sign with this command for that key again. Follow the steps of [the only safeguard](signing_protection_file.md#the-only-safeguard).
