import math
import os
import click
from enum import Enum
import time
import json
import concurrent.futures
import multiprocessing
import multiprocessing.pool
import signal
import sys
import threading
from typing import Any, Self, TypeVar
from collections.abc import Callable, Iterable, Sequence

from eth_typing import Address, HexAddress
from eth_utils import to_canonical_address
from py_ecc.bls import G2ProofOfPossession as bls

from ethstaker_deposit.exceptions import KeysDifferError, KeystoreCheckError, ValidationError
from ethstaker_deposit.utils.exit_transaction import exit_transaction_generation, export_exit_transaction_json
from ethstaker_deposit.key_handling.key_derivation.path import (
    mnemonic_and_path_to_key,
    mnemonic_and_path_to_pq_seed,
)
from ethstaker_deposit.key_handling.key_derivation.pq_tree import (
    leanxmss_key,
    leanxmss_key_from_cache,
    vrf_root,
)
from ethstaker_deposit.key_handling.keystore import (
    Keystore,
    LeanXmssKeystore,
    LeanXmssPbkdf2Keystore,
    LeanXmssScryptKeystore,
    Pbkdf2Keystore,
    ScryptKeystore,
)
from ethstaker_deposit.settings import (
    DEPOSIT_CLI_VERSION,
    BaseChainSetting,
    MainnetSetting,
)
from ethstaker_deposit.utils.constants import (
    EXECUTION_ADDRESS_WITHDRAWAL_PREFIX,
    COMPOUNDING_WITHDRAWAL_PREFIX,
    BUILDER_WITHDRAWAL_PREFIX,
    BUILDER_MIN_DEPOSIT,
    ETH2GWEI,
    LEANXMSS_BASELINE_LEAVES,
    MAX_DEPOSIT_AMOUNT,
)
from ethstaker_deposit.utils.cpu import lower_priority
from ethstaker_deposit.utils.export_data import (
    delete_files,
    export_builder_deposit_data_json as export_builder_deposit_data_json_util,
    export_deposit_data_json as export_deposit_data_json_util,
)
from ethstaker_deposit.utils.intl import load_text
from ethstaker_deposit.utils.ssz import (
    compute_deposit_domain,
    compute_builder_deposit_domain,
    compute_bls_to_execution_change_domain,
    compute_signing_root,
    BLSToExecutionChange,
    DepositData,
    DepositMessage,
    SignedBLSToExecutionChange,
)
from ethstaker_deposit.signing_protection import (
    create_signing_protection,
    require_genesis_validators_root,
    signing_protection_path,
)
from ethstaker_deposit.utils.file_handling import (
    open_sensitive,
)


class WithdrawalType(Enum):
    EXECUTION_ADDRESS_WITHDRAWAL = 0x01
    COMPOUNDING_WITHDRAWAL = 0x02
    BUILDER_WITHDRAWAL = 0xB0


def has_pq_seed_path(chain_id: int | None) -> bool:
    return chain_id is not None and 1 <= chain_id < 2**31


def validate_leanxmss_leaves_chain(chain_setting: BaseChainSetting, devnet_leanxmss_leaves: int | None) -> None:
    # Pruned leanXMSS keys are not the specification's: keep them off Ethereum mainnet
    if devnet_leanxmss_leaves is not None and chain_setting.CHAIN_ID == MainnetSetting.CHAIN_ID:
        raise ValidationError(load_text(['err_devnet_leanxmss_mainnet'], func='from_mnemonic'))


