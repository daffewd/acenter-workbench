# -*- coding: utf-8 -*-
"""
win_api.py — Windows 原生 API 封装（ctypes，零第三方依赖）

提供：
- list_drives()            枚举本地磁盘 + 容量/使用率（GetLogicalDrives + GetDriveTypeW + GetDiskFreeSpaceExW）
- recycle_paths(paths)     把文件/目录移入回收站（SHFileOperationW，FOF_ALLOWUNDO）
"""
import ctypes
import os
from ctypes import wintypes

# ---------------------------------------------------------------- 磁盘枚举与容量

_DRIVE_TYPES = {
    0: "unknown", 1: "invalid", 2: "removable", 3: "fixed",
    4: "network", 5: "cdrom", 6: "ramdisk",
}


def _drive_type(root):
    val = ctypes.windll.kernel32.GetDriveTypeW(root)
    return _DRIVE_TYPES.get(val, "other")


def _disk_free(root):
    """返回 (total_bytes, free_bytes)；失败返回 (0, 0)。"""
    free = wintypes.ULARGE_INTEGER()
    total = wintypes.ULARGE_INTEGER()
    total_free = wintypes.ULARGE_INTEGER()
    ok = ctypes.windll.kernel32.GetDiskFreeSpaceExW(
        root, ctypes.byref(free), ctypes.byref(total), ctypes.byref(total_free))
    if not ok:
        return 0, 0
    return int(total.value), int(free.value)


def list_drives(include_removable=False, skip_network=True):
    """返回磁盘列表（按盘符排序）：

    [{letter, root, type, total, free, used, usage_pct, label}]
    - type: fixed / removable / network / cdrom / ramdisk / other
    - usage_pct: 已用百分比（0-100 整数）
    """
    drives = []
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    for i in range(26):
        if not (mask & (1 << i)):
            continue
        letter = chr(65 + i)
        root = "%s:\\" % letter
        dtype = _drive_type(root)
        if dtype == "network" and skip_network:
            continue
        if dtype == "cdrom":
            continue
        if dtype == "removable" and not include_removable:
            continue
        total, free = _disk_free(root)
        used = total - free if total else 0
        drives.append({
            "letter": letter,
            "root": root,
            "type": dtype,
            "total": total,
            "free": free,
            "used": used,
            "usage_pct": round(used * 100 / total) if total else 0,
            "label": _volume_label(root),
        })
    return drives


def _volume_label(root):
    """读取卷标（GetVolumeInformationW）；失败返回空串。"""
    buf = ctypes.create_unicode_buffer(261)
    nlen = wintypes.DWORD(0)
    flags = wintypes.DWORD(0)
    sn = wintypes.DWORD(0)
    maxlen = wintypes.DWORD(260)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(
        root, buf, 261, ctypes.byref(sn), ctypes.byref(maxlen),
        ctypes.byref(flags), None, 0)
    return buf.value if ok else ""


# ---------------------------------------------------------------- 回收站删除（SHFileOperationW）

class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("wFunc", wintypes.UINT),
        ("pFrom", wintypes.LPCWSTR),
        ("pTo", wintypes.LPCWSTR),
        ("fFlags", wintypes.WORD),
        ("fAnyOperationsAborted", wintypes.BOOL),
        ("hNameMappings", wintypes.LPVOID),
        ("lpszProgressTitle", wintypes.LPCWSTR),
    ]


FO_DELETE = 3
FOF_ALLOWUNDO = 0x40          # 移入回收站（可撤销）
FOF_NOCONFIRMATION = 0x10     # 不弹确认框
FOF_SILENT = 0x4              # 不显示进度 UI
FOF_NOERRORUI = 0x400         # 不弹错误框

_shell32 = ctypes.windll.shell32


def recycle_paths(paths, quiet=True):
    """把文件/目录移入回收站（可撤销）。

    返回 {"ok": [已删除路径], "fail": [失败路径]}。单个失败不影响其余项。
    """
    ok, fail = [], []
    for p in paths:
        p = os.path.normpath(p)
        if not os.path.exists(p):
            fail.append({"path": p, "reason": "路径不存在"})
            continue
        # SHFileOperationW 的 pFrom 必须是双 null 结尾
        buf = (p + "\0\0").encode("utf-16-le")
        pbuf = ctypes.create_unicode_buffer(p + "\0")
        op = _SHFILEOPSTRUCTW()
        op.hwnd = None
        op.wFunc = FO_DELETE
        op.pFrom = ctypes.cast(pbuf, wintypes.LPCWSTR)
        op.pTo = None
        op.fFlags = (FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_NOERRORUI)
        if quiet:
            op.fFlags |= FOF_SILENT
        op.fAnyOperationsAborted = False
        op.hNameMappings = None
        op.lpszProgressTitle = None
        try:
            ret = _shell32.SHFileOperationW(ctypes.byref(op))
        except OSError as e:
            fail.append({"path": p, "reason": "调用失败: %s" % e})
            continue
        # 0 = 成功；1 = 用户取消；其余为错误码
        if ret == 0 and not op.fAnyOperationsAborted:
            ok.append(p)
        else:
            fail.append({"path": p, "reason": "系统拒绝(0x%x)" % ret})
    return {"ok": ok, "fail": fail}


# ---------------------------------------------------------------- 回收站查询 / 清空

class _SHQUERYRBINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("i64Size", ctypes.c_longlong),      # 回收站占用字节数
        ("i64NumItems", ctypes.c_longlong),  # 回收站项目数
    ]


SHERB_NOCONFIRMATION = 0x00000001
SHERB_NOPROGRESSUI = 0x00000002
SHERB_NOSOUND = 0x00000004


def recycle_bin_info(root=None):
    """查询回收站占用：{"bytes": int, "items": int}。root 为空则统计所有盘。"""
    info = _SHQUERYRBINFO()
    info.cbSize = ctypes.sizeof(_SHQUERYRBINFO)
    ret = _shell32.SHQueryRecycleBinW(root, ctypes.byref(info))
    if ret != 0:
        return {"bytes": 0, "items": 0}
    return {"bytes": int(info.i64Size), "items": int(info.i64NumItems)}


def empty_recycle_bin(root=None, quiet=True):
    """清空回收站（不可撤销）。返回 HRESULT，0 表示成功。"""
    flags = SHERB_NOCONFIRMATION
    if quiet:
        flags |= SHERB_NOPROGRESSUI | SHERB_NOSOUND
    return _shell32.SHEmptyRecycleBinW(None, root, flags)
