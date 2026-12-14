# -*- coding: utf-8 -*-
"""东财客户端窗口输入模拟（纯 ctypes）：focus / key / click。

用法：
  python em_window_input.py focus [标题关键词]
  python em_window_input.py key <combo> [标题关键词]   # alt+t / ctrl+a / enter / esc / f12 / c
  python em_window_input.py click <x> <y> [标题关键词] # 窗口坐标(物理像素，与截图一致)
"""
import ctypes
import ctypes.wintypes as wt
import sys
import time

u32 = ctypes.windll.user32
u32.SetProcessDPIAware()

KEYEVENTF_KEYUP = 2
VK = {"alt": 0x12, "ctrl": 0x11, "shift": 0x10, "enter": 0x0D, "esc": 0x1B,
      "tab": 0x09, "space": 0x20, "back": 0x08, "del": 0x2E,
      "down": 0x28, "up": 0x26, "left": 0x25, "right": 0x27,
      "home": 0x24, "end": 0x23, "pgup": 0x21, "pgdn": 0x22}
VK.update({chr(c): c for c in range(ord('A'), ord('Z') + 1)})
VK.update({chr(c): c for c in range(ord('a'), ord('z') + 1)})
VK.update({str(d): 0x30 + d for d in range(10)})
VK.update({"f%d" % i: 0x6F + i for i in range(1, 13)})  # f1..f12 -> 0x70..0x7B


def find_window(key=""):
    """返回 mainfree.exe 可见窗口里面积最大（或标题匹配）的 hwnd。"""
    k32 = ctypes.windll.kernel32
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
    pids = set()
    ok = k32.Process32First(snap, ctypes.byref(pe))
    while ok:
        if pe.szExeFile.decode(errors="ignore").lower() == "mainfree.exe":
            pids.add(pe.th32ProcessID)
        ok = k32.Process32Next(snap, ctypes.byref(pe))
    k32.CloseHandle(snap)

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
            area = (r.right - r.left) * (r.bottom - r.top)
            if area > 150 * 120:
                wins.append({"hwnd": h, "title": n.value, "area": area,
                             "iconic": bool(u32.IsIconic(h))})
        return True

    u32.EnumWindows(EnumProc(cb), 0)
    wins.sort(key=lambda x: -x["area"])
    if key:
        for w in wins:
            if key in w["title"]:
                return w
    return wins[0] if wins else None


def focus(w):
    if w["iconic"]:
        u32.ShowWindow(w["hwnd"], 9)
        time.sleep(0.5)
    u32.keybd_event(0x12, 0, 0, 0)          # Alt 轻敲解锁前台切换
    u32.SetForegroundWindow(w["hwnd"])
    u32.keybd_event(0x12, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.35)


def tap(vk):
    u32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.03)
    u32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)


def main():
    cmd = sys.argv[1]
    arg = sys.argv[2] if len(sys.argv) > 2 else ""
    wkey = sys.argv[3] if len(sys.argv) > 3 else ""
    w = find_window(wkey)
    if not w:
        print("NO WINDOW")
        return 1
    print("target: 0x%X %r" % (w["hwnd"], w["title"]))

    if cmd == "focus":
        focus(w)
        print("focused")
        return 0
    if cmd == "key":
        focus(w)
        mods, main = [], arg.lower()
        parts = main.split("+")
        main = parts[-1]
        mods = parts[:-1]
        time.sleep(0.15)
        for m in mods:
            u32.keybd_event(VK[m], 0, 0, 0)
            time.sleep(0.04)
        tap(VK[main])
        for m in reversed(mods):
            u32.keybd_event(VK[m], 0, KEYEVENTF_KEYUP, 0)
        print("sent", arg)
        return 0
    if cmd == "click":
        x, y = int(arg), int(sys.argv[3])
        wkey2 = sys.argv[4] if len(sys.argv) > 4 else ""
        if wkey2:
            w = find_window(wkey2)
        focus(w)
        r = wt.RECT()
        u32.GetWindowRect(w["hwnd"], ctypes.byref(r))
        ax, ay = r.left + x, r.top + y
        u32.SetCursorPos(ax, ay)
        time.sleep(0.08)
        u32.mouse_event(2, 0, 0, 0, 0)
        time.sleep(0.05)
        u32.mouse_event(4, 0, 0, 0, 0)
        print("clicked %d,%d (screen %d,%d)" % (x, y, ax, ay))
        return 0
    print("unknown cmd")
    return 1


if __name__ == "__main__":
    sys.exit(main())
