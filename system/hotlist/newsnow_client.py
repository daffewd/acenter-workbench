# -*- coding: utf-8 -*-
"""
热榜聚合（hotlist）· NewsNow 数据客户端 —— 纯标准库，零第三方依赖

本模块从 system/media/backend/server_modules/{core,tasks_newsnow_hotspots}.py 中
抽出「只读热榜浏览」需要的最小一整套能力，供独立应用 hotlist 使用：

    sources()                     读取 NewsNow 的源清单（system/newsnow/shared/sources.json）
    ensure_server()               保证「本应用专属」的 NewsNow 服务可用（Vite dev，默认 :5174）
    fetch_hot()                   拉单个源热榜（内存 TTL 缓存 + 失败熔断）
    fetch_hot_batch()             多源并发拉取后按热度合并去重
    status()                      给前端状态徽标用
    shutdown()                    退出时回收自己拉起的 Node 进程树

与 media 版的有意差异：
  1. 端口独立（5174），不与 media 在跑的 :5173 争抢；两边各持自己的进程句柄。
  2. 默认缓存 TTL 收敛到 600s（media 是 12h）——本应用是「看当下热榜」，
     12h 缓存对浏览场景没有意义；用户点「刷新」仍可用 force=1 绕过。
  3. 本机 HTTP 一律走空 ProxyHandler 的 opener。shell 里 HTTP_PROXY 指向沙箱代理，
     urllib 默认会读它，把 127.0.0.1 的请求劫持出去（历史事故）。
  4. 拉起 Node 时显式剔除 *_PROXY：Node 默认不认 HTTP_PROXY，剔除后行为与 media
     现行一致，但对环境变量不再敏感。
  5. 退出时回收进程树（taskkill /T），避免每次重启攒下孤儿 Node。
  6. 启动预热只拉一批「常用源」，不再像 media 那样一次性打满 98 个源。
"""
from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# ── 路径 ─────────────────────────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))                 # system/hotlist
ROOT_DIR = os.path.dirname(os.path.dirname(BASE_DIR))                 # gongzuotai
NEWSNOW_DIR = os.environ.get("HOTLIST_NEWSNOW_DIR") or os.path.join(ROOT_DIR, "system", "newsnow")
SOURCES_PATH = os.path.join(NEWSNOW_DIR, "shared", "sources.json")
ICON_DIR = os.path.join(NEWSNOW_DIR, "public", "icons")
LOG_DIR = os.path.join(ROOT_DIR, "logs")

# ── 参数（全部可用环境变量覆盖，便于排查）──────────────────────────────────
NEWSNOW_PORT = int(os.environ.get("HOTLIST_NEWSNOW_PORT", "5174"))
API_BASE = (os.environ.get("HOTLIST_NEWSNOW_API_BASE") or "http://127.0.0.1:%d" % NEWSNOW_PORT).rstrip("/")
FALLBACK_API_BASE = os.environ.get("HOTLIST_NEWSNOW_FALLBACK", "https://newsnow.busiyi.world").rstrip("/")
CACHE_TTL_SECONDS = int(os.environ.get("HOTLIST_CACHE_TTL", "600"))
# 后台刷新节流：同一源 90s 内最多回源一次（点榜单时只读缓存，回源交给后台）
REFRESH_MIN_INTERVAL = float(os.environ.get("HOTLIST_REFRESH_INTERVAL", "90"))
FAIL_COOLDOWN_SECONDS = int(os.environ.get("HOTLIST_FAIL_COOLDOWN", "300"))
READY_CACHE_SECONDS = float(os.environ.get("HOTLIST_READY_CACHE", "8"))
LOCAL_STARTUP_TIMEOUT = float(os.environ.get("HOTLIST_STARTUP_TIMEOUT", "90"))
REQUEST_WAIT_SECONDS = float(os.environ.get("HOTLIST_REQUEST_WAIT", "8"))
UNAVAILABLE_COOLDOWN = float(os.environ.get("HOTLIST_UNAVAILABLE_COOLDOWN", "120"))
LIMIT_MAX = 50

COLUMN_LABELS = {
    "china": "国内",
    "tech": "科技",
    "finance": "财经",
    "sports": "体育",
    "world": "国际",
}
COLUMN_ORDER = {"china": 0, "tech": 1, "finance": 2, "sports": 3, "world": 4}

