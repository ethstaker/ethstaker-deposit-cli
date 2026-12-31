from dataclasses import (
    asdict,
    dataclass,
    fields,
    field as dataclass_field
)
import json
import os
from jsonschema import ValidationError as JSValidationError, validate as js_validate

from py_ecc.bls import G2ProofOfPossession as bls
from secrets import randbits
from string import hexdigits
from decimal import Context, Decimal
from typing import Any, ClassVar, Self
from unicodedata import normalize
from uuid import uuid4

from ethstaker_deposit.key_handling.key_derivation.path import path_to_nodes
from ethstaker_deposit.key_handling.key_derivation.pq_tree import HARDENED_OFFSET, leanxmss_key
from ethstaker_deposit.utils.crypto import (
    AES_CTR,
    PBKDF2,
    scrypt,
    SHA256,
)
from ethstaker_deposit.utils.constants import (
    UNICODE_CONTROL_CHARS,
)
from ethstaker_deposit.utils.file_handling import (
    open_sensitive,
)
from ethstaker_deposit.schema.keystore import KEYSTORE_JSON_SCHEMA, LEANXMSS_KEYSTORE_JSON_SCHEMA


def encode_bytes(obj: str | dict[str, Any]) -> bytes | str | dict[str, Any]:
    """
    Recursively encodes objects that contain hexstrings into objects that contain bytes.
    """
    if isinstance(obj, str) and all(c in hexdigits for c in obj):
        return bytes.fromhex(obj)
    elif isinstance(obj, dict):
        for key, value in obj.items():
            obj[key] = encode_bytes(value)
    return obj


@dataclass
class BytesDataclass:
    """
    BytesDataClasses are DataClass objects that automatically encode hexstrings into bytes,
    and have an `as_json` function that encodes bytes back into hexstrings.
    """
    def __post_init__(self) -> None:
        for field in fields(self):
            if field.type in (bytes, dict[str, Any]):
                # Convert hexstring to bytes
                self.__setattr__(field.name, encode_bytes(self.__getattribute__(field.name)))

    def as_json(self) -> str:
        # None: the vrf_root of a builder's ERC-8519 keystore, which must not have that field
        return json.dumps({key: value for key, value in asdict(self).items() if value is not None},
                          default=lambda x: x.hex())


@dataclass
class KeystoreModule(BytesDataclass):
    function: str = ''
    params: dict[str, Any] = dataclass_field(default_factory=dict)
    message: bytes = b''


@dataclass
class KeystoreCrypto(BytesDataclass):
    kdf: KeystoreModule = dataclass_field(default_factory=KeystoreModule)
    checksum: KeystoreModule = dataclass_field(default_factory=KeystoreModule)
    cipher: KeystoreModule = dataclass_field(default_factory=KeystoreModule)

    @classmethod
    def from_json(cls, json_dict: dict[Any, Any]) -> Self:
        kdf = KeystoreModule(**json_dict['kdf'])
        # JSON Schema counts 262144.0 as an integer, which the KDFs do not take
        kdf.params = {key: int(value) if isinstance(value, float) else value for key, value in kdf.params.items()}
        checksum = KeystoreModule(**json_dict['checksum'])
        cipher = KeystoreModule(**json_dict['cipher'])
        return cls(kdf=kdf, checksum=checksum, cipher=cipher)


def _exact_number(text: str) -> float | str:
    """
    A `parse_float` for json.load that does not round 31.9999999999999999 to 32.0, which JSON Schema counts as an
    integer: a number that is no float exactly stays text, which the schema refuses.
    """
    number = float(text)
    return number if number == Decimal(text, Context(traps=[])) else text  # no traps: 1e-99999999999999999999


