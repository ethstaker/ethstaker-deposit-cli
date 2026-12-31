# leanXMSS Leaf Reuse

A leanXMSS key is made of `2^32` one-time keys, called leaves, and each leaf is meant to sign one message. This page explains what happens when a leaf signs more than one, and why each key has a [signing protection file](signing_protection_file.md) that you must carry to your validator client or signer as described in [the only safeguard](signing_protection_file.md#the-only-safeguard).

## In short

- **Never sign twice at one leaf.** It is not supported, whatever the message.
- **Two different messages at one leaf let others forge signatures at that leaf**, on messages of their choosing that you never signed. The rest of the key is not exposed: the account seed and the other leaves stay secret. A forgery costs about `2^72` hashes, beyond one person's means but within reach of a state or of anyone who builds Keccak hardware, and less for a quantum computer.
- **Three or more different messages at one leaf make forging cheap**: a month on one computer for three, hours for four.
- **Each further leaf reused this way makes forging cheaper**, because the forger picks the leaf that is easiest to forge at.
- **What a forgery can do depends on the message the forger picks.** Two signatures at one leaf are not slashable in themselves. A forger who picks a message that conflicts with one you signed, as the slashing rules define a conflict, could get a validator slashed.

## How a forgery works

Each leaf's one-time key has 80 hash chains of 4 positions, numbered `0` to `3`. To sign, the signer hashes the message, a randomizer, the key's public parameter and the leaf index into 80 digits from `0` to `3`, and tries randomizers until the digits add up to `160`. It then reveals, on each chain, the value at the position its digit gives. A verifier hashes each revealed value to the end of its chain and checks that it arrives at the leaf's public key.

Anyone who has seen a chain's value at one position can compute every position above it, but none below it.

- **After one signature**, a forger needs digits that add up to `160` and are each at least the signer's: only the signer's own digits do that. Forging means finding another message that hashes to exactly those digits, about `2^160` hashes, which is out of reach.
- **After two signatures with different messages**, the forger knows each chain from the lower of the two positions up. They fix the message they want signed and try randomizers, which verification accepts at any value, until the digits add up to `160` and each is at least that lower position. Each try costs one Keccak permutation.
- **Each further signature** lowers those positions again, and the number of digit patterns that forge grows quickly.

## How much work

The work is the number of tries until one forges. It depends on the digits the signatures happened to have, so it is given for many random sets of signatures at one leaf: for each, the digits were drawn at random among those that add up to `160`, as signing draws them, and the forging digit patterns were counted exactly. The parameters are those of leanXMSS in eth-xmss-vrf 0.2.0: 80 chains of 4 positions, digits that add up to `160`, 20-byte hashes.

| Different messages at one leaf | Median work | 10% to 90% of leaves | Least of 400 |
|---|---|---|---|
| 1 | about `2^160` | | |
| 2 | `2^72` | `2^67` to `2^77` | `2^62` |
| 3 | `2^49` | `2^45` to `2^53` | `2^40` |
| 4 | `2^38` | `2^35` to `2^42` | `2^31` |

When several leaves have each signed two different messages, the forger picks the cheapest. From 4,000 random leaves:

| Leaves reused once | Median work at the cheapest | 10% to 90% |
|---|---|---|
| 1 | `2^72` | `2^67` to `2^78` |
| 10 | `2^66` | `2^63` to `2^69` |
| 100 | `2^63` | `2^61` to `2^65` |

The times below are rough. A CPU core computes about `10^7` Keccak permutations a second. The GPU rate, `10^10` a second, is an assumption, not a measurement.

- **2 messages**, `2^72` tries: about 15 million years on one CPU core, about two months on 100,000 GPUs. The Bitcoin network computes about `7 * 10^20` hashes a second, of another hash function but the same kind of work: at that rate, seconds. A tenth of such leaves take about 30 times less work than the median.
- **3 messages**, `2^49` tries: about 40 days on one 16-thread computer, under a day on one GPU.
- **4 messages**, `2^38` tries: about 8 hours on one CPU core, under a minute on one GPU.

These are classical computers. Finding a randomizer that forges is a search, which a quantum computer speeds up to roughly the square root of the number of tries, by Grover's algorithm: about `2^36` steps for one leaf reused once. A leaf reused even once gives up much of the protection against quantum computers that leanXMSS keys exist to provide.

## Networks that share a chain ID

leanXMSS keys are derived for one chain ID, so the same mnemonic gives different keys on mainnet and on Hoodi. **Networks with the same chain ID get the same keys**: a shadow fork usually keeps the chain ID of the network it was forked from, and some devnets reuse the chain ID of another network. A validator or builder that runs on both signs different messages at the same leaves, and others can then forge its signatures on either network. Neither validator client knows what the other has signed, so nothing stops this.

- Use a different mnemonic for a shadow fork, or for any devnet whose chain ID another network uses.
- Never load the leanXMSS keystores of a mainnet or testnet validator or builder on a shadow fork of that network.

## What to do

- Never let a leaf sign twice: follow [the only safeguard](signing_protection_file.md#the-only-safeguard) for every key.
- If a key has signed two different messages at any leaf, treat it as weakened and replace it: a forgery is within reach of large classical attackers, and well within reach of a quantum computer.
- If a leaf has signed three or more different messages, or several leaves have been reused, treat the key as compromised and replace it at once.
