# -*- coding: utf-8 -*-
"""
rules.py — 规则库（垃圾识别 / 缓存目录 / 系统保护 / 分类辅助）

规则全部可被 config.json 覆盖（用户配置优先级更高）。
Windows 路径匹配一律先 normcase（大小写不敏感）。
"""
import os

# ---------------------------------------------------------------- 系统保护目录（硬编码黑名单，永不入清理清单）
SYSTEM_DIR_PREFIXES = [
    "c:\\windows",
    "c:\\program files",
    "c:\\program files (x86)",
    "c:\\programdata",
    "c:\\$recycle.bin",
    "c:\\system volume information",
    "c:\\recovery",
    "c:\\perflogs",
    "c:\\boot",
    "c:\\efi",
    "c:\\msocache",
]

# 永不清理的单个文件（无论在哪）
SYSTEM_NAMES = {
    "hiberfil.sys", "pagefile.sys", "swapfile.sys",
    "ntuser.dat", "ntuser.dat.log", "bootmgr", "pagefile",
}

# ---------------------------------------------------------------- 垃圾扩展名（低风险）
GARBAGE_EXTS = {
    ".tmp", ".temp", ".bak", ".old", ".~tmp", ".chk", ".dmp",
    ".log", ".log1", ".log2", ".etl", ".wevt", ".evtx",
    ".dat~", ".gid", ".crdownload", ".part", ".partial",
    ".download", ".opdownload", ".!ut", ".lck", ".lock",
}

# 垃圾文件名（精确）
GARBAGE_NAMES = {
    "thumbs.db", "ehthumbs.db", "desktop.ini", ".ds_store",
    "ntuser.ini", "iconcache.db",
}

# 安装包 / 压缩包扩展名（中风险，需确认）
INSTALLER_EXTS = {".exe", ".msi", ".msu", ".msp", ".iso", ".img",
                  ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".cab"}

# 用户数据目录映射（用于分类“用户数据”）
USER_DATA_DIRS = ("desktop", "documents", "downloads", "pictures",
                  "videos", "music", "onedrive", "3d objects")

# ---------------------------------------------------------------- 动态发现的目录命名规则
# 应用缓存目录名（normcase 后精确匹配）——删后应用会自动重建
CACHE_DIR_NAMES = {
    "cache", "cache_data", ".cache", "httpcache", "webcache", "mediacache",
    "code cache", "gpu cache", "gpucache", "cacheddata", "cached data",
    "cachestorage", "service worker", "shadercache", "grshadercache",
    "dawncache", "dawn_graphite_cache", "dawnwebgpucache", "component_crx_cache",
    "scriptcache", "crashpad", "crashdumps", "dumps", "minidump",
    "temp", "tmp",
}

# 日志 / 追踪目录名——应用会滚动重建
LOG_DIR_NAMES = {"logs", "log", "traces", "trace"}


def is_cache_dir_name(name):
    return (name or "").strip().lower() in CACHE_DIR_NAMES


def is_log_dir_name(name):
    return (name or "").strip().lower() in LOG_DIR_NAMES


def is_updater_dir_name(name):
    """electron-updater 类更新残留目录（如 @zcodedesktop-updater）。"""
    n = (name or "").strip().lower()
    return "updater" in n


def default_cache_dirs(env):
    """根据环境变量展开默认缓存目录清单（存在才返回）。"""
    out = []
    def add(p):
        if p and os.path.isdir(p):
            out.append(os.path.normcase(os.path.normpath(p)))

    local = env.get("LOCALAPPDATA", "")
    appdata = env.get("APPDATA", "")
    tmp = env.get("TEMP") or env.get("TMP") or ""
    user = env.get("USERPROFILE", "")

    add(tmp)
    if env.get("SystemRoot"):
        add(os.path.join(env["SystemRoot"], "Temp"))
    add(local)  # 整个 LOCALAPPDATA 不算缓存！下面只加明确的缓存子目录

    # 明确的应用缓存子目录（v1 安全清单）
    add(os.path.join(local, "Temp"))
    add(os.path.join(local, "pip", "cache"))
    add(os.path.join(appdata, "npm-cache"))
    add(os.path.join(local, "Google", "Chrome", "User Data", "Default", "Cache"))
    add(os.path.join(local, "Google", "Chrome", "User Data", "Default", "Code Cache"))
    add(os.path.join(local, "Microsoft", "Edge", "User Data", "Default", "Cache"))
    add(os.path.join(local, "Microsoft", "Edge", "User Data", "Default", "Code Cache"))
    add(os.path.join(local, "Microsoft", "Windows", "Explorer"))
    add(os.path.join(local, "CrashDumps"))
    add(os.path.join(local, "D3DSCache"))
    add(os.path.join(local, "Microsoft", "Windows", "INetCache"))
    add(os.path.join(appdata, "Mozilla", "Firefox", "Profiles"))   # 只列 profile，具体 cache 子目录走规则
    return sorted(set(out))


# ---------------------------------------------------------------- 分类辅助

def norm(path):
    return os.path.normcase(os.path.normpath(path))


def in_prefixes(path, prefixes):
    """path 是否落在任一前缀下（含前缀本身）。"""
    p = norm(path)
    for pre in prefixes:
        pre = norm(pre)
        if p == pre or p.startswith(pre + "\\"):
            return True
    return False


def is_system_path(path):
    return in_prefixes(path, SYSTEM_DIR_PREFIXES) or \
        os.path.basename(norm(path)).lower() in SYSTEM_NAMES
