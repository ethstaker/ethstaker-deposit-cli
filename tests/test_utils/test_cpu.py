import os
import sys
from pathlib import Path

import pytest

import struct

from ethstaker_deposit.utils.cpu import _performance_cores_of_processor_info, allocate_cpus, physical_cores


@pytest.mark.skipif(sys.platform != 'linux', reason='reads the Linux CPU topology')
def test_physical_cores_groups_smt_threads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for cpu, siblings in ((0, '0,2'), (1, '1,3'), (2, '0,2'), (3, '1,3')):
        (tmp_path / f'cpu{cpu}' / 'topology').mkdir(parents=True)
        (tmp_path / f'cpu{cpu}' / 'topology' / 'thread_siblings_list').write_text(f'{siblings}\n')
    # CPU 4 has no topology: a core of its own
    monkeypatch.setattr(os, 'sched_getaffinity', lambda pid: {4, 3, 2, 1, 0})
    assert physical_cores(str(tmp_path), str(tmp_path / 'no_cpu_core')) == [[0, 2], [1, 3], [4]]


@pytest.mark.skipif(sys.platform != 'linux', reason='reads the Linux CPU topology')
def test_physical_cores_only_allowed_cpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for cpu, siblings in ((0, '0-1'), (1, '0-1'), (2, '2-3'), (3, '2-3')):
        (tmp_path / f'cpu{cpu}' / 'topology').mkdir(parents=True)
        (tmp_path / f'cpu{cpu}' / 'topology' / 'thread_siblings_list').write_text(siblings)
    monkeypatch.setattr(os, 'sched_getaffinity', lambda pid: {1, 2, 3})
    assert physical_cores(str(tmp_path), str(tmp_path / 'no_cpu_core')) == [[1], [2, 3]]


def _hybrid_sysfs(tmp_path: Path, siblings: dict[int, str], capacities: dict[int, int] | None = None) -> str:
    for cpu, sibling_list in siblings.items():
        (tmp_path / f'cpu{cpu}' / 'topology').mkdir(parents=True)
        (tmp_path / f'cpu{cpu}' / 'topology' / 'thread_siblings_list').write_text(sibling_list)
        if capacities is not None:
            (tmp_path / f'cpu{cpu}' / 'cpu_capacity').write_text(f'{capacities[cpu]}\n')
    return str(tmp_path)


@pytest.mark.skipif(sys.platform != 'linux', reason='reads the Linux CPU topology')
def test_physical_cores_intel_p_cores_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 2 P-cores with SMT, CPUs 0-3, and 4 E-cores, CPUs 4-7
    sysfs = _hybrid_sysfs(tmp_path, {0: '0-1', 1: '0-1', 2: '2-3', 3: '2-3', 4: '4', 5: '5', 6: '6', 7: '7'})
    (tmp_path / 'cpu_core').write_text('0-3\n')
    monkeypatch.setattr(os, 'sched_getaffinity', lambda pid: set(range(8)))
    assert physical_cores(sysfs, str(tmp_path / 'cpu_core')) == [[0, 1], [2, 3]]
    # Allowed on E-cores only: those, not nothing
    monkeypatch.setattr(os, 'sched_getaffinity', lambda pid: {6, 7})
    assert physical_cores(sysfs, str(tmp_path / 'cpu_core')) == [[6], [7]]


@pytest.mark.skipif(sys.platform != 'linux', reason='reads the Linux CPU topology')
@pytest.mark.parametrize('capacities, expected', [
    # Arm big.LITTLE, LITTLE cores first, as on the RK3588
    ({0: 414, 1: 414, 2: 1024, 3: 1024}, [[2], [3]]),
    # Preferred cores of one type differ a little: all of them
    ({0: 1024, 1: 960, 2: 870, 3: 1024}, [[0], [1], [2], [3]]),
    # All alike
    ({0: 1024, 1: 1024, 2: 1024, 3: 1024}, [[0], [1], [2], [3]]),
])
def test_physical_cores_by_capacity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capacities: dict[int, int],
                                    expected: list[list[int]]) -> None:
    sysfs = _hybrid_sysfs(tmp_path, {cpu: str(cpu) for cpu in range(4)}, capacities)
    monkeypatch.setattr(os, 'sched_getaffinity', lambda pid: set(range(4)))
    assert physical_cores(sysfs, str(tmp_path / 'no_cpu_core')) == expected


def _processor_core(efficiency_class: int, mask: int, group: int = 0) -> bytes:
    # A 64-bit Windows SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX record of one core in one processor group
    return struct.pack('<IIBB20xHQH6x', 0, 48, 0, efficiency_class, 1, mask, group)


@pytest.mark.parametrize('cores, expected', [
    # 2 P-cores with SMT, class 1, and 2 E-cores, class 0
    ([(1, 0b0011), (1, 0b1100), (0, 0b010000), (0, 0b100000)], [[0, 1], [2, 3]]),
    # All alike: all
    ([(0, 0b01), (0, 0b10)], [[0], [1]]),
])
def test_performance_cores_of_processor_info(cores: list[tuple[int, int]], expected: list[list[int]]) -> None:
    info = b''.join(_processor_core(efficiency_class, mask) for efficiency_class, mask in cores)
    assert _performance_cores_of_processor_info(info, 8) == expected


def test_performance_cores_of_processor_info_group_0_only() -> None:
    info = _processor_core(0, 0b1) + _processor_core(1, 0b1, group=1)
    assert _performance_cores_of_processor_info(info, 8) == [[0]]


def test_physical_cores_of_this_machine() -> None:
    cores = physical_cores()
    cpus = [cpu for core in cores for cpu in core]
    assert cores and len(cpus) == len(set(cpus))


SMT_CORES = [[0, 1], [2, 3], [4, 5], [6, 7], [8, 9], [10, 11], [12, 13], [14, 15]]


@pytest.mark.parametrize('num_keys, cores, multithreaded, expected', [
    # At least as many keys as cores: a core each, with its SMT thread when the build can use it
    (10, SMT_CORES, True, SMT_CORES),
    (8, SMT_CORES, False, [[0], [2], [4], [6], [8], [10], [12], [14]]),
    # Fewer keys: 8 cores for 3 keys are 3, 3 and 2
    (3, SMT_CORES, True, [[0, 1, 2, 3, 4, 5], [6, 7, 8, 9, 10, 11], [12, 13, 14, 15]]),
    (3, SMT_CORES, False, [[0], [6], [12]]),
    (1, SMT_CORES, True, [list(range(16))]),
    (1, SMT_CORES, False, [[0]]),
    # No SMT
    (2, [[0], [1], [2]], True, [[0, 1], [2]]),
    (5, [[0], [1], [2]], False, [[0], [1], [2]]),
    # Nothing to build, or nowhere to build it
    (0, SMT_CORES, True, []),
    (3, [], False, []),
])
def test_allocate_cpus(num_keys: int, cores: list[list[int]], multithreaded: bool,
                       expected: list[list[int]]) -> None:
    assert allocate_cpus(num_keys, cores, multithreaded) == expected
