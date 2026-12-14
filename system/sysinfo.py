# -*- coding: utf-8 -*-
"""
sysinfo.py — Windows 系统指标采集（ctypes，零第三方依赖）

提供：
- memory_info()    物理内存：总量 / 已用 / 可用 / 占用率（GlobalMemoryStatusEx）
- cpu_times()      CPU 累计时间（GetSystemTimes，100ns 单位）
- cpu_pct(prev,cur) 两次采样做差 → 当前 CPU 占用率
- process_sample() 扫一遍进程表：PID / 累计 CPU 时间 / 工作集内存
- Sampler          后台线程每 1s 采一次，算出「这一秒」的系统与进程占用率

为什么要后台线程：
    CPU% 与进程 CPU% 都是**两次采样做差**（GetSystemTimes / GetProcessTimes 返回的是
    从进程启动起累计的 CPU 时间，不是瞬时占用率）。放在请求里现采只能拿到「开机以来
    的平均值」，不是当前负载 —— 那样显示出来的数字毫无意义。
    所以采样在后台跑，接口与桌面卡片读的都是最近一次快照（取不到时明说「采样中」）。

复用方（同一份实现，两处口径一致）：
- system/diskmaster/server.py  → GET /api/system（系统大师应用页）
- server.py（工作台主进程）   → _card_diskmaster() 桌面卡片

平台：仅 Windows。非 Windows 上一律返回 None（调用方据此显示「不可用」，不编数字）。
"""
import ctypes
import os
import threading
import time
from ctypes import wintypes

IS_WINDOWS = os.name == "nt"

if IS_WINDOWS:
    try:
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _psapi = ctypes.WinDLL("psapi", use_last_error=True)
    except (AttributeError, OSError):       # 极少数环境 psapi 不在，直接用 windll
        _kernel32 = ctypes.windll.kernel32
        _psapi = ctypes.windll.psapi
else:                                        # pragma: no cover - 非 Windows 兜底
    _kernel32 = None
    _psapi = None

# ---------------------------------------------------------------- 权限常量

PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


# ---------------------------------------------------------------- 小工具

def fmt_bytes(n):
    """字节 → 人类可读（与服务端其它模块的 _fmt 口径一致）。"""
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%.1f %s" % (n, unit)) if unit != "B" else ("%d B" % int(n))
        n /= 1024


def _filetime(v):
    """FILETIME → 100ns 单位的整数。"""
    return (v.dwHighDateTime << 32) | v.dwLowDateTime


# ---------------------------------------------------------------- 内存

class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def memory_info():
    """物理内存快照。失败返回 None（调用方显示「不可用」，不猜数字）。

    「已用」按 总量 - 可用 计算 —— 与任务管理器一致（可用内存里含待机可回收部分）。
    """
    if not IS_WINDOWS:
        return None
    st = _MEMORYSTATUSEX()
    st.dwLength = ctypes.sizeof(st)
    if not _kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
        return None
    total = int(st.ullTotalPhys)
    avail = int(st.ullAvailPhys)
    used = max(0, total - avail)
    return {
        "total": total,
        "used": used,
        "free": avail,
        "pct": round(used * 100 / total) if total else 0,
        "load": int(st.dwMemoryLoad),
        "total_fmt": fmt_bytes(total),
        "used_fmt": fmt_bytes(used),
        "free_fmt": fmt_bytes(avail),
    }


# ---------------------------------------------------------------- CPU

def cpu_times():
    """系统累计 CPU 时间 (idle, kernel, user)，单位 100ns。失败返回 None。"""
    if not IS_WINDOWS:
        return None
    idle = wintypes.FILETIME()
    kernel = wintypes.FILETIME()
    user = wintypes.FILETIME()
    if not _kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        return None
    return _filetime(idle), _filetime(kernel), _filetime(user)


def cpu_cores():
    """逻辑核心数。"""
    n = os.cpu_count() or 0
    return n or 1


