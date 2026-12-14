# -*- coding: utf-8 -*-
"""程序启动器（launcher）· 扫描与元信息

纯标准库。干三件事：
  1) 扫目录：把配置里各个文件夹下的 .lnk / .exe / .url / .bat / .cmd 收成一条条「程序」
  2) 标用途：.lnk 读「备注」字段，.exe 读版本信息里的 FileDescription，都没有就留空待手填
     —— 这三者取到的文案回填给前端 api 字段 purpose_src，前端据此区分「自动」/「手写」
  3) 抠图标：ExtractIconExW 拿 HICON → 画到 32bpp DIB → 手动编 PNG（本机没有 Pillow）

为什么不用 Pillow / pywin32：工作台可能用系统 Python（C:\\Python314）拉起子服务，
那里没有第三方包。ctypes 直接调 user32/gdi32/shell32/version 就够了。

Windows API 的调用约定都集中在本文件，server.py 只做路由。
"""
import ctypes
import ctypes.wintypes as wt
import hashlib
import http.client
import io
import json
import os
import re
import socket
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed

BASE = os.path.dirname(os.path.abspath(__file__))                      # system/launcher
ROOT = os.path.dirname(os.path.dirname(BASE))                          # gongzuotai
DATA = os.path.join(ROOT, "data", "launcher")
CONFIG_PATH = os.path.join(DATA, "config.json")
NOTES_PATH = os.path.join(DATA, "notes.json")
ICON_DIR = os.path.join(DATA, "icons")

EXTS = (".lnk", ".exe", ".url", ".bat", ".cmd")
# 遍历时不进的目录：开始菜单的杂项 + 代码仓库里的杂物（node_modules 不下钻，
# 否则扫 D:/code/<project> 会翻出几千个 .exe/.cmd）
SKIP_DIRS = {"startup", "启动", "windows PowerShell", "Windows 管理工具",
             "windows administrative tools", "windows system", "辅助工具",
             "accessibility", "system tools", "系统工具",
             "node_modules", "__pycache__", ".git", ".github", ".gradle", ".idea",
             ".vscode", ".venv", "venv", ".next", ".nuxt", "obj", ".cache",
             ".pnpm-store", ".yarn", "coverage", "site-packages"}
# 名字里带这些的一律不进列表（卸载器/说明文件对启动器没意义）
SKIP_WORDS = ("uninstall", "卸载", "readme", "说明", "帮助", "help", "license", "许可")
# 路径里出现这些段的直接跳过：基准测试 / 测试夹具里的脚本不是「可用的应用」
SKIP_SEGMENTS = {"bench", "benchmark", "benchmarks", "test", "tests", "__tests__",
                 "fixtures", "e2e", "spec", "specs"}
# 脚本类只认「名字以启动词开头」的入口（START-HERE.bat ✓ / run-chat.bat ✗）
SCRIPT_ENTRY_WORDS = ("start", "launch", "run.", "run_", "打开", "启动")
INSTALLER_WORDS = ("setup", "install", "安装")

SCAN_TTL = 60          # 秒。扫一次开始菜单要几百毫秒，别每次请求都扫

# 仓库识别：有 .git 或这些清单/说明文件之一，就当成一个「仓库」条目
README_NAMES = ("README.md", "readme.md", "Readme.md", "README.markdown",
                "README.rst", "README.txt", "README")
PKG_FILES = ("package.json", "pyproject.toml", "Cargo.toml", "go.mod", "setup.py",
             "requirements.txt", "pom.xml", "build.gradle")


# ══════════════════════════════════════════════════════════════════════════════
# 配置 / 备注
# ══════════════════════════════════════════════════════════════════════════════
CODE_ROOT = r"D:/code/<project>"      # 默认只扫这里：本地仓库里编译出来的可运行产物


def default_dirs():
    """默认目录 = 本地仓库根 D:/code/<project>（只收真能启动的东西）。

    桌面 / 开始菜单作为可选目录列出来但**默认关闭** —— 那两个文件夹一开就是
    一两百个条目，和「集成我自己的应用」不是一回事，需要时在界面里打开即可。

    ⚠️ 路径一律走 SHGetKnownFolderPath，不用 %APPDATA% / %ProgramData%：
    被 WMI / 计划任务拉起的进程常常没有用户环境变量（实测 APPDATA 为 None），
    expandvars 遇到不存在的变量会原样留下 %APPDATA%，目录就永远「不存在」。
    """
    dirs = []
    if os.path.isdir(CODE_ROOT):
        dirs.append({"id": "github", "name": "GitHub 仓库",
                     "path": CODE_ROOT, "enabled": True})
    desk = known_folder("Desktop") or os.path.join(os.path.expanduser("~"), "Desktop")
    dirs.append({"id": "desktop", "name": "桌面", "path": desk, "enabled": False})
    start = known_folder("Programs")
    if start:
        dirs.append({"id": "startmenu", "name": "开始菜单", "path": start, "enabled": False})
    common = known_folder("CommonPrograms")
    if common:
        dirs.append({"id": "startmenu_all", "name": "公共开始菜单",
                     "path": common, "enabled": False})
    return dirs


_KNOWN_FOLDERS = {
    "Desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
    "Programs": "{A77F5D77-2E2B-44C3-A6A2-ABA601054A51}",
    "CommonPrograms": "{0139D44E-6AFE-49F2-8690-3DAFCAE6FFB8}",
}


def known_folder(name):
    """SHGetKnownFolderPath → 真实路径（与系统语言无关，也不依赖环境变量）"""
    guid = _KNOWN_FOLDERS.get(name)
    if not guid:
        return ""
    try:
        g = GUID(guid)
        out = ctypes.c_wchar_p()
        rc = shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(out))
        if rc != 0 or not out.value:
            return ""
        path = out.value
        ole32.CoTaskMemFree(ctypes.cast(out, ctypes.c_void_p))
        return path
    except Exception:
        return ""


def expand(path):
    path = os.path.expandvars(os.path.expanduser(path or ""))
    # expandvars 只认环境里真实存在的变量；缺失的原样留着，这里兜一层 %VAR%
    if "%" in path:
        import re

        def sub(m):
            return os.environ.get(m.group(1), m.group(0))

        path = re.sub(r"%([^%]+)%", sub, path)
    return path