@dataclass
class Keystore(BytesDataclass):
    """
    Implement an EIP 2335-compliant keystore. A keystore is a JSON file that
    stores an encrypted version of a private key under a user-supplied password.

    Ref: https://github.com/ethereum/EIPs/blob/master/EIPS/eip-2335.md
    """
    SCHEMA: ClassVar[dict[str, Any]] = KEYSTORE_JSON_SCHEMA
    CHECKSUM_ERROR: ClassVar[str] = "Checksum message error"

    crypto: KeystoreCrypto = dataclass_field(default_factory=KeystoreCrypto)
    description: str = ''
    pubkey: str = ''
    path: str = ''
    uuid: str = ''
    version: int = 4

    def kdf(self, **kwargs: Any) -> bytes:
        return scrypt(**kwargs) if 'scrypt' in self.crypto.kdf.function else PBKDF2(**kwargs)

    def save(self, filefolder: str) -> None:
        """
        Save self as a JSON keystore.
        """
        with open_sensitive(filefolder) as f:
            f.write(self.as_json())

    @classmethod
    def from_json(cls, json_dict: dict[Any, Any]) -> Self:
        js_validate(instance=json_dict, schema=cls.SCHEMA)
        kwargs = {f.name: json_dict[f.name] for f in fields(cls) if f.name in json_dict}
        return cls(**{**kwargs, 'crypto': KeystoreCrypto.from_json(json_dict['crypto'])})

    @classmethod
    def from_file(cls, path: str) -> Self:
        with open(path, encoding='utf-8') as f:
            return cls.from_json(json.load(f, parse_float=_exact_number))

    def _pubkey(self, secret: bytes) -> str:
        return bls.SkToPk(int.from_bytes(secret, 'big')).hex()

    def _checksum(self, checksum_key: bytes) -> bytes:
        return SHA256(checksum_key + self.crypto.cipher.message)

    @staticmethod
    def _process_password(password: str) -> bytes:
        """
        Encode password as NFKD UTF-8 as per:
        https://github.com/ethereum/EIPs/blob/master/EIPS/eip-2335.md#password-requirements
        """
        password = normalize('NFKD', password)
        password = ''.join(c for c in password if ord(c) not in UNICODE_CONTROL_CHARS)
        return password.encode('UTF-8')

    def _get_decryption_key(self, password: str, kdf_salt: bytes | None = None,
                decryption_key: bytes | None = None) -> bytes:
        """
        Return decryption key, if salt same and cached decryption key is provided returns cached.
        """
        if 'salt' not in self.crypto.kdf.params:
            self.crypto.kdf.params['salt'] = kdf_salt if kdf_salt is not None else randbits(256).to_bytes(32, 'big')
        if decryption_key is None or self.crypto.kdf.params['salt'] != kdf_salt:
            decryption_key = self.kdf(
                password=self._process_password(password),
                **self.crypto.kdf.params
            )
        return decryption_key

    @classmethod
    def encrypt(cls, *, secret: bytes, password: str, path: str = '',
                kdf_salt: bytes | None = None,
                aes_iv: bytes | None = None,
                decryption_key: bytes | None = None,
                pubkey: str | None = None,
                description: str = '',
                **fields: Any) -> Self:
        """
        Encrypt a secret as an EIP 2335 Keystore (or ERC-8519, for LeanXmssKeystore).
        `pubkey` defaults to the public key of `secret`. `fields` are other fields of the keystore: `chain_id`, `role`
        and `vrf_root` of a LeanXmssKeystore.
        """
        keystore = cls(**fields)
        keystore.uuid = str(uuid4())
        decryption_key = keystore._get_decryption_key(password, kdf_salt=kdf_salt, decryption_key=decryption_key)
        keystore.crypto.cipher.params['iv'] = aes_iv if aes_iv is not None else randbits(128).to_bytes(16, 'big')
        # First half of the decryption key is the AES key, second half the checksum key (EIP-2335, ERC-8519)
        half = len(decryption_key) // 2
        cipher = AES_CTR(key=decryption_key[:half], **keystore.crypto.cipher.params)
        keystore.crypto.cipher.message = cipher.encrypt(secret)
        keystore.pubkey = pubkey if pubkey is not None else keystore._pubkey(secret)  # before the checksum (ERC-8519)
        keystore.crypto.checksum.message = keystore._checksum(decryption_key[half:])
        keystore.path = path
        keystore.description = description
        return keystore

    def decrypt(self, password: str, kdf_salt: bytes | None = None,
                decryption_key: bytes | None = None) -> bytes:
        """
        Retrieve the secret from the self keystore by decrypting it with `password`
        """
        if (kdf_salt is None) != (decryption_key is None):
            raise ValueError("kdf_salt and decryption_key must either both be set or both be None")
        if kdf_salt is not None and len(kdf_salt) != 32:
            raise ValueError("kdf_salt must be 32 bytes")
        dklen = self.crypto.kdf.params['dklen']
        if decryption_key is not None and len(decryption_key) != dklen:
            raise ValueError(f"decryption_key must be {dklen} bytes")
        if 'salt' not in self.crypto.kdf.params:
            raise ValueError("Missing kdf salt on decryption")
        decryption_key = self._get_decryption_key(password, kdf_salt=kdf_salt, decryption_key=decryption_key)

        half = len(decryption_key) // 2
        if self._checksum(decryption_key[half:]) != self.crypto.checksum.message:
            raise ValueError(self.CHECKSUM_ERROR)

        cipher = AES_CTR(key=decryption_key[:half], **self.crypto.cipher.params)
        return cipher.decrypt(self.crypto.cipher.message)