def cpu_pct(prev, cur):
    """两次 system_times 采样做差 → 占用率 0~100（None 表示算不出）。"""
    if not prev or not cur:
        return None
    idle_d = cur[0] - prev[0]
    total_d = (cur[1] - prev[1]) + (cur[2] - prev[2])
    if total_d <= 0:
        return None
    busy = total_d - idle_d          # kernel 时间里已经含 idle
    return round(max(0.0, min(100.0, busy * 100.0 / total_d)), 1)


def cpu_split(prev, cur, cores=1):
    """把占用率拆成 用户态 / 内核态 两部分（百分比）。算不出给 None。"""
    if not prev or not cur:
        return None, None
    total_d = (cur[1] - prev[1]) + (cur[2] - prev[2])
    if total_d <= 0:
        return None, None
    user_d = cur[2] - prev[2]
    kern_d = (cur[1] - prev[1]) - (cur[0] - prev[0])
    return (round(user_d * 100.0 / total_d, 1), round(kern_d * 100.0 / total_d, 1))


# ---------------------------------------------------------------- 进程

class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _enum_pids():
    """枚举当前所有进程 PID。"""
    if not IS_WINDOWS:
        return []
    size = 2048
    arr = (ctypes.c_ulong * size)()
    needed = wintypes.DWORD(0)
    if not _psapi.EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(needed)):
        return []
    count = needed.value // ctypes.sizeof(ctypes.c_ulong)
    return [int(p) for p in arr[:count] if p]


def _open_process(pid):
    """打开进程句柄（尽最大权限，失败逐级降权）。拿不到返回 None。"""
    for access in (PROCESS_QUERY_INFORMATION | PROCESS_VM_READ,
                   PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ,
                   PROCESS_QUERY_LIMITED_INFORMATION):
        h = _kernel32.OpenProcess(access, False, int(pid))
        if h:
            return h
    return None


def _process_cpu_time(handle):
    """进程累计 CPU 时间（内核+用户，100ns 单位）。失败返回 None。"""
    c, e, k, u = (wintypes.FILETIME() for _ in range(4))
    if not _kernel32.GetProcessTimes(handle, ctypes.byref(c), ctypes.byref(e),
                                     ctypes.byref(k), ctypes.byref(u)):
        return None
    return _filetime(k) + _filetime(u)


def _process_working_set(handle):
    """进程工作集内存（字节）。取不到返回 0。"""
    pmc = _PROCESS_MEMORY_COUNTERS()
    pmc.cb = ctypes.sizeof(pmc)
    if not _psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), ctypes.sizeof(pmc)):
        return 0
    return int(pmc.WorkingSetSize)


def _process_name(handle):
    """进程名（只取文件名，不含路径）。取不到返回空串。"""
    buf = ctypes.create_unicode_buffer(1024)
    size = wintypes.DWORD(1024)
    if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
        path = buf.value
        return os.path.basename(path) if path else ""
    raw = ctypes.create_string_buffer(1024)      # 老接口写的是 ANSI
    if _psapi.GetProcessImageFileNameW(handle, raw, ctypes.sizeof(raw)):
        try:
            return os.path.basename(raw.value.decode("mbcs", "ignore"))
        except Exception:
            return ""
    return ""


def process_sample():
    """扫一遍进程表。

    返回 (list, count)：list 里每项 {"pid", "cpu_time", "mem"}，
    count 是枚举到的进程总数。进程名**不**在这里取（每轮取名开销大），
    由上层挑出 top-N 之后再补名字。
    """
    out = []
    for pid in _enum_pids():
        h = _open_process(pid)
        if not h:
            continue
        try:
            cpu_t = _process_cpu_time(h)
            mem = _process_working_set(h)
        finally:
            _kernel32.CloseHandle(h)
        if cpu_t is None:
            continue
        out.append({"pid": pid, "cpu_time": cpu_t, "mem": mem})
    return out, len(out)


def _names_for(pids):
    """给一批 PID 补进程名（逐个打开句柄取名字）。"""
    names = {}
    for pid in pids:
        h = _open_process(pid)
        if not h:
            continue
        try:
            names[pid] = _process_name(h)
        finally:
            _kernel32.CloseHandle(h)
    return names


