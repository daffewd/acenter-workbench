# -*- coding: utf-8 -*-
"""List all python.exe processes with full image paths (find finacal venv instances)."""
import ctypes
from ctypes import wintypes

psapi = ctypes.WinDLL('Psapi.dll')
k32 = ctypes.WinDLL('kernel32.dll')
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
for i in range(count):
    pid = arr[i]
    if not pid:
        continue
    h = k32.OpenProcess(0x1000, False, pid)
    if not h:
        continue
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            p = buf.value
            if p.lower().endswith('\\python.exe') or p.lower().endswith('\\pythonw.exe'):
                print(pid, p)
    finally:
        k32.CloseHandle(h)
