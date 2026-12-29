import hashlib

import pytest

from ethstaker_deposit.utils.crypto import (
    scrypt,
    PBKDF2,
    AES_CTR,
    keccak256,
)


@pytest.mark.parametrize(
    'n, r, valid',
    [
        (int(2**(128 * 1 / 8)) * 2, 8, True),
        (int(2**(128 * 1 / 8)) * 1, 8, False),  # Unsafe Parameters
        (int(2**(128 * 1 / 8)) * 1, 1, False),  # Invalid n
        (2**22, 8, False),  # Too expensive
    ]
)
def test_scrypt_invalid_params(n, r, valid):
    if valid:
        scrypt(
            password="MyPasswordIs",
            salt="mysalt",
            n=n,
            r=r,
            p=1,
            dklen=32,
        )
    else:
        with pytest.raises(ValueError):
            scrypt(
                password="MyPasswordIs",
                salt="mysalt",
                n=n,
                r=r,
                p=1,
                dklen=32,
            )


@pytest.mark.parametrize('n, r, p', [
    (2**14, 64, 1),
    (2**10, 1024, 1),
    (2**15, 1, 32),  # the largest n for r = 1
])
def test_scrypt_accepts_every_valid_n(n: int, r: int, p: int) -> None:
    assert scrypt(password=b'password', salt=b'salt', n=n, r=r, p=p, dklen=32) == hashlib.scrypt(
        b'password', salt=b'salt', n=n, r=r, p=p, dklen=32, maxmem=2**29)


@pytest.mark.parametrize(
    'prf, valid',
    [
        ("sha512", True),
        ("512", False),
    ]
)
def test_PBKDF2_invalid_prf(prf, valid):
    if valid:
        PBKDF2(
            password="MyPasswordIs",
            salt="mysalt",
            dklen=64,
            c=2048,
            prf=prf
        )
    else:
        with pytest.raises(ValueError):
            PBKDF2(
                password="MyPasswordIs",
                salt="mysalt",
                dklen=64,
                c=2048,
                prf=prf,
            )


@pytest.mark.parametrize(
    'count, prf, valid',
    [
        (2**18, "sha256", True),
        (2**17, "sha256", False),
        (2**11, "sha512", True),
        (2**22 + 1, "sha256", False),
        (2**22 + 1, "sha512", False),
    ]
)
def test_PBKDF2_invalid_count(count, prf, valid):
    if valid:
        PBKDF2(
            password="MyPasswordIs",
            salt="mysalt",
            dklen=64,
            c=count,
            prf=prf
        )
    else:
        with pytest.raises(ValueError):
            PBKDF2(
                password="MyPasswordIs",
                salt="mysalt",
                dklen=64,
                c=count,
                prf=prf,
            )


@pytest.mark.parametrize(
    'key, iv, valid',
    [
        (b'\x12' * 16, bytes.fromhex("edc2606468f9660ad222690db8836a9d"), True),
        (b'\x12' * 15, bytes.fromhex("edc2606468f9660ad222690db8836a9d"), False),
        (b'\x12' * 32, bytes.fromhex("edc2606468f9660ad222690db8836a9d"), True),
        (b'\x12' * 24, bytes.fromhex("edc2606468f9660ad222690db8836a9d"), False),
    ]
)
def test_AES_CTR(key, iv, valid):
    if valid:
        AES_CTR(key=key, iv=iv)
    else:
        with pytest.raises(ValueError):
            AES_CTR(key=key, iv=iv)


def test_keccak256_vectors() -> None:
    # Empty string Keccak-256 (not NIST SHA3-256)
    assert keccak256(b'').hex() == 'c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470'
    # A 44-byte input: EIP-8483's proof-of-possession domain up to hegota-devnet-1
    assert keccak256(b'leanXMSS registration proof of possession v1').hex() == (
        '2fe199f0484c92004a7143682fc0a7d76126031eb8591245f6db46fed8589497'
    )
