# -*- coding: utf-8 -*-
"""
audit.py — 可清理审计（活体测量已知位置 + A/B 风险分层）

与扫描索引无关：直接测量系统「已知可清理位置」的真实体积。
分两档：
  safe    A · 零风险   临时文件/应用缓存，删除后自动重建
  confirm B · 需确认   可能是要保留的数据或可重下的大件

清理动作不在此实现——由 server 复用 cleaner.preview / cleaner.execute 完成。
"""
import glob
import hashlib
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import rules

CACHE_TTL = 30          # 审计结果缓存秒数
SCAN_BUDGET = 45        # 单次活体测量总预算秒数（超时按已测值返回）
MEASURE_WORKERS = 10    # 并行测量线程数（大量小文件时 IO 并行收益明显）

TIER_ORDER = ("safe", "confirm", "info")
TIERS = {
    "safe":    {"label": "A · 零风险",  "desc": "临时文件与应用缓存，删除后系统/应用会自动重建"},
    "confirm": {"label": "B · 需确认",  "desc": "可能是你要保留的数据或可重下的大件，清理前请逐项确认"},
    "info":    {"label": "C · 未收录",  "desc": "实测用户主目录一级子目录体积，用于发现漏掉的占用大户；仅提示，不计入可清理"},
}

# ---------------------------------------------------------------- 动态发现
# 除了固定的已知位置，再按「目录命名」在用户目录中扫描缓存 / 日志 / 更新残留，
# 覆盖 Electron / Chromium 类应用各自散落的缓存目录（如 *\Cache、*\CachedData、*-updater）。
# (根路径模板, 下钻层数)
DISCOVERY_ROOTS = [
    ("%LOCALAPPDATA%", 4),
    ("%APPDATA%", 4),
    ("%USERPROFILE%", 2),      # 仅用户主目录浅层（AppData 已单独覆盖）
]
DISCOVERY_MIN_BYTES = 16 * 1024 * 1024   # 单个发现项至少 16MB 才纳入
DISCOVERY_MAX_ITEMS = 60                 # 发现项上限（按体积取大）
DISCOVERY_BUDGET = 25                    # 发现阶段预算秒数
DISCOVERY_DIR_CAP = 60000                # 发现阶段最多访问的目录数
# 下钻时直接跳过（体积大且几乎不含缓存）的目录名
DISCOVERY_PRUNE = {
    "appdata", "node_modules", ".git", ".svn", "venv", "site-packages",
    "__pycache__", "dist", "build", "target", ".gradle", ".m2",
}
# 发现阶段永不纳入的前缀（含系统数据库文件，如 WebCacheV01.dat，误删有风险）
DISCOVERY_EXCLUDE = [
    "%LOCALAPPDATA%\\Microsoft\\Windows",
]

# ---------------------------------------------------------------- 未收录目录实测
# 「由大到小定位」：实测用户主目录的一级子目录体积，把没有被 A/B 收录的大目录列出来。
# 命名识别只认缓存/日志/更新残留，像 .workbuddy\workspace 这种「非缓存命名的大户」只能靠实测发现。
CENSUS_ROOTS = ["%USERPROFILE%"]
CENSUS_SKIP_NAMES = {"appdata"}          # 用户主目录下跳过 AppData（其缓存已由固定清单+动态发现覆盖）
CENSUS_MIN_BYTES = 100 * 1024 * 1024     # 未收录部分至少 100MB 才列出
CENSUS_MAX_ITEMS = 15
CENSUS_TTL = 3600                        # 目录体积变化慢，实测结果缓存 1 小时