class Credential:
    """
    A Credential object contains all of the information for a single validator and the corresponding functionality.
    Once created, it is the only object that should be required to perform any processing for a validator.
    """
    def __init__(self, *, mnemonic: str, mnemonic_password: str,
                 index: int, amount: int, chain_setting: BaseChainSetting,
                 hex_withdrawal_address: HexAddress | None,
                 compounding: bool | None = False,
                 use_pbkdf2: bool | None = False,
                 is_builder: bool | None = False,
                 devnet_leanxmss_leaves: int | None = None,
                 max_threads: int | None = None,
                 build_twice: bool = False):
        # Set path as EIP-2334 format
        # https://eips.ethereum.org/EIPS/eip-2334
        # Builders reuse this same derivation path
        purpose = '12381'
        coin_type = '3600'
        account = str(index)
        withdrawal_key_path = f'm/{purpose}/{coin_type}/{account}/0'
        self.signing_key_path = f'{withdrawal_key_path}/0'

        self.withdrawal_sk = mnemonic_and_path_to_key(
            mnemonic=mnemonic, path=withdrawal_key_path, password=mnemonic_password)
        self.signing_sk = mnemonic_and_path_to_key(
            mnemonic=mnemonic, path=self.signing_key_path, password=mnemonic_password)

        # ERC-8517 leanXMSS account seed, only for chain ids and indices it can encode
        # https://github.com/ethereum/ERCs/blob/master/ERCS/erc-8517.md
        self.pq_seed_path: str | None = None
        self.pq_seed: bytes | None = None
        chain_id = chain_setting.CHAIN_ID
        if has_pq_seed_path(chain_id) and index < 2**31:
            role = 1 if is_builder else 0
            self.pq_seed_path = f'm/5326/{coin_type}/{chain_id}/{role}/{account}'
            self.pq_seed = mnemonic_and_path_to_pq_seed(
                mnemonic=mnemonic, path=self.pq_seed_path, password=mnemonic_password)
        self.amount = amount
        self.chain_setting = chain_setting
        self.hex_withdrawal_address = hex_withdrawal_address
        self.compounding = compounding
        self.use_pbkdf2 = use_pbkdf2
        self.is_builder = is_builder
        self.devnet_leanxmss_leaves = devnet_leanxmss_leaves
        self.max_threads = max_threads  # that build its leanXMSS key and VRF tree; None for every CPU
        self.build_twice = build_twice  # its leanXMSS key and VRF tree, to compare the two

    @property
    def signing_pk(self) -> bytes:
        return bls.SkToPk(self.signing_sk)

    @property
    def withdrawal_pk(self) -> bytes:
        return bls.SkToPk(self.withdrawal_sk)

    @property
    def withdrawal_address(self) -> Address:
        if self.hex_withdrawal_address is None:
            raise ValueError("This credential has no withdrawal address.")
        return to_canonical_address(self.hex_withdrawal_address)

    @property
    def withdrawal_prefix(self) -> bytes:
        if self.is_builder:
            return BUILDER_WITHDRAWAL_PREFIX
        elif self.compounding:
            return COMPOUNDING_WITHDRAWAL_PREFIX
        else:
            return EXECUTION_ADDRESS_WITHDRAWAL_PREFIX

    @property
    def withdrawal_type(self) -> WithdrawalType:
        if self.withdrawal_prefix == EXECUTION_ADDRESS_WITHDRAWAL_PREFIX:
            return WithdrawalType.EXECUTION_ADDRESS_WITHDRAWAL
        elif self.withdrawal_prefix == COMPOUNDING_WITHDRAWAL_PREFIX:
            return WithdrawalType.COMPOUNDING_WITHDRAWAL
        elif self.withdrawal_prefix == BUILDER_WITHDRAWAL_PREFIX:
            return WithdrawalType.BUILDER_WITHDRAWAL
        else:
            raise ValueError(f"Invalid withdrawal_prefix {self.withdrawal_prefix.hex()}")

    @property
    def withdrawal_credentials(self) -> bytes:
        if self.withdrawal_type == WithdrawalType.EXECUTION_ADDRESS_WITHDRAWAL:
            withdrawal_credentials = EXECUTION_ADDRESS_WITHDRAWAL_PREFIX
            withdrawal_credentials += b'\x00' * 11
            withdrawal_credentials += self.withdrawal_address
        elif self.withdrawal_type == WithdrawalType.COMPOUNDING_WITHDRAWAL:
            withdrawal_credentials = COMPOUNDING_WITHDRAWAL_PREFIX
            withdrawal_credentials += b'\x00' * 11
            withdrawal_credentials += self.withdrawal_address
        elif (
            self.withdrawal_type == WithdrawalType.BUILDER_WITHDRAWAL
            and self.withdrawal_address is not None
        ):
            withdrawal_credentials = BUILDER_WITHDRAWAL_PREFIX
            withdrawal_credentials += b'\x00' * 11
            withdrawal_credentials += self.withdrawal_address
        else:
            raise ValueError(f"Invalid withdrawal_type {self.withdrawal_type}")
        return withdrawal_credentials

    @property
    def deposit_message(self) -> DepositMessage:
        # on deposit message, the amount should be multiplied by the multiplier
        min_amount = self.chain_setting.MIN_DEPOSIT_AMOUNT * self.chain_setting.MULTIPLIER * ETH2GWEI
        max_amount = MAX_DEPOSIT_AMOUNT
        if not min_amount <= self.amount <= max_amount:
            raise ValidationError(f"{self.amount / ETH2GWEI} ETH deposits are not within the bounds of this cli.")
        return DepositMessage(  # type: ignore[no-untyped-call]
            pubkey=self.signing_pk,
            withdrawal_credentials=self.withdrawal_credentials,
            amount=self.amount,
        )

    @property
    def signed_deposit(self) -> DepositData:
        domain = compute_deposit_domain(fork_version=self.chain_setting.GENESIS_FORK_VERSION)
        signing_root = compute_signing_root(self.deposit_message, domain)
        signed_deposit = DepositData(  # type: ignore[no-untyped-call]
            **self.deposit_message.as_dict(),  # type: ignore[no-untyped-call]
            signature=bls.Sign(self.signing_sk, signing_root)
        )
        return signed_deposit

    @property
    def builder_deposit_message(self) -> DepositMessage:
        """
        Ref: https://github.com/ethereum/consensus-specs/blob/master/specs/gloas/beacon-chain.md#builderdepositrequest
        """
        if not self.is_builder:
            raise ValueError("builder_deposit_message is only valid for builder credentials.")
        if self.amount < BUILDER_MIN_DEPOSIT:
            raise ValidationError(
                f"{self.amount / ETH2GWEI} ETH is below the {BUILDER_MIN_DEPOSIT / ETH2GWEI} ETH builder minimum."
            )
        return DepositMessage(  # type: ignore[no-untyped-call]
            pubkey=self.signing_pk,
            withdrawal_credentials=self.withdrawal_credentials,
            amount=self.amount,
        )

    @property
    def signed_builder_deposit(self) -> DepositData:
        domain = compute_builder_deposit_domain(fork_version=self.chain_setting.GENESIS_FORK_VERSION)
        signing_root = compute_signing_root(self.builder_deposit_message, domain)
        signed_builder_deposit = DepositData(  # type: ignore[no-untyped-call]
            **self.builder_deposit_message.as_dict(),  # type: ignore[no-untyped-call]
            signature=bls.Sign(self.signing_sk, signing_root)
        )
        return signed_builder_deposit

    @property
    def builder_deposit_datum_dict(self) -> dict[str, Any]:
        """
        Return a single builder deposit datum for 1 builder including the information needed
        to verify and submit the deposit.
        """
        signed_builder_deposit = self.signed_builder_deposit
        datum_dict = signed_builder_deposit.as_dict()  # type: ignore[no-untyped-call]
        datum_dict.update({'deposit_message_root': self.builder_deposit_message.hash_tree_root})
        datum_dict.update({'deposit_data_root': signed_builder_deposit.hash_tree_root})
        datum_dict.update({'fork_version': self.chain_setting.GENESIS_FORK_VERSION})
        datum_dict.update({'network_name': self.chain_setting.NETWORK_NAME})
        datum_dict.update({'deposit_cli_version': DEPOSIT_CLI_VERSION})
        return datum_dict

    @property
    def deposit_datum_dict(self) -> dict[str, bytes]:
        """
        Return a single deposit datum for 1 validator including all
        the information needed to verify and process the deposit.
        """
        signed_deposit_datum = self.signed_deposit
        datum_dict = signed_deposit_datum.as_dict()  # type: ignore[no-untyped-call]
        datum_dict.update({'deposit_message_root': self.deposit_message.hash_tree_root})
        datum_dict.update({'deposit_data_root': signed_deposit_datum.hash_tree_root})
        datum_dict.update({'fork_version': self.chain_setting.GENESIS_FORK_VERSION})
        datum_dict.update({'network_name': self.chain_setting.NETWORK_NAME})
        datum_dict.update({'deposit_cli_version': DEPOSIT_CLI_VERSION})
        return datum_dict

    def _keystore_target(self, pq: bool) -> tuple[type[Keystore], bytes, str]:
        '''
        Returns the keystore class, secret and path of the BLS signing keystore, or with `pq` of the leanXMSS one.
        '''
        keystore: type[Keystore]
        if not pq:
            keystore = Pbkdf2Keystore if self.use_pbkdf2 else ScryptKeystore
            return keystore, self.signing_sk.to_bytes(32, 'big'), self.signing_key_path
        if self.pq_seed is None or self.pq_seed_path is None:
            raise ValueError("No ERC-8517 seed: chain id or index out of its range.")
        keystore = LeanXmssPbkdf2Keystore if self.use_pbkdf2 else LeanXmssScryptKeystore
        return keystore, self.pq_seed, self.pq_seed_path

    def signing_keystore(self, password: str, kdf_salt: bytes | None = None,
                         decryption_key: bytes | None = None, pq: bool = False,
                         leanxmss: tuple[bytes, bytes | None] | None = None) -> tuple[Keystore, bytes | None]:
        '''
        Returns the signing keystore and, with `pq` for a full key, the ERC-8519 tree cache of its leanXMSS key.
        `leanxmss` is the leanXMSS pubkey and tree cache when already built, as on a GPU.
        '''
        keystore, secret, path = self._keystore_target(pq)
        pubkey, cache, description = None, None, ''
        if pq:
            # One key build gives both: a full leanXMSS key takes hours
            pubkey_bytes, cache = leanxmss or build_and_compare(
                lambda on_progress: leanxmss_key(secret, self.devnet_leanxmss_leaves, self.max_threads, on_progress),
                self.build_twice)
            pubkey = pubkey_bytes.hex()
            if self.devnet_leanxmss_leaves is not None:
                description = (f'DEVNET ONLY: leanXMSS key pruned to leaves 0 to {self.devnet_leanxmss_leaves - 1}. '
                               'Its pubkey is not the specification\'s.')
        signing_keystore = keystore.encrypt(
            secret=secret,
            password=password,
            path=path,
            kdf_salt=kdf_salt,
            decryption_key=decryption_key,
            pubkey=pubkey,
            description=description)
        return signing_keystore, cache

    def keystore_path(self, folder: str, timestamp: float, pq: bool = False) -> str:
        path = self._keystore_target(pq)[2].replace('/', '_')
        return os.path.join(folder, f'keystore-{path}-{int(timestamp)}.json')

    def save_signing_keystore(self, password: str, folder: str, timestamp: float,
                              kdf_salt: bytes | None = None,
                              decryption_key: bytes | None = None, pq: bool = False,
                              leanxmss: tuple[bytes, bytes | None] | None = None) -> str:
        keystore, cache = self.signing_keystore(password, kdf_salt, decryption_key, pq, leanxmss)
        filefolder = self.keystore_path(folder, timestamp, pq)
        keystore.save(filefolder)
        if cache is not None:
            with open_sensitive(LeanXmssKeystore.cache_path(filefolder), 'wb') as f:
                f.write(cache)
        if pq:
            create_signing_protection(signing_protection_path(filefolder),
                                      require_genesis_validators_root(self.chain_setting),
                                      bytes.fromhex(keystore.pubkey))
        return filefolder

    def verify_keystore(self, keystore_filefolder: str, password: str, kdf_salt: bytes | None = None,
                              decryption_key: bytes | None = None, pq: bool = False) -> bool:
        if pq:
            saved_keystore = LeanXmssKeystore.from_file(keystore_filefolder)
            # The checksum covers the pubkey
            secret_bytes = saved_keystore.decrypt(password, kdf_salt, decryption_key)
            if self.devnet_leanxmss_leaves is None:  # pruned devnet keys have no tree cache
                with open(LeanXmssKeystore.cache_path(keystore_filefolder), 'rb') as f:
                    leanxmss_key_from_cache(secret_bytes, bytes.fromhex(saved_keystore.pubkey), f.read())
        else:
            secret_bytes = Keystore.from_file(keystore_filefolder).decrypt(password, kdf_salt, decryption_key)
        return secret_bytes == self._keystore_target(pq)[1]

    def _get_keystore_key(self, keystore_filefolder: str, password: str, pq: bool = False) -> tuple[bytes, bytes]:
        saved_keystore = (LeanXmssKeystore if pq else Keystore).from_file(keystore_filefolder)
        decryption_key = saved_keystore._get_decryption_key(password=password)
        return (decryption_key, saved_keystore.crypto.kdf.params['salt'])

    def _require_genesis_validators_root(self) -> bytes:
        if self.chain_setting.GENESIS_VALIDATORS_ROOT is None:
            raise ValidationError("The genesis validators root should NOT be empty "
                                  "for this chain to obtain the BLS to execution change.")
        return self.chain_setting.GENESIS_VALIDATORS_ROOT

    def get_bls_to_execution_change(self, validator_index: int) -> SignedBLSToExecutionChange:
        if self.withdrawal_address is None:
            raise ValueError("The withdrawal address should NOT be empty.")
        message = BLSToExecutionChange(  # type: ignore[no-untyped-call]
            validator_index=validator_index,
            from_bls_pubkey=self.withdrawal_pk,
            to_execution_address=self.withdrawal_address,
        )
        domain = compute_bls_to_execution_change_domain(
            fork_version=self.chain_setting.GENESIS_FORK_VERSION,
            genesis_validators_root=self._require_genesis_validators_root(),
        )
        signing_root = compute_signing_root(message, domain)
        signature = bls.Sign(self.withdrawal_sk, signing_root)

        return SignedBLSToExecutionChange(  # type: ignore[no-untyped-call]
            message=message,
            signature=signature,
        )

    def get_bls_to_execution_change_dict(self, validator_index: int) -> dict[str, bytes]:
        result_dict: dict[str, Any] = {}
        signed_bls_to_execution_change = self.get_bls_to_execution_change(validator_index)
        message = {
            'validator_index':
                str(signed_bls_to_execution_change.message.validator_index),  # type: ignore[attr-defined]
            'from_bls_pubkey': '0x'
                + signed_bls_to_execution_change.message.from_bls_pubkey.hex(),  # type: ignore[attr-defined]
            'to_execution_address': '0x'
                + signed_bls_to_execution_change.message.to_execution_address.hex(),  # type: ignore[attr-defined]
        }
        result_dict.update({'message': message})
        result_dict.update({'signature': '0x'
                            + signed_bls_to_execution_change.signature.hex()})  # type: ignore[attr-defined]

        # metadata
        metadata: dict[str, Any] = {
            'network_name': self.chain_setting.NETWORK_NAME,
            'genesis_validators_root': '0x' + self._require_genesis_validators_root().hex(),
            'deposit_cli_version': DEPOSIT_CLI_VERSION,
        }

        result_dict.update({'metadata': metadata})
        return result_dict

    def save_exit_transaction(self, validator_index: int, epoch: int, folder: str, timestamp: float) -> str:
        signing_key = self.signing_sk

        signed_voluntary_exit = exit_transaction_generation(
            chain_setting=self.chain_setting,
            signing_key=signing_key,
            validator_index=validator_index,
            epoch=epoch
        )

        return export_exit_transaction_json(folder=folder, signed_exit=signed_voluntary_exit, timestamp=timestamp)


