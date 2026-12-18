# Signing Protection file

A signing protection file is created next to each [leanXMSS keystore](leanxmss_keystores.md) by the **[new-mnemonic](new_mnemonic.md)**, **[existing-mnemonic](existing_mnemonic.md)**, **[builder](builder.md)** and **[pq-registration](pq_registration.md)** commands. Its name is the keystore's own derivation path and timestamp, `signing_protection-m_5326_3600_<chain_id>_<role>_<index>-<timestamp>.json`, so that it is clear which keystore it belongs to, even when keys of several mnemonics share one folder.

The file is a JSON file in the format of [EIP-8559](https://github.com/ethereum/EIPs/pull/12926), the [EIP-3076](https://eips.ethereum.org/EIPS/eip-3076) slashing protection interchange format extended for leanXMSS keys, at `interchange_format_version` `6`. It records the leaves the key has used. A leanXMSS key is made of `2^32` one-time keys, called leaves, and must never sign two different messages at the same leaf: that can expose the key.

## Importing

Always import this file into your validator client or signer together with its keystore. A signer that imports it never signs at a leaf it records. A signer that does not import it may start at a leaf, such as leaf `0`, that [pq-registration](pq_registration.md) has already used for the [EIP-8483](https://eips.ethereum.org/EIPS/eip-8483) proof of possession.

The file is not authenticated: whoever can change it can remove a used leaf and make a signer use it again. Store and move it with the same care as the keystore. Unlike the keystore, it is not read-only, so that `pq-registration` can update it.

## Contents

- `metadata.interchange_format_version`: `6`.
- `metadata.genesis_validators_root`: the chain the key is for. A signer refuses a file for another chain. On a devnet, `--devnet_chain_setting` must include `genesis_validator_root`, or no leanXMSS keystore is created.
- `data`: one entry, for the key of the keystore.
  - `pubkey`: the leanXMSS public key, the same as the keystore's `pubkey`.
  - `used_leaf_ranges`: the ranges of leaves the key has used, each from `first` to `last`, both included. Empty when the keys are created; `pq-registration` adds the leaf it signs at.
  - `signed_blocks` and `signed_attestations`: always empty here. A validator client fills them when it exports its own history.

`pq-registration` keeps every record already in the file, and adds the leaf it signs the proof of possession at as a range of its own. That leaf is one of the key's top `2^24` leaves, from leaf `4278190080` to its last leaf, `4294967295`, chosen by a hash of the signed message; for a pruned devnet key, one of its top half. A validator client signs from the lowest leaves up, and would need centuries to reach these: even one that imported an outdated copy of this file, which does not record the proof of possession, does not sign at its leaf. Signing the same message again picks the same leaf, and makes the same signature, which exposes nothing; another message, for example with another BLS key, almost surely picks another leaf. A leaf the file records as used is skipped: running the command again for the same key signs at the next unused leaf below it, wrapping around within the top leaves.

While `pq-registration` records a leaf, it locks a file next to the signing protection file, with the same name and `.lock` added, so that two runs at the same time never take the same leaf. The lock file holds nothing and does not need to be copied. The lock only protects one file on one computer. A copy of the file elsewhere, or a second keystore of the same key, such as one written by another `pq-registration` run in Build mode, keeps its own record: the leaf from the message's hash makes a collision with it very unlikely, but does not rule it out. Keep one signing protection file per key, and sign only with it.

## Example

After `pq-registration`:

```JSON
{
  "metadata": {
    "interchange_format_version": "6",
    "genesis_validators_root": "0x4b363db94e286120d76eb905340fdd4e54bfe9f06bf33ff6cf5ad27f511bfe95"
  },
  "data": [
    {
      "pubkey": "0x9023e9124c4c6a0af5f47af8c4d042dcb93c2341654d727c3d8ec48199d05b04e8c13a9c0d2e1f3a",
      "used_leaf_ranges": [
        {
          "first": "4287361924",
          "last": "4287361924"
        }
      ],
      "signed_blocks": [],
      "signed_attestations": []
    }
  ]
}
```