# 启动预热用的常用源（用户点「全部源合并」时仍会按需拉其余源）
POPULAR_SOURCES = [
    "weibo", "zhihu", "baidu", "douyin", "toutiao", "bilibili-hot-search", "tieba",
    "ithome", "36kr-quick", "thepaper", "jin10", "xueqiu-hotstock", "hupu", "douban",
    "sspai", "cls-telegraph",
]

# ── 运行时状态 ───────────────────────────────────────────────────────────────
_sources_cache: dict = {"ts": 0.0, "data": None}
_hot_cache: dict = {}        # {(source_id, limit): {"ts": float, "data": dict}}
_fail_cache: dict = {}       # {source_id: {"ts": float, "error": str}}
_proc = None
_lock = threading.Lock()                 # 保证 Vite dev 只被拉起一次
_ready_until = 0.0
_unavailable_until = 0.0
_warmup_started = False
_log_fh = None
# stale-while-revalidate：后台刷新去重（同源同时只跑一个，90s 内不重复）
_refresh_lock = threading.Lock()
_refresh_inflight: set = set()
_refresh_ts: dict = {}

_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def log(level: str, msg: str = "", /, **fields) -> None:
    # ⚠️ msg 声明为 positional-only：调用方可能顺手写 log("warn", "evt", msg=...)，
    # 若 msg 是普通形参就会直接抛 TypeError（曾因此让 _child_env() 每次都崩、
    # NewsNow 永远拉不起来，日志里攒了 16 万条 api_try_failed ... 'msg'）。
    dup = fields.pop("msg", None)
    if not msg and dup is not None:
        msg, dup = dup, None
    if dup is not None:
        fields["detail"] = dup
    parts = ["[hotlist] %s %-5s %s" % (time.strftime("%H:%M:%S"), level.upper(), msg)]
    for k, v in fields.items():
        parts.append("%s=%s" % (k, v))
    line = " ".join(parts)
    try:
        print(line, flush=True)
    except Exception:
        pass


# ══════════════════════════════════════════════════════════════════════════════
# HTTP 工具
# ══════════════════════════════════════════════════════════════════════════════
def is_local_base(base: str) -> bool:
    return bool(re.search(r"^https?://(?:127\.0\.0\.1|localhost|\[::1\]):\d+", str(base or "")))


def _opener(base: str):
    """本机地址必须绕开代理（否则被 HTTP_PROXY 劫持成 502）。"""
    return _NO_PROXY if is_local_base(base) else urllib.request.build_opener()


def _get_json(url: str, base: str, timeout: float, headers: dict | None = None):
    req = urllib.request.Request(url, method="GET")
    req.add_header("User-Agent", "hotlist/1.0 (+workbench)")
    req.add_header("Accept", "application/json, text/plain, */*")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with _opener(base).open(req, timeout=timeout) as resp:
        raw = resp.read()
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8", "replace"))