def _credential_builder(kwargs: dict[str, Any]) -> Credential:
    credential = Credential(**kwargs)
    if credential.build_twice:
        again = Credential(**kwargs)
        if (vars(again) != vars(credential) or again.signing_pk != credential.signing_pk
                or again.withdrawal_pk != credential.withdrawal_pk):
            raise KeysDifferError
    return credential


def _keystore_exporter(kwargs: dict[str, Any]) -> str:
    '''
    Saves a keystore. A leanXMSS one is then read back and checked, before hours of building the next: raises
    KeystoreCheckError if that fails.
    '''
    credential: Credential = kwargs.pop('credential')
    filefolder = credential.save_signing_keystore(**kwargs)
    if kwargs['pq']:
        check = {'credential': credential, 'keystore_filefolder': filefolder, 'password': kwargs['password'],
                 'pq': True}
        if credential.devnet_leanxmss_leaves is not None:  # built in seconds: do not derive the same key for each
            check.update(kdf_salt=kwargs['kdf_salt'], decryption_key=kwargs['decryption_key'])
        if not _keystore_verifier(check):
            raise KeystoreCheckError(filefolder)
    return filefolder


# In the worker of _key_pool, shared with the process that shows it: the keys built, counting the done part of the
# current one
_keys_built: Any = None


