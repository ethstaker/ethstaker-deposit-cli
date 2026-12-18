import os
import sys


def physical_cores(sysfs: str = '/sys/devices/system/cpu') -> list[list[int]]:
    '''
    The physical CPU cores this process may run on, each as the logical CPUs (SMT threads) it holds, lowest first.
    '''
    if sys.platform == 'linux':
        cores: dict[str, list[int]] = {}
        for cpu in sorted(os.sched_getaffinity(0)):
            try:
                with open(f'{sysfs}/cpu{cpu}/topology/thread_siblings_list', encoding='utf-8') as f:
                    siblings = f.read().strip()
            except OSError:
                siblings = str(cpu)
            cores.setdefault(siblings, []).append(cpu)
        return list(cores.values())
    if sys.platform == 'win32':
        import ctypes

        class LogicalProcessorInformation(ctypes.Structure):  # SYSTEM_LOGICAL_PROCESSOR_INFORMATION
            _fields_ = [('mask', ctypes.c_size_t), ('relationship', ctypes.c_int), ('union', ctypes.c_ulonglong * 2)]

        kernel32 = ctypes.windll.kernel32
        size = ctypes.c_ulong(0)
        kernel32.GetLogicalProcessorInformation(None, ctypes.byref(size))
        infos = (LogicalProcessorInformation * (size.value // ctypes.sizeof(LogicalProcessorInformation)))()
        if kernel32.GetLogicalProcessorInformation(infos, ctypes.byref(size)):
            # shortcut: processor group 0 only, at most 64 logical CPUs; use processor groups if bigger machines matter
            return [[cpu for cpu in range(64) if info.mask >> cpu & 1] for info in infos if info.relationship == 0]
    # macOS cannot tell, and on Apple silicon, its only leanXMSS platform, every core is one thread
    return [[cpu] for cpu in range(os.cpu_count() or 1)]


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