def _read_json(path, fallback):
    try:
        with io.open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return fallback


def _write_json(path, obj):
    d = os.path.dirname(path)
    if not os.path.isdir(d):
        os.makedirs(d)
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False, indent=2))
    os.replace(tmp, path)


def load_config():
    cfg = _read_json(CONFIG_PATH, None)
    if not isinstance(cfg, dict) or not isinstance(cfg.get("dirs"), list) or not cfg["dirs"]:
        cfg = {"dirs": default_dirs(), "max_depth": 3}
        save_config(cfg)
    cfg.setdefault("max_depth", 3)
    # 补齐字段，容忍手工改坏
    for d in cfg["dirs"]:
        d.setdefault("enabled", True)
        d.setdefault("name", os.path.basename(expand(d.get("path", ""))) or d.get("path", ""))
        d["resolved"] = expand(d.get("path", ""))
        d["exists"] = bool(d["resolved"]) and os.path.isdir(d["resolved"])
    return cfg


def save_config(cfg):
    clean = {"dirs": [], "max_depth": int(cfg.get("max_depth") or 3)}
    for d in cfg.get("dirs") or []:
        path = (d.get("path") or "").strip()
        if not path:
            continue
        clean["dirs"].append({
            "id": d.get("id") or hashlib.sha1(path.lower().encode("utf-8")).hexdigest()[:8],
            "name": (d.get("name") or "").strip() or path,
            "path": path,
            "enabled": bool(d.get("enabled", True)),
        })
    _write_json(CONFIG_PATH, clean)
    return clean


def load_notes():
    j = _read_json(NOTES_PATH, {})
    return j if isinstance(j, dict) else {}


def save_note(item_id, note):
    notes = load_notes()
    note = (note or "").strip()
    if note:
        notes[item_id] = {"note": note, "at": int(time.time())}
    else:
        notes.pop(item_id, None)
    _write_json(NOTES_PATH, notes)
    bust_cache()
    return notes.get(item_id, {}).get("note", "")


# ══════════════════════════════════════════════════════════════════════════════
# Win32：.lnk 字段 / .exe 版本信息
# ══════════════════════════════════════════════════════════════════════════════
class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD),
                ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]

    def __init__(self, s):
        super().__init__()
        p = s.strip("{}").split("-")
        self.Data1, self.Data2, self.Data3 = int(p[0], 16), int(p[1], 16), int(p[2], 16)
        for i, b in enumerate(bytes.fromhex(p[3] + p[4])):
            self.Data4[i] = b


_CLSID_ShellLink = GUID("{00021401-0000-0000-C000-000000000046}")
_IID_IShellLinkW = GUID("{000214F9-0000-0000-C000-000000000046}")
_IID_IPersistFile = GUID("{0000010B-0000-0000-C000-000000000046}")
HRESULT = ctypes.c_long
ole32 = ctypes.windll.ole32
shell32 = ctypes.windll.shell32
user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32


def _vt(ptr, index, restype, *argtypes):
    """取 COM vtable 上第 index 个函数"""
    tbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(tbl[index])


def _release(ptr):
    try:
        _vt(ptr, 2, ctypes.c_ulong)(ptr)
    except Exception:
        pass


def read_lnk(path):
    """读 .lnk 的 target / args / workdir / 备注 / 图标位置。任何一步失败都返回空字段。"""
    out = {"target": "", "args": "", "workdir": "", "desc": "", "icon": ""}
    hr = ole32.CoInitializeEx(None, 0x2)
    psl = ctypes.c_void_p()
    try:
        rc = ole32.CoCreateInstance(ctypes.byref(_CLSID_ShellLink), None, 0x1,
                                    ctypes.byref(_IID_IShellLinkW), ctypes.byref(psl))
        if rc < 0:
            return out
        pf = ctypes.c_void_p()
        rc = _vt(psl, 0, HRESULT, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))(
            psl, ctypes.byref(_IID_IPersistFile), ctypes.byref(pf))
        if rc < 0:
            return out
        try:
            if _vt(pf, 5, HRESULT, ctypes.c_wchar_p, wt.DWORD)(pf, path, 0) < 0:
                return out
        finally:
            _release(pf)

        buf = ctypes.create_unicode_buffer(1024)
        _vt(psl, 3, HRESULT, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, wt.DWORD)(
            psl, buf, 1024, None, 0)
        out["target"] = buf.value
        for key, idx, n in (("workdir", 8, 1024), ("args", 10, 1024), ("desc", 6, 1024)):
            b = ctypes.create_unicode_buffer(n)
            _vt(psl, idx, HRESULT, ctypes.c_wchar_p, ctypes.c_int)(psl, b, n)
            out[key] = b.value or ""
        b = ctypes.create_unicode_buffer(260)
        idx_ = ctypes.c_int()
        _vt(psl, 16, HRESULT, ctypes.c_wchar_p, ctypes.c_int,
            ctypes.POINTER(ctypes.c_int))(psl, b, 260, ctypes.byref(idx_))
        if b.value:
            out["icon"] = "%s,%d" % (b.value, idx_.value)
        return out
    except Exception:
        return out
    finally:
        _release(psl)
        try:
            ole32.CoUninitialize()
        except Exception:
            pass