def _init_key_worker(keys_built: Any) -> None:
    global _keys_built
    _keys_built = keys_built
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)  # a fork inherits the handler of deposit.py
    lower_priority()


def report_progress(done: int, total: int) -> None:
    '''
    The `on_progress` of a key or VRF tree build. Does nothing outside the worker of _key_pool.
    '''
    if _keys_built is not None:
        _keys_built.value = int(_keys_built.value) + done / total


T = TypeVar('T')


def build_and_compare(build: Callable[[Callable[[int, int], None]], T], twice: bool) -> T:
    '''
    The result of `build`, a key or VRF tree build that is given its `on_progress`. With `twice`, builds it again, each
    build being half of the progress, and raises KeysDifferError if the results differ.
    '''
    if not twice:
        return build(report_progress)
    built = build(lambda done, total: report_progress(done, 2 * total))
    if build(lambda done, total: report_progress(total + done, 2 * total)) != built:
        raise KeysDifferError
    return built


# Shown when the second build of a leanXMSS key starts. Not translated
SECOND_BUILD_TEXT = '''
Oh, build twice
'Cause it's another day
For you and me in paradise
'''


def keys_differ_error(run_files: Iterable[str] = ()) -> ValidationError:
    '''
    Deletes `run_files`, all that this run wrote, and returns the error that explains a KeysDifferError to the user.
    '''
    delete_files(run_files)
    return ValidationError(load_text(['err_keys_differ']))


