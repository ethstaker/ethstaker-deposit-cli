from copy import deepcopy
from typing import Any

# Based on EIP-2335 JSON Schema on https://eips.ethereum.org/EIPS/eip-2335#json-schema
KEYSTORE_JSON_SCHEMA: dict[str, Any] = {
  "$ref": "#/definitions/Keystore",
  "definitions": {
    "Keystore": {
      "type": "object",
      "properties": {
        "crypto": {
          "type": "object",
          "properties": {
            "kdf": {
              "type": "object",
              "required": ["function", "params", "message"],
              "properties": {
                "function": {
                  "enum": ["pbkdf2", "scrypt"]
                },
                "params": {
                  "type": "object"
                },
                "message": {
                  "const": ""
                }
              },
              "allOf": [
                {
                  "if": {
                    "properties": {"function": {"const": "pbkdf2"}},
                    "required": ["function"]
                  },
                  "then": {
                    "properties": {
                      "params": {
                        "type": "object",
                        "properties": {
                          "dklen": {"const": 32},
                          "c": {"type": "integer", "minimum": 1},
                          "prf": {"const": "hmac-sha256"},
                          "salt": {
                            "type": "string",
                            "pattern": "^[0-9a-fA-F]{2,}$"
                          }
                        },
                        "required": ["dklen", "c", "prf", "salt"],
                        "additionalProperties": False
                      }
                    },
                    "required": ["params"]
                  }
                },
                {
                  "if": {
                    "properties": {"function": {"const": "scrypt"}},
                    "required": ["function"]
                  },
                  "then": {
                    "properties": {
                      "params": {
                        "type": "object",
                        "properties": {
                          "dklen": {"const": 32},
                          "n": {"type": "integer", "minimum": 1},
                          "p": {"type": "integer", "minimum": 1},
                          "r": {"type": "integer", "minimum": 1},
                          "salt": {
                            "type": "string",
                            "pattern": "^[0-9a-fA-F]{2,}$"
                          }
                        },
                        "required": ["dklen", "n", "p", "r", "salt"],
                        "additionalProperties": False
                      }
                    },
                    "required": ["params"]
                  }
                }
              ],
              "additionalProperties": False
            },
            "checksum": {
              "type": "object",
              "required": ["function", "params", "message"],
              "properties": {
                "function": {
                  "const": "sha256"
                },
                "params": {
                  "type": "object",
                  "additionalProperties": False
                },
                "message": {
                  "type": "string",
                  "pattern": "^[0-9a-fA-F]{64}$",
                  "description": "64-character lowercase hex string (SHA-256 digest)"
                }
              },
              "additionalProperties": False
            },
            "cipher": {
              "type": "object",
              "required": ["function", "params", "message"],
              "properties": {
                "function": {
                  "const": "aes-128-ctr"
                },
                "params": {
                  "type": "object",
                  "properties": {
                    "iv": {
                      "type": "string",
                      "pattern": "^[0-9a-fA-F]{32}$",
                      "description": "32-character lowercase hex string (16-byte IV)"
                    }
                  },
                  "required": ["iv"],
                  "additionalProperties": False
                },
                "message": {
                  "type": "string",
                  "pattern": "^[0-9a-fA-F]{64}$",
                  "description": "64-character lowercase hex string (encrypted data fragment)"
                }
              },
              "additionalProperties": False
            }
          },
          "required": ["kdf", "checksum", "cipher"],
          "additionalProperties": False
        },
        "description": {
          "type": "string"
        },
        "pubkey": {
          "type": "string",
          "pattern": "^[0-9a-fA-F]{96}$",
          "description": "96-character lowercase hex string (48-byte BLS public key)"
        },
        "path": {
          "type": "string",
          "pattern": "^(m/[0-9]+(/[0-9]+)+(/[0-9]+)?)?$",
          "description": "Empty when not known (EIP-2335), or BIP-32 style derivation path:"
                         " m/purpose/coin_type/account/change/index (indices"
                         " are non-negative integers; supports Ethereum test vectors with coin type 60 and others)"
        },
        "uuid": {
          "type": "string",
          "format": "uuid",
          "description": "UUID v4 in canonical hyphenated format"
        },
        "version": {
          "const": 4
        }
      },
      "required": ["crypto", "path", "pubkey", "uuid", "version"],
      "title": "EIP-2335 Strict Keystore Schema (v4)"
    }
  }
}


# ERC-8519: EIP-2335 with a 64-byte decryption key, AES-256, version 5, `scheme`, `chain_id`, `role`,
# for validators only, `vrf_root`, and for devnets the log lifetimes of pruned trees. LeanXmssKeystore.from_json also
# compares `path` with `chain_id` and `role`
# https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8519.md#json-schema
LEANXMSS_KEYSTORE_JSON_SCHEMA = deepcopy(KEYSTORE_JSON_SCHEMA)
_leanxmss = LEANXMSS_KEYSTORE_JSON_SCHEMA["definitions"]["Keystore"]
for _kdf in _leanxmss["properties"]["crypto"]["properties"]["kdf"]["allOf"]:
    _kdf["then"]["properties"]["params"]["properties"]["dklen"] = {"const": 64}
_leanxmss["properties"]["crypto"]["properties"]["cipher"]["properties"]["function"] = {"const": "aes-256-ctr"}
_leanxmss["properties"]["scheme"] = {"enum": ["leanxmss"]}
_leanxmss["properties"]["pubkey"] = {"type": "string", "pattern": "^[0-9a-f]{80}$"}
_leanxmss["properties"]["chain_id"] = {"type": "integer", "minimum": 1, "maximum": 2**31 - 1}
_leanxmss["properties"]["role"] = {"type": "integer", "enum": [0, 1]}
_leanxmss["properties"]["vrf_root"] = {"type": "string", "pattern": "^[0-9a-f]{80}$", "maxLength": 80}
for _field in ("xmss_log_lifetime", "vrf_log_lifetime"):
    _leanxmss["properties"][_field] = {"type": "integer", "minimum": 0, "maximum": 32}
_leanxmss["properties"]["path"] = {"type": "string", "pattern": "^(m/5326/3600(/[0-9]+){4})?$"}
_leanxmss["properties"]["version"] = {"const": 5}
_leanxmss["required"] = ["crypto", "scheme", "chain_id", "role", "pubkey", "path", "uuid", "version"]
_leanxmss["if"] = {"properties": {"role": {"const": 0}}}
_leanxmss["then"] = {"required": ["vrf_root"]}
_leanxmss["else"] = {"properties": {"vrf_root": False, "vrf_log_lifetime": False}}
_leanxmss["title"] = "ERC-8519 Keystore Schema (v5)"