# ══════════════════════════════════════════════════════════════════════════════
# 源清单
# ══════════════════════════════════════════════════════════════════════════════
def load_sources(ttl: int = 60) -> list:
    """读取 NewsNow 的 shared/sources.json，返回 hottest / realtime 两类热榜源。

    未声明 type 的源按 NewsNow 的约定视为 hottest。redirect 别名源（如
    v2ex -> v2ex-share）仍保留并带 redirect 字段，由前端决定是否隐藏——
    抓取时 NewsNow 会自行跟随 redirect，不会 500。
    """
    now = time.time()
    if _sources_cache["data"] is not None and now - _sources_cache["ts"] < ttl:
        return _sources_cache["data"]
    try:
        with open(SOURCES_PATH, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except Exception as exc:
        log("error", "sources_load_failed", error=str(exc), path=SOURCES_PATH)
        return _sources_cache["data"] or []

    items = []
    for key, meta in (raw or {}).items():
        if not isinstance(meta, dict):
            continue
        src_type = meta.get("type") or "hottest"
        if src_type not in ("hottest", "realtime"):
            continue
        label = meta.get("name") or key
        title = meta.get("title") or ""
        column = meta.get("column") or "china"
        items.append({
            "id": key,
            "name": label,
            "title": title,
            "label": label + ((" · " + title) if title else ""),
            "type": src_type,
            "column": column,
            "column_label": COLUMN_LABELS.get(column, column),
            "home": meta.get("home") or "",
            "color": meta.get("color") or "",
            "disabled": bool(meta.get("disable")),
            "disable_reason": meta.get("disable") or "",
            "redirect": meta.get("redirect") or "",
            "icon_url": "/newsnow-icons/%s.png" % key.split("-")[0],
            "interval": meta.get("interval") or 0,
        })
    items.sort(key=lambda x: (COLUMN_ORDER.get(x["column"], 9), x["name"], x["id"]))
    _sources_cache["ts"] = now
    _sources_cache["data"] = items
    return items


def source_map() -> dict:
    return {s["id"]: s for s in load_sources()}


# ══════════════════════════════════════════════════════════════════════════════
# 本应用专属 NewsNow 服务（Vite dev）
# ══════════════════════════════════════════════════════════════════════════════
_NODE_PICK = {"path": None}


def _node_candidates() -> list:
    """可能可用的 node.exe：显式指定 > PATH > 常见安装位置 > 托管多版本目录。"""
    out = []
    env = (os.environ.get("HOTLIST_NODE") or "").strip()
    if env:
        out.append(env)
    found = shutil.which("node")
    if found:
        out.append(found)
    out += [
        r"D:\nodejs\node.exe",
        r"C:\Program Files\nodejs\node.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "nodejs", "node.exe"),
    ]
    # WorkBuddy 的托管 Node（多版本）—— 默认 PATH 上的往往是大版本，ABI 可能对不上
    base = os.path.join(os.path.expanduser("~"), ".workbuddy", "binaries", "node", "versions")
    if os.path.isdir(base):
        for d in sorted(os.listdir(base), reverse=True):
            p = os.path.join(base, d, "node.exe")
            if os.path.isfile(p):
                out.append(p)
    seen, res = set(), []
    for p in out:
        if p and p not in seen and os.path.isfile(p):
            seen.add(p)
            res.append(p)
    return res


def _node_loads_sqlite(node: str) -> bool:
    """这个 node 能否加载 newsnow 的 better-sqlite3（原生模块 ABI 必须对上）。

    newsnow 的 node_modules 是给某个 Node 大版本编的；换大版本跑就
    `NODE_MODULE_VERSION` 不匹配 → 数据库建不起来 → 每个源都退化成现抓（慢、且更易超时）。
    直接用 process.dlopen 试一下，能加载就是「对的那个 node」。
    """
    mod = os.path.join(NEWSNOW_DIR, "node_modules", "better-sqlite3",
                       "build", "Release", "better_sqlite3.node")
    if not os.path.isfile(mod):
        return True                 # 没有这个原生模块就不挑版本，按候选顺序取第一个
    code = "try{process.dlopen({exports:{}},process.argv[1])}catch(e){process.exit(3)}"
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        r = subprocess.run([node, "-e", code, mod], capture_output=True,
                           timeout=20, creationflags=flags)
        return r.returncode == 0
    except Exception:
        return False


def _resolve_node() -> str | None:
    """定位 node.exe，并**优先挑能加载 better-sqlite3 的那个**（ABI 要匹配）。

    实测：PATH 上的 node 是 v24，而 newsnow 的原生模块是给 v22 编的 →
    `failed to init database`（内存兜底能跑，但缓存全废）。所以不能「PATH 优先」。
    """
    if _NODE_PICK["path"] and os.path.isfile(_NODE_PICK["path"]):
        return _NODE_PICK["path"]
    cands = _node_candidates()
    if not cands:
        return None
    chosen = next((n for n in cands if _node_loads_sqlite(n)), cands[0])
    if chosen != cands[0]:
        log("info", "node.pick", chosen=chosen, why="better-sqlite3 ABI match")
    _NODE_PICK["path"] = chosen
    return chosen


def _find_launcher() -> list | None:
    """定位 Vite 启动器。

    pnpm / npm 在 Windows 下的 .bin/vite 可能是 POSIX 脚本，无法直接 CreateProcess，
    因此优先用 node 直接跑 node_modules/vite/bin/vite.js。
    """
    node = _resolve_node()
    nodes = [node] if node else []

    direct = os.path.join(NEWSNOW_DIR, "node_modules", "vite", "bin", "vite.js")
    if os.path.isfile(direct) and nodes:
        return nodes + [direct]

    pnpm_root = os.path.join(NEWSNOW_DIR, "node_modules", ".pnpm")
    if os.path.isdir(pnpm_root):
        for entry in sorted((e for e in os.listdir(pnpm_root) if e.startswith("vite@")), reverse=True):
            js = os.path.join(pnpm_root, entry, "node_modules", "vite", "bin", "vite.js")
            if os.path.isfile(js) and nodes:
                return nodes + [js]

    bin_dir = os.path.join(NEWSNOW_DIR, "node_modules", ".bin")
    if os.name == "nt":
        for name in ("vite.CMD", "vite.cmd", "vite.exe"):
            p = os.path.join(bin_dir, name)
            if os.path.isfile(p):
                return [p]
        return None
    p = os.path.join(bin_dir, "vite")
    return [p] if os.path.isfile(p) else None


def _system_proxy() -> str:
    """读 Windows「系统代理」（Clash 等）。

    Node 的 fetch **默认不读系统代理**，所以要把它显式转成 HTTP(S)_PROXY 喂给子进程 ——
    否则被墙的站（news.ycombinator / v2ex / tiktok…）会直连超时，
    表现出来就是「有几个热榜源一直是坏的」。
    """
    if os.name != "nt":
        return ""
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        try:
            if not int(winreg.QueryValueEx(key, "ProxyEnable")[0]):
                return ""
        except OSError:
            return ""
        raw = str(winreg.QueryValueEx(key, "ProxyServer")[0] or "").strip()
    except Exception:
        return ""
    if not raw:
        return ""
    if "=" in raw:          # 形如 http=127.0.0.1:7890;https=127.0.0.1:7891
        pairs = dict(p.split("=", 1) for p in raw.split(";") if "=" in p)
        raw = (pairs.get("https") or pairs.get("http") or "").strip()
    if not raw:
        return ""
    return raw if "://" in raw else "http://" + raw


def _proxy_bypass() -> list:
    """系统代理的「例外」列表 → NO_PROXY（照搬用户自己的意图）。

    ProxyOverride 形如 `*zhihu.com;*jd.com;localhost;10.*;192.168.*`，
    只挑真域名（带点的）—— IP 段那种 NewsNow 也不会去访问。
    """
    out = ["127.0.0.1", "localhost", "::1"]
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Internet Settings")
        raw = str(winreg.QueryValueEx(key, "ProxyOverride")[0] or "")
    except Exception:
        return out
    for item in raw.split(";"):
        item = item.strip().lstrip("*").strip()
        if not item or item == "<local>":
            continue
        if re.fullmatch(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+", item):
            out.append(item)
    return out


def _child_env() -> dict:
    """NewsNow 子进程环境。

    ⚠️ 旧实现**把 `*_PROXY` 全剥掉**，等于让 Node 直连 —— 而这台机器上 Clash 只开了
    「系统代理」，Node 既不读系统代理、（Node 22 起）也不认 HTTP_PROXY，
    于是被墙的源（HN / V2EX / TikTok…）全部超时。现在改成把系统代理**显式喂进去**，
    并用 `NODE_USE_ENV_PROXY=1` 让 Node 认它（`HOTLIST_NEWSNOW_PROXY` 可覆盖）。
    """
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
              "http_proxy", "https_proxy", "all_proxy"):
        env.pop(k, None)
    proxy = (os.environ.get("HOTLIST_NEWSNOW_PROXY") or "").strip() or _system_proxy()
    if proxy:
        if "://" not in proxy:
            proxy = "http://" + proxy
        env["HTTP_PROXY"] = env["HTTPS_PROXY"] = proxy
        env["http_proxy"] = env["https_proxy"] = proxy
        env["NODE_USE_ENV_PROXY"] = "1"
    else:
        log("warn", "proxy.none", detail="未检测到系统代理，被墙的热榜源会直连超时")
    env["NO_PROXY"] = env["no_proxy"] = ",".join(_proxy_bypass())
    return env


def _health_ok(timeout: float = 1.0) -> bool:
    try:
        _get_json(API_BASE + "/api/latest", API_BASE, timeout)
        return True
    except Exception:
        return False


def _spawn() -> None:
    """拉起 Vite dev（调用方需持有 _lock）。"""
    global _proc, _log_fh
    launcher = _find_launcher()
    if not launcher:
        raise RuntimeError("找不到 NewsNow 启动器（node_modules/vite/bin/vite.js 或 .bin/vite）")
    cmd = launcher + ["dev", "--host", "127.0.0.1", "--port", str(NEWSNOW_PORT), "--strictPort"]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        _log_fh = open(os.path.join(LOG_DIR, "hotlist-newsnow.log"), "ab", buffering=0)
    except Exception:
        _log_fh = subprocess.DEVNULL
    _proc = subprocess.Popen(
        cmd,
        cwd=NEWSNOW_DIR,
        stdin=subprocess.DEVNULL,
        stdout=_log_fh,
        stderr=_log_fh,
        env=_child_env(),
        creationflags=flags,
    )
    log("info", "newsnow.spawn", pid=_proc.pid, port=NEWSNOW_PORT, cwd=NEWSNOW_DIR)


def ensure_server(warmup: bool = False, wait_seconds: float | None = None) -> bool:
    """确保 NewsNow 本地服务可用；未启动则拉起。

    返回 True 表示就绪；非本地 base 直接返回 False；等待超时抛 RuntimeError
    （由上层回退到公共实例）。
    """
    global _ready_until, _unavailable_until
    if not is_local_base(API_BASE):
        return False

    now = time.time()
    if _ready_until > now:
        return True
    if _health_ok(1.0):
        _ready_until = time.time() + READY_CACHE_SECONDS
        _unavailable_until = 0.0
        return True

    if not warmup and _unavailable_until > now:
        raise RuntimeError("本地 NewsNow 暂不可用（启动失败冷却中），已回退远程实例")

    if wait_seconds is None:
        wait_seconds = LOCAL_STARTUP_TIMEOUT if warmup else REQUEST_WAIT_SECONDS

    with _lock:
        if not (_proc and _proc.poll() is None):
            if not _health_ok(0.8):          # 双重检查：可能已被别的线程拉起
                try:
                    _spawn()
                except Exception as exc:
                    # 拉起失败（找不到启动器 / 环境构造炸了）也走冷却，
                    # 否则前端的每次轮询都会再试一遍，日志会被刷爆。
                    _unavailable_until = time.time() + UNAVAILABLE_COOLDOWN
                    log("error", "newsnow.spawn_failed", error=str(exc),
                        cooldown=int(UNAVAILABLE_COOLDOWN))
                    raise RuntimeError("本地 NewsNow 拉起失败：%s" % exc) from exc

    deadline = time.time() + max(1.0, wait_seconds)
    while time.time() < deadline:
        if _health_ok(1.5):
            _ready_until = time.time() + READY_CACHE_SECONDS
            _unavailable_until = 0.0
            return True
        time.sleep(0.8)

    _unavailable_until = time.time() + UNAVAILABLE_COOLDOWN
    raise RuntimeError("本地 NewsNow 尚未就绪（正在后台启动，请稍后重试）")


def shutdown() -> None:
    """回收自己拉起的 Node 进程树（工作台 quit 时也会 taskkill /T 代劳，这里是兜底）。"""
    global _proc
    p = _proc
    _proc = None
    pid = p.pid if p is not None and p.poll() is None else _port_pid(NEWSNOW_PORT)
    if not pid:
        return
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10, creationflags=flags)
        elif p is not None:
            p.terminate()
        log("info", "newsnow.stopped", pid=pid)
    except Exception as exc:
        log("warn", "newsnow.stop_failed", error=str(exc))


