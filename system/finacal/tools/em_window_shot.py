# -*- coding: utf-8 -*-
"""东财客户端窗口截图工具（纯 ctypes Win32，零第三方依赖）。

用法：
  python em_window_shot.py <输出.bmp> [窗口标题关键词]
不带关键词时列出 mainfree.exe 全部可见窗口并抓最大的一张。
"""
import ctypes
import ctypes.wintypes as wt
import os
import struct
import sys
import time

u32 = ctypes.windll.user32
k32 = ctypes.windll.kernel32
g32 = ctypes.windll.gdi32
u32.SetProcessDPIAware()

PW_RENDERFULLCONTENT = 2


def find_pids(name):
    TH32CS_SNAPPROCESS = 2

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD),
                    ("th32ProcessID", wt.DWORD), ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                    ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                    ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wt.DWORD), ("szExeFile", ctypes.c_char * 260)]

    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    pe = PE()
    pe.dwSize = ctypes.sizeof(PE)
    pids = []
    ok = k32.Process32First(snap, ctypes.byref(pe))
    while ok:
        if pe.szExeFile.decode(errors="ignore").lower() == name.lower():
            pids.append(pe.th32ProcessID)
        ok = k32.Process32Next(snap, ctypes.byref(pe))
    k32.CloseHandle(snap)
    return pids


def list_windows(pids):
    EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    wins = []

    def cb(h, _):
        pid = wt.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids and u32.IsWindowVisible(h):
            n = ctypes.create_unicode_buffer(256)
            u32.GetWindowTextW(h, n, 256)
            r = wt.RECT()
            u32.GetWindowRect(h, ctypes.byref(r))
            w, hh = r.right - r.left, r.bottom - r.top
            if w > 150 and hh > 120:
                wins.append({"hwnd": h, "title": n.value, "rect": (r.left, r.top, w, hh),
                             "area": w * hh, "iconic": bool(u32.IsIconic(h))})
        return True

    u32.EnumWindows(EnumProc(cb), 0)
    wins.sort(key=lambda x: -x["area"])
    return wins


def print_window(hwnd, path):
    r = wt.RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    if w <= 0 or h <= 0:
        return False, "bad rect"

    class BMI(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                    ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG),
                    ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

    hdc = u32.GetWindowDC(hwnd)
    mem = g32.CreateCompatibleDC(hdc)
    bmi = BMI(ctypes.sizeof(BMI), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)  # 负高=自上而下
    bits = ctypes.c_void_p()
    bmp = g32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    if not bmp:
        u32.ReleaseDC(hwnd, hdc)
        g32.DeleteDC(mem)
        return False, "CreateDIBSection failed"
    old = g32.SelectObject(mem, bmp)
    ok = u32.PrintWindow(hwnd, mem, PW_RENDERFULLCONTENT)
    row = w * 4
    data = ctypes.string_at(bits, row * h) if ok else b""
    # 空图检测（全黑/全同色）：采样 64 个点
    sample = data[:row:97 * 4] + data[len(data) // 2::97 * 4]
    blank = ok and len(set(sample[i:i + 4] for i in range(0, len(sample) - 3, 4))) <= 1
    g32.SelectObject(mem, old)
    g32.DeleteObject(bmp)
    g32.DeleteDC(mem)
    u32.ReleaseDC(hwnd, hdc)
    if not ok or blank:
        return False, "PrintWindow 空/失败 (ok=%s)" % ok

    # BMP：文件头 14B + 信息头 40B + 32bit 自上而下像素
    off = 54
    size = off + len(data)
    fh = struct.pack("<2sIHHI", b"BM", size, 0, 0, off)
    ih = struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 32, 0, len(data), 0, 0, 0, 0)
    with open(path, "wb") as f:
        f.write(fh + ih + data)
    return True, "%dx%d" % (w, h)


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.environ.get("TEMP", "."), "_em_win.bmp")
    key = sys.argv[2] if len(sys.argv) > 2 else ""
    pids = find_pids("mainfree.exe")
    print("mainfree pids:", pids)
    wins = list_windows(pids)
    for w in wins[:10]:
        print("  hwnd=0x%X iconic=%s area=%s rect=%s title=%r" %
              (w["hwnd"], w["iconic"], w["area"], w["rect"], w["title"]))
    if not wins:
        print("NO WINDOW")
        return 1
    target = next((w for w in wins if key and key in w["title"]), wins[0])
    if target["iconic"]:
        u32.ShowWindow(target["hwnd"], 9)  # SW_RESTORE
        time.sleep(0.8)
        print("restored iconic window")
    ok, msg = print_window(target["hwnd"], out)
    print("SHOT %s -> %s (%s)" % ("OK" if ok else "FAIL", out, msg))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
