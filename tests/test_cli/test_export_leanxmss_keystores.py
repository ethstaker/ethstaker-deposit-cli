import concurrent.futures
from multiprocessing import Process
import os
import signal
import sys
import time
from types import SimpleNamespace
from multiprocessing.pool import ThreadPool
import threading

import pytest

from ethstaker_deposit import credentials as credentials_module
from ethstaker_deposit.cli import generate_keys
from ethstaker_deposit.credentials import Credential, CredentialList
from ethstaker_deposit.exceptions import KeystoreCheckError, ValidationError
from ethstaker_deposit.settings import EphemerySetting, HoodiSetting, MainnetSetting
from ethstaker_deposit.utils.constants import ETH2GWEI

MNEMONIC = 'abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about'


def credential_list(num_keys: int, chain_setting=MainnetSetting, devnet_leanxmss_leaves=None,
                    max_threads=None) -> CredentialList:
    return CredentialList([
        Credential(
            mnemonic=MNEMONIC,
            mnemonic_password='',
            index=index,
            amount=32 * ETH2GWEI,
            chain_setting=chain_setting,
            hex_withdrawal_address='0x00000000219ab540356cBB839Cbe05303d7705Fa',
            devnet_leanxmss_leaves=devnet_leanxmss_leaves,
            max_threads=max_threads,
        )
        for index in range(num_keys)
    ])


@pytest.fixture
def exports(monkeypatch, gpu_test_inline) -> list[bool]:
    '''
    Records leanXMSS exports instead of building keys, which takes hours for a full key.
    '''
    def no_gpu(limit, waiting):
        raise generate_keys.GpuError('No usable GPU.')

    calls: list[bool] = []
    monkeypatch.setattr(generate_keys, 'open_devices', no_gpu)  # whatever this machine has
    monkeypatch.setattr(CredentialList, 'export_keystores', lambda self, **kwargs: calls.append(kwargs['pq']) or [])
    return calls


def test_full_keygen_warns_measured_time(monkeypatch, capsys, exports) -> None:
    monkeypatch.setattr(generate_keys.os, 'cpu_count', lambda: 16)
    monkeypatch.setattr(generate_keys, 'leanxmss_key_seconds', lambda max_threads: 15 * 3600 + 20 * 60)
    generate_keys.export_leanxmss_keystores(credential_list(3), 'password', 'folder', 0)
    output = capsys.readouterr().out
    # One at a time: 3 times the 15 h 20 min this machine measured, in the memory of one
    assert 'about 46 h 0 min for 3 key(s), using up to about 0.6 GB of memory' in output
    assert '--devnet_leanxmss_leaves' in output
    assert 'GPU' not in output  # there is none
    assert exports == [True]


@pytest.mark.parametrize('cpus, max_threads, gb', [
    (54, None, '0.6'), (128, None, '1.5'), (128, 64, '0.8'), (128, 4, '0.6'), (None, None, '0.6'),
])
def test_full_keygen_is_estimated_for_its_threads(monkeypatch, capsys, exports, cpus, max_threads, gb) -> None:
    monkeypatch.setattr(generate_keys.os, 'cpu_count', lambda: cpus)
    timed = []
    monkeypatch.setattr(generate_keys, 'leanxmss_key_seconds', lambda threads: timed.append(threads) or 3600)
    generate_keys.export_leanxmss_keystores(credential_list(1, max_threads=max_threads), 'password', 'folder', 0)
    assert f'using up to about {gb} GB of memory' in capsys.readouterr().out
    assert timed == [max_threads]


def _crash(*args) -> None:
    os._exit(1)  # as a crash does, without an exception


def _hang(*args) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(600)


class FakeGpu:
    def __init__(self, name: str, seconds: float):
        self.name, self.seconds, self.closed = name, seconds, False

    def close(self) -> None:
        self.closed = True


def test_gpu_keygen_warns_measured_time(monkeypatch, capsys, exports) -> None:
    gpus = [FakeGpu('cuda:0 (Fast GPU)', 5 * 60), FakeGpu('cuda:1 (Slow GPU)', 10 * 60)]

    def open_devices(limit, waiting):
        assert limit == 3  # no more GPUs than keys
        waiting('cuda:1')
        return gpus

    monkeypatch.setattr(generate_keys, 'leanxmss_key_seconds', None)  # the CPU is not timed
    monkeypatch.setattr(generate_keys, 'open_devices', open_devices)
    monkeypatch.setattr(generate_keys, 'leanxmss_key_gpu_seconds', lambda device: device.seconds)
    monkeypatch.setattr(CredentialList, 'export_keystores',
                        lambda self, **kwargs: exports.append(kwargs['gpu_devices']) or [])
    generate_keys.export_leanxmss_keystores(credential_list(3), 'password', 'folder', 0, use_gpu=True)
    output = capsys.readouterr().out
    assert 'Waiting for another run that is using cuda:1 to finish.' in output
    # The fast GPU builds keys 1 and 3 while the slow one builds key 2
    assert 'on cuda:0 (Fast GPU), cuda:1 (Slow GPU) takes about 10 min for 3 key(s)' in output
    assert 'up to about 2.5 GB of RAM' in output
    assert exports == [gpus]
    assert all(gpu.closed for gpu in gpus)


