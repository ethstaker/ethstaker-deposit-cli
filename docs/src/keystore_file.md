# Keystore file

A keystore file is created when calling the **[new-mnemonic](new_mnemonic.md)**, the **[existing-mnemonic](existing_mnemonic.md)**, or the **[builder](builder.md)** command.

The format of the keystore file is defined in the [ERC-2335: BLS12-381 Keystore](https://eips.ethereum.org/EIPS/eip-2335) document.

In the context of staking on the Ethereum blockchain, the keystore file is used to store the validator signing key and transport it across devices while being protected with a password. Once created by a tool such as ethstaker-deposit-cli, it will generally be copied on a device running a validator client to be imported by that validator client with the associated password. Once the validator signing key is available to the validator client, it generally provides all the secrets needed to perform the associated validator's duties.

## leanXMSS keystore file

Next to each validator or builder keystore, these commands also create a post-quantum keystore, as described in [leanXMSS Keystores](leanxmss_keystores.md), `keystore-m_5326_3600_<chain_id>_<role>_<index>-<timestamp>.json`, when the network and the platform support it. Its format is defined in [ERC-8519: Post-Quantum Validator Keystore](https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8519.md): an ERC-2335 keystore with version `5`, which encrypts the [ERC-8517](https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8517.md) account seed of the validator or builder and holds its leanXMSS public key in clear.

The checksum of a leanXMSS keystore also covers its public key, as ERC-8519 specifies. A public key changed without the password is therefore refused, like a wrong password: the two cannot be told apart.

Building the leanXMSS public key takes hours. A `.treecache` file with the same name as the keystore holds one level of the leanXMSS tree, in the tree cache format of ERC-8519, so that a signer does not have to build the whole tree again. It holds no secret and is not encrypted. A signer checks it against the public key of the keystore, and can rebuild the tree from the keystore without it. It holds level 10 of the tree, the level that the leanXMSS library eth-xmss-vrf caches: 2^22 nodes of 20 bytes, about 80 MiB per key.

Keys built with `--devnet_leanxmss_leaves` are pruned and get no `.treecache` file: a tree cache holds a whole level of the full tree.

Each leanXMSS keystore also has a [signing protection file](signing_protection_file.md), `signing_protection-` followed by the keystore's derivation path and timestamp, that records the leaves the key has used. Import it with the keystore, after [pq-registration](pq_registration.md) if you register the key: see [the only safeguard](signing_protection_file.md#the-only-safeguard).
