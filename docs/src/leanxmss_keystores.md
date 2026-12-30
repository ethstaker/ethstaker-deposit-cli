# leanXMSS Keystores

## Description

**[new-mnemonic](new_mnemonic.md)**, **[existing-mnemonic](existing_mnemonic.md)** and **[builder](builder.md)** also create a post-quantum leanXMSS keystore for each validator or builder, after its BLS keystore and the deposit data file are written. The keystore holds the [ERC-8517](https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8517.md) account seed of the validator or builder, derived from your mnemonic, and its leanXMSS public key. Registering that key on chain is done separately, with **[pq-registration](pq_registration.md)**.

leanXMSS keystores are encrypted with the same password as the BLS keystores, and use pbkdf2 instead of scrypt when `--pbkdf2` is given. The same mnemonic always gives the same leanXMSS keys, so the keystores can be created again with **[existing-mnemonic](existing_mnemonic.md)**.

## When leanXMSS keystores are created

The commands skip leanXMSS keystores, with a message saying why, when:

- the leanXMSS library, eth-xmss-vrf, has no build for the platform. It runs on Linux (`x86_64`, `aarch64`), macOS (`arm64`, `x86_64`) and Windows (`amd64`, `arm64`).
- the network has no chain ID between `1` and `2^31 - 1`, which ERC-8517 needs for its seed path. Mainnet, sepolia, hoodi, gnosis and chiado have one built in. [Ephemery](#ephemery) has none. A `--devnet_chain_setting` gives one with its `chain_id` key.
- a key index is `2^31` or above.

## Time and memory

Building the public key of a leanXMSS key means building its whole tree of `2^32` leaves. This takes hours per key, and about 0.6 GB of memory, or more with over 54 CPU threads: for example about 4 hours on a Ryzen 7 7700X, whose 8 cores and AVX-512 the leanXMSS library uses. Keys are built one after the other, each on all CPU cores, at the lowest CPU priority so that other programs on the computer, such as a validating node, go first. Before it starts, the command times a small pruned key on this computer, which can take a minute or longer with few or slow CPU cores, and shows its estimate of the time and memory needed. It then shows a progress bar of how much of the keys is built, with the estimated time remaining, which after a minute comes from the speed of the build itself. A build cannot be paused or resumed: if it is stopped, with Ctrl-C or `docker stop`, it starts again from the beginning.

`--max-threads N` builds each key with at most `N` CPU threads, to keep CPU cores free for other programs. The keys are the same, but take longer: on the Ryzen 7 7700X, about 5 hours with 8 of its 16 threads, 8.5 hours with 4 and 30 hours with 1. The time shown is measured with the same limit. BLS keystores, which take seconds, are not limited. `--max-threads` cannot be used with `--use-gpu`.

When the output is not a terminal, such as a file or the log of a container without `tty`, the progress is printed as one line per percent instead of a bar. Docker does not show the bar itself in `docker logs`: to watch it there, leave out `tty: true` in Docker Compose and run the tool with [`--non_interactive`](landing.md) and all its options. In a terminal, `docker run -it` and `docker compose run` show the bar.

The BLS keystores and the deposit data file are written before the leanXMSS build starts, so they are not lost if it is stopped. From the [stop date for BLS deposits](new_mnemonic.md#stop-date-for-bls-deposits), a new mnemonic only gets leanXMSS keystores.

## Building keys twice

Bad RAM or an overheating CPU or GPU can give a wrong public key or VRF tree that still passes every check, as a tree cache is only checked against the root hashed from it. `--build-twice` builds each leanXMSS key twice, on the CPU or with `--use-gpu` on the GPU, and compares the public key and the tree cache before it writes the keystore. [`pq-registration`](pq_registration.md) also builds each VRF tree twice. The BLS keys and the ERC-8517 account seeds are derived from the mnemonic twice, which takes seconds. The time shown is for both builds. Pruned devnet keys are built twice too. If all keys are the same both times, the command says so at the end.

If the two differ, the command stops and deletes all files it created, including the BLS keystores and the deposit data file, so do not use any of them before the command has finished. The hardware of this computer is faulty: do not trust it for key generation. After `new-mnemonic`, run [`existing-mnemonic`](existing_mnemonic.md) on another computer, with the mnemonic you wrote down.

This catches random faults. It does not catch hardware that gives the same wrong result both times: for that, build the keys on another computer as well, or once with and once without `--use-gpu`, and compare the `pubkey` of the keystores.

## Output files

Each leanXMSS keystore, `keystore-m_5326_3600_<chain_id>_<role>_<index>-<timestamp>.json`, is written into the same folder as the BLS keystores. `<role>` is `0` for a validator and `1` for a builder. Its format is described in [leanXMSS keystore file](keystore_file.md#leanxmss-keystore-file).

Next to each keystore, a `.treecache` file with the same name holds one level of the leanXMSS tree, about 80 MiB per key, so that a signer does not have to spend hours building the tree again. It holds level 10 of the tree, as described in [leanXMSS keystore file](keystore_file.md#leanxmss-keystore-file). It holds no secret. Keep it with its keystore: a signer that does not have it can rebuild the tree from the keystore.

Next to each keystore, `signing_protection-m_5326_3600_<chain_id>_<role>_<index>-<timestamp>.json`, with the keystore's derivation path and timestamp, is its [EIP-8559](https://eips.ethereum.org/EIPS/eip-8559) [signing protection file](signing_protection_file.md). It records the leaves the key has used: none yet, until [`pq-registration`](pq_registration.md) signs, at one of leaves `0` to `2^15 - 2`, reserved for occasional signers. Import it with its keystore into your validator client or signer, so that the key never signs twice at one leaf. If you will register the key with `pq-registration`, import both only after it has signed, with the file it updated: see [the only safeguard](signing_protection_file.md#the-only-safeguard). Store and move it with the same care as the keystore: whoever can change it can make a signer reuse leaves. It needs the chain's genesis validators root: on a devnet, `--devnet_chain_setting` must include `genesis_validator_root`, or no leanXMSS keystore is built.

After writing the files of a key, and before building the next, the command reads them back: it decrypts the leanXMSS keystore and checks its tree cache against its public key. If that fails, it stops. If it is stopped later, the keys it finished are written and checked.

## Devnet keys

`--devnet_leanxmss_leaves N` builds keys pruned to leaves `0` to `N - 1`, in seconds instead of hours. `N` must be a power of two, up to `2^32`. Do not build keys of one mnemonic for the same chain id with two different `N`: eth-xmss-vrf requires that a key's seed is used with one only. It can also be set with the `DEVNET_LEANXMSS_LEAVES` environment variable. The public keys of pruned keys are not those of the full keys, so they only work on a devnet set up for pruned keys. Their keystores say `DEVNET ONLY` in their description, and they get no `.treecache` file. Pruned keys are refused on Ethereum mainnet.

### Ephemery

Ephemery starts again every 28 days with a new chain ID, and leanXMSS keys are derived for one chain ID. They have to be built again for each reset, which pruned keys make possible in seconds. `--chain ephemery` creates no leanXMSS keystores, as the chain ID and the genesis validators root are not known in advance. Give those of the current reset with `--devnet_chain_setting` instead:

```sh
./deposit existing-mnemonic \
  --devnet_chain_setting '{"network_name":"ephemery","genesis_fork_version":"1000101b","exit_fork_version":"4000101b","chain_id":<CHAIN_ID>,"genesis_validator_root":"<GENESIS_VALIDATORS_ROOT>"}' \
  --devnet_leanxmss_leaves 1048576
```

- Both values are in `network-config.tar.gz` of the [latest Ephemery release](https://github.com/ephemery-testnet/ephemery-genesis/releases/latest): `CHAIN_ID` in `retention.vars`, and the root in `metadata/genesis_validators_root.txt`.
- `1048576` is `2^20` leaves. Do not use fewer: a validator's VRF tree has one leaf per slot, and 28 days have 806,400 slots of 3 seconds. [ERC-8570](https://github.com/ethereum/ERCs/pull/2401) reserves the first `2^15` leaves of the leanXMSS key for occasional signers such as [`pq-registration`](pq_registration.md) and for exits, and your validator client signs with the others. Those are enough for a signature every 3 seconds until the next reset.
- `pq-registration` takes the same two options.

## GPU keygen

`--use-gpu` hashes each full key's tree on a GPU, which takes minutes per key on a recent GPU instead of hours on the CPU. It uses the NVIDIA GPUs through CUDA, which needs only the NVIDIA driver, a Mac's GPU through Metal, else the GPUs of the first OpenCL driver. With several GPUs, each builds one key at a time, and takes the next key when it is done. Before building, the command times each GPU and shows how long the keys will take and how much RAM they use, about 1.25 GB per GPU. A GPU is used by one run of the command at a time: another run that wants it waits until it is done. The GPU kernel is that of [eth2-val-tools](https://github.com/ethpandaops/eth2-val-tools/tree/master/internal/gpu) by ethPandaOps.

The command also helps to choose between CPU and GPU. Without `--use-gpu`, it times the GPUs too if there are any, unless another run is using one. With `--use-gpu`, it times the CPU too if a key takes the GPUs 2 hours or more. It then shows both times, in a red frame if the one you did not choose is clearly faster (yours takes over 10% longer), and builds the keys as you asked. If the GPU driver crashes while it is timed, or takes over 5 minutes per GPU, the command says so: with `--use-gpu` it then stops, without it the keys are built on the CPU. To switch, stop it with Ctrl-C and run the command with or without `--use-gpu`. After `new-mnemonic`, run [`existing-mnemonic`](existing_mnemonic.md) with the mnemonic you just wrote down, as `new-mnemonic` would create another one. This writes the BLS keystores and the deposit data file again: delete those of the first run, so that you do not deposit twice.

The GPU builds level 10 of the tree, the tree cache, in jobs of 4096 nodes. Three nodes of each job are cross-checked: the GPU hashes each again on its own, and hashes the node at the same place in the tree of a throwaway key, which must match the one eth-xmss-vrf hashes on the CPU. The throwaway key is random, made once per run, and used for nothing else: no leaf of your keys is used for the check. The CPU hashes the levels above. eth-xmss-vrf then loads the key from its tree cache, which checks the cache against the public key, before the keystore is written. The keystores, tree caches and signing protection files are the same as those built on the CPU.

In [`pq-registration`](pq_registration.md), `--use-gpu` also hashes full validator VRF trees on the GPU (in both build and reuse modes), in seconds per tree instead of minutes. The GPU hashes level 14 of each VRF tree in 16 jobs of 16,384 nodes. At least one node from every dispatched part of each job is cross-checked against eth-xmss-vrf, which catches a GPU that hashes wrongly every time. A random fault in another node is only caught by [`--build-twice`](#building-keys-twice). The CPU hashes the levels above, and eth-xmss-vrf checks that the root matches the level-16 cache before signing. If a check fails, the command stops and signs nothing.

On WSL2, the Windows NVIDIA driver gives the GPU to Linux: do not install an NVIDIA driver inside WSL. `nvidia-smi` in WSL shows the GPU when it works.

## Example Usage

A devnet with pruned leanXMSS keys:

```sh
./deposit new-mnemonic \
  --devnet_chain_setting '{"network_name":"<NAME>","genesis_fork_version":"<FORK_VER>","exit_fork_version":"<EXIT_VER>","chain_id":<CHAIN_ID>,"genesis_validator_root":"<GENESIS_VALIDATORS_ROOT>"}' \
  --devnet_leanxmss_leaves 16
```
