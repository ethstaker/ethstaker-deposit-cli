# Deposit Data file

A deposit data file is created when calling the **[new-mnemonic](new_mnemonic.md)**, the **[existing-mnemonic](existing_mnemonic.md)** or the **[partial-deposit](partial_deposit.md)** command, as `bls_deposit_data-<timestamp>.json`.

The deposit data file is a JSON file that contains a list of deposits that is mostly used for the [Ethereum Staking Launchpad](https://github.com/ethereum/staking-launchpad). It is loosely based on [the DepositData structure](https://github.com/ethereum/consensus-specs/blob/master/specs/phase0/beacon-chain.md#depositdata) and the [deposit function](https://github.com/ethereum/consensus-specs/blob/master/specs/phase0/deposit-contract.md#deposit-function) from the [deposit smart contract](https://github.com/ethereum/consensus-specs/blob/master/specs/phase0/deposit-contract.md)

## Format
Each deposit from the list will contain this structure:
```JSON
{
    "pubkey": "string",
    "withdrawal_credentials": "string",
    "amount": "number",
    "signature": "string",
    "deposit_message_root": "string",
    "deposit_data_root": "string",
    "fork_version": "string",
    "network_name": "string",
    "deposit_cli_version": "string"
}
```

- **pubkey**: The validator public key value to be passed to the deposit function call.
- **withdrawal_credentials**: The withdrawal credentials value to be passed to the deposit function call. Contains a version (`02` or `01`), 0-padding, and the withdrawal address.
- **amount**: The deposit amount to be sent with the call to the deposit function call. The unit for this value is GWEI. Depositing at least 32 ETH in total (in GWEI, `32000000000`) allows a validator to be activated. The unit for this value is GWEI. This value can be an integer value higher or equal than 1 ETH and lower than or equal to 2048 ETH. Legacy Type 1 (0x01) validators will send anything above 32 ETH back to the withdrawal address.
- **signature**: The signature value to be passed to the deposit function call.
- **deposit_message_root**: A deposit message root value used for validation by the Ethereum Staking Launchpad.
- **deposit_data_root**: The deposit data root value to be passed to the deposit function call.
- **fork_version**: The fork version of the network that this deposit file was created for.
- **network_name**: The network name of the network that this deposit file was created for.
- **deposit_cli_version**: The tool version used to create this file.

## Example
```JSON
[
  {
    "pubkey":"b3e445d43871965d890a398f719348a1405ac72e35b92727cc570026f54471af7ea7b2040622a8fd0b5bfb2a209b5911",
    "withdrawal_credentials":"02000000000000000000000000000000219ab540356cbb839cbe05303d7705fa",
    "amount":64000000000,
    "signature":"8c2d89c0fdb72ddb136d48bac7130abba04d98084aa707bea002423616edd9bd98c2b74307a26dc2ecdde4de8fa8a112087fb299bf1990b0afa88033411eaf6027480e96f89b92fef3fd7ce2bd8d6388328bafdd2517c075af02631f18ba2d55",
    "deposit_message_root":"b6cfa873ea9b2b238a01e7529472f48a2718022772e86973a1b2ec72e53cd2ac",
    "deposit_data_root":"40c3e4f75174c1220dcaf1990394f27b9800fd3bdf177a956d5fc2b785f51e6a",
    "fork_version":"10000910",
    "network_name":"hoodi",
    "deposit_cli_version":"2.0.0"
  },
  {
    "pubkey":"aeb399bf5648b0e9980c1731824c269631a41320c3d7f730c40587e1a37a5e1c8b5755fd90080a7b3fb90d3fd419c0a7",
    "withdrawal_credentials":"01000000000000000000000000000000219ab540356cbb839cbe05303d7705fa",
    "amount":32000000000,
    "signature":"89cf595397e424f7eb1576407915b9daa4ea30121df213570cd039b73ff269acda925100c72de3f1d7ac6687c8efe1860d3dfbc1d31ca302bca30037394282d599ce811fcfdf02f313bccb2860247d91a2a30fcd86002f9b434aab6d82897962",
    "deposit_message_root":"46090380073ce3729e784a1f2ee0581d59936399dfd046e35d17673d27a4867b",
    "deposit_data_root":"38b157a5c2b8bb1c8ee0634a55ea95f189864df6ec72e2680bd9b5c69fee601c",
    "fork_version":"10000910",
    "network_name":"hoodi",
    "deposit_cli_version":"2.0.0"
  }
]
```
