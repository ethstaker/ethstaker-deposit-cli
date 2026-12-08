from .mnemonic import get_seed
from .tree import (
    derive_master_SK,
    derive_child_SK,
)
from .pq_tree import (
    derive_master_node,
    derive_child_node,
)


def path_to_nodes(path: str) -> list[int]:
    """
    Maps from a path string to a list of indices where each index represents the corresponding level in the path.
    """
    path = path.replace(' ', '')
    if not set(path).issubset(set('m1234567890/')):
        raise ValueError(f"Invalid path {path}")

    indices = path.split('/')

    if indices[0] != 'm':
        raise ValueError(f"The first character of path should be `m`. Got {indices[0]}.")
    indices.pop(0)

    return [int(index) for index in indices]


def mnemonic_and_path_to_key(*, mnemonic: str, path: str, password: str) -> int:
    """
    Return the SK at position `path`, derived from `mnemonic`. The password is to be
    compliant with BIP39 mnemonics that use passwords, but is not used by this CLI outside of tests.
    """
    seed = get_seed(mnemonic=mnemonic, password=password)
    sk = derive_master_SK(seed)
    for node in path_to_nodes(path):
        sk = derive_child_SK(parent_SK=sk, index=node)
    return sk


def mnemonic_and_path_to_pq_seed(*, mnemonic: str, path: str, password: str) -> bytes:
    """
    Return the ERC-8517 account seed at position `path`, derived from `mnemonic`.
    """
    seed = get_seed(mnemonic=mnemonic, password=password)
    key, chain_code = derive_master_node(seed)
    for node in path_to_nodes(path):
        key, chain_code = derive_child_node(key, chain_code, node)
    return key
