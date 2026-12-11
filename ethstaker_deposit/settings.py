from typing import NamedTuple
from eth_utils import decode_hex

from ethstaker_deposit import __version__

DEPOSIT_CLI_VERSION = __version__


class BaseChainSetting(NamedTuple):
    NETWORK_NAME: str
    GENESIS_FORK_VERSION: bytes
    EXIT_FORK_VERSION: bytes  # capella fork version for voluntary exits (EIP-7044)
    GENESIS_VALIDATORS_ROOT: bytes | None = None
    MULTIPLIER: int = 1
    MIN_ACTIVATION_AMOUNT: float = 32
    MIN_DEPOSIT_AMOUNT: float = 1
    CHAIN_ID: int | None = None  # EIP-155, for ERC-8517 leanXMSS seed paths

    def __str__(self) -> str:
        gvr_value = self.GENESIS_VALIDATORS_ROOT.hex() if self.GENESIS_VALIDATORS_ROOT is not None else 'None'
        return (f'Network {self.NETWORK_NAME}\n'
                f'  - Genesis fork version: {self.GENESIS_FORK_VERSION.hex()}\n'
                f'  - Exit fork version: {self.EXIT_FORK_VERSION.hex()}\n'
                f'  - Genesis validators root: {gvr_value}\n'
                f'  - Multiplier: {self.MULTIPLIER}\n'
                f'  - Minimum activation amount: {self.MIN_ACTIVATION_AMOUNT}'
                f'  - Minimum deposit amount: {self.MIN_DEPOSIT_AMOUNT}\n'
                f'  - Chain ID: {self.CHAIN_ID}')


MAINNET = 'mainnet'
SEPOLIA = 'sepolia'
HOODI = 'hoodi'
PLATABERGET = 'plataberget'
EPHEMERY = 'ephemery'
GNOSIS = 'gnosis'
CHIADO = 'chiado'

# Mainnet setting
MainnetSetting = BaseChainSetting(
    NETWORK_NAME=MAINNET,
    GENESIS_FORK_VERSION=bytes.fromhex('00000000'),
    EXIT_FORK_VERSION=bytes.fromhex('03000000'),
    GENESIS_VALIDATORS_ROOT=bytes.fromhex('4b363db94e286120d76eb905340fdd4e54bfe9f06bf33ff6cf5ad27f511bfe95'),
    CHAIN_ID=1)
# Sepolia setting
SepoliaSetting = BaseChainSetting(
    NETWORK_NAME=SEPOLIA,
    GENESIS_FORK_VERSION=bytes.fromhex('90000069'),
    EXIT_FORK_VERSION=bytes.fromhex('90000072'),
    GENESIS_VALIDATORS_ROOT=bytes.fromhex('d8ea171f3c94aea21ebc42a1ed61052acf3f9209c00e4efbaaddac09ed9b8078'),
    CHAIN_ID=11155111)
# Hoodi setting
HoodiSetting = BaseChainSetting(
    NETWORK_NAME=HOODI,
    GENESIS_FORK_VERSION=bytes.fromhex('10000910'),
    EXIT_FORK_VERSION=bytes.fromhex('40000910'),
    GENESIS_VALIDATORS_ROOT=bytes.fromhex('212f13fc4df078b6cb7db228f1c8307566dcecf900867401a92023d7ba99cb5f'),
    CHAIN_ID=560048)
# Plataberget setting
PlatabergetSetting = BaseChainSetting(
    NETWORK_NAME=PLATABERGET,
    GENESIS_FORK_VERSION=bytes.fromhex('10733183'),
    EXIT_FORK_VERSION=bytes.fromhex('40733183'),
    GENESIS_VALIDATORS_ROOT=bytes.fromhex('bb4a1a9e3f7f4e10edcd734e4acc3b5ffd4f830efe0af2748fa458cfee5d2658'),
    CHAIN_ID=7091047534)
# Ephemery setting
# From https://github.com/ephemery-testnet/ephemery-genesis/blob/master/values.env
EphemerySetting = BaseChainSetting(
    NETWORK_NAME=EPHEMERY,
    EXIT_FORK_VERSION=bytes.fromhex('4000101b'),
    GENESIS_FORK_VERSION=bytes.fromhex('1000101b'),
    # There is no builtin GENESIS_VALIDATORS_ROOT since the root changes with each reset.
    # You can manually obtain the GENESIS_VALIDATORS_ROOT with each reset on
    # https://github.com/ephemery-testnet/ephemery-genesis/releases
    GENESIS_VALIDATORS_ROOT=None)
# Gnosis setting
GnosisSetting = BaseChainSetting(
    NETWORK_NAME=GNOSIS,
    GENESIS_FORK_VERSION=bytes.fromhex('00000064'),
    EXIT_FORK_VERSION=bytes.fromhex('03000064'),
    GENESIS_VALIDATORS_ROOT=bytes.fromhex('f5dcb5564e829aab27264b9becd5dfaa017085611224cb3036f573368dbb9d47'),
    MULTIPLIER=32,
    MIN_ACTIVATION_AMOUNT=1,
    MIN_DEPOSIT_AMOUNT=0.03125,
    CHAIN_ID=100)
# Chiado setting
ChiadoSetting = BaseChainSetting(
    NETWORK_NAME=CHIADO,
    GENESIS_FORK_VERSION=bytes.fromhex('0000006f'),
    EXIT_FORK_VERSION=bytes.fromhex('0300006f'),
    GENESIS_VALIDATORS_ROOT=bytes.fromhex('9d642dac73058fbf39c0ae41ab1e34e4d889043cb199851ded7095bc99eb4c1e'),
    MULTIPLIER=32,
    MIN_ACTIVATION_AMOUNT=1,
    MIN_DEPOSIT_AMOUNT=0.03125,
    CHAIN_ID=10200)
ALL_CHAINS: dict[str, BaseChainSetting] = {
    MAINNET: MainnetSetting,
    SEPOLIA: SepoliaSetting,
    HOODI: HoodiSetting,
    PLATABERGET: PlatabergetSetting,
    EPHEMERY: EphemerySetting,
    GNOSIS: GnosisSetting,
    CHIADO: ChiadoSetting,
}

ALL_CHAIN_KEYS: tuple[str, ...] = tuple(ALL_CHAINS.keys())


def get_chain_setting(chain_name: str = MAINNET) -> BaseChainSetting:
    return ALL_CHAINS[chain_name]


def get_devnet_chain_setting(network_name: str,
                             genesis_fork_version: str,
                             exit_fork_version: str,
                             genesis_validator_root: str | None,
                             multiplier: int = 1,
                             min_activation_amount: float = 32,
                             min_deposit_amount: float = 1,
                             chain_id: int | None = None) -> BaseChainSetting:

    return BaseChainSetting(
        NETWORK_NAME=network_name,
        GENESIS_FORK_VERSION=decode_hex(genesis_fork_version),
        EXIT_FORK_VERSION=decode_hex(exit_fork_version),
        GENESIS_VALIDATORS_ROOT=decode_hex(genesis_validator_root) if genesis_validator_root is not None else None,
        MULTIPLIER=multiplier,
        MIN_ACTIVATION_AMOUNT=min_activation_amount,
        MIN_DEPOSIT_AMOUNT=min_deposit_amount,
        CHAIN_ID=chain_id,
    )
