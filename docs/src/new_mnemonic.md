# new-mnemonic

{{#include ./snippet/warning_message.md}}

## Description
Generates a new random BIP-39 mnemonic along with validator keystore and deposit files depending on how many validators you wish to create.

## Optional Arguments

- **`--mnemonic_language`**: The language of the BIP-39 mnemonic. Options are: 'english', 'french', 'italian', 'japanese', 'korean', 'portuguese', 'chinese_simplified', 'chinese_traditional', 'czech', 'spanish'.

- **`--chain`**: The chain to use for generating the deposit data. Options are: 'mainnet', 'sepolia', 'hoodi', 'ephemery', 'gnosis', or 'chiado'.

- **`--num_validators`**: Number of validators to create.

- **`--keystore_password`**: The password that is used to encrypt the provided keystore. Note: It's not your optional mnemonic password. <span class="warning"></span>

- **`--withdrawal_address`**: The Ethereum address that will be used in withdrawal. It starts with '0x' followed by 40 hexadecimal characters. Please make sure you have full control over the address you choose here, either an EOA or a smart contract wallet. Do not choose an exchange wallet. Once you set a withdrawal address on chain, it cannot be changed.

- **`--compounding / --regular_withdrawal`**: Generates compounding Type 2 (0x02) validators with a 2048 ETH maximum effective balance by default, or regular withdrawal Type 1 (0x01) validators with a 32 ETH maximum effective balance if regular withdrawal is chosen. Defaults to compounding withdrawal.

- **`--amount`**: The amount to deposit per validator in ether. Only applies to Type 2 (0x02) compounding validators. Must be at least the chain's minimum deposit amount (1 ETH on mainnet) with no greater precision than 1 gwei. Defaults to the chain's minimum activation amount (32 ETH on mainnet).

- **`--pbkdf2`**: Will use pbkdf2 key encryption instead of scrypt for generated keystore files as defined in [EIP-2335](https://eips.ethereum.org/EIPS/eip-2335#decryption-key). This can be a good alternative if you intend to work with a large number of keys, as it can improve performance. pbkdf2 encryption is, however, less secure than scrypt. You should only use this option if you understand the associated risks and have familiarity with encryption.

- **`--folder`**: The folder where keystore and deposit data files will be saved.

- **`--devnet_chain_setting`**: The custom chain setting of a devnet or testnet. Note that it will override your `--chain` choice. This should be a JSON string containing an object with the following keys: network_name, genesis_fork_version, exit_fork_version, genesis_validator_root, chain_id, multiplier, min_activation_amount and min_deposit_amount. `multiplier` must be a JSON integer, and `min_activation_amount` and `min_deposit_amount` JSON numbers, without quotes: `"multiplier": 4`, not `"multiplier": "4"`. leanXMSS keystores are only created when chain_id, the EIP-155 chain ID of the network, is set, and then genesis_validator_root is required.

- **`--devnet_leanxmss_leaves`**: [DEVNET ONLY] Builds the leanXMSS keys pruned to leaves 0 to N-1, which takes seconds per key instead of hours. N is a power of two, from 2^16 (65536) to 2^32. The public keys of pruned keys are not those of the full keys the specification describes, so they only work on a devnet set up for pruned keys. This can also be set with the `DEVNET_LEANXMSS_LEAVES` environment variable. Not allowed on Ethereum mainnet.
- **`--use_gpu`**: Hashes the full leanXMSS keys on the GPU, in minutes per key instead of hours. Only samples of the GPU's work are cross-checked against building on your CPU: `--build_twice` also catches random faults in the rest. Does not work in WSL2 or Docker. Pruned devnet keys are built on the CPU. See [leanXMSS keystores](leanxmss_keystores.md#gpu-keygen).
- **`--max_threads`**: Uses at most this many CPU threads to build leanXMSS keys, which leaves the other CPU cores free but takes longer. By default, every CPU core is used, at the lowest priority. Cannot be used with `--use_gpu`. See [leanXMSS keystores](leanxmss_keystores.md#time-and-memory).
- **`--build_twice`**: Builds each key twice and compares the two, to safeguard against hardware failure such as bad RAM or overheating components. This takes twice as long. If the two differ, all files the run created are deleted. See [leanXMSS keystores](leanxmss_keystores.md#building-keys-twice).

- **`--unsafe_create_bls_deposit_late`**: UNSAFE. Creates BLS keys and a deposit data file even after the [stop date for BLS deposits](new_mnemonic.md#stop-date-for-bls-deposits). ETH deposited with a BLS key after the Izar upgrade does not reach a validator or builder.

## Output files
A successful call to this command will result in one or many [keystore files](keystore_file.md) created, one per validator created, and one [deposit data file](deposit_data_file.md) created. Non-compounding validators always deposit the chain's minimum activation amount (32 ETH on mainnet). Where the network and platform support it, a [leanXMSS keystore](leanxmss_keystores.md), its tree cache and its [signing protection file](signing_protection_file.md) are also created for each validator, which takes hours. If you will register these keys with [pq-registration](pq_registration.md), import the leanXMSS keystores into your validator client or signer only after it has signed, with the signing protection files it updated: see [the only safeguard](signing_protection_file.md#the-only-safeguard).

## Stop date for BLS deposits

The Izar upgrade ends BLS deposits. ETH deposited with a BLS key after it does **not** reach a validator or builder. The [current draft of Izar](https://github.com/ethereum/consensus-specs/pull/6128) refunds it to the withdrawal address of the deposit, but do not rely on this: Izar is not final, and a deposit without a withdrawal address, which this version does not create, is not refunded. A new validator needs time before the upgrade to become active and [register its post-quantum key](pq_registration.md). Izar had no date when this version was released, so from **2027-01-07** (UTC), some weeks before the earliest date it could have, this version no longer creates deposits for mainnet:

| Command | BLS keystores | leanXMSS keystores | Deposit data file |
|---|---|---|---|
| **new-mnemonic** | no | yes | no |
| **[existing-mnemonic](existing_mnemonic.md)** | yes | yes | no |
| **[builder](builder.md)** with a new mnemonic | no | yes | no |
| **[builder](builder.md)** with an existing mnemonic | yes | yes | no |
| **[partial-deposit](partial_deposit.md)** | refuses to run | | |

The withdrawal address and the deposit amount are then not asked for. Check for a [newer version](https://github.com/ethstaker/ethstaker-deposit-cli/releases), which may have a later date. The date is compared with the clock of your computer, so make sure that it is right, also on an offline machine.

`--unsafe_create_bls_deposit_late` creates the BLS keys and deposits anyway. Only use it when you are sure that your deposit is processed, and your post-quantum key registered, before Izar.

## Example Usage

```sh
./deposit new-mnemonic
```

## Note

The withdrawal address **must** be under your control, either an EOA or a smart contract wallet. Do **not** use an exchange wallet. If you do not control the withdrawal address, funds **cannot** be recovered.

The newly generated mnemonic **must** be written down, on a piece of paper or transferred to steel. The application will attempt to clear the clipboard when this command finishes. If the mnemonic is lost and the validator does not have a withdrawal address, funds **cannot** be recovered.

For non-compounding validators, a custom deposit amount requires an existing keystore file and the **[partial-deposit](partial_deposit.md)** command. Compounding validators (0x02 withdrawal credentials) can set a custom deposit amount directly using `--amount`.
