# leanXMSS Keystores

## Description

**[new-mnemonic](new_mnemonic.md)**, **[existing-mnemonic](existing_mnemonic.md)** and **[builder](builder.md)** also create a post-quantum leanXMSS keystore for each validator or builder, after its BLS keystore and the deposit data file are written. The keystore holds the [ERC-8517](https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8517.md) account seed of the validator or builder, derived from your mnemonic, and its leanXMSS public key. Registering that key on chain is done separately, with **[pq-registration](pq_registration.md)**.

leanXMSS keystores are encrypted with the same password as the BLS keystores, and use pbkdf2 instead of scrypt when `--pbkdf2` is given. The same mnemonic always gives the same leanXMSS keys, so the keystores can be created again with **[existing-mnemonic](existing_mnemonic.md)**.

## When leanXMSS keystores are created

The commands skip leanXMSS keystores, with a message saying why, when:

- the leanXMSS library, py-lean-pq, has no build for the platform. It runs on Linux (`x86_64`, `aarch64`), macOS (`arm64`) and Windows (`amd64`, `arm64`), not on Intel macOS.
- an `x86_64` CPU lacks AVX2 or PCLMULQDQ support.
- the network has no chain ID between `1` and `2^31 - 1`, which ERC-8517 needs for its seed path. Mainnet, sepolia, hoodi, gnosis and chiado have one built in. Plataberget's chain ID is too large, and ephemery has none. A `--devnet_chain_setting` gives one with its `chain_id` key.
- a key index is `2^31` or above.

## Time and memory

Building the public key of a leanXMSS key means building its whole tree of `2^32` leaves. This takes about 15 to 16 hours per key on one core of a recent desktop CPU with AVX-512, which the leanXMSS library uses when the CPU has it, and about 0.5 GB of memory. A CPU with only AVX2 takes about 24 hours per key. Keys are built in parallel, one per physical CPU core, and on Linux and Windows each build is pinned to one thread of its core. Before it starts, the command shows its estimate of the hours and memory needed. It then times a small pruned key, for about a minute, and shows a progress bar with the estimated time remaining, which it corrects each time a round of keys finishes. A build cannot be paused or resumed: if it is stopped, it starts again from the beginning.

The BLS keystores and the deposit data file are written before the leanXMSS build starts, so they are not lost if it is stopped.

## Output files

Each leanXMSS keystore, `keystore-m_5326_3600_<chain_id>_<role>_<index>-<timestamp>.json`, is written into the same folder as the BLS keystores. `<role>` is `0` for a validator and `1` for a builder. Its format is described in [leanXMSS keystore file](keystore_file.md#leanxmss-keystore-file).

Next to each keystore, a `.treecache` file with the same name holds one level of the leanXMSS tree, about 72 MiB per key, so that a signer does not have to spend hours building the tree again. It holds level 10 of the tree, as described in [leanXMSS keystore file](keystore_file.md#leanxmss-keystore-file). It holds no secret. Keep it with its keystore: a signer that does not have it can rebuild the tree from the keystore.

After writing the files, the command decrypts each leanXMSS keystore and checks its tree cache against its public key.

## Devnet keys

`--devnet_leanxmss_leaves N` builds keys pruned to leaves `0` to `N - 1`, in seconds instead of hours. It can also be set with the `DEVNET_LEANXMSS_LEAVES` environment variable. The public keys of pruned keys are not those of the full keys, so they only work on a devnet set up for pruned keys. Their keystores say `DEVNET ONLY` in their description, and they get no `.treecache` file. Pruned keys are refused on Ethereum mainnet.

## Example Usage

A devnet with pruned leanXMSS keys:

```sh
./deposit new-mnemonic \
  --devnet_chain_setting '{"network_name":"<NAME>","genesis_fork_version":"<FORK_VER>","exit_fork_version":"<EXIT_VER>","chain_id":<CHAIN_ID>}' \
  --devnet_leanxmss_leaves 16
```