atexit.register(shutdown)


# ══════════════════════════════════════════════════════════════════════════════
# 热榜拉取
# ══════════════════════════════════════════════════════════════════════════════
_HEAT_LIKE = re.compile(r"^\D{0,6}(\d+(?:\.\d+)?)\s*([万亿kKmM]?)\D{0,6}$")


def parse_heat(text):
    """把「3914 万热度」「1.2亿」「12.3k」这类短字符串解析成整数。

    只接受**看起来就是热度**的短串：长度 ≤ 24 且整串近似「前缀+数字+单位+后缀」。
    media 原版对 extra.hover 无差别正则，而 baidu 等源的 hover 是一整段新闻描述，
    「10月11日，在WTT…」会被抓出 `10` 当成热度——这里显式挡掉。
    返回 (分数, 原文) ；无法判定时返回 (0, "")。
    """
    text = str(text or "").strip()
    if not text or len(text) > 24:
        return 0, ""
    m = _HEAT_LIKE.match(text.replace(",", "").replace(" ", ""))
    if not m:
        return 0, ""
    num = float(m.group(1))
    unit = m.group(2).lower()
    if unit == "万":
        num *= 10000
    elif unit == "亿":
        num *= 100000000
    elif unit == "k":
        num *= 1000
    elif unit == "m":
        num *= 1000000
    return int(num), text