@pytest.mark.parametrize('gpu_hours, cpu_hours, times, framed', [
    ([1.99], None, None, False),  # fast enough: the CPU is not timed
    ([3, 3], None, None, False),  # 2 GPUs build 2 keys in 3 hours, 1.5 hours per key
    ([2], 1.5, 'CPU: 3 h 0 min\nGPU: 4 h 0 min', True),
    ([2.15], 2, 'CPU: 4 h 0 min\nGPU: 4 h 18 min', False),  # neck and neck
    ([2.25], 2, 'CPU: 4 h 0 min\nGPU: 4 h 30 min', True),
    ([2], 5, 'CPU: 10 h 0 min\nGPU: 4 h 0 min', False),
])
def test_slow_gpu_is_compared_with_cpu(monkeypatch, capsys, exports, gpu_hours, cpu_hours, times, framed) -> None:
    gpus = [FakeGpu('gpu', hours * 3600) for hours in gpu_hours]
    monkeypatch.setattr(generate_keys, 'open_devices', lambda limit, waiting: gpus)
    monkeypatch.setattr(generate_keys, 'leanxmss_key_gpu_seconds', lambda device: device.seconds)
    monkeypatch.setattr(generate_keys, 'leanxmss_key_seconds', None if cpu_hours is None else lambda: cpu_hours * 3600)
    generate_keys.export_leanxmss_keystores(credential_list(2), 'password', 'folder', 0, use_gpu=True)
    output = capsys.readouterr().out
    frame = '!' * 72
    assert ('CPU:' in output) == (times is not None)
    if times is not None:
        assert times in output
    assert (f'{frame}\n{times}\n{frame}' in output) == framed
    assert exports == [True]  # the GPU builds the keys either way


@pytest.mark.parametrize('gpu_hours, gpu_time, framed', [
    (1, '1 h 0 min', True),
    (3.5, '3 h 30 min', True),
    (3.75, '3 h 45 min', False),  # neck and neck
    (9, '9 h 0 min', False),
])
def test_cpu_is_compared_with_idle_gpu(monkeypatch, capsys, exports, gpu_hours, gpu_time, framed) -> None:
    gpu = FakeGpu('gpu', gpu_hours * 3600)
    monkeypatch.setattr(generate_keys, 'open_devices', lambda limit, waiting: [gpu])
    monkeypatch.setattr(generate_keys, 'leanxmss_key_gpu_seconds', lambda device: device.seconds)
    monkeypatch.setattr(generate_keys, 'leanxmss_key_seconds', lambda max_threads: 4 * 3600)
    monkeypatch.setattr(CredentialList, 'export_keystores',
                        lambda self, **kwargs: exports.append((kwargs['gpu_devices'], gpu.closed)) or [])
    generate_keys.export_leanxmss_keystores(credential_list(1), 'password', 'folder', 0)
    output = capsys.readouterr().out
    times, frame = f'CPU: 4 h 0 min\nGPU: {gpu_time}', '!' * 72
    assert times in output
    assert (f'{frame}\n{times}\n{frame}' in output) == framed
    assert exports == [([], True)]  # built on the CPU, with the GPU free again


def test_cpu_keygen_ignores_a_gpu_in_use_or_broken(monkeypatch, capsys, exports) -> None:
    monkeypatch.setattr(generate_keys, 'leanxmss_key_seconds', lambda max_threads: 4 * 3600)
    monkeypatch.setattr(generate_keys, 'open_devices',
                        lambda limit, waiting: waiting('cuda:0') or pytest.fail('waited for the GPU'))
    generate_keys.export_leanxmss_keystores(credential_list(1), 'password', 'folder', 0)

    def broken(device):
        raise generate_keys.GpuError('hashed a node differently')

    gpu = FakeGpu('gpu', 0)
    monkeypatch.setattr(generate_keys, 'open_devices', lambda limit, waiting: [gpu])
    monkeypatch.setattr(generate_keys, 'leanxmss_key_gpu_seconds', broken)
    generate_keys.export_leanxmss_keystores(credential_list(1), 'password', 'folder', 0)
    assert 'GPU' not in capsys.readouterr().out
    assert gpu.closed and exports == [True, True]


