# -*- coding: utf-8 -*-
"""Replicate routes/qmt.py _proc_exe_paths/_proc_running verbatim and test with live PTrade."""
import os as _os
import subprocess as _subprocess
import time

_PROC_PATHS_CACHE = {}


def _proc_exe_paths(image_name):
    """verbatim copy of routes/qmt.py"""
    now = time.time()
    hit = _PROC_PATHS_CACHE.get(image_name)
    if hit and now - hit[0] < 2.0:
        return hit[1], hit[2]
    paths, ok = [], False
    try:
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
                ok = True
                break
            need = wintypes.DWORD(need.value * 2)
        if ok:
            count = cb.value // ctypes.sizeof(wintypes.DWORD)
            suffix = '\\' + image_name.lower()
            for i in range(count):
                pid = arr[i]
                if not pid:
                    continue
                h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
                if not h:
                    continue
                try:
                    buf = ctypes.create_unicode_buffer(1024)
                    size = wintypes.DWORD(1024)
                    if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                        p = buf.value
                        if p and p.lower().endswith(suffix):
                            paths.append(p)
                finally:
                    k32.CloseHandle(h)
    except Exception as e:
        ok = False
        print('ENUM EXCEPTION: %r' % e)
    _PROC_PATHS_CACHE[image_name] = (now, paths, ok)
    return paths, ok


def _proc_running(exe):
    """verbatim copy of routes/qmt.py (fallback branch prints diagnostic)"""
    exe = (exe or '').strip()
    if not exe:
        return False
    name = _os.path.basename(exe)
    paths, ok = _proc_exe_paths(name)
    print('  [dbg] name=%s ok=%s paths=%s' % (name, ok, paths))
    if ok:
        if _os.path.dirname(exe):
            return any(p.lower() == exe.lower() for p in paths)
        return bool(paths)
    print('  [dbg] FALLBACK to tasklist')
    try:
        out = _subprocess.run(
            ['tasklist', '/FI', 'IMAGENAME eq %s' % name],
            capture_output=True, timeout=6).stdout or b''
        return name.encode('ascii', 'ignore').lower() in out.lower()
    except Exception:
        return False


if __name__ == '__main__':
    print('== ptrade_UAT (should be True) ==')
    r1 = _proc_running(r'D:\program\ptrade_UAT\PTrade.exe')
    print('result:', r1)
    print('== ptrade (should be False) ==')
    r2 = _proc_running(r'D:\program\ptrade\PTrade.exe')
    print('result:', r2)
