import os
import sys
from pathlib import Path

import pytest

from ethstaker_deposit.utils.cpu import allocate_cpus, physical_cores


@pytest.mark.skipif(sys.platform != 'linux', reason='reads the Linux CPU topology')
def test_physical_cores_groups_smt_threads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for cpu, siblings in ((0, '0,2'), (1, '1,3'), (2, '0,2'), (3, '1,3')):
        (tmp_path / f'cpu{cpu}' / 'topology').mkdir(parents=True)
        (tmp_path / f'cpu{cpu}' / 'topology' / 'thread_siblings_list').write_text(f'{siblings}\n')
    # CPU 4 has no topology: a core of its own
    monkeypatch.setattr(os, 'sched_getaffinity', lambda pid: {4, 3, 2, 1, 0})
    assert physical_cores(str(tmp_path)) == [[0, 2], [1, 3], [4]]


@pytest.mark.skipif(sys.platform != 'linux', reason='reads the Linux CPU topology')
def test_physical_cores_only_allowed_cpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for cpu, siblings in ((0, '0-1'), (1, '0-1'), (2, '2-3'), (3, '2-3')):
        (tmp_path / f'cpu{cpu}' / 'topology').mkdir(parents=True)
        (tmp_path / f'cpu{cpu}' / 'topology' / 'thread_siblings_list').write_text(siblings)
    monkeypatch.setattr(os, 'sched_getaffinity', lambda pid: {1, 2, 3})
    assert physical_cores(str(tmp_path)) == [[1], [2, 3]]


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