def _api_get_from_base(base: str, source_id: str, latest: bool = True) -> dict:
    url = "%s/api/s?id=%s&latest=%s" % (
        base.rstrip("/"), urllib.parse.quote(source_id), "true" if latest else "false")
    if is_local_base(base):
        return _get_json(url, base, 18)
    # 公共实例（newsnow.busiyi.world 等）有 WAF，必须带浏览器化请求头
    return _get_json(url, base, 12, headers={
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"),
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": base.rstrip("/") + "/",
        "Origin": base.rstrip("/"),
    })


def _api_get(source_id: str, latest: bool = True) -> dict:
    errors = []
    bases = [API_BASE] + ([FALLBACK_API_BASE] if FALLBACK_API_BASE and FALLBACK_API_BASE != API_BASE else [])
    for base in bases:
        try:
            if is_local_base(base):
                ensure_server()
            payload = _api_get_from_base(base, source_id, latest=latest)
            payload["_api_base"] = base
            return payload
        except Exception as exc:
            errors.append("%s -> %s" % (base, exc))
            log("warn", "api_try_failed", base=base, source=source_id, error=str(exc))
    raise RuntimeError("NewsNow 不可用：" + "；".join(errors))


def _render_data(source: dict, source_id: str, payload: dict, limit: int) -> dict:
    """把 NewsNow 的原始 payload 转成本应用的数据结构（纯函数，不发请求）。"""
    items = []
    for idx, item in enumerate((payload.get("items") or [])[:limit], 1):
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        extra = item.get("extra") if isinstance(item.get("extra"), dict) else {}
        raw_info = str(extra.get("info") or "")
        raw_hover = str(extra.get("hover") or "")
        # 热度：优先 extra.info（知乎这类是「3914 万热度」），再退到 item 上的 hot/heat/views。
        # extra.hover 多为正文摘要，只在 info 缺失且它本身短得像热度时才当热度用。
        heat_score, heat_text = parse_heat(raw_info)
        if not heat_score:
            heat_score, heat_text = parse_heat(raw_hover)
        if not heat_score:
            for key in ("hot", "heat", "views"):
                heat_score, heat_text = parse_heat(item.get(key))
                if heat_score:
                    break
        # 摘要：hover 优先（正文描述），否则取 info（当 info 不是热度串时才有意义）
        desc = raw_hover or (raw_info if not parse_heat(raw_info)[0] else "")
        items.append({
            "id": "%s:%s" % (source_id, item.get("id") or idx),
            "source_id": source_id,
            "source_label": source.get("label"),
            "source_name": source.get("name") or source_id,
            "platform": source.get("name") or source_id,
            "column": source.get("column"),
            "rank": idx,
            "title": title,
            "url": item.get("url") or item.get("mobileUrl") or source.get("home") or "",
            "heat_score": heat_score,
            "heat_text": heat_text,
            "desc": desc[:300],
            "pub_date": item.get("pubDate") or extra.get("date") or "",
        })

    return {
        "source": source,
        "items": items,
        "updated_time": payload.get("updatedTime"),
        "status": payload.get("status") or "success",
        "api_base": payload.get("_api_base") or API_BASE,
    }