# label, tier, mode, path, desc/regenerate/patterns/excludes/actionable/note
# mode: children(清空目录内容、保留目录) | tree(连目录一起删) | glob(按通配删文件)
AUDIT_TARGETS = [
    # ---------------- A · 零风险 ----------------
    {"id": "user-temp", "label": "用户临时文件", "tier": "safe", "mode": "children",
     "path": "%TEMP%", "excludes": ["trae-agent-toolhost"], "regenerate": True},
    {"id": "win-temp", "label": "系统临时文件", "tier": "safe", "mode": "children",
     "path": "%SystemRoot%\\Temp", "regenerate": True},
    {"id": "updater-swapface", "label": "Swapface 更新残留", "tier": "safe", "mode": "tree",
     "path": "%LOCALAPPDATA%\\swapface-updater", "regenerate": True},
    {"id": "updater-neo4j", "label": "Neo4j 更新残留", "tier": "safe", "mode": "tree",
     "path": "%LOCALAPPDATA%\\neo4j-desktop-updater", "regenerate": True},
    {"id": "updater-genie", "label": "Genie WorkBuddy 更新残留", "tier": "safe", "mode": "tree",
     "path": "%LOCALAPPDATA%\\@genieworkbuddy-desktop-updater", "regenerate": True},
    {"id": "updater-zcode", "label": "ZCode 更新残留", "tier": "safe", "mode": "tree",
     "path": "%LOCALAPPDATA%\\@zcodedesktop-updater", "regenerate": True},
    {"id": "chrome-cache", "label": "Chrome Cache", "tier": "safe", "mode": "children",
     "path": "%LOCALAPPDATA%\\Google\\Chrome\\User Data\\Default\\Cache", "regenerate": True},
    {"id": "chrome-code-cache", "label": "Chrome Code Cache", "tier": "safe", "mode": "children",
     "path": "%LOCALAPPDATA%\\Google\\Chrome\\User Data\\Default\\Code Cache", "regenerate": True},
    {"id": "chrome-gpu-cache", "label": "Chrome GPUCache", "tier": "safe", "mode": "children",
     "path": "%LOCALAPPDATA%\\Google\\Chrome\\User Data\\Default\\GPUCache", "regenerate": True},
    {"id": "edge-cache", "label": "Edge Cache", "tier": "safe", "mode": "children",
     "path": "%LOCALAPPDATA%\\Microsoft\\Edge\\User Data\\Default\\Cache", "regenerate": True},
    {"id": "thumbnails", "label": "缩略图缓存", "tier": "safe", "mode": "glob",
     "path": "%LOCALAPPDATA%\\Microsoft\\Windows\\Explorer", "patterns": ["thumbcache_*.db"], "regenerate": True},
    {"id": "d3dscache", "label": "着色器缓存 D3DSCache", "tier": "safe", "mode": "children",
     "path": "%LOCALAPPDATA%\\D3DSCache", "regenerate": True},
    {"id": "inetcache", "label": "IE/系统网络缓存 INetCache", "tier": "safe", "mode": "children",
     "path": "%LOCALAPPDATA%\\Microsoft\\Windows\\INetCache", "regenerate": True},
    {"id": "crashdumps", "label": "崩溃转储 CrashDumps", "tier": "safe", "mode": "children",
     "path": "%LOCALAPPDATA%\\CrashDumps", "regenerate": True},
    {"id": "conda-pkgs", "label": "Conda 包缓存", "tier": "safe", "mode": "children",
     "path": "%USERPROFILE%\\.conda\\pkgs", "regenerate": True},
    {"id": "vscode-cache", "label": "VSCode Cache", "tier": "safe", "mode": "children",
     "path": "%APPDATA%\\Code\\Cache", "regenerate": True},
    {"id": "vscode-cacheddata", "label": "VSCode CachedData", "tier": "safe", "mode": "children",
     "path": "%APPDATA%\\Code\\CachedData", "regenerate": True},
    {"id": "pip-cache-local", "label": "pip 缓存", "tier": "safe", "mode": "children",
     "path": "%LOCALAPPDATA%\\pip\\Cache", "regenerate": True},
    {"id": "npm-cache", "label": "npm 缓存", "tier": "safe", "mode": "children",
     "path": "%LOCALAPPDATA%\\npm-cache", "regenerate": True},
    {"id": "trae-cache", "label": "Trae CN Cache", "tier": "safe", "mode": "children",
     "path": "%APPDATA%\\Trae CN\\Cache", "regenerate": True},
    {"id": "c-tmp", "label": "C:\\tmp 测试残留", "tier": "safe", "mode": "children",
     "path": "C:\\tmp", "regenerate": True},
    {"id": "c-360", "label": "360 安全区残留", "tier": "safe", "mode": "tree",
     "path": "C:\\$360Section", "regenerate": True},
    {"id": "c-selenium", "label": "Selenium 临时配置", "tier": "safe", "mode": "children",
     "path": "C:\\selenium", "regenerate": True},
    {"id": "recycle-bin", "label": "回收站", "tier": "safe", "mode": "children",
     "path": "C:\\$Recycle.Bin", "regenerate": False},
    {"id": "nvidia-downloader", "label": "NVIDIA 驱动下载残留", "tier": "safe", "mode": "tree",
     "path": "C:\\ProgramData\\NVIDIA Corporation\\Downloader", "regenerate": True,
     "allow_protected": True, "note": "驱动包下载缓存，装完即可删除"},

    # ---------------- B · 需确认 ----------------
    {"id": "downloads-installers", "label": "下载目录安装包", "tier": "confirm", "mode": "glob",
     "path": "%USERPROFILE%\\Downloads",
     "patterns": ["*.exe", "*.msi", "*.msu", "*.rar", "*.7z", "*.iso"],
     "regenerate": False, "note": "装完即可删除；确认后清理全部安装包"},
    {"id": "d-pip-cache", "label": "D:\\pip_cache 下载缓存", "tier": "confirm", "mode": "children",
     "path": "D:\\pip_cache", "regenerate": True, "note": "删除后 pip 会重新下载"},
    {"id": "d-pnpm-store", "label": "D:\\.pnpm-store 全局存储", "tier": "confirm", "mode": "children",
     "path": "D:\\.pnpm-store", "regenerate": True, "note": "删除后 pnpm 会重新拉取"},
    {"id": "user-cache", "label": "用户 .cache（模型/运行时）", "tier": "confirm", "mode": "children",
     "path": "%USERPROFILE%\\.cache", "regenerate": True, "note": "含 codex-runtimes / huggingface，删除后会重下"},
    {"id": "d-ollama", "label": "D:\\LLM\\Ollama 本地模型", "tier": "confirm", "mode": "children",
     "path": "D:\\LLM\\Ollama", "regenerate": False, "note": "本地大模型，删除后需重新下载"},
    {"id": "d-docker", "label": "Docker 数据盘 (wsl vhdx)", "tier": "confirm", "mode": "tree",
     "path": "D:\\Docker\\wsl", "regenerate": False, "actionable": False,
     "note": "请用 docker system prune 回收，勿直接删除 vhdx"},
    {"id": "d-i4tools-backup", "label": "爱思助手 iPhone 备份", "tier": "confirm", "mode": "tree",
     "path": "D:\\i4Tools9", "regenerate": False, "note": "含 CustomizedBackup 真实备份数据，删除前务必确认"},
    {"id": "package-cache", "label": "VS/VC 安装缓存 Package Cache", "tier": "confirm", "mode": "children",
     "path": "C:\\ProgramData\\Package Cache", "regenerate": False, "allow_protected": True,
     "note": "Visual Studio / VC++ 安装包缓存；删除后修复/卸载可能需要重新下载"},
    {"id": "chromium-snapshots", "label": "Chromium 浏览器二进制快照", "tier": "confirm", "mode": "tree",
     "path": "%USERPROFILE%\\.chromium-browser-snapshots", "regenerate": False,
     "note": "Playwright/Puppeteer 下载的浏览器，按需可重新下载"},
    {"id": "larkshell-cache", "label": "飞书 LarkShell 本地缓存", "tier": "confirm", "mode": "children",
     "path": "%APPDATA%\\LarkShell\\aha", "regenerate": True,
     "note": "飞书消息/文档本地缓存与下载记录，删除后首次进入会重新拉取"},
    {"id": "wechat-files", "label": "微信接收文件 xwechat_files", "tier": "confirm", "mode": "tree",
     "path": "%USERPROFILE%\\xwechat_files", "regenerate": False,
     "note": "微信聊天接收的图片/文件/视频，删除后无法恢复"},
]

