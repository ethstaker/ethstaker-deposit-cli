# ethstaker-deposit-cli docs

<!-- START doctoc generated TOC please keep comment here to allow auto update -->
<!-- DON'T EDIT THIS SECTION, INSTEAD RE-RUN doctoc TO UPDATE -->
## Documentation
- [Introduction](https://deposit-cli.ethstaker.cc/landing.html)
- [Quick Setup](https://deposit-cli.ethstaker.cc/quick_setup.html)

<!-- END doctoc generated TOC please keep comment here to allow auto update -->

## Urgent: set a withdrawal address before the Izar upgrade

This is for Ethereum validators without a withdrawal address (`0x00` withdrawal credentials).

- **Set a withdrawal address now**: create the change with [generate-bls-to-execution-change](https://deposit-cli.ethstaker.cc/generate_bls_to_execution_change.html), then [broadcast it](https://deposit-cli.ethstaker.cc/bls_to_execution_change_file.html#broadcasting). This is no longer possible after Izar. To keep validating, also [register a post-quantum key](https://deposit-cli.ethstaker.cc/pq_registration.html) once the withdrawal address is set.
- **After Izar, validators without a withdrawal address are in limbo**: they are exited, and their ETH is locked. Ethereum's developers have not agreed on whether to rescue this ETH later or to burn it.
- **Do not send any ETH to such a validator**, neither to create one nor to top one up. From the Heze upgrade on, which comes before Izar, a deposit for a new one is lost: no validator is created, and nothing is refunded.
- **Do not use `v1.3.0` or older to make keys without a withdrawal address.** Newer versions always ask for one.

## Introduction

`ethstaker-deposit-cli` is a tool for creating [EIP-2335 format](https://eips.ethereum.org/EIPS/eip-2335) BLS12-381 keystores and a corresponding `bls_deposit_data*.json` file for [Ethereum Staking Launchpad](https://github.com/ethereum/staking-launchpad) or the [Gnosis Beacon Chain deposit UI](https://github.com/gnosischain/gbc-deposit-ui/). One can also provide a keystore file to generate a `signed_exit_transaction*.json` file to be broadcast at a later date to exit a validator.

- **Warning: Please generate your keystores on your own safe, completely offline device.**
- **Warning: Please backup your mnemonic, keystores, and password securely.**

Please read [Launchpad Validator FAQs](https://launchpad.ethereum.org/faq#keys) before generating the keys.

The project has been through various security audits over the years. You can find them here:
- March 4, 2026: [Security assessment report by Trail of Bits](https://github.com/trailofbits/publications/blob/master/reviews/2026-03-ethstaker-deposit-cli-securityreview.pdf)
- December 13, 2024: [Security assessment report by Trail of Bits](https://github.com/trailofbits/publications/blob/master/reviews/2024-12-ethstaker-depositcli-securityreview.pdf)
- September 4, 2020: [Security assessment report by Trail of Bits](https://github.com/trailofbits/publications/blob/master/reviews/ETH2DepositCLI.pdf) of the original staking-deposit-cli project

## Canonical BLS Deposit Contract and Launchpad

Ethstaker confirms the canonical Ethereum staking deposit contract addresses and launchpad URLs.
Please be sure that your ETH is deposited only to this deposit contract address, depending on chain.

Depositing to the wrong address **will** lose you your ETH.

- Ethereum mainnet
  - Deposit address: [0x00000000219ab540356cBB839Cbe05303d7705Fa](https://etherscan.io/address/0x00000000219ab540356cBB839Cbe05303d7705Fa)
  - [Launchpad](https://launchpad.ethereum.org/)
- Ethereum Hoodi testnet
  - Deposit address: [0x00000000219ab540356cBB839Cbe05303d7705Fa](https://hoodi.etherscan.io/address/0x00000000219ab540356cBB839Cbe05303d7705Fa)
  - [Launchpad](https://hoodi.launchpad.ethereum.org/)

- Gnosis mainnet
  - Deposit address: [0x0B98057eA310F4d31F2a452B414647007d1645d9](https://gnosis.blockscout.com/address/0x0B98057eA310F4d31F2a452B414647007d1645d9)
  - [Gnosis Beacon Chain deposit UI](https://deposit.gnosischain.com/)
- Chiado testnet
  - Deposit address: [0xb97036A26259B7147018913bD58a774cf91acf25](https://gnosis-chiado.blockscout.com/address/0xb97036A26259B7147018913bD58a774cf91acf25)
  - [Gnosis Beacon Chain deposit UI](https://deposit.gnosischain.com/)

## Canonical Builder Deposit Contract

The deposit addresses above are for validators. Send a deposit created with the `builder` command only to the builder deposit contract of [EIP-8282](https://eips.ethereum.org/EIPS/eip-8282), and never to a validator deposit contract: the ETH would be lost. See [where to send the deposit](https://deposit-cli.ethstaker.cc/builder.html#where-to-send-the-deposit).

- Ethereum mainnet
  - Builder deposit address: [0x0000bFF46984e3725691FA540a8C7589300D8282](https://etherscan.io/address/0x0000bFF46984e3725691FA540a8C7589300D8282)
- Ethereum Hoodi testnet
  - Builder deposit address: [0x0000bFF46984e3725691FA540a8C7589300D8282](https://hoodi.etherscan.io/address/0x0000bFF46984e3725691FA540a8C7589300D8282)

## Canonical PQ Deposit Contract and Staker Console

Ethstaker will confirm the canonical Ethereum Post-Quantum deposit contract addresses, once they have been determined.

- Ethereum mainnet
  - [Staker Console](https://console.ethstaker.org)
- Ethereum Hoodi testnet
  - [Staker Console](https://hoodi.console.ethstaker.org)

## PQ pre-registration Contract and Staker Console

Ethstaker will confirm the canonical Ethereum Post-Quantum pre-registration contract addresses once they are final. They are to be used before the Izar hardfork, with an expected cutoff ~4 days before Izar.

The addresses below are **tentative-final, pending audits**. They are the ones in [EIP-8483](https://eips.ethereum.org/EIPS/eip-8483), for the contracts in [sys-asm](https://github.com/ethereum/sys-asm/tree/6eedcea154707b6e8405cd4eb0863e3fe9f7f1ba). New, final addresses are expected once the audits are complete, so check here again before you pre-register.

Before you send a pre-registration, check that the contract is [deployed](https://deposit-cli.ethstaker.cc/pq_registration.html) on your network. A transaction to an address without code succeeds, but registers nothing.

Pre-registering on the wrong address will cause your validator to be exited at the Izar hardfork.

- All networks
  - Validator pre-registration address: [0x8b60B223EedAaffD3d87794C0233a8cB540a8483](https://etherscan.io/address/0x8b60B223EedAaffD3d87794C0233a8cB540a8483)
  - Builder pre-registration address: [0xfdA7E1f25B9142e1E4E3e2B01cF8Be40620b8483](https://etherscan.io/address/0xfdA7E1f25B9142e1E4E3e2B01cF8Be40620b8483)
  - leanXMSS verifier address: [0xF6CC809047689a1aDf3cee4F53D6F1aA980c8483](https://etherscan.io/address/0xF6CC809047689a1aDf3cee4F53D6F1aA980c8483)
- Ethereum mainnet
  - [Staker Console](https://console.ethstaker.org)
- Ethereum Hoodi testnet
  - [Staker Console](https://hoodi.console.ethstaker.org)