def exe_desc(path):
    """读 exe 的版本信息 FileDescription（资源管理器「说明」那一栏）。"""
    ver = ctypes.windll.version
    ver.GetFileVersionInfoSizeW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(wt.DWORD)]
    ver.GetFileVersionInfoSizeW.restype = wt.DWORD
    ver.GetFileVersionInfoW.argtypes = [ctypes.c_wchar_p, wt.DWORD, wt.DWORD, ctypes.c_void_p]
    ver.GetFileVersionInfoW.restype = wt.BOOL
    ver.VerQueryValueW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                   ctypes.POINTER(ctypes.c_void_p),
                                   ctypes.POINTER(ctypes.c_uint)]
    ver.VerQueryValueW.restype = wt.BOOL
    try:
        dummy = wt.DWORD(0)
        size = ver.GetFileVersionInfoSizeW(path, ctypes.byref(dummy))
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(path, 0, size, buf):
            return ""
        pbuf = ctypes.cast(buf, ctypes.c_void_p)
        pv, ln = ctypes.c_void_p(), ctypes.c_uint(0)
        if not ver.VerQueryValueW(pbuf, u"\\VarFileInfo\\Translation",
                                  ctypes.byref(pv), ctypes.byref(ln)) or ln.value < 4:
            return ""
        pairs = ctypes.cast(pv, ctypes.POINTER(ctypes.c_ushort))
        count = ln.value // 4
        for i in range(max(1, count)):
            lang, cp = pairs[i * 2], pairs[i * 2 + 1]
            sub = u"\\StringFileInfo\\%04x%04x\\FileDescription" % (lang, cp)
            vp, vl = ctypes.c_void_p(), ctypes.c_uint(0)
            if ver.VerQueryValueW(pbuf, sub, ctypes.byref(vp), ctypes.byref(vl)) and vl.value:
                return ctypes.wstring_at(vp, vl.value).strip("\x00").strip()
        return ""
    except Exception:
        return ""


# ══════════════════════════════════════════════════════════════════════════════
# Win32：写系统剪贴板
# ══════════════════════════════════════════════════════════════════════════════
def set_clipboard(text):
    """把文本写进 Windows 剪贴板。

    前端在跨端口 iframe 里跑，navigator.clipboard 常被权限策略拒绝、
    execCommand('copy') 也可能返回 false，所以复制走服务端这条路最靠得住。
    剪贴板可能被别的程序占着（OpenClipboard 返回 0），重试几次即可。
    """
    CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x0002
    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    u32.OpenClipboard.argtypes = [ctypes.c_void_p]
    u32.OpenClipboard.restype = wt.BOOL
    u32.SetClipboardData.argtypes = [wt.UINT, ctypes.c_void_p]
    u32.SetClipboardData.restype = ctypes.c_void_p
    k32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
    k32.GlobalAlloc.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = [ctypes.c_void_p]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    k32.GlobalFree.argtypes = [ctypes.c_void_p]
    data = (text or "").encode("utf-16-le") + b"\x00\x00"
    for _ in range(6):
        if not u32.OpenClipboard(None):
            time.sleep(0.06)
            continue
        try:
            u32.EmptyClipboard()
            h = k32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not h:
                return False
            p = k32.GlobalLock(h)
            if not p:
                k32.GlobalFree(h)
                return False
            ctypes.memmove(p, data, len(data))
            k32.GlobalUnlock(h)
            if not u32.SetClipboardData(CF_UNICODETEXT, h):
                k32.GlobalFree(h)
                return False
            return True
        finally:
            u32.CloseClipboard()
    return False


# ══════════════════════════════════════════════════════════════════════════════
# Win32：抠图标 → PNG
# ══════════════════════════════════════════════════════════════════════════════
class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


