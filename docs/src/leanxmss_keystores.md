# leanXMSS Keystores

## Description

**[new-mnemonic](new_mnemonic.md)**, **[existing-mnemonic](existing_mnemonic.md)** and **[builder](builder.md)** also create a post-quantum leanXMSS keystore for each validator or builder, after its BLS keystore and the deposit data file are written. The keystore holds the [ERC-8517](https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8517.md) account seed of the validator or builder, derived from your mnemonic, its leanXMSS public key, and for a validator the root of its VRF tree. Registering that key on chain is done separately, with **[pq-registration](pq_registration.md)**.

leanXMSS keystores are encrypted with the same password as the BLS keystores, and use pbkdf2 instead of scrypt when `--pbkdf2` is given. The same mnemonic always gives the same leanXMSS keys for a chain ID, so the keystores can be created again with **[existing-mnemonic](existing_mnemonic.md)**. That includes any other network with that chain ID, such as a shadow fork: use a different mnemonic there, see [Networks that share a chain ID](leanxmss_leaf_reuse.md#networks-that-share-a-chain-id).

## When leanXMSS keystores are created

The commands skip leanXMSS keystores, with a message saying why, when:

- the leanXMSS library, eth-xmss-vrf, has no build for the platform. It runs on Linux (`x86_64`, `aarch64`), macOS (`arm64`, `x86_64`) and Windows (`amd64`, `arm64`).
- the network has no chain ID between `1` and `2^31 - 1`, which ERC-8517 needs for its seed path. Mainnet, sepolia, hoodi, gnosis and chiado have one built in. [Ephemery](#ephemery) has none. A `--devnet_chain_setting` gives one with its `chain_id` key.
- a key index is `2^31` or above.

## Time and memory

Building the public key of a leanXMSS key means building its whole tree of `2^32` leaves. This takes hours per key, and about 0.6 GB of memory: for example about 1.7 hours on a Ryzen 7 7700X, whose 8 cores and AVX-512 the leanXMSS library uses. Keys are built one after the other, each on all CPU cores, at the lowest CPU priority so that other programs on the computer, such as a validating node, go first. Before it starts, the command times a small pruned key on this computer, which can take a minute or longer with few or slow CPU cores, and shows its estimate of the time and memory needed. It then shows a progress bar of how much of the keys is built, with the estimated time remaining, which after a minute comes from the speed of the build itself. A validator's VRF tree is built right after its key, which adds 1 to 2% to the time, and its root goes into the keystore. A build cannot be paused or resumed: if it is stopped, with Ctrl-C or `docker stop`, it starts again from the beginning.

`--max_threads N` builds each key with at most `N` CPU threads, to keep CPU cores free for other programs. The keys are the same, but take longer: on the Ryzen 7 7700X, about 2.4 hours with 8 of its 16 threads, 4.3 hours with 4 and 16 hours with 1. The time shown is measured with the same limit. BLS keystores, which take seconds, are not limited. `--max_threads` cannot be used with `--use_gpu`.

When the output is not a terminal, such as a file or the log of a container without `tty`, the progress is printed as one line per percent instead of a bar. Docker does not show the bar itself in `docker logs`: to watch it there, leave out `tty: true` in Docker Compose and run the tool with [`--non_interactive`](landing.md) and all its options. In a terminal, `docker run -it` and `docker compose run` show the bar.

The BLS keystores and the deposit data file are written before the leanXMSS build starts, so they are not lost if it is stopped. From the [stop date for BLS deposits](new_mnemonic.md#stop-date-for-bls-deposits), a new mnemonic only gets leanXMSS keystores.

## Building keys twice

Bad RAM or an overheating CPU or GPU can give a wrong public key or VRF tree that still passes every check, as a tree cache is only checked against the root hashed from it. `--build_twice` builds each leanXMSS key twice, on the CPU or with `--use_gpu` on the GPU, and compares the public key, a validator's VRF root and the tree caches before it writes the keystore. The BLS keys and the ERC-8517 account seeds are derived from the mnemonic twice, which takes seconds. The time shown and the progress bar are for both builds of all keys. Pruned devnet keys are built twice too. If all keys are the same both times, the command says so at the end.

If the two differ, the command stops and deletes all files it created, including the BLS keystores and the deposit data file, so do not use any of them before the command has finished. The hardware of this computer is faulty: do not trust it for key generation. After `new-mnemonic`, run [`existing-mnemonic`](existing_mnemonic.md) on another computer, with the mnemonic you wrote down.

This catches random faults. It does not catch hardware that gives the same wrong result both times: for that, build the keys on another computer as well, or once with and once without `--use_gpu`, and compare the `pubkey` of the keystores.

## Output files

Each leanXMSS keystore, `keystore-m_5326_3600_<chain_id>_<role>_<index>_0-<timestamp>.json`, is written into the same folder as the BLS keystores. `<role>` is `0` for a validator and `1` for a builder. The last `0` is the key's generation: this tool only creates the first one. Its format is described in [leanXMSS keystore file](keystore_file.md#leanxmss-keystore-file).

Next to each keystore, a `.xmsscache` file with the same name holds one level of the leanXMSS tree, about 10 MiB per key, so that a signer does not have to spend hours building the tree again. It holds level 13 of the tree, as described in [leanXMSS keystore file](keystore_file.md#leanxmss-keystore-file). It holds no secret. Keep it with its keystore: a signer that does not have it can rebuild the tree from the keystore. A validator's keystore also gets a `.vrfcache` file, about 2.5 MiB, which does the same for its VRF tree.

Next to each keystore, `signing_protection-m_5326_3600_<chain_id>_<role>_<index>_0-<timestamp>.json`, with the keystore's derivation path and timestamp, is its [EIP-8559](https://eips.ethereum.org/EIPS/eip-8559) [signing protection file](signing_protection_file.md). It records the leaves the key has used: none yet, until [`pq-registration`](pq_registration.md) signs, at one of leaves `0` to `2^15 - 2^10 - 1`, reserved for occasional signers. Import it with its keystore into your validator client or signer, so that the key never signs twice at one leaf. If you will register the key with `pq-registration`, import both only after it has signed, with the file it updated: see [the only safeguard](signing_protection_file.md#the-only-safeguard). Store and move it with the same care as the keystore: whoever can change it can make a signer reuse leaves. It needs the chain's genesis validators root: on a devnet, `--devnet_chain_setting` must include `genesis_validator_root`, or no leanXMSS keystore is built.

After writing the files of a key, and before building the next, the command reads them back: it decrypts the leanXMSS keystore and checks its tree cache against its public key, and a validator's VRF cache against its VRF root. If that fails, it stops. If it is stopped later, the keys it finished are written and checked.

## Devnet keys

`--devnet_leanxmss_leaves N` builds keys pruned to leaves `0` to `N - 1`, in seconds instead of hours. `N` must be a power of two, from `65536` (`2^16`) to `2^32`: [ERC-8570](https://github.com/ethereum/ERCs/pull/2401) supports no smaller keys, as they have no leaves for a validator client. Do not build keys of one mnemonic for the same chain id with two different `N`: eth-xmss-vrf requires that a key's seed is used with one only. It can also be set with the `DEVNET_LEANXMSS_LEAVES` environment variable. The public keys of pruned keys are not those of the full keys, so they only work on a devnet set up for pruned keys. Their keystores say `DEVNET ONLY` in their description and hold the size of their trees, see [leanXMSS keystore file](keystore_file.md#leanxmss-keystore-file), and they get no `.xmsscache` or `.vrfcache` file. Pruned keys are refused on Ethereum mainnet.

### Ephemery

Ephemery starts again every 28 days with a new chain ID, and leanXMSS keys are derived for one chain ID. They have to be built again for each reset, which pruned keys make possible in seconds. `--chain ephemery` creates no leanXMSS keystores, as the chain ID and the genesis validators root are not known in advance. Give those of the current reset with `--devnet_chain_setting` instead:

```sh
./deposit existing-mnemonic \
  --devnet_chain_setting '{"network_name":"ephemery","genesis_fork_version":"1000101b","exit_fork_version":"4000101b","chain_id":<CHAIN_ID>,"genesis_validator_root":"<GENESIS_VALIDATORS_ROOT>"}' \
  --devnet_leanxmss_leaves 1048576
```

- Both values are in `network-config.tar.gz` of the [latest Ephemery release](https://github.com/ephemery-testnet/ephemery-genesis/releases/latest): `CHAIN_ID` in `retention.vars`, and the root in `metadata/genesis_validators_root.txt`.
- `1048576` is `2^20` leaves. Do not use fewer: a validator's VRF tree has one leaf per slot, and 28 days have 806,400 slots of 3 seconds. [ERC-8570](https://github.com/ethereum/ERCs/pull/2401) reserves the first `2^15` leaves of the leanXMSS key for occasional signers such as [`pq-registration`](pq_registration.md) and for messages with a leaf of their own, such as exits, and your validator client signs with the others, up to 16 of them per epoch. Those last for about 70 days.
- For builder keys, use `8388608` (`2^23`). ERC-8570 gives a builder up to 256 leaves per epoch: `2^20` leaves last for only about 4 days after a reset, and `2^23` for about 36. Builder keys have seeds of their own, so they can come from the same mnemonic as validator keys with `2^20` leaves.
- `pq-registration` takes the same two options.

## GPU keygen

`--use_gpu` hashes each full key's tree on a GPU, which takes minutes per key on a recent GPU instead of hours on the CPU. The keystores, tree caches and signing protection files are the same as those built on the CPU. The work is done by [eth-xmss-vrf-gpu](https://github.com/ethereum/eth-xmss-vrf/tree/master/bindings/python-gpu), which picks one GPU of the computer and builds one key at a time on it. Before building, the command times the GPU and shows how long the keys will take and how much RAM they use.

### Drivers

- **Windows**: the normal graphics driver.
- **macOS**: nothing to install.
- **Linux with an NVIDIA GPU**: the Vulkan part of the NVIDIA driver, and the Vulkan loader. A desktop has both. A server often has only the compute part of the driver: `nvidia-smi` and CUDA then work, but `--use_gpu` does not. If they are missing on Ubuntu or Debian, the command says which packages to install:
  - Ubuntu: `sudo apt install libnvidia-gl-<version> libvulkan1`. The version is that of the installed driver, with `-server` if the driver has it, such as `libnvidia-gl-580-server`. `libnvidia-gl` does not install `libvulkan1` itself.
  - Debian: `sudo apt install nvidia-vulkan-icd`.
- **Linux with an AMD or Intel GPU**: `mesa-vulkan-drivers`.
- **WSL2**: does not work, as WSL2 has no Vulkan driver for the GPU, and `libnvidia-gl` does not change that. Run the Windows version of this tool instead.
- **Docker**: does not work, as the image has no Vulkan driver.

If no GPU is found on Linux although the driver is installed:

- `vulkaninfo --summary`, from the package `vulkan-tools`, lists the GPUs that Vulkan finds. `llvmpipe` is not a GPU: it is the CPU, and is refused.
- Restart the computer if the NVIDIA driver was updated since the last start, also by automatic updates: the new driver files do not work with the old driver that is still loaded. `nvidia-smi` then says `Driver/library version mismatch`.
- Over SSH with X11 forwarding (`ssh -X`), the NVIDIA Vulkan driver can fail. Connect without it, or run the command with `env -u DISPLAY` in front.
- For an AMD or Intel GPU, a user who is logged in over SSH may have to be in the `render` group: `sudo usermod -aG render $USER`, then log in again.

With several GPUs, the command uses one, usually the fastest, and shows its name before it builds. If it shows the graphics unit inside your CPU instead of your graphics card, the driver of the card is missing.

The command also helps to choose between CPU and GPU. Without `--use_gpu`, it times the GPU too if there is one. With `--use_gpu`, it times the CPU too if a key takes the GPU 2 hours or more. It then shows both times, in a red frame that says how to switch if the one you did not choose is clearly faster (yours takes over 10% longer), and builds the keys as you asked. If the GPU driver crashes while it is timed, or takes over 5 minutes, the command says so: with `--use_gpu` it then stops, without it the keys are built on the CPU. To switch, stop it with Ctrl-C and run the command with or without `--use_gpu`. After `new-mnemonic`, run [`existing-mnemonic`](existing_mnemonic.md) with the mnemonic you just wrote down, as `new-mnemonic` would create another one. This writes the BLS keystores and the deposit data file again: delete those of the first run, so that you do not deposit twice.

**Only samples of the GPU's work are cross-checked.** The GPU hashes one level of each tree in batches, and eth-xmss-vrf-gpu hashes one node of every batch again on the CPU, at a position that varies, and also the first and last node of the level. This catches a GPU or driver that hashes every node wrongly, or a whole batch: the command then stops, does not write that key, and lists the files of the keys that the same GPU built before it in this run. Do not use those either. A fault in only some nodes of a batch can spare the one checked, and then gives a wrong public key that still passes every check. [`--build_twice`](#building-keys-twice) catches it only if the two builds differ, as with a random fault. To check all of the GPU's work, build a key without `--use_gpu` as well, and compare the `pubkey` of the two keystores.

Validators' VRF trees are hashed on the GPU as well, in seconds per tree.

## Example Usage

A devnet with pruned leanXMSS keys:

```sh
./deposit new-mnemonic \
  --devnet_chain_setting '{"network_name":"<NAME>","genesis_fork_version":"<FORK_VER>","exit_fork_version":"<EXIT_VER>","chain_id":<CHAIN_ID>,"genesis_validator_root":"<GENESIS_VALIDATORS_ROOT>"}' \
  --devnet_leanxmss_leaves 65536
```