# ---------------------------------------------------------------- 采样器

class Sampler:
    """后台采样线程：每 interval 秒采一次系统与进程占用率。

    用法：
        s = Sampler(); s.start()
        s.snapshot()   # 最近一次快照（dict），随时可读，不会阻塞在采样上
    """

    def __init__(self, interval=1.0, top=10):
        self.interval = float(interval)
        self.top = int(top)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._prev_times = None
        self._prev_proc = {}
        self._prev_ts = None
        self._snap = {"ok": False, "error": "采样尚未启动", "ts": 0}
        self._cores = cpu_cores()

    # -- 生命周期 --------------------------------------------------
    def start(self):
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="sysinfo-sampler", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()

    # -- 内部 ------------------------------------------------------
    def _loop(self):
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as e:                     # 采样永远不能把服务带崩
                with self._lock:
                    self._snap = {"ok": False, "error": "采样失败：%s" % type(e).__name__, "ts": 0}
            self._stop.wait(self.interval)

    def _tick(self):
        now = time.time()
        times = cpu_times()
        procs, count = process_sample()
        mem = memory_info()

        # 系统 CPU%
        pct = cpu_pct(self._prev_times, times)
        user_pct, kern_pct = cpu_split(self._prev_times, times, self._cores)

        # 进程 CPU%：与上一轮的累计时间做差
        dt = (now - self._prev_ts) if self._prev_ts else 0
        cur_proc = {}
        rows = []
        for p in procs:
            pid = p["pid"]
            cpu_time = p["cpu_time"]
            cur_proc[pid] = cpu_time
            ppct = None
            prev = self._prev_proc.get(pid)
            if prev is not None and dt > 0:
                delta = (cpu_time - prev) / 1e7          # 100ns → 秒
                ppct = round(max(0.0, delta / dt / self._cores * 100), 1)
            rows.append({"pid": pid, "cpu_pct": ppct, "mem": p["mem"]})

        # 只给 top-N 补名字（整表取名太贵）
        by_cpu = sorted([r for r in rows if r["cpu_pct"] is not None],
                        key=lambda r: r["cpu_pct"], reverse=True)[:self.top]
        by_mem = sorted(rows, key=lambda r: r["mem"], reverse=True)[:self.top]
        want = {r["pid"] for r in by_cpu} | {r["pid"] for r in by_mem}
        names = _names_for(want)

        total_mem = (mem or {}).get("total") or 0

        def _pack(r):
            name = names.get(r["pid"]) or ("PID %d" % r["pid"])
            return {
                "pid": r["pid"],
                "name": name,
                "cpu_pct": r["cpu_pct"],
                "mem": r["mem"],
                "mem_fmt": fmt_bytes(r["mem"]),
                "mem_pct": round(r["mem"] * 100 / total_mem, 1) if total_mem else None,
            }

        snap = {
            "ok": True,
            "ts": int(now),
            "cpu": {"pct": pct, "cores": self._cores, "user_pct": user_pct, "sys_pct": kern_pct},
            "memory": mem,
            "processes": [_pack(r) for r in by_cpu],
            "mem_processes": [_pack(r) for r in by_mem],
            "process_count": count,
        }

        self._prev_times = times
        self._prev_proc = cur_proc
        self._prev_ts = now
        with self._lock:
            self._snap = snap

    # -- 对外 ------------------------------------------------------
    def snapshot(self):
        """最近一次快照（浅拷贝）。采样还没跑出第一轮时 ok=False。"""
        with self._lock:
            return dict(self._snap)


# 模块级单例：主进程与子服务各留一个即可（进程间不共享）
_sampler = None
_sampler_lock = threading.Lock()


def get_sampler(top=10, interval=1.0):
    """拿全局采样器（没有就起一个后台线程）。"""
    global _sampler
    with _sampler_lock:
        if _sampler is None:
            _sampler = Sampler(interval=interval, top=top)
            _sampler.start()
        return _sampler


def snapshot(top=10):
    """一步到位：确保采样器在跑，返回最近一次快照。"""
    return get_sampler(top=top).snapshot()