def _png(rows, w, h):
    raw = b"".join(b"\x00" + bytes(r) for r in rows)

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def icon_to_png(icon_src, out_path, size=32):
    """从 .lnk/.exe/.ico 里抠一个图标，写成 RGBA PNG。失败返回 False。"""
    large = ctypes.c_void_p()
    small = ctypes.c_void_p()
    try:
        n = shell32.ExtractIconExW(ctypes.c_wchar_p(icon_src), 0,
                                   ctypes.byref(large), ctypes.byref(small), 1)
        hicon = large if (n and large.value) else (small if (n and small.value) else None)
        if not hicon:
            return False

        hdc = user32.GetDC(None)
        memdc = gdi32.CreateCompatibleDC(hdc)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = size
        bmi.bmiHeader.biHeight = -size          # 负数 = 自上而下，省一次翻转
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0          # BI_RGB
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(memdc, ctypes.byref(bmi), 0,
                                      ctypes.byref(bits), None, 0)
        if not hbmp:
            return False
        old = gdi32.SelectObject(memdc, hbmp)
        ctypes.memset(bits, 0, size * size * 4)
        # DI_NORMAL = 0x0003
        user32.DrawIconEx(memdc, 0, 0, hicon, size, size, 0, None, 0x0003)
        raw = ctypes.string_at(bits, size * size * 4)

        rows = []
        any_alpha = False
        any_color = False
        for y in range(size):
            row = bytearray()
            for x in range(size):
                i = (y * size + x) * 4
                b, g, r, a = raw[i], raw[i + 1], raw[i + 2], raw[i + 3]
                if a:
                    any_alpha = True
                if b or g or r:
                    any_color = True
                row += bytes((r, g, b, a))
            rows.append(row)

        # 抠不出东西（全透明 / 全黑）就当失败，交给前端画字母兜底，
        # 不要在列表里留一个看不见的方框
        if not any_color:
            gdi32.SelectObject(memdc, old)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(memdc)
            user32.ReleaseDC(None, hdc)
            return False

        if not any_alpha:                        # 老式 24bpp 图标没有 alpha 通道：
            for row in rows:                     # 只把非黑像素设为不透明
                for x in range(0, len(row), 4):
                    if row[x] or row[x + 1] or row[x + 2]:
                        row[x + 3] = 255

        gdi32.SelectObject(memdc, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(memdc)
        user32.ReleaseDC(None, hdc)
    finally:
        for h in (large, small):
            if h and h.value:
                user32.DestroyIcon(h)

    d = os.path.dirname(out_path)
    if not os.path.isdir(d):
        os.makedirs(d)
    with open(out_path, "wb") as fh:
        fh.write(_png(rows, size, size))
    return True


# ══════════════════════════════════════════════════════════════════════════════
# 扫描
# ══════════════════════════════════════════════════════════════════════════════
_cache = {"ts": 0.0, "items": [], "dirs": []}


def bust_cache():
    _cache["ts"] = 0.0


def item_id(path):
    return hashlib.sha1(os.path.normcase(os.path.abspath(path)).encode("utf-8")).hexdigest()[:12]


def _skip(name, ext, rel_dir=""):
    low = name.lower()
    if any(w in low for w in SKIP_WORDS):
        return True
    if rel_dir:
        segs = {s.lower() for s in rel_dir.replace("/", "\\").split("\\") if s}
        if segs & SKIP_SEGMENTS:
            return True
    # .bat/.cmd 只认「启动入口」；gradlew.bat、build_windows.bat、BENCH.bat、
    # UPDATE.bat、SETUP.bat、run-chat.bat 这些构建/基准脚本一律排除
    if ext in (".bat", ".cmd"):
        return not any(low.startswith(w) for w in SCRIPT_ENTRY_WORDS)
    if ext == ".exe":
        if low.startswith(("unins", "uninstall")):
            return True
        # 命令行工具双击等于闪一下就没了，不算「可用的应用」
        if low in ("cli.exe",) or low.endswith("-cli.exe"):
            return True
    return False


def is_installer(name):
    low = os.path.splitext(name)[0].lower()
    return any(low.startswith(w) or w in low for w in INSTALLER_WORDS)


def script_desc(path, max_lines=40, max_len=180):
    """从 .bat/.cmd 头部的 rem / :: 注释里读用途。

    仓库里的启动脚本通常第一行就写着它干什么（`rem Strata for Windows: ...`），
    比让用户手填强。只读前 4KB，不执行任何东西。
    """
    try:
        with open(path, "rb") as fh:
            raw = fh.read(4096)
    except OSError:
        return ""
    text = None
    for enc in ("utf-8", "gbk"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("latin-1", "replace")

    parts = []
    for line in text.splitlines()[:max_lines]:
        s = line.strip()
        low = s.lower()
        if low.startswith("rem "):
            parts.append(s[4:].strip())
        elif s.startswith("::"):
            parts.append(s[2:].strip())
        elif not s or low.startswith("@echo"):
            continue
        elif parts:
            break
    return " ".join(p for p in parts if p)[:max_len]


# ────────────────────────────── 文本读取 ──────────────────────────────
def _read_text(path, limit=24000):
    """读文本文件前 limit 字节并正确解码。

    ⚠️ 截断必须落在换行处：直接 raw[:6000] 会把一个中文字符从中间切开，
    utf-8 严格解码必然报错 → 落到 gbk 分支「成功」解出乱码
    （ai-money-maker-handbook 曾显示成「å ¼èèµé±æ¹æ¡åç©é¦」正是这个原因）。
    """
    try:
        with open(path, "rb") as fh:
            raw = fh.read(limit)
    except OSError:
        return ""
    cut = raw.rfind(b"\n")
    if cut > 0:
        raw = raw[:cut + 1]
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", "replace")


# ───────────────────────── 仓库 → GitHub 身份 / 元信息 ─────────────────────────
GH_CACHE_PATH = os.path.join(DATA, "github.json")
GH_TTL = 12 * 3600                 # 星数一天变不了几次
# api.github.com 的边缘 IP：域名被拦或解析不稳时直接连 IP（TLS 仍用域名做 SNI）
GH_API_IPS = ["20.205.243.168", "140.82.121.6"]
GH_TOKEN_PATHS = [os.path.join(os.path.expanduser("~"), ".workbuddy", "github_token")]
# 本地那些 tar 解压来的非 git 目录没有 origin，用 star 清单把目录名对回 owner/repo
STARRED_FILES = [os.path.join(CODE_ROOT, ".workbuddy", "starred.json")]

_REMOTE_RE = re.compile(r"github\.com[:/]([^/\s]+)/(.+?)(?:\.git)?/*$", re.I)
_GH_STATE = {"doc": None, "lock": threading.Lock(), "warming": False}
_STARRED = None
_MD_CACHE = {}                     # (path, mtime) → (desc, features)


class _SniConn(http.client.HTTPSConnection):
    """连固定 IP，但 TLS 握手的 SNI 仍写 api.github.com —— 证书才验得过。

    本机走域名会被代理规则拦、解析也偶发失败，这条 IP 直连是兜底路径。
    """

    def __init__(self, ip, sni, timeout=12):
        super().__init__(ip, 443, timeout=timeout)
        self._sni = sni

    def connect(self):
        sock = socket.create_connection((self.host, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self._sni)


def _norm_remote(url):
    """把各种 remote 写法收敛成 owner/repo；不是 GitHub 的返回空串"""
    url = (url or "").strip()
    m = _REMOTE_RE.search(url)
    return ("%s/%s" % (m.group(1), m.group(2))).strip("/") if m else ""


def repo_remote(path):
    """从 .git/config 读 origin，不跑 git 子进程（扫描要快）

    .git 可能是目录，也可能是 worktree/submodule 的「gitdir: …」文件。
    """
    git = os.path.join(path, ".git")
    cfg = ""
    if os.path.isdir(git):
        cfg = os.path.join(git, "config")
    elif os.path.isfile(git):
        try:
            with io.open(git, "r", encoding="utf-8", errors="ignore") as fh:
                head = fh.read(300).strip()
        except OSError:
            head = ""
        if head.lower().startswith("gitdir:"):
            gd = expand(head[7:].strip())
            if gd and not os.path.isabs(gd):
                gd = os.path.normpath(os.path.join(path, gd))
            cfg = os.path.join(gd, "config")
    if not cfg or not os.path.isfile(cfg):
        return ""
    try:
        with io.open(cfg, "r", encoding="utf-8", errors="ignore") as fh:
            text = fh.read(20000)
    except OSError:
        return ""
    section, urls = "", []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            section = s[1:-1].strip().lower()
            continue
        if section.startswith("remote") and s.lower().startswith("url"):
            urls.append(s.split("=", 1)[1].strip() if "=" in s else "")
    for u in urls:                                  # 优先 origin（通常是第一条）
        r = _norm_remote(u)
        if r:
            return r
    return ""


def _starred_index():
    """目录名（小写）→ owner/repo，来源是同步脚本维护的 star 清单"""
    global _STARRED
    if _STARRED is not None:
        return _STARRED
    idx = {}
    for p in STARRED_FILES:
        data = _read_json(p, None)
        if not isinstance(data, list):
            continue
        for x in data:
            fn = (x.get("full_name") or "").strip() if isinstance(x, dict) else ""
            if "/" in fn:
                idx[fn.split("/", 1)[1].lower()] = fn
    _STARRED = idx
    return idx


def starred_seed(remote):
    """star 清单里的现成字段（stars / language / description）—— 先有数，再去刷新"""
    for p in STARRED_FILES:
        data = _read_json(p, None)
        if not isinstance(data, list):
            continue
        for x in data:
            if isinstance(x, dict) and (x.get("full_name") or "").lower() == remote.lower():
                return {"stars": x.get("stars"), "lang": x.get("language") or "",
                        "desc": x.get("description") or "", "src": "star"}
    return None


def _gh_doc():
    if _GH_STATE["doc"] is None:
        doc = _read_json(GH_CACHE_PATH, None)
        if not isinstance(doc, dict):
            doc = {}
        doc.setdefault("repos", {})
        _GH_STATE["doc"] = doc
    return _GH_STATE["doc"]


def _gh_token():
    for p in GH_TOKEN_PATHS:
        try:
            with io.open(p, "r", encoding="utf-8") as fh:
                tok = fh.read().strip()
        except OSError:
            continue
        if tok:
            return tok
    return ""


def gh_meta(remote):
    """缓存优先，缺失时用 star 清单兜底。都没有就返回 None —— 不编数据。"""
    if not remote:
        return None
    e = _gh_doc()["repos"].get(remote)
    if e and (e.get("stars") is not None or e.get("desc")):
        return e
    seed = starred_seed(remote)
    if seed:
        return seed
    return e or None


def _gh_json(remote, token, via_ip=False):
    """请求 /repos/<owner>/<repo> 并解析。via_ip = 用边缘 IP + SNI 绕开域名解析/拦截。"""
    path = "/repos/" + remote
    headers = {"Accept": "application/vnd.github+json",
               "User-Agent": "gongzuotai-launcher"}
    if token:
        headers["Authorization"] = "Bearer %s" % token
    if via_ip:
        conn = _SniConn(GH_API_IPS[0], "api.github.com", timeout=9)
        try:
            conn.request("GET", path, headers=dict(headers))
            resp = conn.getresponse()
            body = resp.read()
            if resp.status >= 400:
                raise urllib.error.HTTPError("https://api.github.com" + path,
                                             resp.status, resp.reason, resp.headers, None)
            return json.loads(body.decode("utf-8", "replace"))
        finally:
            conn.close()
    # 必须绕代理：工作台的环境里注入了 HTTP_PROXY，境外域名会被劫持成 502
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request("https://api.github.com" + path, headers=headers)
    with opener.open(req, timeout=9) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _gh_fetch(remote, token, tries=2):
    """单个仓库的元信息。本机直连 api.github.com 会随机被重置，重试两次改走边缘 IP。

    失败就抛出去 —— 调用方记 fail 并退避，绝不返回凑出来的数字。
    """
    last = None
    for i in range(tries):
        try:
            d = _gh_json(remote, token, via_ip=(i >= 2))
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 404, 429):
                raise                                  # 限流/不存在，重试没意义
            last = exc
        except Exception as exc:
            last = exc
        else:
            lic = (d.get("license") or {}).get("spdx_id") or ""
            return {
                "stars": d.get("stargazers_count"),
                "forks": d.get("forks_count"),
                "issues": d.get("open_issues_count"),
                "lang": d.get("language") or "",
                "desc": (d.get("description") or "").strip(),
                "topics": (d.get("topics") or [])[:8],
                "license": "" if lic in ("NOASSERTION", "none") else lic,
                "archived": bool(d.get("archived")),
                "pushed": d.get("pushed_at") or "",
                "html_url": d.get("html_url") or ("https://github.com/" + remote),
                "src": "api",
                "at": int(time.time()),
            }
        time.sleep(0.7 * (i + 1))
    raise last or RuntimeError("fetch failed")


def _gh_stale(entry):
    return not entry or (time.time() - int(entry.get("at") or 0)) > GH_TTL


def _gh_recently_failed(remote):
    """失败也要退避：没网的机器上不能每个请求都去撞一次，白等 12 秒"""
    f = (_gh_doc().get("fail") or {}).get(remote) or {}
    return (time.time() - int(f.get("at") or 0)) < 6 * 3600


def _gh_worker(remotes, token):
    """后台线程池补全，边拿边落盘。失败只记错误、不写假数据。

    单次 API 在本机要 3~4 秒（直连 github 边缘节点），串行 60 个太慢，5 路并发。
    """
    doc = _gh_doc()
    fails = doc.setdefault("fail", {})
    errors, ok = [], 0

    def one(remote):
        try:
            return remote, _gh_fetch(remote, token), None, None
        except urllib.error.HTTPError as exc:
            return remote, None, "HTTP %s" % exc.code, exc.code
        except Exception as exc:
            return remote, None, type(exc).__name__, None

    try:
        with ThreadPoolExecutor(max_workers=5) as ex:
            futs = [ex.submit(one, r) for r in remotes]
            for fut in as_completed(futs):
                remote, entry, err, code = fut.result()
                if entry:
                    doc["repos"][remote] = entry
                    fails.pop(remote, None)
                    ok += 1
                    if ok % 10 == 0:
                        doc["ts"] = int(time.time())
                        _write_json(GH_CACHE_PATH, doc)
                else:
                    errors.append("%s: %s" % (remote, err))
                    fails[remote] = {"at": int(time.time()), "error": err}
                    if code == 404:
                        # 上游删库/私有：记下来，别每隔几天又去撞一次
                        doc["repos"][remote] = {"gone": True, "src": "api",
                                                "at": int(time.time())}
                    if code in (403, 429):       # 限流 → 剩下的别撞了
                        for f in futs:
                            f.cancel()
    finally:
        doc["ts"] = int(time.time())
        doc["last_error"] = errors[-3:]
        _write_json(GH_CACHE_PATH, doc)
        _GH_STATE["warming"] = False
        bust_cache()
        if ok or errors:
            sys.stderr.write("[gh] 补全 %d 个仓库，失败 %d 个 %s\n"
                             % (ok, len(errors), errors[:3]))
            sys.stderr.flush()


def warm_github(remotes, force=False):
    """缺数据 / 过期的仓库丢给后台线程去补；返回这轮要补的个数（0 = 不用动）

    force=True（＝用户点了「重新扫描」）会无视 TTL 和失败退避，全部重拉一遍。
    """
    uniq = sorted({r for r in remotes if r})
    if not uniq:
        return 0
    doc = _gh_doc()
    todo = [r for r in uniq
            if (force or (_gh_stale(doc["repos"].get(r)) and not _gh_recently_failed(r)))]
    if not todo:
        return 0
    with _GH_STATE["lock"]:
        if _GH_STATE["warming"]:
            return len(todo)
        _GH_STATE["warming"] = True
    threading.Thread(target=_gh_worker, args=(todo, _gh_token()), daemon=True).start()
    return len(todo)


def warm_github(remotes, force=False):
    """缺数据 / 过期的仓库丢给后台线程去补；返回这轮要补的个数（0 = 不用动）"""
    uniq = sorted({r for r in remotes if r})
    if not uniq:
        return 0
    doc = _gh_doc()
    todo = [r for r in uniq if force or _gh_stale(doc["repos"].get(r))]
    if not todo:
        return 0
    with _GH_STATE["lock"]:
        if _GH_STATE["warming"]:
            return len(todo)
        _GH_STATE["warming"] = True
    threading.Thread(target=_gh_worker, args=(todo, _gh_token()), daemon=True).start()
    return len(todo)


def gh_snapshot():
    """给前端轮询用的轻量快照（只含展示字段，不含 token 之类）"""
    doc = _gh_doc()
    repos = {}
    for k, v in doc["repos"].items():
        repos[k] = {x: v.get(x) for x in ("stars", "forks", "lang", "desc",
                                          "topics", "license", "archived", "src")}
    return {"repos": repos, "warming": bool(_GH_STATE["warming"]),
            "ts": doc.get("ts") or 0, "last_error": doc.get("last_error") or []}


# ────────────────────────────── 仓库条目 ──────────────────────────────
def is_repo_dir(path):
    """有 .git（目录或 worktree 的 .git 文件），或有 README / 工程清单，就算一个仓库"""
    if os.path.isdir(os.path.join(path, ".git")) or os.path.isfile(os.path.join(path, ".git")):
        return True
    for n in README_NAMES + PKG_FILES:
        if os.path.isfile(os.path.join(path, n)):
            return True
    return False


def _md_plain(s):
    """Markdown → 一行纯文本（去图片、链接留文字、去徽章/HTML/标记符号）"""
    # 段落以标题行开头（"# Doory\nDoory is a design editor…"）→ 先丢掉标题行，
    # 不然压成一行就是「Doory Doory is a design editor…」
    s = re.sub(r"\A\s{0,3}#{1,6}[^\n]*\n+", "", s)
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)            # 图片/徽章
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)        # 链接 → 文字
    s = re.sub(r"<[^>]+>", "", s)                          # HTML 标签
    s = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", s)              # 标题记号（逐行）
    s = re.sub(r"[*_`>]+", "", s)
    return " ".join(s.split()).strip()


