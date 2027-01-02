# Signing Protection file

A signing protection file is created next to each [leanXMSS keystore](leanxmss_keystores.md) by the **[new-mnemonic](new_mnemonic.md)**, **[existing-mnemonic](existing_mnemonic.md)**, **[builder](builder.md)** and **[pq-registration](pq_registration.md)** commands. Its name is the keystore's own derivation path and timestamp, `signing_protection-m_5326_3600_<chain_id>_<role>_<index>_0-<timestamp>.json`, so that it is clear which keystore it belongs to, even when keys of several mnemonics share one folder.

The file is a JSON file in the format of [EIP-8559](https://eips.ethereum.org/EIPS/eip-8559), the [EIP-3076](https://eips.ethereum.org/EIPS/eip-3076) slashing protection interchange format extended for leanXMSS keys, at `interchange_format_version` `6`. It records the leaves the key has used. A leanXMSS key is made of `2^32` one-time keys, called leaves, and must never sign twice at the same leaf: that lets others forge signatures at that leaf, on messages you never signed. See [leanXMSS leaf reuse](leanxmss_leaf_reuse.md).

## The only safeguard

Nothing but you keeps a leanXMSS key from signing twice at one leaf. A validator client or signer knows which leaves the key has used only from the signing protection file it imports. It cannot tell whether that file is missing, out of date, or a copy that lacks a leaf, and neither can the chain, which sees a reused leaf only once it has signed twice. Follow these steps for each key, in this order, without exception:

1. **Create the key** with [new-mnemonic](new_mnemonic.md), [existing-mnemonic](existing_mnemonic.md), [builder](builder.md) or [pq-registration](pq_registration.md). Do not import it yet.
2. **Sign the pre-registration** with [pq-registration](pq_registration.md). It records the leaf it signs at in this signing protection file.
3. **Stop.** Never run `pq-registration`, or any other tool that signs, with this key again.
4. **Import the key and this file together** into your validator client or signer: the keystore, its `.xmsscache`, a validator's `.vrfcache`, and the signing protection file as `pq-registration` left it in step 2. Not a copy made before step 2: it lacks the used leaf.
5. **From then on, only that validator client or signer signs** with the key. The signing protection file left behind is out of date from its first signature on: never sign with it. To move the key to another validator client, export the signing protection file from the old one, and import it into the new one before the new one signs.
6. **Never restore that validator client or signer from a backup or snapshot** of its database, disk or virtual machine, and never run a copy of it. It would not know the leaves used since then, and could sign at them again. If you lost it and have no signing protection file exported after its last signature, do not sign with the key again.

A key that is not registered with `pq-registration` skips steps 2 and 3: import it with the signing protection file the command that created it wrote.

The file is not authenticated: whoever can change it can remove a used leaf and make a signer use it again. Store and move it with the same care as the keystore. Unlike the keystore, it is not read-only, so that `pq-registration` can update it.

## Contents

- `metadata.interchange_format_version`: `6`.
- `metadata.genesis_validators_root`: the chain the key is for. A signer refuses a file for another chain. On a devnet, `--devnet_chain_setting` must include `genesis_validator_root`, or no leanXMSS keystore is created.
- `data`: one entry, for the key of the keystore.
  - `pubkey`: the leanXMSS public key, the same as the keystore's `pubkey`.
  - `used_leaf_ranges`: the ranges of leaves the key has used, each from `first` to `last`, both included. Empty when the keys are created; `pq-registration` adds the leaf it signs at.
  - `signed_blocks` and `signed_attestations`: always empty here. A validator client fills them when it exports its own history.

`pq-registration` keeps every record already in the file, and adds the leaf it signs the proof of possession at. It writes the used leaves as sorted ranges, and merges ranges that overlap or follow each other without a gap. If the file has several entries for one key, it merges them into the first, with all their used leaves, signed blocks and signed attestations, and removes the others. Exact duplicates among the signed blocks and attestations are written once. Fields that EIP-8559 does not define are kept: entries or ranges in which they differ are not merged. The leaf it signs at is one of leaves `0` to `2^15 - 2^10 - 1`, the `OCCASIONAL` range that [ERC-8570](https://github.com/ethereum/ERCs/pull/2401) reserves for occasional signers such as this tool (leaves `2^15 - 2^10` to `2^15 - 1` are reserved for messages with a leaf of their own, such as exits, and the leaves above them for validator clients and other signers with recurring duties). It is the SHA-256 hash of the signed message, as a big-endian number, modulo the size of that range. A copy of the file that does not record the proof of possession picks the same leaf again for the same message: never sign with such a copy. Another message, for example with another BLS key, very likely picks another leaf. A leaf the file records as used is never signed at again, whatever the message: the command hashes the hash again, until it gives an unused leaf of the range, and stops if all of them are used.

While `pq-registration` records a leaf, it locks a file next to the signing protection file, with the same name and `.lock` added, so that two runs at the same time never take the same leaf. The lock file holds nothing and does not need to be copied. The lock only protects one file on one computer. A copy of the file elsewhere, or a second keystore of the same key, such as one written by another `pq-registration` run in Build mode, keeps its own record: signing the same message with it signs at the same leaf again, and another message gets the same leaf with a probability of 1 in 31,744. Keep one signing protection file per key, and sign only with it. `pq-registration` refuses to sign if the file is missing, or if another one of the same key is next to it. A file with several hard links is refused, as each would become a separate record.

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
          "first": "19013",
          "last": "19013"
        }
      ],
      "signed_blocks": [],
      "signed_attestations": []
    }
  ]
}
```