_cache = {"at": 0.0, "data": None, "entries": None}


def _fmt(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % int(n)
        n /= 1024


def _expand(path):
    return os.path.expandvars(path)


def _real_of(path):
    """真实路径（解 junction / 符号链接）；不是链接时返回空串，前端就不多显示一行。"""
    try:
        ab = os.path.abspath(path)
        real = os.path.realpath(ab)
    except OSError:
        return ""
    if os.path.normcase(os.path.normpath(real)) != os.path.normcase(os.path.normpath(ab)):
        return real
    return ""


def _drive_of(path):
    """数据实际所在的盘符（如 'C:'）。Downloads/Documents 等是指向 D 盘的 junction，
    显示路径在 C 盘、实体其实在 D 盘——必须按真实位置归属，否则汇总会误导。"""
    try:
        real = os.path.realpath(os.path.abspath(path))
    except OSError:
        real = path
    return (os.path.splitdrive(real)[0] or "?").upper()


def _drive_breakdown(items):
    """按真实盘符汇总体积与项数（用于解决「C/D 混在一个数字里」）。"""
    agg = {}
    for it in items:
        d = it.get("drive") or "?"
        a = agg.setdefault(d, {"drive": d, "bytes": 0, "items": 0})
        a["bytes"] += it["bytes"]
        a["items"] += 1
    out = sorted(agg.values(), key=lambda x: -x["bytes"])
    for a in out:
        a["bytes_fmt"] = _fmt(a["bytes"])
    return out


def _dirsize(path, deadline):
    """返回 (bytes, files)。容忍错误、不跟随符号链接、deadline 超时截断。"""
    total = 0
    files = 0
    stack = [path]
    while stack:
        if time.time() > deadline:
            break
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError:
                        pass
        except OSError:
            pass
    return total, files


def _resolve_paths(entry):
    """返回该项「实际可删除」的路径清单。"""
    path = _expand(entry["path"])
    mode = entry["mode"]
    if mode == "glob":
        out = []
        for pat in entry.get("patterns", ["*"]):
            out.extend(glob.glob(os.path.join(path, pat)))
        return out
    if mode == "tree" or not os.path.isdir(path):
        return [path] if os.path.exists(path) else []
    excludes = set(entry.get("excludes", []))
    out = []
    try:
        with os.scandir(path) as it:
            for e in it:
                if e.name in excludes:
                    continue
                out.append(e.path)
    except OSError:
        pass
    return out


def _measure(entry, deadline):
    total = 0
    files = 0
    for p in _resolve_paths(entry):
        if os.path.isdir(p) and not os.path.islink(p):
            b, f = _dirsize(p, deadline)
            total += b
            files += f
        else:
            try:
                total += os.path.getsize(p)
                files += 1
            except OSError:
                pass
    return total, files


_disc = {"at": 0.0, "data": None}
_census_cache = {"at": 0.0, "data": None}


def _known_target_paths():
    """固定清单展开后的绝对路径（normcase），用于给发现结果去重。"""
    out = []
    for e in AUDIT_TARGETS:
        out.append(rules.norm(_expand(e["path"])))
    return out


def _contains_known(np_path, known):
    """np_path 是否包住了某个固定目标（避免连固定目标一起删）。"""
    for k in known:
        if k.startswith(np_path + "\\"):
            return True
    return False


def _entry_from(kind, path):
    """把发现的目录转成与 AUDIT_TARGETS 同构的条目。"""
    name = os.path.basename(path)
    parent = os.path.basename(os.path.dirname(path))
    label = ("%s\\%s" % (parent, name)) if parent else name
    if kind == "updater":
        mode, note = "tree", "自动发现：应用更新残留，装完新版即废弃"
    elif kind == "log":
        mode, note = "children", "自动发现：应用日志/追踪，滚动重建"
    else:
        mode, note = "children", "自动发现：应用缓存，删除后自动重建"
    return {
        "id": "disc-" + hashlib.md5(rules.norm(path).encode("utf-8")).hexdigest()[:10],
        "label": label, "tier": "safe", "mode": mode, "path": path,
        "regenerate": True, "discovered": True, "kind": kind, "note": note,
    }


def _walk_discover(root, depth_left, known, protect, exclude, out, deadline, budget):
    """按目录命名下钻找缓存/日志/更新残留；命中即止（不再深入）。"""
    stack = [(root, depth_left)]
    while stack:
        if time.time() > deadline or budget["dirs"] <= 0:
            return
        cur, left = stack.pop()
        budget["dirs"] -= 1
        try:
            entries = list(os.scandir(cur))
        except OSError:
            continue
        for e in entries:
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if e.name.strip().lower() in DISCOVERY_PRUNE:
                continue
            p = e.path
            np_ = rules.norm(p)
            if rules.is_system_path(p) or rules.in_prefixes(p, protect) \
                    or rules.in_prefixes(p, exclude):
                continue
            kind = None
            if rules.is_updater_dir_name(e.name):
                kind = "updater"
            elif rules.is_cache_dir_name(e.name):
                kind = "cache"
            elif rules.is_log_dir_name(e.name):
                kind = "log"
            if kind:
                if not rules.in_prefixes(np_, known) and not _contains_known(np_, known):
                    out.append(_entry_from(kind, p))
                continue
            if left > 1:
                stack.append((p, left - 1))


def _discover(config):
    """在用户目录中动态发现缓存/日志/更新残留（带 TTL 缓存）。"""
    now = time.time()
    if _disc["data"] is not None and now - _disc["at"] < CACHE_TTL:
        return _disc["data"]
    protect = [rules.norm(p) for p in config.get("protect", [])]
    exclude = [rules.norm(_expand(p)) for p in DISCOVERY_EXCLUDE]
    known = _known_target_paths()
    out = []
    deadline = time.time() + DISCOVERY_BUDGET
    budget = {"dirs": DISCOVERY_DIR_CAP}
    for tpl, depth in DISCOVERY_ROOTS:
        root = _expand(tpl)
        if os.path.isdir(root):
            _walk_discover(root, depth, known, protect, exclude, out, deadline, budget)
    dedup = {}
    for it in out:
        dedup[rules.norm(it["path"])] = it
    items = list(dedup.values())
    _disc["at"] = time.time()
    _disc["data"] = items
    return items


def _census_candidates(protect):
    """实测候选：用户主目录下的一级子目录（排除 AppData / 系统目录 / 跨盘链接）。

    跨盘链接（如 Downloads → D:\\Cdata）不算本盘占用，直接跳过，避免又把 D 盘数据算到 C 盘。
    """
    out = []
    seen = set()
    for tpl in CENSUS_ROOTS:
        root = _expand(tpl)
        if not os.path.isdir(root):
            continue
        root_drive = _drive_of(root)
        try:
            entries = list(os.scandir(root))
        except OSError:
            continue
        for e in entries:
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if e.name.strip().lower() in CENSUS_SKIP_NAMES:
                continue
            p = e.path
            np_ = rules.norm(p)
            if np_ in seen or rules.is_system_path(p) or rules.in_prefixes(p, protect):
                continue
            if _drive_of(p) != root_drive:
                continue
            seen.add(np_)
            out.append({
                "id": "census-" + hashlib.md5(np_.encode("utf-8")).hexdigest()[:10],
                "label": e.name, "tier": "info", "mode": "children", "path": p,
                "actionable": False, "regenerate": False,
            })
    return out


def _census_sizes(cands, deadline, progress=None):
    """实测候选目录体积。带 TTL 缓存：目录体积变化慢，没必要每次审计都重走一遍。"""
    cache = _census_cache["data"]
    if not cache or time.time() - _census_cache["at"] > CENSUS_TTL:
        cache = {}
    todo = [c for c in cands if rules.norm(c["path"]) not in cache]
    if todo:
        got = _measure_all(todo, deadline, progress=progress, lo=86, hi=96)
        for c in todo:
            cache[rules.norm(c["path"])] = got.get(c["id"], (0, 0))
        _census_cache["at"] = time.time()
    _census_cache["data"] = cache
    out = {}
    for c in cands:
        key = rules.norm(c["path"])
        if key in cache:
            out[c["id"]] = cache[key]
    return out


def _measure_all(entries, deadline, progress=None, lo=0.0, hi=1.0):
    """并行测量各条目 (bytes, files)；返回 {id: (bytes, files)}。

    progress(done, total, label): 每测完一项回调一次，供前端进度条使用。
    """
    res = {}
    total = len(entries)
    if not total:
        return res
    workers = max(1, min(MEASURE_WORKERS, total))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_measure, e, deadline): e for e in entries}
        n = 0
        for fut in as_completed(futs):
            e = futs[fut]
            try:
                res[e["id"]] = fut.result()
            except Exception:  # noqa: BLE001
                res[e["id"]] = (0, 0)
            n += 1
            if progress:
                try:
                    progress(lo + (hi - lo) * n / total, n, total, e.get("label", ""))
                except Exception:  # noqa: BLE001
                    pass
    return res


