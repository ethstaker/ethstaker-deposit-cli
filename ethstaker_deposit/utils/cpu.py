import os
import struct
import sys


def physical_cores(sysfs: str = '/sys/devices/system/cpu',
                   intel_p_cores: str = '/sys/devices/cpu_core/cpus') -> list[list[int]]:
    '''
    The physical CPU cores this process may run on, each as the logical CPUs (SMT threads) it holds, lowest first.
    On a CPU with performance and efficiency cores, only its performance cores: an efficiency core builds a leanXMSS
    key far slower, and the last keys of a batch would hold up the whole batch.
    '''
    if sys.platform == 'linux':
        groups: dict[str, list[int]] = {}
        for cpu in sorted(os.sched_getaffinity(0)):
            try:
                with open(f'{sysfs}/cpu{cpu}/topology/thread_siblings_list', encoding='utf-8') as f:
                    siblings = f.read().strip()
            except OSError:
                siblings = str(cpu)
            groups.setdefault(siblings, []).append(cpu)
        return _linux_performance_cores(list(groups.values()), sysfs, intel_p_cores)
    if sys.platform == 'win32':
        windows_cores = _windows_performance_cores()
        if windows_cores:
            return windows_cores
    if sys.platform == 'darwin':
        # Apple silicon, the only macOS leanXMSS platform, has one thread per core and cannot pin: count only
        return [[cpu] for cpu in range(_macos_performance_core_count() or os.cpu_count() or 1)]
    return [[cpu] for cpu in range(os.cpu_count() or 1)]


def _cpu_list(text: str) -> set[int]:
    '''The CPUs of a Linux CPU list such as `0-7,16-23`.'''
    cpus: set[int] = set()
    for part in text.strip().split(','):
        if part:
            first, _, last = part.partition('-')
            cpus.update(range(int(first), int(last or first) + 1))
    return cpus


def _linux_performance_cores(cores: list[list[int]], sysfs: str, intel_p_cores: str) -> list[list[int]]:
    '''
    Of `cores`, the performance cores: those Intel lists as its P-cores, or else those within 80% of the highest
    `cpu_capacity`, as on Arm big.LITTLE and AMD Zen 5c. 80% and not the highest alone: preferred cores of one type
    differ a little. All of `cores` when this cannot tell, or when the process may run on efficiency cores only.
    '''
    try:
        with open(intel_p_cores, encoding='utf-8') as f:
            p_cpus = _cpu_list(f.read())
        performance = [core for core in cores if core[0] in p_cpus]
    except (OSError, ValueError):
        try:
            capacities = []
            for core in cores:
                with open(f'{sysfs}/cpu{core[0]}/cpu_capacity', encoding='utf-8') as f:
                    capacities.append(int(f.read()))
        except (OSError, ValueError):
            return cores
        highest = max(capacities, default=0)
        performance = [core for core, capacity in zip(cores, capacities, strict=True) if capacity * 5 >= highest * 4]
    return performance or cores


def _windows_performance_cores() -> list[list[int]]:
    '''
    The cores of the highest efficiency class, as Windows reports it: the P-cores, or every core when they are all
    alike. Empty when Windows cannot tell.
    '''
    if sys.platform != 'win32':
        return []
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    kernel32.GetLogicalProcessorInformationEx.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    size = wintypes.DWORD(0)
    kernel32.GetLogicalProcessorInformationEx(0, None, ctypes.byref(size))  # 0: RelationProcessorCore
    buffer = ctypes.create_string_buffer(size.value)
    if not kernel32.GetLogicalProcessorInformationEx(0, buffer, ctypes.byref(size)):
        return []
    return _performance_cores_of_processor_info(buffer.raw[:size.value], ctypes.sizeof(ctypes.c_void_p))


def _performance_cores_of_processor_info(info: bytes, pointer_size: int) -> list[list[int]]:
    '''
    The cores of the highest efficiency class in `info`, the SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX records of
    Windows' processor cores: each Relationship, Size, then PROCESSOR_RELATIONSHIP: Flags, EfficiencyClass, 20 reserved
    bytes, GroupCount and GroupMask, each a pointer-sized KAFFINITY mask, its group and 3 reserved words.
    '''
    mask_format = 'Q' if pointer_size == 8 else 'I'
    classes, offset = [], 0
    while offset < len(info):
        record_size, efficiency_class = struct.unpack_from('<4xIxB', info, offset)
        group_count = struct.unpack_from('<H', info, offset + 30)[0]
        for group in range(group_count):
            mask, group_number = struct.unpack_from(f'<{mask_format}H', info, offset + 32 + group * (pointer_size + 8))
            # shortcut: processor group 0 only, at most 64 logical CPUs; use processor groups if bigger machines matter
            if group_number == 0 and mask:
                classes.append((efficiency_class, [cpu for cpu in range(64) if mask >> cpu & 1]))
        if record_size == 0:
            break
        offset += record_size
    highest = max((efficiency_class for efficiency_class, _ in classes), default=0)
    return [core for efficiency_class, core in classes if efficiency_class == highest]


def _macos_performance_core_count() -> int:
    '''The performance cores of Apple silicon, or 0 when macOS does not say.'''
    import ctypes

    count, size = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
    libc = ctypes.CDLL(None)
    libc.sysctlbyname.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p,
                                  ctypes.c_size_t]
    if libc.sysctlbyname(b'hw.perflevel0.physicalcpu', ctypes.byref(count), ctypes.byref(size), None, 0) != 0:
        return 0
    return count.value


def pin_to_cpus(cpus: list[int]) -> None:
    '''
    Restricts this process, and the threads it starts, to the logical CPUs `cpus`. macOS cannot pin and does not.
    '''
    if sys.platform == 'linux':
        os.sched_setaffinity(0, cpus)
    elif sys.platform == 'win32':
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetProcessAffinityMask.argtypes = [wintypes.HANDLE, ctypes.c_size_t]
        kernel32.SetProcessAffinityMask(kernel32.GetCurrentProcess(), sum(1 << cpu for cpu in cpus))


def lower_priority() -> None:
    '''
    Gives this process, and the threads it starts, the lowest CPU priority: a validating node on the same machine
    must not starve.
    '''
    if sys.platform == 'win32':
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), 0x40)  # IDLE_PRIORITY_CLASS
    else:
        os.nice(19)


def allocate_cpus(num_keys: int, cores: list[list[int]], multithreaded: bool) -> list[list[int]]:
    '''
    The logical CPUs of each key build that runs at once, at most one build per physical core of `cores`. With
    `multithreaded`, each build gets its whole cores, SMT threads included, and with fewer keys than cores the cores
    are shared out, the first keys taking one more each when they do not divide evenly. Without it, each build gets
    one thread of its first core.
    '''
    workers = min(num_keys, len(cores))
    if workers < 1:
        return []
    share, extra = divmod(len(cores), workers)
    groups, start = [], 0
    for key in range(workers):
        groups.append(cores[start:start + share + (key < extra)])
        start += share + (key < extra)
    if not multithreaded:
        return [group[0][:1] for group in groups]
    return [[cpu for core in group for cpu in core] for group in groups]
