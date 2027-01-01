"""Windows starts what its task scheduler starts as background work: less processor, disk work behind everybody else's, memory taken away first. The desktop helper is
started that way at logon, and every program it starts inherits it: a search of the old chats took 17 seconds and came back empty, which takes 2 at normal speed
(2026-12-26). Agents work for a person who waits, so the helper and its servers put themselves back to normal. Windows 11 also slows any program without a window to save
power: reading a spoken sentence took 0.75 to 1 second instead of 0.52 (2027-01-01)."""
from __future__ import annotations

import sys

NORMAL_CLASS, IO_PRIORITY, PAGE_PRIORITY = 0x20, 33, 39      # winbase.h; PROCESSINFOCLASS of NtSetInformationProcess
NORMAL_IO, NORMAL_PAGE = 2, 5
POWER_THROTTLING, EXECUTION_SPEED = 4, 1                     # PROCESS_INFORMATION_CLASS; PROCESS_POWER_THROTTLING_STATE


def normal(pid: int | None = None) -> bool:
    """This process (or that one) at the speed any program has that a person starts. What it starts afterwards inherits it."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    kernel, nt = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("ntdll")
    kernel.OpenProcess.restype = kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.SetPriorityClass.argtypes, kernel.CloseHandle.argtypes = [wintypes.HANDLE, wintypes.DWORD], [wintypes.HANDLE]
    kernel.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    nt.NtSetInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.ULONG]
    process = kernel.OpenProcess(0x0200, False, pid) if pid else kernel.GetCurrentProcess()       # 0x0200: PROCESS_SET_INFORMATION
    if not process:
        return False
    try:
        done = bool(kernel.SetPriorityClass(process, NORMAL_CLASS))
        for what, value in ((IO_PRIORITY, NORMAL_IO), (PAGE_PRIORITY, NORMAL_PAGE)):
            number = wintypes.ULONG(value)
            done = nt.NtSetInformationProcess(process, what, ctypes.byref(number), ctypes.sizeof(number)) == 0 and done
        full = (wintypes.ULONG * 3)(1, EXECUTION_SPEED, 0)           # version, what is set, not slowed
        kernel.SetProcessInformation(process, POWER_THROTTLING, ctypes.byref(full), ctypes.sizeof(full))      # older Windows does not know it: that is no failure
        return done
    finally:
        if pid:
            kernel.CloseHandle(process)


if __name__ == "__main__":
    for given in sys.argv[1:]:
        print(given, normal(int(given)))