def readme_desc(path, max_len=140):
    """README 第一段能读的正文 —— 大多数仓库头一段就是「这东西是干什么的」"""
    return readme_meta(path, max_len=max_len)[0]


# 「功能 / 特性 / Features」这一类的标题 —— 下面紧跟的列表就是能力清单
_FEAT_HEAD = re.compile(
    r"(功能|特性|亮点|能力|特色|features?|highlights?|capabilities|what'?s\s+(new|inside))",
    re.I)
_LIST_ITEM = re.compile(r"^\s{0,3}(?:[-*+]|\d+[.)])\s+(.+)$")


def _clean_feature(text, max_len=24):
    """把一条列表项压成短标签：去 markdown、去掉冒号/破折号后面的解释"""
    s = _md_plain(text)
    s = re.split(r"[：:（(]|\s+[—–-]\s+|\s*—\s*", s)[0].strip()
    s = s.strip(" 。.,;:、·")
    if not (2 <= len(s) <= max_len * 2):
        return ""
    return s[:max_len] + ("…" if len(s) > max_len else "")


def _readme_features(text, max_items=5):
    """从 README 的「功能 / Features」小节里抓列表项，最多 max_items 条"""
    if not text:
        return []
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out, in_block = [], False
    for raw in lines:
        line = raw.rstrip()
        head = re.match(r"^(#{1,6})\s*(.+?)\s*#*$", line)
        if head:
            if in_block:                       # 已经收集完一节，遇下一个标题就收工
                break
            in_block = bool(_FEAT_HEAD.search(head.group(2)))
            continue
        if not in_block:
            continue
        item = _LIST_ITEM.match(line)
        if item:
            label = _clean_feature(item.group(1))
            if label and label not in out:
                out.append(label)
            if len(out) >= max_items:
                break
        elif line.strip() and not line.lstrip().startswith(("|", ">", "```")):
            if out:                            # 列表结束 → 这一节读完了
                break
    return out[:max_items]