def _refresh_bg(source_id: str, limit: int) -> None:
    """后台把某个源刷新成最新（stale-while-revalidate 的 revalidate 部分）。"""
    t0 = time.time()
    try:
        payload = _api_get(source_id, latest=True)
        source = source_map().get(source_id) or {}
        data = _render_data(source, source_id, payload, limit)
        if not data["items"]:
            # 回源回来是空的（fastbull 这种上游时好时坏）：**别拿空结果盖掉旧缓存**，
            # 否则用户刷新一下反而从「有内容」变成「空列表」。
            log("warn", "hot.refresh_empty", source=source_id,
                ms=int((time.time() - t0) * 1000))
            return
        _hot_cache[(source_id, limit)] = {"ts": time.time(), "data": data}
        _fail_cache.pop(source_id, None)
        log("info", "hot.refresh_ok", source=source_id,
            ms=int((time.time() - t0) * 1000), count=len(data["items"]))
    except Exception as exc:  # noqa: BLE001
        log("warn", "hot.refresh_failed", source=source_id, error=str(exc))


def _schedule_refresh(source_id: str, limit: int) -> None:
    """同一源同时只跑一个后台刷新，且 90s 内不重复（避免鼠标连点刷爆上游）。"""
    now = time.time()
    with _refresh_lock:
        if source_id in _refresh_inflight:
            return
        if now - _refresh_ts.get(source_id, 0) < REFRESH_MIN_INTERVAL:
            return
        _refresh_inflight.add(source_id)
        _refresh_ts[source_id] = now

    def _run():
        try:
            _refresh_bg(source_id, limit)
        finally:
            with _refresh_lock:
                _refresh_inflight.discard(source_id)

    threading.Thread(target=_run, name="hotlist-refresh-%s" % source_id, daemon=True).start()


