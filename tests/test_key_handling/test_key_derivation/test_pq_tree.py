import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import eth_xmss_vrf
import pytest

from ethstaker_deposit.key_handling.key_derivation.path import (
    mnemonic_and_path_to_pq_seed,
    path_to_nodes,
)
from ethstaker_deposit.key_handling.key_derivation.pq_tree import (
    LEANXMSS_NODE_SIZE as N,
    TREE_CACHE_MAX_SIZE,
    VRF_NODE_SIZE,
    derive_child_node,
    derive_master_node,
    derive_vrf_seed,
    derive_xmss_seed,
    leanxmss_key_from_cache,
    leanxmss_key,
    pruned_b,
    read_tree_cache,
    tree_cache_from_library,
    tree_cache_to_library,
    check_vrf_cache,
    vrf_tree,
)
from ethstaker_deposit.utils.cpu import lower_priority

# ERC-8517 test vectors
MNEMONIC = 'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about'
PASSPHRASE = 'TREZOR'


@pytest.mark.parametrize('path, account_seed', [
    ('m/5326/3600/1/0/0/0', 'ee1d40066f53bd0d20a88ab57c1280de92664310e9d761cbbdaeca74a4f423ee'),
    ('m/5326/3600/1/0/1/0', '608358cb660b25413ae950b20d1b48a247e48b4639cb367d9d7e0864949217ac'),
    ('m/5326/3600/1/1/0/0', '470b58a1f4c83393bb23a1624580572e97498ee71db90638020242ba5e32dfb8'),
    ('m/5326/3600/560048/0/0/0', '18a45e80de0890e3fd960d7c292d99d1f1e47c2f718ca3519a3882765a58374e'),
    ('m/5326/3600/1/0/0/1', '43068227ffb4a0eccf2aa741137bcfce1def34d269be0061751daabdf7e4572e'),
])
def test_mnemonic_and_path_to_pq_seed(path: str, account_seed: str) -> None:
    assert mnemonic_and_path_to_pq_seed(mnemonic=MNEMONIC, path=path, password=PASSPHRASE).hex() == account_seed