def _pbkdf2_crypto(dklen: int, cipher: str) -> KeystoreCrypto:
    return KeystoreCrypto(
        kdf=KeystoreModule(function='pbkdf2', params={'c': 2**18, 'dklen': dklen, 'prf': 'hmac-sha256'}),
        checksum=KeystoreModule(function='sha256'),
        cipher=KeystoreModule(function=cipher),
    )


def _scrypt_crypto(dklen: int, cipher: str) -> KeystoreCrypto:
    return KeystoreCrypto(
        kdf=KeystoreModule(function='scrypt', params={'dklen': dklen, 'n': 2**18, 'r': 8, 'p': 1}),
        checksum=KeystoreModule(function='sha256'),
        cipher=KeystoreModule(function=cipher),
    )


@dataclass
class Pbkdf2Keystore(Keystore):
    crypto: KeystoreCrypto = dataclass_field(default_factory=lambda: _pbkdf2_crypto(32, 'aes-128-ctr'))


@dataclass
class ScryptKeystore(Keystore):
    crypto: KeystoreCrypto = dataclass_field(default_factory=lambda: _scrypt_crypto(32, 'aes-128-ctr'))


@dataclass
class LeanXmssKeystore(Keystore):
    """
    Implement an ERC-8519 keystore: EIP 2335 with a 64-byte decryption key, AES-256 and version 5,
    encrypting an ERC-8517 account seed. Its checksum also covers `pubkey`, `vrf_root`, `chain_id`, `role` and
    the log lifetimes, so that they cannot be changed without the password: decrypt verifies them with the password, and
    never rebuilds the leanXMSS key or the VRF tree. `path` is not covered.

    Ref: https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8519.md
    """
    SCHEMA: ClassVar[dict[str, Any]] = LEANXMSS_KEYSTORE_JSON_SCHEMA
    CHECKSUM_ERROR: ClassVar[str] = "Wrong password, or the keystore was modified"

    version: int = 5
    scheme: str = 'leanxmss'
    chain_id: int = 0
    role: int = 0  # 0 for a validator, 1 for a builder
    vrf_root: str | None = None  # of a validator
    # b of a tree pruned to leaves 0 to 2**b - 1, for devnets only. None: 32, the full tree
    xmss_log_lifetime: int | None = None
    vrf_log_lifetime: int | None = None  # of a validator

    @classmethod
    def from_json(cls, json_dict: dict[Any, Any]) -> Self:
        keystore = super().from_json(json_dict)
        # JSON Schema counts 1.0 as an integer
        for name in ('chain_id', 'role', 'xmss_log_lifetime', 'vrf_log_lifetime'):
            if (value := getattr(keystore, name)) is not None:
                setattr(keystore, name, int(value))
        if keystore.path:
            _, _, chain_id, role, account, generation = path_to_nodes(keystore.path)
            if (chain_id, role) != (keystore.chain_id, keystore.role) or max(account, generation) >= HARDENED_OFFSET:
                raise JSValidationError(f'{keystore.path!r} is not an ERC-8517 path of chain_id {keystore.chain_id} '
                                        f'and role {keystore.role}')
        return keystore

    def _pubkey(self, secret: bytes) -> str:
        return leanxmss_key(secret)[0].hex()  # hours: callers that already know the pubkey pass it to encrypt

    @staticmethod
    def cache_path(keystore_path: str) -> str:
        """
        Path of the XMSS cache file written next to the keystore at `keystore_path`.
        """
        return os.path.splitext(keystore_path)[0] + '.xmsscache'

    @staticmethod
    def vrf_cache_path(keystore_path: str) -> str:
        """
        Path of the VRF cache file written next to a validator's keystore at `keystore_path`.
        """
        return os.path.splitext(keystore_path)[0] + '.vrfcache'

    def _checksum(self, checksum_key: bytes) -> bytes:
        numbers = [self.chain_id, self.role, 32 if self.xmss_log_lifetime is None else self.xmss_log_lifetime]
        if self.vrf_root is not None:
            numbers.append(32 if self.vrf_log_lifetime is None else self.vrf_log_lifetime)
        return SHA256(checksum_key + self.crypto.cipher.params['iv'] + self.crypto.cipher.message
                      + bytes.fromhex(self.pubkey) + bytes.fromhex(self.vrf_root or '')
                      + b''.join(number.to_bytes(4, 'big') for number in numbers))


@dataclass
class LeanXmssPbkdf2Keystore(LeanXmssKeystore):
    crypto: KeystoreCrypto = dataclass_field(default_factory=lambda: _pbkdf2_crypto(64, 'aes-256-ctr'))


@dataclass
class LeanXmssScryptKeystore(LeanXmssKeystore):
    crypto: KeystoreCrypto = dataclass_field(default_factory=lambda: _scrypt_crypto(64, 'aes-256-ctr'))