def fetch_hot(source_id: str, limit: int = 30, latest: bool = True,
              force: bool = False, ttl: int | None = None) -> dict:
    """拉取单个源的热榜（内存缓存 + 失败熔断）。

    🔴 慢的根因（2026-11-03）：早先一律 `latest=true` 打 NewsNow，而 NewsNow 的语义是
    「缓存超过该源的 interval（默认 10min）就**同步**回源」，回源耗时 1~10s（被墙的源
    更是卡满 10s 超时）→ 点一个久未看过的榜单要转圈好几秒。现在改成 SWR：
    先用 `latest=false` 拿缓存（实测 13~30ms），命中就立即返回并在**后台**刷新；
    只有连缓存都没有（首次点击 / 冷启动）才阻塞等一次上游。
    """
    sources = source_map()
    source = sources.get(source_id)
    if not source:
        raise ValueError("未知热榜源: " + str(source_id))
    if source.get("disabled"):
        raise ValueError("该热榜源当前被 NewsNow 标记为不可用: " + source.get("label", source_id))

    ttl = CACHE_TTL_SECONDS if ttl is None else int(ttl)
    limit = max(1, min(LIMIT_MAX, int(limit or 30)))
    key = (source_id, limit)
    now = time.time()
    cached = _hot_cache.get(key)
    if not force and cached and now - cached.get("ts", 0) < ttl:
        return cached["data"]

    if not force:
        fail = _fail_cache.get(source_id)
        if fail and now - fail.get("ts", 0) < FAIL_COOLDOWN_SECONDS:
            left = int(FAIL_COOLDOWN_SECONDS - (now - fail.get("ts", 0)))
            raise ValueError("热榜源「%s」近期连续失败，已熔断（%d 秒后重试）：%s"
                             % (source.get("label") or source_id, left, fail.get("error")))

    payload = None
    if not force:
        try:
            payload = _api_get(source_id, latest=False)     # 只读 NewsNow 缓存，毫秒级
        except Exception as exc:  # noqa: BLE001
            log("warn", "api_cache_miss", source=source_id, error=str(exc))
            payload = None
        if payload is not None and not (payload.get("items") or []):
            payload = None                                  # 缓存是空的 → 只能等上游

    blocked = payload is None          # 走没走「阻塞等上游」这条路
    if payload is None:
        try:
            payload = _api_get(source_id, latest=True)
        except Exception as exc:
            _fail_cache[source_id] = {"ts": now, "error": str(exc)}
            raise
        _fail_cache.pop(source_id, None)
    else:
        _schedule_refresh(source_id, limit)                # 手上已有数据，后台补新

    data = _render_data(source, source_id, payload, limit)
    _hot_cache[key] = {"ts": now, "data": data}
    if blocked and not data["items"]:
        # 回源回来还是空的（fastbull 这类上游已废的源要等满 10s）：记进熔断表，
        # 这样 300s 内再点它是「秒回一句原因」，而不是又转 10 秒圈。
        _fail_cache[source_id] = {"ts": now, "error": "上游返回空数据"}
    return data


