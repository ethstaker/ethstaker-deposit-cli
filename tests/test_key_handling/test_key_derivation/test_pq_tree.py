import hashlib
import os
from types import SimpleNamespace

import eth_xmss_vrf
import pytest
from Crypto.Hash import keccak  # noqa: S413

from ethstaker_deposit.key_handling.key_derivation.path import (
    mnemonic_and_path_to_pq_seed,
    path_to_nodes,
)
from ethstaker_deposit.key_handling.key_derivation.pq_tree import (
    LEANXMSS_NODE_SIZE as N,
    derive_child_node,
    derive_master_node,
    derive_vrf_seed,
    derive_xmss_seed,
    leanxmss_key_from_cache,
    leanxmss_key,
    pruned_b,
    tree_cache_from_library,
    tree_cache_to_library,
    vrf_root,
)
from ethstaker_deposit.utils.cpu import lower_priority

# ERC-8517 test vectors
MNEMONIC = 'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about'
PASSPHRASE = 'TREZOR'


@pytest.mark.parametrize('path, account_seed', [
    ('m/5326/3600/1/0/0', '78897286a417216b2c8fed7023496767bff03e25ce194c3c8123ab1a93feaed1'),
    ('m/5326/3600/1/0/1', '6f2f82f43e691d722ec3b2c3c6acd4e27e171089c32147e5b9287d18be9c34c1'),
    ('m/5326/3600/1/1/0', 'c7e588290de2bacb01c12a2fdab2e5cb7d92d3eaa0ca7dd4964cc5dadc0004c6'),
    ('m/5326/3600/560048/0/0', '0c605f1757ec93579bd21b36fc405485831805b12c83f7192a6d8e2e2288f029'),
])
def test_mnemonic_and_path_to_pq_seed(path: str, account_seed: str) -> None:
    assert mnemonic_and_path_to_pq_seed(mnemonic=MNEMONIC, path=path, password=PASSPHRASE).hex() == account_seed


@pytest.mark.parametrize('seed, master_key, master_chain_code, path, account_seed', [
    (
        'c55257c360c07c72029aebc1b53c05ed0362ada38ead3e3e9efa3708e53495531f09a6987599d18264c1e1c92f2cf141630c7a3c4ab7c81b2f001698e7463b04',  # noqa: E501
        '677bd6e9a2326115c3ab6bba3b781135e055220703b4049b3a68f3b44e3bc6ce',
        '608452b43eb5cffb4c40cad053235bd7daae1dcab03c53ccdfea69a7e92982ce',
        'm/5326/3600/1/0/0',
        '78897286a417216b2c8fed7023496767bff03e25ce194c3c8123ab1a93feaed1',
    ),
    (
        '3141592653589793238462643383279502884197169399375105820974944592',
        '4c6871abf495324e1cc4cf7822d24dcfca7e268cd86fb81c79447a3bfe33d433',
        '3f1a9d39e9ecb890cc8f41786055e60eef457d02d00c3f330379057556eb5965',
        'm/5326/3600/2147483647/0/2147483647',
        '467efb6bfc0ee03abf8895395464b3b44600de04dd19d1454ca105ddccc3d0c6',
    ),
])
def test_seed_to_pq_seed(seed: str, master_key: str, master_chain_code: str, path: str, account_seed: str) -> None:
    key, chain_code = derive_master_node(bytes.fromhex(seed))
    assert (key.hex(), chain_code.hex()) == (master_key, master_chain_code)
    for index in path_to_nodes(path):
        key, chain_code = derive_child_node(key, chain_code, index)
    assert key.hex() == account_seed


@pytest.mark.parametrize('length', [15, 65])
def test_master_node_seed_length(length: int) -> None:
    with pytest.raises(ValueError):
        derive_master_node(b'\x00' * length)


@pytest.mark.parametrize('index', [-1, 2**31])
def test_child_node_index_range(index: int) -> None:
    with pytest.raises(ValueError):
        derive_child_node(b'\x00' * 32, b'\x00' * 32, index)


@pytest.mark.parametrize('account_seed, xmss_seed', [
    ('78897286a417216b2c8fed7023496767bff03e25ce194c3c8123ab1a93feaed1',
     'aa81fb7ad2abaadad451a643181480e0c96b3edbfd71a09aea5fe5032072227e'),
    ('6f2f82f43e691d722ec3b2c3c6acd4e27e171089c32147e5b9287d18be9c34c1',
     '635f163bd9e56ed4bfd6728a222848d9b165dc239f14addaa92f0831549555bb'),
    ('c7e588290de2bacb01c12a2fdab2e5cb7d92d3eaa0ca7dd4964cc5dadc0004c6',
     '00d635c0a0c0ff0790158dde24c629ccfdf0e91ee5d3d871fc902a470b68c203'),
    ('0c605f1757ec93579bd21b36fc405485831805b12c83f7192a6d8e2e2288f029',
     '0e3230b57757ab5f11b934431ddf1e487ef36d66bbd334b00aec0e70f95345ea'),
    ('467efb6bfc0ee03abf8895395464b3b44600de04dd19d1454ca105ddccc3d0c6',
     '3379ba16de185155bdb07f291453a6bd7892c2ec2bd18ee4133d849a38b29ca6'),
])
def test_derive_xmss_seed(account_seed: str, xmss_seed: str) -> None:
    assert derive_xmss_seed(bytes.fromhex(account_seed)).hex() == xmss_seed


