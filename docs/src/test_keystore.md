# test-keystore

{{#include ./snippet/warning_message.md}}

## Description
Will verify access to the provided keystore file by attempting to decrypt it with the provided keystore password.

Both BLS keystores and [leanXMSS keystores](leanxmss_keystores.md) are supported. The checksum of a leanXMSS keystore also covers its public key, VRF root, chain id, role and log lifetimes, so a change to one of them gives the same error as a wrong password. The `.xmsscache` and `.vrfcache` files next to a leanXMSS keystore are not checked.


## Optional Arguments

- **`--keystore`**: The keystore file you wish to verify.

- **`--keystore_password`**: The password used to attempt decryption of the provided keystore file. Note: It is not your mnemonic password. <span class="warning"></span>


## Example Usage

```sh
./deposit test-keystore --keystore /path/to/keystore.json
```
