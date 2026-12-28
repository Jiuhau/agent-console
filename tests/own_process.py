"""Ends the made-up service of a test by the number it wrote down, and nobody else who has that number by now."""
import ctypes
from ctypes import wintypes
import os
import signal


def end(pid_file):
    """Whether it was still running."""
    try:
        with open(pid_file) as file:
            pid = int(file.read())
        written = os.path.getmtime(pid_file)
    except (OSError, ValueError):
        return False
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # held until the end, so that the number stays this one's
    if not handle:
        return False
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        kernel.GetProcessTimes(handle, *map(ctypes.byref, times))
        began = ((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime) / 1e7 - 11644473600
        if began > written + 1:  # it came later than the note
            return False
        os.kill(pid, signal.SIGTERM)
        return True
    except OSError:
        return False
    finally:
        kernel.CloseHandle(handle)