def _is_blocked(entry, path, protect):
    """统一保护判定：显式 allow_protected 的条目可越过系统目录黑名单。"""
    allow = bool(entry.get("allow_protected", False))
    if rules.is_system_path(path) and not allow:
        return True
    return rules.in_prefixes(path, protect)


def cached():
    """仍在 TTL 内则返回上次审计结果，否则 None（用于不发请求就能拿到数据）。"""
    if _cache["data"] and time.time() - _cache["at"] < CACHE_TTL:
        return _cache["data"]
    return None


def scan(config, refresh=False, progress=None):
    """活体审计：测量已知可清理位置 + 动态发现，按 A/B/C 聚合。带 TTL 缓存。

    progress(dict)：阶段进度回调
        {"stage": "discover|measure|census|done", "pct": 0-100,
         "processed": n, "total": m, "current": "当前项", "elapsed": s}
    """
    now = time.time()
    if not refresh and _cache["data"] and now - _cache["at"] < CACHE_TTL:
        if progress:
            progress({"stage": "done", "pct": 100, "processed": 0, "total": 0,
                      "current": "", "elapsed": 0.0, "cached": True})
        return _cache["data"]

    t0 = time.time()
    deadline = t0 + SCAN_BUDGET
    protect = config.get("protect", [])

    def emit(stage, pct, processed=0, total=0, current=""):
        if not progress:
            return
        try:
            progress({"stage": stage, "pct": int(pct), "processed": processed,
                      "total": total, "current": current,
                      "elapsed": round(time.time() - t0, 1)})
        except Exception:  # noqa: BLE001
            pass

    fixed = list(AUDIT_TARGETS)
    census = _census_candidates(protect)
    emit("discover", 2, current="正在发现应用缓存 / 日志 / 更新残留")

    # 发现阶段与固定项测量并行（原来串行，白白多等一整段发现耗时）
    step = lambda pct, n, total, label: emit("measure", pct, n, total, label)  # noqa: E731
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_disc = pool.submit(_discover, config)
        sizes = _measure_all(fixed, deadline, progress=step, lo=2, hi=45)
        discovered = f_disc.result()

    sizes.update(_measure_all(discovered, deadline, progress=step, lo=45, hi=85))
    emit("census", 86, current="正在实测用户目录大项")
    sizes.update(_census_sizes(census, deadline, progress=step))
    emit("measure", 96, current="正在汇总")

    # 发现项：过滤受保护 / 过小，按体积取前 N 大（大头优先）
    cand = []
    for entry in discovered:
        path = _expand(entry["path"])
        b, f = sizes.get(entry["id"], (0, 0))
        if b < DISCOVERY_MIN_BYTES or _is_blocked(entry, path, protect):
            continue
        cand.append((b, entry))
    cand.sort(key=lambda x: -x[0])
    _cache["entries"] = fixed + [e for _b, e in cand[:DISCOVERY_MAX_ITEMS]]

    tiers = {k: {"key": k, "label": TIERS[k]["label"], "desc": TIERS[k]["desc"],
                 "bytes": 0, "cleanable": 0, "files": 0, "items": []}
             for k in TIER_ORDER}

    covered = {}          # 已被收录路径 → 体积，用于给「未收录」扣减
    for entry in _cache["entries"]:
        path = _expand(entry["path"])
        b, f = sizes.get(entry["id"], (0, 0))
        actionable = bool(entry.get("actionable", True))
        protected = _is_blocked(entry, path, protect)
        item = {
            "id": entry["id"], "label": entry["label"], "path": path,
            "bytes": b, "bytes_fmt": _fmt(b), "files": f,
            "drive": _drive_of(path), "real_path": _real_of(path),
            "protected": protected, "actionable": actionable,
            "regenerate": bool(entry.get("regenerate", False)),
            "discovered": bool(entry.get("discovered", False)),
            "note": entry.get("note", ""),
        }
        covered[rules.norm(path)] = b
        t = tiers[entry["tier"]]
        t["items"].append(item)
        t["bytes"] += b
        t["files"] += f
        if (not protected) and actionable:
            t["cleanable"] += b

    # 未收录大目录：实测体积 - 其中已被 A/B 收录的部分
    info = []
    for entry in census:
        b, f = sizes.get(entry["id"], (0, 0))
        np_ = rules.norm(entry["path"])
        sub = sum(v for k, v in covered.items() if k.startswith(np_ + "\\"))
        rest = b - sub
        if rest < CENSUS_MIN_BYTES:
            continue
        info.append({
            "id": entry["id"], "label": entry["label"], "path": entry["path"],
            "bytes": b, "bytes_fmt": _fmt(b), "files": f,
            "covered": sub, "covered_fmt": _fmt(sub),
            "rest": rest, "rest_fmt": _fmt(rest),
            "drive": _drive_of(entry["path"]), "real_path": _real_of(entry["path"]),
            "protected": False, "actionable": False, "regenerate": False,
            "discovered": False, "note": "未收录：不计入可清理，仅供定位占用大户",
        })
    info.sort(key=lambda x: -x["rest"])
    for item in info[:CENSUS_MAX_ITEMS]:
        tiers["info"]["items"].append(item)
        tiers["info"]["bytes"] += item["bytes"]
        tiers["info"]["files"] += item["files"]

    for k in TIER_ORDER:
        t = tiers[k]
        if k == "info":
            t["items"].sort(key=lambda x: -x["rest"])
        else:
            t["items"].sort(key=lambda x: -x["bytes"])
        t["bytes_fmt"] = _fmt(t["bytes"])
        t["cleanable_fmt"] = _fmt(t["cleanable"])
        t["drives"] = _drive_breakdown(t["items"])

    data = {
        "ok": True,
        "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t0)),
        "scanned_ts": t0,
        "elapsed": round(time.time() - t0, 1),
        "tiers": [tiers[k] for k in TIER_ORDER],
        "totals": {
            "safe_cleanable": tiers["safe"]["cleanable"],
            "confirm_cleanable": tiers["confirm"]["cleanable"],
            "safe_cleanable_fmt": _fmt(tiers["safe"]["cleanable"]),
            "confirm_cleanable_fmt": _fmt(tiers["confirm"]["cleanable"]),
        },
    }
    _cache["at"] = time.time()
    _cache["data"] = data
    emit("done", 100, current="完成")
    return data