@pytest.mark.parametrize('seed, master_key, master_chain_code, path, account_seed', [
    (
        'c55257c360c07c72029aebc1b53c05ed0362ada38ead3e3e9efa3708e53495531f09a6987599d18264c1e1c92f2cf141630c7a3c4ab7c81b2f001698e7463b04',  # noqa: E501
        '677bd6e9a2326115c3ab6bba3b781135e055220703b4049b3a68f3b44e3bc6ce',
        '608452b43eb5cffb4c40cad053235bd7daae1dcab03c53ccdfea69a7e92982ce',
        'm/5326/3600/1/0/0/0',
        'ee1d40066f53bd0d20a88ab57c1280de92664310e9d761cbbdaeca74a4f423ee',
    ),
    (
        '3141592653589793238462643383279502884197169399375105820974944592',
        '4c6871abf495324e1cc4cf7822d24dcfca7e268cd86fb81c79447a3bfe33d433',
        '3f1a9d39e9ecb890cc8f41786055e60eef457d02d00c3f330379057556eb5965',
        'm/5326/3600/2147483647/0/2147483647/2147483647',
        'ee80d82949019113c4bac1dc6179d02ab0dcf2c2a57cf22a7e34af531d97097e',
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
    ('ee1d40066f53bd0d20a88ab57c1280de92664310e9d761cbbdaeca74a4f423ee',
     'ba3b36677abd2e43ea745ce0e5edb213f30ed7d9e57d12af13108bfca66f4143'),
    ('608358cb660b25413ae950b20d1b48a247e48b4639cb367d9d7e0864949217ac',
     'c8d90e161986b65ba4006bde8028cdb6d6e4a48fa7d5deaea918a41024d93da4'),
    ('470b58a1f4c83393bb23a1624580572e97498ee71db90638020242ba5e32dfb8',
     '52789e0af71ff8a311bb238c676102c07041405c3459462593751183b1914791'),
    ('18a45e80de0890e3fd960d7c292d99d1f1e47c2f718ca3519a3882765a58374e',
     '77b9c9d51131b2838a1925b1a96b13a8d4365ab2d7422d2ce09cad8b0164101a'),
    ('ee80d82949019113c4bac1dc6179d02ab0dcf2c2a57cf22a7e34af531d97097e',
     'a25e5720b4f13345f1dff03ef8ecb7498fe88160f0789260a253b24464345d24'),
])
def test_derive_xmss_seed(account_seed: str, xmss_seed: str) -> None:
    assert derive_xmss_seed(bytes.fromhex(account_seed)).hex() == xmss_seed


def test_leanxmss_key_devnet() -> None:
    account_seed = bytes.fromhex('ee1d40066f53bd0d20a88ab57c1280de92664310e9d761cbbdaeca74a4f423ee')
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
        return SimpleNamespace(public_key=bytes(40), cache_to_bytes=lambda: FULL_KEY_LEAVES + bytes(VRF_NODE_SIZE))

    keys = leanxmss_key(seed, 2**16, max_threads)[0], vrf_tree(seed, 2**16, max_threads)
    assert keys == (leanxmss_key(seed, 2**16)[0], vrf_tree(seed, 2**16))  # the same keys with any number of threads
    for name in ('XmssSecretKey', 'VrfSecretKey'):
        monkeypatch.setattr(eth_xmss_vrf, name, SimpleNamespace(from_seed=from_seed))
    for leaves in (2**16, None):
        leanxmss_key(seed, leaves, max_threads)
        vrf_tree(seed, leaves, max_threads)
    assert used == [max_threads] * 4


@pytest.mark.parametrize('build', [leanxmss_key, vrf_tree])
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


@pytest.mark.parametrize('node_size', [N, VRF_NODE_SIZE])
@pytest.mark.parametrize('level', [32, 31, 30, 16])
def test_tree_cache_format(level: int, node_size: int) -> None:
    nodes = os.urandom(node_size * 2**(32 - level))
    cache = tree_cache_from_library(FULL_KEY_LEAVES + nodes, node_size)
    # ERC-8519: version 1, the level, the first and last leaf, then its 2^(32 - level) nodes
    assert cache == bytes([1, level]) + FULL_KEY_LEAVES + nodes
    assert len(cache) == 10 + node_size * 2**(32 - level)
    assert tree_cache_to_library(cache, node_size) == FULL_KEY_LEAVES + nodes


@pytest.mark.parametrize('library_cache', [
    bytes.fromhex('000000000f000000') + bytes(N),  # a pruned key's, leaves 0 to 15
    FULL_KEY_LEAVES,  # no node
    FULL_KEY_LEAVES + bytes(N * 3),  # not a level
    FULL_KEY_LEAVES + bytes(N + 1),  # not whole nodes
])
def test_tree_cache_from_library_refuses(library_cache: bytes) -> None:
    with pytest.raises(ValueError):
        tree_cache_from_library(library_cache, N)


@pytest.mark.parametrize('cache', [
    b'',
    b'\x01',
    bytes([1, 32]) + FULL_KEY_LEAVES,  # no node
    bytes([2, 32]) + FULL_KEY_LEAVES + bytes(N),  # unknown version
    bytes([1, 33]) + FULL_KEY_LEAVES + bytes(N),  # no such level
    bytes([1, 32]) + FULL_KEY_LEAVES + bytes(N * 2),  # length of level 31
    bytes([1, 31]) + FULL_KEY_LEAVES + bytes(N),  # length of level 32
    bytes([1, 32]) + bytes(N),  # no leaves, as before ERCs PR 2458
    bytes([1, 32]) + bytes.fromhex('01000000ffffffff') + bytes(N),  # not from leaf 0
    # ERC-8519's cache of a key pruned to leaves 0 to 3
    bytes.fromhex('010d0000000003000000de475bc0e98c313618e30e17cb34f32e5701ae3e'),
])
def test_tree_cache_to_library_refuses(cache: bytes) -> None:
    with pytest.raises(ValueError):
        tree_cache_to_library(cache, N)


def test_read_tree_cache_reads_no_more_than_the_largest_cache(tmp_path: Path) -> None:
    path = tmp_path / 'keystore.xmsscache'
    with open(path, 'wb') as f:
        f.write(bytes([1, 13]) + bytes(4) + b'\xff' * 4)
        f.truncate(TREE_CACHE_MAX_SIZE)
    assert len(tree_cache_to_library(read_tree_cache(str(path)), N)) == TREE_CACHE_MAX_SIZE - 2
    with open(path, 'r+b') as f:
        f.truncate(TREE_CACHE_MAX_SIZE + 1000)
    cache = read_tree_cache(str(path))
    assert len(cache) == TREE_CACHE_MAX_SIZE + 1
    with pytest.raises(ValueError, match='Not the ERC-8519 tree cache'):
        tree_cache_to_library(cache, N)


@pytest.mark.skipif(not os.environ.get('LEANXMSS_FULL_KEYGEN_TEST'),
                    reason='builds a full VRF tree, which takes minutes: set LEANXMSS_FULL_KEYGEN_TEST=1')
def test_vrf_tree_full() -> None:
    # The vrf_root and VRF cache of ERC-8519's validator keystores, whose secret is ERC-8517 test case 0
    account_seed = bytes.fromhex('ee1d40066f53bd0d20a88ab57c1280de92664310e9d761cbbdaeca74a4f423ee')
    root, cache = vrf_tree(account_seed)
    assert root.hex() == '52ab4f181f3a989d155dbe786814ad2be2f74e5321ce908cc2ab1c5df996f3f2dc01c333f8dffd3f'
    assert cache is not None
    assert (cache[:16].hex(), len(cache)) == ('011000000000ffffffffedc3f6c1553e', 2621450)
    # SHA-256 of the binary .vrfcache file as written
    assert hashlib.sha256(cache).hexdigest() == '240ee01a47cc696cee78fb03c58b9dbb009cfb6a282137fcfe490da69896eb9f'
    check_vrf_cache(account_seed, root, cache)
    with pytest.raises(ValueError):
        check_vrf_cache(account_seed, root, cache[:-1] + bytes([cache[-1] ^ 1]))


@pytest.mark.skipif(not os.environ.get('LEANXMSS_FULL_KEYGEN_TEST'),
                    reason='builds a full leanXMSS key, which takes hours: set LEANXMSS_FULL_KEYGEN_TEST=1')
def test_leanxmss_key_full() -> None:
    # Pubkey and level-13 XMSS cache of ERC-8519's builder keystore, whose secret is ERC-8517 test case 2
    # (https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8519.md)
    account_seed = bytes.fromhex('470b58a1f4c83393bb23a1624580572e97498ee71db90638020242ba5e32dfb8')
    # Hours on every core, outside the CLI's niced workers: the rest of this pytest session stays at nice 19 too
    lower_priority()
    pubkey, cache = leanxmss_key(account_seed)
    assert pubkey.hex() == 'ab64f6242ab6f940b5aef800a76804a47858437b985486d0f4e0a1d95a0e2042faa5c5693cd3702c'
    assert cache is not None
    assert cache[:16].hex() == '010d00000000ffffffff6a11ced2ab94'
    assert len(cache) == 10485770
    # SHA-256 of the binary .xmsscache file as written, so `sha256sum` on the file gives the same: no text formatting
    assert hashlib.sha256(cache).hexdigest() == '447556c98e19b4688da1828dee7175131cb2bba8b0e275d33b438f7c37d22ace'
    leanxmss_key_from_cache(account_seed, pubkey, cache)
    with pytest.raises(ValueError):
        leanxmss_key_from_cache(account_seed, pubkey, cache[:-1] + bytes([cache[-1] ^ 1]))


@pytest.mark.parametrize('account_seed, vrf_seed', [
    # Official ERC-8517 Test Cases 0, 1, 3, 4 (validator accounts)
    ('ee1d40066f53bd0d20a88ab57c1280de92664310e9d761cbbdaeca74a4f423ee',
     'e1519a65ee50baa9d450c011348cc35676a172de941b5f38b627e104001ede12'),
    ('608358cb660b25413ae950b20d1b48a247e48b4639cb367d9d7e0864949217ac',
     '0456e2076e24bd7881540204d23594b8531e75fdbcd63e03013b56b90efc3149'),
    ('18a45e80de0890e3fd960d7c292d99d1f1e47c2f718ca3519a3882765a58374e',
     '895afc24e4eb57281c848149244f667446b10ad73f327e0eb5e60471563b4fed'),
    ('ee80d82949019113c4bac1dc6179d02ab0dcf2c2a57cf22a7e34af531d97097e',
     '835f93ded2fcbf3503f479e018dcaa9a0746e637696a2c2b9530131665701239'),
])
def test_derive_vrf_seed(account_seed: str, vrf_seed: str) -> None:
    assert derive_vrf_seed(bytes.fromhex(account_seed)).hex() == vrf_seed