@pytest.mark.parametrize('use_gpu', [True, False])
@pytest.mark.parametrize('failure, warning', [
    (_crash, 'The GPU speed test crashed'),
    (_hang, 'The GPU speed test did not finish in 1 min'),
])
def test_crashing_or_hanging_gpu_driver_gives_a_warning(monkeypatch, capsys, exports, failure, warning,
                                                        use_gpu) -> None:
    started = []

    def process(**kwargs):
        started.append(Process(**kwargs))
        return started[0]

    monkeypatch.setattr(generate_keys, 'Process', process)
    monkeypatch.setattr(generate_keys, '_time_gpus', failure)
    monkeypatch.setattr(generate_keys, 'GPU_TEST_TIMEOUT', 1 if failure is _hang else 60)
    monkeypatch.setattr(generate_keys, 'open_devices', lambda *args: pytest.fail('opened the GPU after a failure'))
    monkeypatch.setattr(generate_keys, 'leanxmss_key_seconds', lambda max_threads: 4 * 3600)
    if use_gpu:
        with pytest.raises(ValidationError, match=f'{warning}.*without --use-gpu'):
            generate_keys.export_leanxmss_keystores(credential_list(1), 'password', 'folder', 0, use_gpu=True)
        assert exports == []
    else:
        generate_keys.export_leanxmss_keystores(credential_list(1), 'password', 'folder', 0)
        assert f'WARNING: {warning}' in capsys.readouterr().out
        assert exports == [True]
    started[0].join(20)
    assert started[0].exitcode is not None  # not left running


def test_gpu_test_time_limit(monkeypatch, capsys, gpu_test_inline) -> None:
    messages, limits = ['cuda:1', 2, [7.0]], []
    receiver = SimpleNamespace(poll=lambda limit: limits.append(limit) or True, recv=lambda: messages.pop(0),
                               close=lambda: None)
    monkeypatch.setattr(generate_keys, 'Pipe', lambda duplex: (receiver, SimpleNamespace(close=lambda: None)))
    monkeypatch.setattr(generate_keys, '_time_gpus', lambda *args: None)
    assert generate_keys.time_gpus(2, [], 'Waiting for {device}') == [7.0]
    assert limits == [300, None, 600]  # to open them, none while another run uses one, for each of the two
    assert capsys.readouterr().out == 'Waiting for cuda:1\n'


def test_gpu_keygen_without_gpu_stops_before_building(exports) -> None:
    with pytest.raises(ValidationError, match='No usable GPU'):
        generate_keys.export_leanxmss_keystores(credential_list(1), 'password', 'folder', 0, use_gpu=True)
    assert exports == []


def test_gpu_keygen_reuses_caller_devices_without_closing(monkeypatch, exports) -> None:
    gpus = [FakeGpu('cuda:0 (Fast GPU)', 5 * 60)]
    monkeypatch.setattr(generate_keys, 'open_devices', lambda *args: pytest.fail('reopened GPU'))
    monkeypatch.setattr(generate_keys, 'leanxmss_key_gpu_seconds', lambda device: device.seconds)
    monkeypatch.setattr(CredentialList, 'export_keystores',
                        lambda self, **kwargs: exports.append(kwargs['gpu_devices']) or [])
    generate_keys.export_leanxmss_keystores(
        credential_list(1), 'password', 'folder', 0, use_gpu=True, devices=gpus, gpu_seconds=300)
    assert exports == [gpus]
    assert not gpus[0].closed


def test_devnet_keygen_warns_devnet_only(capsys, exports) -> None:
    generate_keys.export_leanxmss_keystores(credential_list(1, devnet_leanxmss_leaves=16), 'password', 'folder', 0)
    output = capsys.readouterr().out
    assert 'DEVNET ONLY' in output and 'hours' not in output
    assert exports == [True]


def test_unsupported_chain_skips(capsys, exports) -> None:
    generate_keys.export_leanxmss_keystores(credential_list(1, EphemerySetting), 'password', 'folder', 0)
    assert 'No leanXMSS keystores were created' in capsys.readouterr().out
    assert exports == []


def test_devnet_without_genesis_validators_root_is_refused(exports) -> None:
    setting = MainnetSetting._replace(NETWORK_NAME='devnet', GENESIS_VALIDATORS_ROOT=None)
    with pytest.raises(ValidationError, match='genesis_validator_root'):
        generate_keys.export_leanxmss_keystores(credential_list(1, setting, 16), 'password', 'folder', 0)
    assert exports == []


