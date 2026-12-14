# -*- coding: utf-8 -*-
"""Show creation time of given PIDs (or all python processes) via GetProcessTimes."""
import ctypes
import datetime
import sys
from ctypes import wintypes

k32 = ctypes.WinDLL('kernel32.dll')


def creation_time(pid):
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        ct, et, kt, ut = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
        if not k32.GetProcessTimes(h, ctypes.byref(ct), ctypes.byref(et), ctypes.byref(kt), ctypes.byref(ut)):
            return None
        # FILETIME -> datetime (100ns since 1601-01-01 UTC)
        ts = (ct.dwHighDateTime << 32) | ct.dwLowDateTime
        return datetime.datetime(1601, 1, 1) + datetime.timedelta(microseconds=ts // 10)
    finally:
        k32.CloseHandle(h)


if __name__ == '__main__':
    import os
    pids = [int(x) for x in sys.argv[1:]] or []
    if not pids:
        psapi = ctypes.WinDLL('Psapi.dll')
        need = wintypes.DWORD(4096)
        cb = wintypes.DWORD()
        while True:
            arr = (wintypes.DWORD * need.value)()
            if not psapi.EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(cb)):
                break
            if cb.value < ctypes.sizeof(arr):
                break
            need = wintypes.DWORD(need.value * 2)
        count = cb.value // ctypes.sizeof(wintypes.DWORD)
        pids = [arr[i] for i in range(count) if arr[i]]
    for pid in pids:
        t = creation_time(pid)
        print(pid, t.strftime('%Y-%m-%d %H:%M:%S') if t else '(inaccessible)')