def readme_meta(path, max_len=140):
    """一次读盘同时拿到 (简介, 功能点)。按 mtime 缓存 —— 扫描一轮要读 60 多个 README"""
    best = ""
    for n in README_NAMES:
        p = os.path.join(path, n)
        if not os.path.isfile(p):
            continue
        try:
            mtime = os.stat(p).st_mtime
        except OSError:
            mtime = 0
        key = (p, mtime)
        if key in _MD_CACHE:
            desc, feats = _MD_CACHE[key]
        else:
            text = _read_text(p, 24000)
            desc = _first_para(text, max_len)
            feats = _readme_features(text)
            _MD_CACHE[key] = (desc, feats)
        if desc and not best:
            best = desc
        if desc or feats:
            return best or desc, feats
    return best, []


def _first_para(text, max_len=140):
    """README 正文第一段能当用途的段落（跳过标题/徽章/目录/多语言切换条）"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # 跳过 YAML front matter
    if text.lstrip().startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            text = parts[2]

    for block in text.split("\n\n"):
        block = block.strip()
        if not block or block.startswith(("|", "```", "<", "=", "-")) and len(block) < 40:
            continue
        plain = _md_plain(block)
        # 太短（徽章/一行标题/表格残留）就换下一段
        if len(plain) < 24 or plain.lower().startswith(("table of contents", "目录")):
            continue
        # 多语言切换条：English · 简体中文 · 繁體中文 …（不是用途）
        if re.search(r"English\s*[·|]|简体中文.?(繁體|日本語|한국어)", plain):
            continue
        return plain[:max_len] + ("…" if len(plain) > max_len else "")
    return ""


def pkg_desc(path, max_len=140):
    """package.json / pyproject.toml 里的 description"""
    p = os.path.join(path, "package.json")
    if os.path.isfile(p):
        try:
            with io.open(p, "r", encoding="utf-8") as fh:
                d = (json.load(fh) or {}).get("description") or ""
            if d.strip():
                return d.strip()[:max_len]
        except Exception:
            pass
    p = os.path.join(path, "pyproject.toml")
    if os.path.isfile(p):
        try:
            with io.open(p, "r", encoding="utf-8") as fh:
                for line in fh:
                    if line.strip().startswith("description") and "=" in line:
                        v = line.split("=", 1)[1].strip().strip("\"'")
                        if v:
                            return v[:max_len]
        except Exception:
            pass
    return ""


def _junk_desc(s):
    """GitHub 上有些仓库的 description 就是一行等号/一个点，别拿来当简介"""
    s = (s or "").strip()
    if len(s) < 6:
        return True
    return bool(re.search(r"={\s*4,}|^\W{4,}$", s))


def _manifest_remote(path):
    """没有 .git 的目录（下载的 zip / tar 解压）里，工程清单常写着仓库地址"""
    p = os.path.join(path, "package.json")
    if os.path.isfile(p):
        d = _read_json(p, None) or {}
        repo = d.get("repository")
        url = repo.get("url") if isinstance(repo, dict) else (repo if isinstance(repo, str) else "")
        r = _norm_remote(url) or _norm_remote(d.get("homepage") or "")
        if r:
            return r
    for name in ("pyproject.toml", "Cargo.toml", "setup.py"):
        p = os.path.join(path, name)
        if not os.path.isfile(p):
            continue
        text = _read_text(p, 12000)
        m = re.search(r"(?mi)^\s*(?:repository|homepage|repo|url)\s*[=:]\s*[\"']?"
                                      r"(https?://[^\s\"',]+)", text)
        if m:
            r = _norm_remote(m.group(1))
            if r:
                return r
    return ""


def _repo_ident(n, full):
    """目录 → owner/repo：.git/config 的 origin > star 清单 > 工程清单里的仓库地址"""
    remote = repo_remote(full)
    if not remote:
        remote = _starred_index().get(n.lower(), "")
    if not remote:
        remote = _manifest_remote(full)
    return remote


def _repo_items(root, d, notes, apps_by_group):
    """把一个目录下的顶层子目录里「像仓库的」收成条目。

    只在同一层出现 ≥2 个仓库时才启用 —— 这是「这是一个代码根目录」的可靠信号，
    免得对着普通文件夹（桌面、开始菜单）也硬造一堆仓库条目。
    """
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    repos = []
    for n in names:
        full = os.path.join(root, n)
        if not os.path.isdir(full) or n.startswith((".", "$")) or n.lower() in SKIP_DIRS:
            continue
        if is_repo_dir(full):
            repos.append((n, full))
    if len(repos) < 2:
        return []

    out = []
    for n, full in repos:
        iid = item_id(full + os.sep)
        note = (notes.get(iid) or {}).get("note", "")
        readme_desc_, feats = readme_meta(full)
        remote = _repo_ident(n, full)
        meta = gh_meta(remote) or {}

        # 简介优先级：手写 > GitHub description > README 首段 > 工程清单
        desc, src = meta.get("desc") or "", "github"
        if _junk_desc(desc):
            desc, src = readme_desc_, "readme"
        if not desc:
            desc, src = pkg_desc(full), "pkg"
        if not desc:
            src = ""
        if note:
            desc, src = note, "manual"

        # 功能点：README 的「功能/Features」列表优先，没有就用 GitHub topics
        feats = feats or [t.replace("-", " ") for t in (meta.get("topics") or [])][:5]

        # 找「同名/同前缀」的 release 目录里编出来的应用（pdfcraft ↔ pdfcraft-release）
        linked = []
        for key, group_apps in apps_by_group.items():
            g = key.lower()
            if g == n.lower() or g.startswith(n.lower()) or n.lower().startswith(g):
                linked.extend(group_apps)
        linked.sort(key=lambda x: (not x.get("installer"), x["name"].lower()))
        first = linked[0] if linked else None

        # 仓库行图标：产物是 exe/lnk 才借得到图标；.bat/.cmd 没有图标资源，
        # 这时候留空，前端画 git 字形，别发一个必然 404 的请求
        repo_icon_ref = ""
        if first and os.path.splitext(first["path"])[1].lower() in (".exe", ".lnk"):
            repo_icon_ref = first["path"]

        try:
            mtime = int(os.stat(full).st_mtime)
        except OSError:
            mtime = 0

        out.append({
            "id": iid,
            "name": n,
            "path": full,
            "target": "",
            "kind": "repo",
            "group": n,
            "group_path": n,
            "group_id": d["id"],
            "group_name": d["name"],
            "purpose": desc,
            "purpose_src": src,
            "note": note,
            "installer": False,
            "missing": False,
            "mtime": mtime,
            # 仓库自己没有图标可抠（ExtractIconExW 只认 exe/lnk/dll），借产物的
            "icon": ("/api/launcher/icon/%s.png" % iid) if repo_icon_ref else "",
            "icon_ref": repo_icon_ref,
            "app_id": first["id"] if first else "",
            "app_path": first["path"] if first else "",
            "app_name": first["name"] if first else "",
            "app_count": len(linked),
            # 安装包不能当「应用」点开（点了就开始装东西）→ 主按钮退回「打开文件夹」，
            # 只在标签上提示这里有安装包
            "app_installer": bool(first and first.get("installer")),
            "can_launch": bool(first and not first.get("installer")),
            # ── GitHub 身份与元信息（没有 remote 就全为空，前端不显示这几栏）──
            "remote": remote,
            "url": ("https://github.com/" + remote) if remote else "",
            "stars": meta.get("stars"),
            "forks": meta.get("forks"),
            "lang": meta.get("lang") or "",
            "license": meta.get("license") or "",
            "archived": bool(meta.get("archived")),
            "topics": (meta.get("topics") or [])[:8],
            "features": feats[:5],
            "meta_src": meta.get("src") or "",
            "gone": bool(meta.get("gone")),
        })
    return out


def repo_remotes(items):
    return [it.get("remote") for it in items if it.get("kind") == "repo"]


def _walk(root, max_depth):
    """广度有限地遍历，返回 (full, rel_dir) 列表"""
    out = []
    root_depth = root.rstrip("\\/").count(os.sep)
    for cur, dirs, files in os.walk(root):
        depth = cur.rstrip("\\/").count(os.sep) - root_depth
        if depth >= max_depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS
                   and d.lower() not in ("startup",) and not d.startswith(("$", "."))]
        rel = os.path.relpath(cur, root)
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if ext in EXTS and not _skip(f, ext, rel):
                out.append((os.path.join(cur, f), rel))
    return out


def scan(force=False):
    """扫全部启用的目录，返回 {items, dirs, ts, elapsed_ms}"""
    if not force and _cache["items"] and (time.time() - _cache["ts"]) < SCAN_TTL:
        return _cache

    t0 = time.time()
    cfg = load_config()
    notes = load_notes()
    items, seen, dirs_out = [], set(), []

    for d in cfg["dirs"]:
        if not d.get("enabled"):
            continue
        root = d["resolved"]
        if not d.get("exists"):
            dirs_out.append({"id": d["id"], "name": d["name"], "path": d["path"],
                             "exists": False, "count": 0})
            continue

        dir_items = []
        for full, rel in _walk(root, cfg["max_depth"]):
            key = os.path.normcase(full)
            if key in seen:
                continue
            seen.add(key)
            it = _describe(full, rel, d, notes)
            if it:
                dir_items.append(it)

        # 仓库条目：把同名的 release 目录里编出来的应用挂到仓库上
        apps_by_group = {}
        for it in dir_items:
            if it.get("group"):
                apps_by_group.setdefault(it["group"], []).append(it)
        repos = _repo_items(root, d, notes, apps_by_group)

        # 仓库行会用自己的「启动」打开那一份产物，单列的产物就没有必要再占一行
        linked_ids = {r["app_id"] for r in repos if r.get("app_count") == 1 and r.get("app_id")}
        dir_items = [it for it in dir_items if it["id"] not in linked_ids]

        items.extend(repos)
        items.extend(dir_items)
        dirs_out.append({"id": d["id"], "name": d["name"], "path": d["path"],
                         "exists": True, "count": len(dir_items) + len(repos)})

    # 仓库排在前面（先看「有哪些项目」），同组内按名字
    items.sort(key=lambda x: (0 if x["kind"] == "repo" else 1, x["name"].lower()))
    _cache.update({"ts": time.time(), "items": items, "dirs": dirs_out,
                   "elapsed_ms": int((time.time() - t0) * 1000)})
    # 星数/简介缺数据的仓库丢给后台线程去补（不阻塞这次响应，补完前端会自己来取）
    _cache["pending_meta"] = warm_github(repo_remotes(items), force=force)
    return _cache


def _describe(full, rel, d, notes):
    name = os.path.splitext(os.path.basename(full))[0]
    if not name:
        return None
    ext = os.path.splitext(full)[1].lower()
    kind = ext.lstrip(".")
    target, desc, purpose_src = "", "", ""

    if ext == ".lnk":
        info = read_lnk(full)
        target = info["target"]
        desc = (info["desc"] or "").strip()
        purpose_src = "lnk" if desc else ""
        # 快捷方式指向的程序已经不在了 → 标出来，别让人点了个寂寞
        missing = bool(target) and not os.path.exists(target)
    else:
        missing = False
        if ext == ".exe":
            desc = exe_desc(full)
            purpose_src = "exe" if desc else ""
        elif ext in (".bat", ".cmd"):
            desc = script_desc(full)
            purpose_src = "script" if desc else ""

    iid = item_id(full)
    note = (notes.get(iid) or {}).get("note", "")
    if note:
        purpose, purpose_src = note, "manual"
    else:
        purpose = desc

    try:
        st = os.stat(full)
        mtime = int(st.st_mtime)
    except OSError:
        mtime = 0

    # group 用仓库/顶层目录名（pdfcraft-release 这种），比深路径更好读
    rel_clean = "" if rel in (".", "") else rel
    group = rel_clean.split(os.sep)[0] if rel_clean else ""

    installer = is_installer(os.path.basename(full))
    # 文件名就叫 setup.exe 的话列表里看不出是谁的，用仓库名兜一下
    if installer and name.lower() in ("setup", "install", "installer") and group:
        name = group.replace("-release", "").replace("_release", "") + " 安装包"

    return {
        "id": iid,
        "name": name,
        "path": full,
        "target": target,
        "kind": kind,
        "group": group,
        "group_path": rel_clean,
        "group_id": d["id"],
        "group_name": d["name"],
        "purpose": purpose,
        "purpose_src": purpose_src,
        "note": note,
        "installer": installer,
        "missing": missing,
        "mtime": mtime,
        "icon": "/api/launcher/icon/%s.png" % iid,
    }


def get_item(iid):
    for it in scan()["items"]:
        if it["id"] == iid:
            return it
    return None


def ensure_icon(it):
    """按需生成图标 PNG，已存在直接返回路径；失败返回 None"""
    path = os.path.join(ICON_DIR, it["id"] + ".png")
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        return path
    src = it["path"]
    if it.get("kind") == "repo":
        # 仓库目录抠不出图标 —— 借它那个产物的 exe 用（icon_ref 由 _repo_items 填）
        src = it.get("icon_ref") or ""
        if not src or not os.path.exists(src):
            return None
    elif it["kind"] == "lnk":
        info = read_lnk(it["path"])
        icon = info.get("icon") or ""
        if icon:
            cand = expand(icon.rsplit(",", 1)[0].strip().strip('"'))
            if os.path.exists(cand):
                src = cand
        elif it.get("target") and os.path.exists(it["target"]):
            src = it["target"]
    try:
        if icon_to_png(src, path):
            return path
    except Exception:
        pass
    return None