def test_unavailable_library_skips(monkeypatch, capsys, exports) -> None:
    monkeypatch.setattr(generate_keys, 'leanxmss_available', lambda: False)
    generate_keys.export_leanxmss_keystores(credential_list(1), 'password', 'folder', 0)
    assert 'eth-xmss-vrf' in capsys.readouterr().out
    assert exports == []


def test_failed_verification_raises(monkeypatch, exports) -> None:
    def export_keystores(self, **kwargs):
        raise KeystoreCheckError('folder/keystore.json')

    monkeypatch.setattr(CredentialList, 'export_keystores', export_keystores)
    with pytest.raises(ValidationError, match='Failed to verify the leanXMSS keystores.\nfolder/keystore.json'):
        generate_keys.export_leanxmss_keystores(credential_list(1, devnet_leanxmss_leaves=16), 'password', 'f', 0)


@pytest.mark.parametrize('seconds, expected', [
    (0, '1 min'), (-5, '1 min'), (59, '1 min'), (61, '2 min'), (3600, '1 h 0 min'), (3601, '1 h 1 min'),
    (17 * 3600, '17 h 0 min'),
])
def test_format_duration_rounds_up(seconds, expected) -> None:
    assert credentials_module.format_duration(seconds) == expected


def test_run_key_jobs_one_key_at_a_time(monkeypatch) -> None:
    # Threads stand in for the worker processes, which would not see these patches
    monkeypatch.setattr(credentials_module, '_keys_built', None)  # restores it: _init_key_worker sets it here
    pools = []

    def pool(workers=None, initializer=None, initargs=()):
        pools.append(workers)
        return ThreadPool(workers, initializer, initargs)
    monkeypatch.setattr(credentials_module.multiprocessing, 'Pool', pool)
    monkeypatch.setattr(credentials_module.signal, 'signal', lambda *args: None)  # main thread only
    lowered: list[None] = []
    monkeypatch.setattr(credentials_module, 'lower_priority', lambda: lowered.append(None))
    monkeypatch.setattr(credentials_module, '_leanxmss_baseline', lambda max_threads: 0.001 * (max_threads or 1))
    monkeypatch.setattr(credentials_module, '_vrf_baseline', lambda max_threads: 0.002 * (max_threads or 1))

    def job(kwargs):
        return f"keystore-{kwargs['index']}"

    assert credentials_module.run_key_jobs(job, [{'index': i} for i in range(5)], 'label', 60) == [
        f'keystore-{i}' for i in range(5)]
    assert pools == [1] and len(lowered) == 1

    # The baseline runs as the builds do, scaled from its 2^22 leaves to 2^32
    assert credentials_module.leanxmss_key_seconds() == pytest.approx(0.001 * 1024)
    assert credentials_module.leanxmss_key_seconds(vrf=True) == pytest.approx(0.002 * 1024)
    assert credentials_module.leanxmss_key_seconds(3) == pytest.approx(0.003 * 1024)
    assert credentials_module.leanxmss_key_seconds(3, vrf=True) == pytest.approx(0.006 * 1024)
    assert pools == [1] * 5 and len(lowered) == 5

    # Without a time per job, a job per CPU, or as many as asked for
    assert credentials_module.run_key_jobs(job, [{'index': i} for i in range(3)], 'label') == [
        f'keystore-{i}' for i in range(3)]
    assert credentials_module.run_key_jobs(job, [{'index': 7}], 'label', workers=1) == ['keystore-7']
    assert pools == [1] * 5 + [None, 1] and len(lowered) == 5


def test_run_key_jobs_shows_what_is_built(monkeypatch, capsys) -> None:
    # Two keys estimated at 2 hours each take 1 hour each: the progress at each time in seconds
    steps = [(0, 0, 0), (59, 0, 1), (900, 0, 25), (1800, 0, 50), (3600, 0, 100), (4500, 1, 25), (7199, 1, 99),
             (7200, 1, 100)]
    clock, step, shown = [0], [threading.Event() for _ in steps], [threading.Event() for _ in steps]
    current = []

    def job(index):
        for number, (_, key, percent) in enumerate(steps):
            if key == index:
                step[number].wait(10)
                credentials_module.report_progress(percent, 100)
                shown[number].set()
        return index

    def sleep(seconds):
        number = len(current)
        if number < len(steps):
            current.append(number)
            step[number].set()
            assert shown[number].wait(10)
            clock[0] = steps[number][0]
        else:
            real_sleep(0.01)

    real_sleep = time.sleep
    monkeypatch.setattr(credentials_module, '_init_key_worker',
                        lambda built: monkeypatch.setattr(credentials_module, '_keys_built', built))
    monkeypatch.setattr(credentials_module.multiprocessing, 'Pool', ThreadPool)
    monkeypatch.setattr(credentials_module, 'time', SimpleNamespace(sleep=sleep, monotonic=lambda: clock[0]))
    assert credentials_module.run_key_jobs(job, [0, 1], 'label', 7200) == [0, 1]
    label, *lines = capsys.readouterr().out.splitlines()
    assert label == 'label'
    assert [line.split(']')[1].split(maxsplit=1) for line in lines] == [
        ['0%', 'est time remaining: 4 h 0 min'],  # the estimate, as at 59 seconds, still at 0%
        ['12%', 'est time remaining: 1 h 45 min'],  # from the speed so far
        ['25%', 'est time remaining: 1 h 30 min'],
        ['50%', 'est time remaining: 1 h 0 min'],
        ['62%', 'est time remaining: 45 min'],
        ['99%', 'est time remaining: 1 min'],
        ['100%'],
    ]


