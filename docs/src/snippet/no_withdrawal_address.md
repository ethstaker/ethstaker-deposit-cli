<div class="warning">

**Urgent: does your Ethereum validator have no withdrawal address (`0x00` withdrawal credentials)? Set one before the Izar upgrade.**

- **Set a withdrawal address now**: create the change with [generate-bls-to-execution-change](generate_bls_to_execution_change.md), then [broadcast it](bls_to_execution_change_file.md#broadcasting). This is no longer possible after Izar. To keep validating, also [register a post-quantum key](pq_registration.md) once the withdrawal address is set.
- **After Izar, validators without a withdrawal address are in limbo**: they are exited, and their ETH is locked. Ethereum's developers have not agreed on whether to rescue this ETH later or to burn it.
- **Do not send any ETH to such a validator**, neither to create one nor to top one up. From the Heze upgrade on, which comes before Izar, a deposit for a new one is lost: no validator is created, and nothing is refunded.
- **Do not use `v1.3.0` or older to make keys without a withdrawal address.** Newer versions always ask for one.

</div>
