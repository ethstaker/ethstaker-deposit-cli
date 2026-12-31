# Keystore file

A keystore file is created when calling the **[new-mnemonic](new_mnemonic.md)**, the **[existing-mnemonic](existing_mnemonic.md)**, or the **[builder](builder.md)** command.

The format of the keystore file is defined in the [ERC-2335: BLS12-381 Keystore](https://eips.ethereum.org/EIPS/eip-2335) document.

In the context of staking on the Ethereum blockchain, the keystore file is used to store the validator signing key and transport it across devices while being protected with a password. Once created by a tool such as ethstaker-deposit-cli, it will generally be copied on a device running a validator client to be imported by that validator client with the associated password. Once the validator signing key is available to the validator client, it generally provides all the secrets needed to perform the associated validator's duties.

## leanXMSS keystore file

Next to each validator or builder keystore, these commands also create a post-quantum keystore, as described in [leanXMSS Keystores](leanxmss_keystores.md), `keystore-m_5326_3600_<chain_id>_<role>_<index>_0-<timestamp>.json`, when the network and the platform support it. Its format is defined in [ERC-8519: Post-Quantum Validator Keystore](https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8519.md): an ERC-2335 keystore with version `5`, which encrypts the [ERC-8517](https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8517.md) account seed of the validator or builder and holds its leanXMSS public key in clear.

It also holds the chain id of its network in `chain_id`, its role in `role`, `0` for a validator and `1` for a builder, and for a validator the root of its VRF tree in `vrf_root`. A signer or registration tool compares the first two with its own network and role, and `pq-registration` takes the VRF root from the keystore. If the keystore has a `path`, its chain id and role must be the same.

The keystore of a key pruned with `--devnet_leanxmss_leaves` also says so: `xmss_log_lifetime` and, for a validator, `vrf_log_lifetime` are `b` when its leanXMSS and VRF trees have the leaves `0` to `2^b - 1`. Without these fields the trees are full, with `2^32` leaves. Tools must refuse pruned keys unless they are set up for a devnet that uses them.

The checksum of a leanXMSS keystore also covers these fields and the public key, but not `path`, as ERC-8519 specifies. If one of them was changed without the password, the keystore is therefore refused, like a wrong password: the two cannot be told apart.

Building the leanXMSS public key takes hours. A `.xmsscache` file with the same name as the keystore holds one level of the leanXMSS tree, in the cache format of ERC-8519, which starts with a version, the level, and the first and last leaf, so that a signer does not have to build the whole tree again. It holds no secret and is not encrypted. A signer checks it against the public key of the keystore, and can rebuild the tree from the keystore without it. It holds level 13 of the tree, the level that ERC-8519 recommends: 2^19 nodes of 20 bytes, about 10 MiB per key.

A validator's keystore also gets a `.vrfcache` file, which saves a signer the minutes it takes to build its VRF tree. It holds level 16 of that tree, the level that ERC-8519 recommends: 2^16 nodes of 40 bytes, about 2.5 MiB per key. It holds no secret either.

Keys built with `--devnet_leanxmss_leaves` are pruned and get neither file, as their trees are built in seconds.

Each leanXMSS keystore also has a [signing protection file](signing_protection_file.md), `signing_protection-` followed by the keystore's derivation path and timestamp, that records the leaves the key has used. Import it with the keystore, after [pq-registration](pq_registration.md) if you register the key: see [the only safeguard](signing_protection_file.md#the-only-safeguard).