def test_benchmark_shows_what_is_built(monkeypatch, capsys) -> None:
    updates = []

    def baseline(max_threads):
        for done in (1, 2, 4):
            credentials_module.report_progress(done, 4)
            updates.append(credentials_module._keys_built.value)
        return 1.0

    monkeypatch.setattr(credentials_module, '_init_key_worker',
                        lambda built: monkeypatch.setattr(credentials_module, '_keys_built', built))
    monkeypatch.setattr(credentials_module.multiprocessing, 'Pool', ThreadPool)
    monkeypatch.setattr(credentials_module, '_leanxmss_baseline', baseline)
    assert credentials_module.leanxmss_key_seconds() == 1024
    assert updates == [0.25, 0.5, 1]


def test_report_progress_outside_a_key_worker() -> None:
    credentials_module.report_progress(1, 2)
    assert credentials_module._keys_built is None


@pytest.mark.parametrize('leaves, workers', [(None, 1), (16, None)])
def test_full_keys_are_checked_one_at_a_time(monkeypatch, leaves, workers) -> None:
    pools = []

    def pool(max_workers=None):
        pools.append(max_workers)
        return concurrent.futures.ThreadPoolExecutor(1)

    monkeypatch.setattr(credentials_module.concurrent.futures, 'ProcessPoolExecutor', pool)
    monkeypatch.setattr(credentials_module, '_keystore_verifier', lambda kwargs: True)
    monkeypatch.setattr(Credential, '_get_keystore_key', lambda self, *args: (b'', b''))
    credentials = credential_list(2, HoodiSetting, leaves)
    assert credentials.verify_keystores(['a', 'b'], 'password', pq=True)
    assert credentials.verify_keystores(['a', 'b'], 'password')
    assert pools == [workers, None]  # BLS keystores take little memory


def test_progress_lines_without_a_terminal(monkeypatch, capsys) -> None:
    def work(item, device, progress):
        for _ in range(1000):
            progress(1)
        return item

    # A line per percent, as a container's log only shows whole lines
    assert credentials_module._run_gpu_jobs(work, ['a', 'b'], 1000, 'label', ['gpu']) == ['a', 'b']
    label, *lines = capsys.readouterr().out.splitlines()
    assert label == 'label'
    assert [line.split(']')[1].split()[0] for line in lines] == [f'{percent}%' for percent in range(101)]

    # On a terminal, click's own bar shows it
    monkeypatch.setattr(credentials_module.sys.stdout, 'isatty', lambda: True)
    credentials_module._run_gpu_jobs(work, ['a'], 1000, 'label', ['gpu'])
    assert '%\n' not in capsys.readouterr().out.replace('100%\n', '')


def _die(_: object) -> None:
    os.kill(os.getpid(), signal.SIGKILL)


@pytest.mark.skipif(sys.platform == 'win32', reason='no SIGKILL')
@pytest.mark.parametrize('key_seconds', [None, 3600])
def test_killed_worker_ends_the_run(key_seconds) -> None:
    with pytest.raises(ValidationError, match='ran out of memory'):
        credentials_module.run_key_jobs(_die, [{}], 'label', key_seconds, workers=1)


@pytest.mark.parametrize('key_seconds', [None, 3600])
def test_another_process_that_ends_does_not_end_the_run(key_seconds) -> None:
    # As the killed GPU speed test, which can take a moment to end
    other = Process(target=time.sleep, args=(1,))
    other.start()
    try:
        credentials_module.run_key_jobs(time.sleep, [3], 'label', key_seconds, workers=1)
        assert not other.is_alive()
    finally:
        other.kill()