def _leanxmss_baseline(max_threads: int | None) -> float:
    start = time.monotonic()
    leanxmss_key(bytes(32), LEANXMSS_BASELINE_LEAVES, max_threads, report_progress)
    return time.monotonic() - start


def _vrf_baseline(max_threads: int | None) -> float:
    start = time.monotonic()
    vrf_root(bytes(32), LEANXMSS_BASELINE_LEAVES, max_threads, report_progress)
    return time.monotonic() - start


def format_duration(seconds: float) -> str:
    '''
    `seconds` in hours and minutes, or in minutes under an hour, rounded up to at least a minute.
    '''
    hours, minutes = divmod(max(1, math.ceil(seconds / 60)), 60)
    if hours:
        return load_text(['msg_hours_minutes']).format(hours=hours, minutes=minutes)
    return load_text(['msg_minutes']).format(minutes=minutes)


def _key_pool(keys_built: Any) -> multiprocessing.pool.Pool:
    '''
    A Pool of one worker, at the lowest priority: eth-xmss-vrf uses many threads for one key. Ctrl-C must stop leanXMSS
    key builds at once: a Pool terminates its worker on exit, and it ignores SIGINT. Its progress is in `keys_built`.
    '''
    return multiprocessing.Pool(1, _init_key_worker, (keys_built,))


def _require_alive(workers: Sequence[Any]) -> None:
    '''
    Raises if one of `workers`, the first processes of a Pool, was killed: the Pool replaces it, but never ends its job.
    Not multiprocessing.active_children(): the GPU speed test, just killed, can still be one of those.
    '''
    if not all(worker.is_alive() for worker in workers):
        raise ValidationError(load_text(['err_worker_killed'], func='run_key_jobs'))


def leanxmss_key_seconds(max_threads: int | None = None, vrf: bool = False) -> float:
    '''
    The seconds one full leanXMSS key, or with `vrf` one full VRF tree, takes on this machine: a pruned one timed, with
    a progress bar, on every CPU or up to `max_threads` threads, and scaled to all 2**32 leaves.
    '''
    keys_built = multiprocessing.Value('d', lock=False)
    with _key_pool(keys_built) as pool:
        workers_started = list(pool._pool)  # type: ignore[attr-defined]
        baseline = pool.apply_async(_vrf_baseline if vrf else _leanxmss_baseline, (max_threads,))
        with click.progressbar(length=1000, label=load_text(['msg_leanxmss_baseline']), show_eta=False) as bar:
            while not baseline.ready():
                _require_alive(workers_started)
                baseline.wait(1)
                bar.update(int(keys_built.value * 1000) - bar.pos)
            bar.update(1000 - bar.pos)
        return baseline.get() * 2**32 / LEANXMSS_BASELINE_LEAVES


def _show_item(text: str | None) -> str | None:
    # Typed, unlike a lambda, so mypy infers the progress bar's items as str
    return text


def _echo_progress(bar: Any, next_percent: int) -> int:
    '''
    Prints the state of `bar` as a line of its own once it reaches `next_percent`, when the output is not a terminal,
    such as a container's log or a file: click then shows only the label, for hours. Returns the next percent to print.
    '''
    percent = int(bar.pct * 100)
    if sys.stdout.isatty() or percent < next_percent:
        return next_percent
    click.echo(bar.format_progress_line())
    return percent + 1