def test_leanxmss_key_devnet() -> None:
    account_seed = bytes.fromhex('78897286a417216b2c8fed7023496767bff03e25ce194c3c8123ab1a93feaed1')
    pubkey, cache = leanxmss_key(account_seed, 2**16)
    assert len(pubkey) == 40
    assert cache is None  # an ERC-8519 tree cache holds a whole level of the full tree
    assert pubkey == leanxmss_key(account_seed, 2**16)[0]
    assert pubkey != leanxmss_key(account_seed, 2**17)[0]


@pytest.mark.parametrize('max_threads', [None, 1, 3])
def test_max_threads_reaches_the_library(monkeypatch, max_threads: int | None) -> None:
    seed, used = bytes(32), []

    def from_seed(*args, threads, on_progress):
        assert on_progress is None
        used.append(threads)
        return SimpleNamespace(public_key=bytes(40), cache_to_bytes=lambda: FULL_KEY_LEAVES + bytes(N))

    keys = leanxmss_key(seed, 2**16, max_threads)[0], vrf_root(seed, 2**16, max_threads)
    assert keys == (leanxmss_key(seed, 2**16)[0], vrf_root(seed, 2**16))  # the same keys with any number of threads
    for name in ('XmssSecretKey', 'VrfSecretKey'):
        monkeypatch.setattr(eth_xmss_vrf, name, SimpleNamespace(from_seed=from_seed))
    for leaves in (2**16, None):
        leanxmss_key(seed, leaves, max_threads)
        vrf_root(seed, leaves, max_threads)
    assert used == [max_threads] * 4


@pytest.mark.parametrize('build', [leanxmss_key, vrf_root])
def test_library_reports_progress(build) -> None:
    calls: list[tuple[int, int]] = []
    assert build(bytes(32), 2**16, None, lambda *args: calls.append(args)) == build(bytes(32), 2**16)
    total = calls[-1][1]
    assert calls[-1] == (total, total)  # only the last call is of all the work, which run_key_jobs counts on
    assert [done for done, _ in calls] == sorted({done for done, _ in calls}) and {t for _, t in calls} == {total}


@pytest.mark.parametrize('leaves, b', [(2**16, 16), (2**20, 20), (2**32, 32)])
def test_pruned_b(leaves: int, b: int) -> None:
    assert pruned_b(leaves) == b


@pytest.mark.parametrize('leaves', [-1, 0, 1, 2**15, 2**16 - 1, 2**16 + 1, 2**32 - 1, 2**33])
def test_pruned_b_refuses(leaves: int) -> None:
    with pytest.raises(ValueError, match='must be a power of two'):
        pruned_b(leaves)


FULL_KEY_LEAVES = bytes.fromhex('00000000ffffffff')


@pytest.mark.parametrize('level', [32, 31, 30, 22])
def test_tree_cache_format(level: int) -> None:
    nodes = os.urandom(N * 2**(32 - level))
    cache = tree_cache_from_library(FULL_KEY_LEAVES + nodes)
    # ERC-8519: version 1, the level, then its 2^(32 - level) nodes of N octets
    assert cache == bytes([1, level]) + nodes
    assert len(cache) == 2 + N * 2**(32 - level)
    assert tree_cache_to_library(cache) == FULL_KEY_LEAVES + nodes


@pytest.mark.parametrize('library_cache', [
    bytes.fromhex('000000000f000000') + bytes(N),  # a pruned key's, leaves 0 to 15
    FULL_KEY_LEAVES,  # no node
    FULL_KEY_LEAVES + bytes(N * 3),  # not a level
    FULL_KEY_LEAVES + bytes(N + 1),  # not whole nodes
])
def test_tree_cache_from_library_refuses(library_cache: bytes) -> None:
    with pytest.raises(ValueError):
        tree_cache_from_library(library_cache)


@pytest.mark.parametrize('cache', [
    b'',
    b'\x01',
    bytes([2, 32]) + bytes(N),  # unknown version
    bytes([1, 33]) + bytes(N),  # no such level
    bytes([1, 32]) + bytes(N * 2),  # length of level 31
    bytes([1, 31]) + bytes(N),  # length of level 32
])
def test_tree_cache_to_library_refuses(cache: bytes) -> None:
    with pytest.raises(ValueError):
        tree_cache_to_library(cache)