def fetch_hot_batch(source_ids: list, limit: int = 30, keyword: str = "",
                    sort_mode: str = "heat", force: bool = False) -> dict:
    """多源并发拉取，标题去重后按热度（或各源原排名）合并排序。"""
    limit = max(1, min(LIMIT_MAX, int(limit or 30)))
    keyword = (keyword or "").strip().lower()
    results, errors = {}, {}
    rlock = threading.Lock()

    def _worker(sid):
        try:
            data = fetch_hot(sid, limit=limit, force=force)
            with rlock:
                results[sid] = data
        except Exception as exc:
            with rlock:
                errors[sid] = str(exc)

    threads = []
    for sid in source_ids:
        t = threading.Thread(target=_worker, args=(sid,), daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join(timeout=20)

    merged, seen = [], set()
    for sid in source_ids:
        payload = results.get(sid)
        if not payload:
            continue
        for item in payload.get("items", []):
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            if keyword and keyword not in title.lower():
                continue
            norm = re.sub(r"\s+", "", title).lower()
            if norm in seen:
                continue
            seen.add(norm)
            merged.append(item)

    if sort_mode == "rank":
        # 名次均衡：各源的 #1 先排（同层内热度高的靠前），再 #2 …… 多源混合时最公平
        merged.sort(key=lambda x: (x.get("rank") or 999, -(x.get("heat_score") or 0)))
    else:
        # 热度优先：有真实热度的排前面（按热度倒序），没有热度的按各源原名次兜底。
        # 注意不同源的热度量纲不可比（知乎「3914万」 vs 微博无热度），故 rank 模式更实用。
        merged.sort(key=lambda x: (0 if (x.get("heat_score") or 0) > 0 else 1,
                                   -(x.get("heat_score") or 0),
                                   x.get("rank") or 999))

    return {
        "items": merged,
        "count": len(merged),
        "sources_requested": source_ids,
        "sources_ok": [s for s in source_ids if s in results],
        "sources_failed": [s for s in source_ids if s in errors],
        "errors": errors,
        "sort": sort_mode,
        "keyword": keyword,
    }


# ══════════════════════════════════════════════════════════════════════════════
# 启动预热 / 状态
# ══════════════════════════════════════════════════════════════════════════════
def start_warmup() -> None:
    """后台预热：先把 NewsNow 服务拉起来，再分批拉常用源进缓存。"""
    global _warmup_started
    if _warmup_started:
        return
    _warmup_started = True

    def _worker():
        try:
            ensure_server(warmup=True)
            log("info", "newsnow.ready", base=API_BASE)
        except Exception as exc:
            log("warn", "newsnow.warmup_failed", error=str(exc))
            return
        ids = [s["id"] for s in load_sources() if not s.get("disabled") and s["id"] in POPULAR_SOURCES]
        batch = 4
        for i in range(0, len(ids), batch):
            group = ids[i:i + batch]
            ts = []
            for sid in group:
                t = threading.Thread(target=lambda s=sid: _safe_fetch(s), daemon=True)
                t.start()
                ts.append(t)
            for t in ts:
                t.join()
            log("info", "warmup.progress", done=min(i + batch, len(ids)), total=len(ids))

    threading.Thread(target=_worker, daemon=True, name="hotlist-warmup").start()


def _safe_fetch(sid):
    try:
        fetch_hot(sid, limit=30)
    except Exception:
        pass


def _port_pid(port: int) -> int | None:
    """谁在监听这个端口（Windows netstat）。用来认领「不是本进程拉起、但还活着」的实例。"""
    if os.name != "nt":
        return None
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                             text=True, timeout=4,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except Exception:  # noqa: BLE001
        return None
    needle = ":%d" % port
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[3].upper() == "LISTENING" and parts[1].endswith(needle):
            try:
                return int(parts[4])
            except ValueError:
                continue
    return None


def status() -> dict:
    """给前端状态徽标用。

    注意 server_running 的语义是「API 真的能应答」，不是「进程还活着」——
    Vite+Nitro 冷启动时进程在、端口没开，若按进程判活前端会以为就绪而立刻拉数据，
    结果必然报错。另外单独给 process_alive / starting 两个字段供横幅区分文案。
    """
    global _ready_until
    alive = bool(_proc and _proc.poll() is None)
    ready = _health_ok(0.6)
    if ready:
        _ready_until = time.time() + READY_CACHE_SECONDS
    # 端口有实例、但不是我拉起的（例如上一个 hotlist 进程被 kill、Node 没跟着退）
    pid = _proc.pid if alive else None
    if not alive and ready:
        pid = _port_pid(NEWSNOW_PORT)
    return {
        "api_base": API_BASE,
        "fallback_api_base": FALLBACK_API_BASE,
        "local": is_local_base(API_BASE),
        "server_running": ready,
        "process_alive": alive or bool(pid),
        "starting": alive and not ready,
        "server_pid": pid,
        "newsnow_dir": NEWSNOW_DIR,
        "sources_total": len(load_sources()),
        "cached_entries": len(_hot_cache),
        "cooling_down": _unavailable_until > time.time(),
    }