def run_key_jobs(job: Callable[[dict[str, Any]], Any], executor_kwargs: list[dict[str, Any]], label: str,
                 key_seconds: float | None = None, workers: int | None = None, build_twice: bool = False) -> list[Any]:
    '''
    Runs `job` on each of `executor_kwargs` in worker processes, with a progress bar labelled `label`, and returns the
    results in order. Ctrl-C must stop leanXMSS key builds, which take hours: a Pool terminates its workers on exit, and
    they ignore SIGINT so that none dies holding the queue lock.

    With `key_seconds`, for jobs that take hours, runs one job at a time, at the lowest priority, and shows how much
    of the keys is built and the time remaining: from `key_seconds` per job, and after a minute from the speed so far.
    Without, runs `workers` jobs at a time, by default one per CPU, and counts the jobs done.
    `build_twice` says that the jobs build leanXMSS keys twice: shows SECOND_BUILD_TEXT once, as the second build of the
    first key starts.
    '''
    if key_seconds is None:
        results: list[Any] = []
        with click.progressbar(length=len(executor_kwargs), label=label, show_percent=False, show_pos=True) as bar:
            with multiprocessing.Pool(workers, signal.signal, (signal.SIGINT, signal.SIG_IGN)) as pool:
                workers_started = list(pool._pool)  # type: ignore[attr-defined]
                job_results = pool.imap(job, executor_kwargs)
                while len(results) < len(executor_kwargs):
                    try:
                        results.append(job_results.next(timeout=1))
                        bar.update(1)
                    except multiprocessing.TimeoutError:
                        _require_alive(workers_started)
        return results
    # One key at a time: eth-xmss-vrf uses every CPU it may for it, so several at once would not be faster
    keys_built = multiprocessing.Value('d', lock=False)
    with _key_pool(keys_built) as pool:
        workers_started = list(pool._pool)  # type: ignore[attr-defined]
        async_results = [pool.apply_async(job, (kwargs,)) for kwargs in executor_kwargs]
        num_jobs, next_percent, remaining_text = len(async_results), 0, load_text(['msg_time_remaining'])
        # update_min_steps=0: redraw every second, though a step of a full key's bar takes many
        with click.progressbar(length=1000, label=label,
                               show_eta=False, show_percent=True, item_show_func=_show_item,
                               update_min_steps=0) as bar:
            start = time.monotonic()
            # get() raises
            while len(done := [result.get() for result in async_results if result.ready()]) < num_jobs:
                _require_alive(workers_started)
                built, elapsed = keys_built.value, time.monotonic() - start
                if build_twice and built >= 0.5:
                    click.echo('\n' + SECOND_BUILD_TEXT)
                    build_twice = False  # once in a run
                if built and elapsed >= 60:
                    key_seconds = elapsed / built
                remaining = remaining_text.format(time=format_duration((num_jobs - built) * key_seconds))
                # Not 100% before the last keystore is written
                bar.update(min(int(built / num_jobs * 1000), 999) - bar.pos, remaining)
                next_percent = _echo_progress(bar, next_percent)
                time.sleep(1)
            bar.update(1000 - bar.pos, '')
            _echo_progress(bar, next_percent)
    return done


class _Stopped(Exception):
    pass


def _run_gpu_jobs(work: Callable[[Any, Any, Callable[[int], None]], Any], items: Sequence[Any], units: int,
                  label: str, devices: Sequence[Any]) -> list[Any]:
    '''
    Runs `work(item, device, progress)` on each of `items` across `devices`, opened by pq_gpu.open_devices: a thread
    for each GPU, which takes the next item when it is done with one, with a progress bar of `units` steps per item.
    '''
    from ethstaker_deposit.key_handling.key_derivation.pq_gpu import GpuError  # loads no GPU library unless asked to

    todo = iter(enumerate(items))
    results: list[Any] = [None] * len(items)
    lock, stop, next_percent = threading.Lock(), threading.Event(), 0
    with click.progressbar(length=len(items) * units, label=label, show_eta=True) as bar:
        def progress(steps: int) -> None:
            nonlocal next_percent
            if stop.is_set():  # another GPU failed, or the user stopped: within a job
                raise _Stopped
            with lock:
                bar.update(steps)
                next_percent = _echo_progress(bar, next_percent)

        def build(device: Any) -> None:
            try:
                while not stop.is_set():
                    with lock:
                        item = next(todo, None)
                    if item is None:
                        return
                    index, value = item
                    results[index] = work(value, device, progress)
            except BaseException:
                stop.set()
                raise

        pool = concurrent.futures.ThreadPoolExecutor(len(devices))
        try:
            futures = [pool.submit(build, device) for device in devices]
            concurrent.futures.wait(futures)
        except BaseException:
            stop.set()
            raise
        finally:
            pool.shutdown()
    errors = [f.exception() for f in futures if f.exception() is not None and not isinstance(f.exception(), _Stopped)]
    if errors:
        for error in errors:
            if isinstance(error, KeysDifferError):  # the caller deletes the output of the run
                raise error
        if isinstance(errors[0], GpuError):
            raise ValidationError(str(errors[0])) from errors[0]
        raise errors[0]  # type: ignore[misc]
    return results