@pytest.mark.skipif(not os.environ.get('LEANXMSS_FULL_KEYGEN_TEST'),
                    reason='builds a full leanXMSS key, which takes hours: set LEANXMSS_FULL_KEYGEN_TEST=1')
def test_leanxmss_key_full() -> None:
    # Pubkey and level-16 tree cache of the account seed of ERC-8517 test case 0, from ERC-8519's test vectors
    # (https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8519.md). eth-xmss-vrf writes level 10, which the ERC does
    # not give: the level-10 hash is from a py-lean-pq 0.24.0b1 run, and its nodes hash up to the ERC's level 16
    account_seed = bytes.fromhex('78897286a417216b2c8fed7023496767bff03e25ce194c3c8123ab1a93feaed1')
    # Hours on every core, outside the CLI's niced workers: the rest of this pytest session stays at nice 19 too
    lower_priority()
    pubkey, cache = leanxmss_key(account_seed)
    assert pubkey.hex() == 'a981d7cfc5f9ca875237a6beb0db78ecc00eb892783b39ff49d3bd750b317fb11a4c1b5d14cf2666'
    assert cache is not None
    # eth-xmss-vrf caches level 10: 2^22 nodes
    assert cache[:2] == bytes([1, 10]) and len(cache) == 2 + N * 2**22
    # SHA-256 of the binary .treecache file as written, so `sha256sum` on the file gives the same: no text formatting
    assert hashlib.sha256(cache).hexdigest() == '20c760fc9f47220fde99f69c4422012639df049ca4e3a3e67f90efd0a1b3dfa2'
    leanxmss_key_from_cache(account_seed, pubkey, cache)
    with pytest.raises(ValueError):
        leanxmss_key_from_cache(account_seed, pubkey, cache[:-1] + bytes([cache[-1] ^ 1]))
    erc_cache = tree_cache_up(cache, pubkey, 16)
    assert erc_cache[:8].hex() == '01101d4c6def6454'
    assert len(erc_cache) == 1310722
    assert hashlib.sha256(erc_cache).hexdigest() == '5f05df9687a55a3415c5cf9c716babe4d2a5804f08958e5629c13b062d6db14d'
    assert tree_cache_up(erc_cache, pubkey, 32) == bytes([1, 32]) + pubkey[N:]  # the root: the hashing is right


def tree_cache_up(cache: bytes, pubkey: bytes, level: int) -> bytes:
    """
    The ERC-8519 tree cache of `level` from one of a lower level: each node `j` of level `L` is
    Truncate_N(Keccak-256(P | ADRS(TREE, 0, L, j) | left | right)), P the first half of `pubkey`.
    """
    public_param, nodes = pubkey[:N], [cache[i:i + N] for i in range(2, len(cache), N)]
    for parent_level in range(cache[1] + 1, level + 1):
        nodes = [keccak.new(digest_bits=256, data=public_param + bytes(9) + bytes([2])
                            + (0).to_bytes(4, 'big') + parent_level.to_bytes(4, 'big') + j.to_bytes(4, 'big')
                            + nodes[2 * j] + nodes[2 * j + 1]).digest()[:N]
                 for j in range(len(nodes) // 2)]
    return bytes([1, level]) + b''.join(nodes)


@pytest.mark.parametrize('account_seed, vrf_seed', [
    # Official ERC-8517 Test Cases 0, 1, 3, 4 (validator accounts)
    ('78897286a417216b2c8fed7023496767bff03e25ce194c3c8123ab1a93feaed1',
     'e5048c4e07939596458c5b78ce63143c8ba44d228254ab5d8e8325349d740b42'),
    ('6f2f82f43e691d722ec3b2c3c6acd4e27e171089c32147e5b9287d18be9c34c1',
     '8d3511f06d95a8e1a6ec04693bb5ad23c6315981472872529f70ef95795f528b'),
    ('0c605f1757ec93579bd21b36fc405485831805b12c83f7192a6d8e2e2288f029',
     '170aed89e7a5927d5d51f4879f26c35f20fc09fdc4d921bae4e9decd336b8e53'),
    ('467efb6bfc0ee03abf8895395464b3b44600de04dd19d1454ca105ddccc3d0c6',
     '44c79c2244df1d8e6b4b30393e223681ed1e6f60c8d74640a63dcd7841b49ca6'),
])
def test_derive_vrf_seed(account_seed: str, vrf_seed: str) -> None:
    assert derive_vrf_seed(bytes.fromhex(account_seed)).hex() == vrf_seed