def cleanable_paths(config, tier, item_id=None):
    """某档（或单个条目）下真正可交给 cleaner 执行的具体路径清单。"""
    protect = config.get("protect", [])
    entries = _cache.get("entries")
    if not entries:
        entries = list(AUDIT_TARGETS) + _discover(config)
    out = []
    for entry in entries:
        if entry["tier"] != tier:
            continue
        if item_id and entry["id"] != item_id:
            continue
        if not entry.get("actionable", True):
            continue
        path = _expand(entry["path"])
        if _is_blocked(entry, path, protect):
            continue
        out.extend(_resolve_paths(entry))
    return out


def allowed_system_paths(config, tier, item_id=None):
    """本档中允许越过系统黑名单的显式白名单路径（normcase）。"""
    entries = _cache.get("entries")
    if not entries:
        entries = list(AUDIT_TARGETS) + _discover(config)
    out = []
    for entry in entries:
        if entry["tier"] != tier:
            continue
        if item_id and entry["id"] != item_id:
            continue
        if entry.get("allow_protected"):
            out.append(rules.norm(_expand(entry["path"])))
    return out


def invalidate():
    _cache["at"] = 0.0
    _cache["data"] = None
    _cache["entries"] = None
    _disc["at"] = 0.0
    _disc["data"] = None
    _census_cache["at"] = 0.0
    _census_cache["data"] = None