def _export_keystores_on_gpu(executor_kwargs: list[dict[str, Any]], label: str, devices: Sequence[Any]) -> list[str]:
    '''
    Saves the leanXMSS keystores of `executor_kwargs`, as _keystore_exporter does, with their full keys hashed on
    `devices`, opened by pq_gpu.open_devices: a thread for each GPU, which takes the next key when it is done with one.
    One key at a time on a GPU: a key keeps it busy.
    '''
    from ethstaker_deposit.key_handling.key_derivation.pq_gpu import (  # loads no GPU library unless asked to
        LAYER_NODES,
        leanxmss_key_gpu,
    )

    def build(kwargs: dict[str, Any], device: Any, progress: Callable[[int], None]) -> str:
        credential: Credential = kwargs['credential']
        seed = credential._keystore_target(pq=True)[1]
        leanxmss = leanxmss_key_gpu(seed, device, progress)
        if credential.build_twice:
            if kwargs is executor_kwargs[0]:  # once in a run
                click.echo('\n' + SECOND_BUILD_TEXT)
            if leanxmss_key_gpu(seed, device, progress) != leanxmss:
                raise KeysDifferError
        return _keystore_exporter({**kwargs, 'leanxmss': leanxmss})

    units = LAYER_NODES * (2 if executor_kwargs[0]['credential'].build_twice else 1)
    return _run_gpu_jobs(build, executor_kwargs, units, label, devices)


def vrf_roots_on_gpu(account_seeds: Sequence[bytes], label: str, devices: Sequence[Any],
                     build_twice: bool = False) -> list[bytes]:
    '''
    Computes the full 40-byte VRF roots of `account_seeds` on `devices`, opened by pq_gpu.open_devices: a thread for
    each GPU, one tree at a time on each GPU. With `build_twice`, raises KeysDifferError if two builds of a tree differ.
    '''
    from ethstaker_deposit.key_handling.key_derivation.pq_gpu import (  # loads no GPU library unless asked to
        VRF_LAYER_NODES,
        vrf_root_gpu,
    )

    def build(account_seed: bytes, device: Any, progress: Callable[[int], None]) -> bytes:
        root = vrf_root_gpu(account_seed, device, progress)
        if build_twice and vrf_root_gpu(account_seed, device, progress) != root:
            raise KeysDifferError
        return root

    return _run_gpu_jobs(build, account_seeds, VRF_LAYER_NODES * (2 if build_twice else 1), label, devices)


def _deposit_data_builder(credential: Credential) -> dict[str, bytes]:
    return credential.deposit_datum_dict


def _builder_deposit_data_builder(credential: Credential) -> dict[str, Any]:
    return credential.builder_deposit_datum_dict


def _keystore_verifier(kwargs: dict[str, Any]) -> bool:
    credential: Credential = kwargs.pop('credential')
    try:
        return credential.verify_keystore(**kwargs)
    except (ValueError, TypeError, OSError):  # OSError: a leanXMSS keystore without its tree cache file
        return False


def _bls_to_execution_change_builder(kwargs: dict[str, Any]) -> dict[str, bytes]:
    credential: Credential = kwargs.pop('credential')
    return credential.get_bls_to_execution_change_dict(**kwargs)


