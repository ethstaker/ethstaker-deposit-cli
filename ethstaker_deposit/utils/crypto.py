from typing import Any

from Crypto.Hash import (  # noqa: S413
    SHA256 as _sha256,
    SHA512 as _sha512,
    keccak as _keccak,
)
from Crypto.Protocol.KDF import (
    scrypt as _scrypt,
    HKDF as _HKDF,
    PBKDF2 as _PBKDF2,
)
from Crypto.Cipher import (  # noqa: S413
    AES as _AES
)


SCRYPT_MIN_COST = 2**20  # 128 MiB of memory
SCRYPT_MAX_COST = 2**24  # 8x the default 2**18 * 8 * 1; at most 2 GiB of memory
PBKDF2_MIN_COUNT = 2**18
PBKDF2_MAX_COUNT = 2**22  # 16x the default 2**18, a few seconds


def SHA256(x: bytes) -> bytes:
    return _sha256.new(x).digest()


def keccak256(x: bytes) -> bytes:
    return _keccak.new(digest_bits=256, data=x).digest()


def scrypt(*, password: str, salt: str, n: int, r: int, p: int, dklen: int) -> bytes:
    if n * r * p < SCRYPT_MIN_COST:
        raise ValueError("The Scrypt parameters chosen are not secure.")
    if n * r * p > SCRYPT_MAX_COST:
        raise ValueError("The Scrypt parameters chosen are too expensive.")
    if n.bit_length() > 128 * r // 8:
        raise ValueError(f"The given `n` should be less than `2**(128 * r / 8)`.\tGot `n={n}`, r={r}")
    res = _scrypt(password=password, salt=salt, key_len=dklen, N=n, r=r, p=p)
    return res if isinstance(res, bytes) else res[0]  # PyCryptodome can return Tuple[bytes]


def PBKDF2(*, password: bytes, salt: bytes, dklen: int, c: int, prf: str) -> bytes:
    if 'sha' not in prf:
        raise ValueError(f"String 'sha' is not in `prf`({prf})")
    if 'sha256' in prf and c < PBKDF2_MIN_COUNT:
        '''
        Verify the number of rounds of SHA256-PBKDF2. SHA512 not checked as use in BIP39
        does not require, and therefore doesn't use, safe parameters (c=2048).

        Ref: https://github.com/bitcoin/bips/blob/master/bip-0039.mediawiki#from-mnemonic-to-seed
        '''
        raise ValueError("The PBKDF2 parameters chosen are not secure.")
    if c > PBKDF2_MAX_COUNT:
        raise ValueError("The PBKDF2 parameters chosen are too expensive.")
    _hash = _sha256 if 'sha256' in prf else _sha512
    res = _PBKDF2(password=password, salt=salt, dkLen=dklen, count=c, hmac_hash_module=_hash)
    return res if isinstance(res, bytes) else res[0]  # PyCryptodome can return Tuple[bytes]


def HKDF(*, salt: bytes, IKM: bytes, L: int, info: bytes = b'') -> bytes:
    res = _HKDF(master=IKM, key_len=L, salt=salt, hashmod=_sha256, context=info)
    return res if isinstance(res, bytes) else res[0]  # PyCryptodome can return Tuple[bytes]


def AES_CTR(*, key: bytes, iv: bytes) -> Any:
    if len(key) not in (16, 32):
        raise ValueError(f"The key length should be 16 or 32. Got {len(key)}.")
    return _AES.new(key=key, mode=_AES.MODE_CTR, initial_value=iv, nonce=b'')