class CredentialList:
    """
    A collection of multiple Credentials, one for each validator.
    """
    def __init__(self, credentials: list[Credential]):
        self.credentials = credentials

    @classmethod
    def from_mnemonic(cls,
                      *,
                      mnemonic: str,
                      mnemonic_password: str,
                      num_keys: int,
                      amounts: Sequence[float],
                      chain_setting: BaseChainSetting,
                      start_index: int,
                      hex_withdrawal_address: HexAddress | None,
                      compounding: bool | None = False,
                      use_pbkdf2: bool | None = False,
                      is_builder: bool | None = False,
                      devnet_leanxmss_leaves: int | None = None,
                      max_threads: int | None = None,
                      build_twice: bool = False,
                      indices: Sequence[int] | None = None) -> Self:
        '''
        Credentials for `num_keys` consecutive indices from `start_index`, or for `indices`, in order, when given.
        With `build_twice`, each is derived twice, and raises ValidationError if the two differ.
        '''
        validate_leanxmss_leaves_chain(chain_setting, devnet_leanxmss_leaves)
        if len(amounts) != num_keys:
            raise ValueError(
                f"The number of keys ({num_keys}) doesn't equal to the corresponding deposit amounts ({len(amounts)})."
            )
        key_indices = range(start_index, start_index + num_keys) if indices is None else indices
        if len(key_indices) != num_keys:
            raise ValueError(
                f"The number of keys ({num_keys}) doesn't equal the number of indices ({len(key_indices)}).")

        credentials: list[Credential] = []
        with click.progressbar(length=num_keys, label=load_text(['msg_key_creation']),
                               show_percent=False, show_pos=True) as bar:
            executor_kwargs = [{
                'mnemonic': mnemonic,
                'mnemonic_password': mnemonic_password,
                'index': index,
                'amount': amount,
                'chain_setting': chain_setting,
                'hex_withdrawal_address': hex_withdrawal_address,
                'compounding': compounding,
                'use_pbkdf2': use_pbkdf2,
                'is_builder': is_builder,
                'devnet_leanxmss_leaves': devnet_leanxmss_leaves,
                'max_threads': max_threads,
                'build_twice': build_twice,
            } for index, amount in zip(key_indices, amounts)]

            try:
                with concurrent.futures.ProcessPoolExecutor() as executor:
                    for credential in executor.map(_credential_builder, executor_kwargs):
                        credentials.append(credential)
                        bar.update(1)
            except KeysDifferError as e:
                raise keys_differ_error() from e
        return cls(credentials)

    def export_keystores(self, password: str, folder: str, timestamp: float, pq: bool = False,
                         leanxmss_seconds: float | None = None, gpu_devices: Sequence[Any] = ()) -> list[str]:
        '''
        Exports the BLS keystores, or with `pq` the leanXMSS ones, and checks those too. Full leanXMSS keys take
        `leanxmss_seconds` for each build, for the time remaining, which is measured first when not given. With
        `gpu_devices`, full leanXMSS keys are hashed on those GPUs instead, one key at a time on each.
        '''
        # Re-use same decryption key and salt
        if len(self.credentials) < 1:
            return []
        decryption_key = None
        kdf_salt = None
        is_pbkdf2 = self.credentials[0].use_pbkdf2
        # NOTE: we can re-use pbkdf2 too
        reuse_kdf_key = not is_pbkdf2
        if reuse_kdf_key:
            keystore = self.credentials[0]._keystore_target(pq)[0]()
            decryption_key = keystore._get_decryption_key(password=password)
            kdf_salt = keystore.crypto.kdf.params['salt']
        executor_kwargs = [{
            'credential': credential,
            'password': password,
            'folder': folder,
            'timestamp': timestamp,
            'kdf_salt': kdf_salt,
            'decryption_key': decryption_key,
            'pq': pq,
        } for credential in self.credentials]
        if gpu_devices and pq and self.credentials[0].devnet_leanxmss_leaves is None:
            return _export_keystores_on_gpu(executor_kwargs, load_text(['msg_keystore_creation']), gpu_devices)
        key_seconds, max_threads = None, self.credentials[0].max_threads
        if pq and self.credentials[0].devnet_leanxmss_leaves is None:
            key_seconds = leanxmss_key_seconds(max_threads) if leanxmss_seconds is None else leanxmss_seconds
            if self.credentials[0].build_twice:
                key_seconds *= 2
        return run_key_jobs(_keystore_exporter, executor_kwargs, load_text(['msg_keystore_creation']), key_seconds,
                            workers=1 if pq and max_threads else None,  # a key uses max_threads itself
                            build_twice=pq and self.credentials[0].build_twice)

    def export_deposit_data_json(self, folder: str, timestamp: float) -> str:
        deposit_data = []
        with click.progressbar(length=len(self.credentials),
                               label=load_text(['msg_depositdata_creation']),
                               show_percent=False, show_pos=True) as bar:

            with concurrent.futures.ProcessPoolExecutor() as executor:
                for datum_dict in executor.map(_deposit_data_builder, self.credentials):
                    deposit_data.append(datum_dict)
                    bar.update(1)

        return export_deposit_data_json_util(folder, timestamp, deposit_data)

    def export_builder_deposit_data_json(self, folder: str, timestamp: float) -> str:
        builder_deposit_data = []
        with click.progressbar(length=len(self.credentials),
                               label=load_text(['msg_depositdata_creation']),
                               show_percent=False, show_pos=True) as bar:

            with concurrent.futures.ProcessPoolExecutor() as executor:
                for datum_dict in executor.map(_builder_deposit_data_builder, self.credentials):
                    builder_deposit_data.append(datum_dict)
                    bar.update(1)

        return export_builder_deposit_data_json_util(folder, timestamp, builder_deposit_data)

    def verify_keystores(self, keystore_filefolders: list[str], password: str, pq: bool = False) -> bool:
        all_valid_keystores = True
        if len(self.credentials) < 1:
            return all_valid_keystores
        # Try to use first decryption key if salt is same, if different will use actual salt (as before)
        (decryption_key, kdf_salt) = self.credentials[0]._get_keystore_key(keystore_filefolders[0], password, pq)
        with click.progressbar(length=len(self.credentials),
                               label=load_text(['msg_keystore_verification']),
                               show_percent=False, show_pos=True) as bar:
            executor_kwargs = [{
                'credential': credential,
                'keystore_filefolder': fileholder,
                'password': password,
                'decryption_key': decryption_key,
                'kdf_salt': kdf_salt,
                'pq': pq,
            } for credential, fileholder in zip(self.credentials, keystore_filefolders)]

            # Loading a full leanXMSS key takes GB_PER_LEANXMSS_KEY of memory: check one at a time
            workers = 1 if pq and self.credentials[0].devnet_leanxmss_leaves is None else None
            with concurrent.futures.ProcessPoolExecutor(workers) as executor:
                for valid_keystore in executor.map(_keystore_verifier, executor_kwargs):
                    all_valid_keystores &= valid_keystore
                    bar.update(1)

        return all_valid_keystores

    def export_bls_to_execution_change_json(self, folder: str, validator_indices: Sequence[int]) -> str:
        bls_to_execution_changes = []
        with click.progressbar(length=len(self.credentials),
                               label=load_text(['msg_bls_to_execution_change_creation']),
                               show_percent=False, show_pos=True) as bar:

            executor_kwargs = [{
                'credential': credential,
                'validator_index': validator_indices[i],
            } for i, credential in enumerate(self.credentials)]

            with concurrent.futures.ProcessPoolExecutor() as executor:
                for bls_to_execution_change in executor.map(_bls_to_execution_change_builder, executor_kwargs):
                    bls_to_execution_changes.append(bls_to_execution_change)
                    bar.update(1)

        filefolder = os.path.join(folder, f'bls_to_execution_change-{int(time.time())}.json')
        with open_sensitive(filefolder) as f:
            json.dump(bls_to_execution_changes, f)
        return filefolder
