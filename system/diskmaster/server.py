# -*- coding: utf-8 -*-
"""
系统大师 · 独立服务入口（纯标准库，零第三方依赖）

- 与工作台解耦：独立进程、独立端口（58012），可从工作台 设置 → 应用管理 启停
- 前端：app/diskmaster/（Vue 3 本地化 + ECharts 本地化，本服务直接托管）
- 后端：win_api / rules / db / classifier / scanner / recognizer / cleaner
- 数据：gongzuotai/data/diskmaster/（index.db 扫描索引 + history.db 快照/历史 + config.json）
- 运行: python server.py   （由工作台按 app/apps.json 拉起）

⚠️ 目录/端口/数据目录名仍叫 diskmaster（改了要动 apps.json、data 路径、启动脚本），
   对外展示名是「系统大师」——2026-11-12 从「磁盘管理大师」改名：除了磁盘，
   现在还管内存 / CPU / 进程占用。

接口一览（见需求文档 6.3）：
  GET  /api/health | /api/disks | /api/overview | /api/history
  POST /api/scan/start | /api/scan/cancel
  GET  /api/scan/status | /api/categories | /api/large-files | /api/duplicates
  GET  /api/garbage | /api/clean/history | /api/rules | /api/protect | /api/recycle
  POST /api/clean/preview | /api/clean/execute | /api/rules | /api/protect | /api/recycle/empty
  GET  /api/system   ← 系统指标（内存 / CPU / 进程占用百分比），见 system/sysinfo.py
"""
import json
import logging
import os
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))                 # system/diskmaster
ROOT = os.path.dirname(os.path.dirname(BASE))                     # gongzuotai
APP_FRONTEND = os.path.join(ROOT, "app", "diskmaster")            # 前端目录
DATA_DIR = os.path.join(ROOT, "data", "diskmaster")               # 数据目录
PORT = int(os.environ.get("PORT", "58012"))

sys.path.insert(0, BASE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)          # 让 `from system.sysinfo import ...` 能用
from db import DB                          # noqa: E402
import audit                                # noqa: E402
import classifier                           # noqa: E402
import cleaner                              # noqa: E402
import recognizer                           # noqa: E402
import rules                                # noqa: E402
from scanner import Scanner                 # noqa: E402
from win_api import list_drives             # noqa: E402
from system import sysinfo                 # noqa: E402  系统指标（内存/CPU/进程）

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("diskmaster")

# ---------------------------------------------------------------- 配置

DEFAULT_CONFIG = {
    "drives": ["C:"],
    "large_min_mb": 500,
    "stale_days": 180,
    "dup_enabled": True,
    "delete_mode": "recycle",
    "warn_pct": 70,
    "alert_pct": 85,
    "alert_enabled": True,
    "scan_mode": "incremental",
    "cache_dirs": [],
    "protect": [],
    # 每日自动清理 A 档
    "auto_clean_enabled": False,
    "auto_clean_hour": 3,
    "auto_clean_mode": "delete",
    "auto_clean_last": "",
}

_cfg_lock = threading.Lock()
_cfg = None


def _config_path():
    return os.path.join(DATA_DIR, "config.json")


def load_config():
    global _cfg
    with _cfg_lock:
        if _cfg is not None:
            return _cfg
        cfg = dict(DEFAULT_CONFIG)
        try:
            with open(_config_path(), "r", encoding="utf-8") as f:
                user = json.load(f)
            for k, v in user.items():
                cfg[k] = v
        except (OSError, ValueError):
            pass
        if not cfg["cache_dirs"]:
            cfg["cache_dirs"] = rules.default_cache_dirs(os.environ)
        _cfg = cfg
        return _cfg


def save_config(patch):
    global _cfg
    cfg = load_config()
    for k, v in (patch or {}).items():
        if k in DEFAULT_CONFIG:
            cfg[k] = v
    if not cfg["cache_dirs"]:
        cfg["cache_dirs"] = rules.default_cache_dirs(os.environ)
    try:
        with open(_config_path(), "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError as e:
        return {"ok": False, "error": str(e)}
    _cfg = cfg
    return {"ok": True, "config": cfg}


# ---------------------------------------------------------------- 全局对象

db = DB(DATA_DIR)
scanner = Scanner(db, load_config)


# ---------------------------------------------------------------- 业务逻辑

def _fmt(n):
    """字节 → 人类可读。"""
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % int(n)
        n /= 1024


def _level(pct, cfg):
    if pct >= cfg["alert_pct"]:
        return "danger"
    if pct >= cfg["warn_pct"]:
        return "warn"
    return "ok"


def api_health():
    return {"ok": True, "app": "diskmaster", "name": "系统大师", "port": PORT,
            "version": "0.2", "data_dir": DATA_DIR}


def api_disks():
    cfg = load_config()
    drives = list_drives()
    for d in drives:
        d["level"] = _level(d["usage_pct"], cfg)
        d["total_fmt"] = _fmt(d["total"])
        d["used_fmt"] = _fmt(d["used"])
        d["free_fmt"] = _fmt(d["free"])
    return {"ok": True, "drives": drives, "scan_drives": cfg.get("drives", [])}


def api_overview():
    cfg = load_config()
    drives = list_drives()
    total = sum(d["total"] for d in drives)
    used = sum(d["used"] for d in drives)
    free = sum(d["free"] for d in drives)
    conn = db.conn_index()
    try:
        est = recognizer.cleanable_estimate(conn)
        cleanable = sum(est.values())
    finally:
        conn.close()
    usage = round(used * 100 / total) if total else 0
    # 健康评分：使用率越低越好 + 可清理占比加成
    score = max(0, min(100, round(100 - usage * 0.85 + min(cleanable * 100 / max(used, 1), 100) * 0.12)))
    advice = []
    if cleanable:
        advice.append("建议清理约 %s 可安全释放空间" % _fmt(cleanable))
    alerts = []
    for d in drives:
        if d["usage_pct"] >= cfg["alert_pct"]:
            alerts.append({"drive": d["root"], "usage_pct": d["usage_pct"],
                           "free_fmt": _fmt(d["free"]), "level": "danger"})
        elif d["usage_pct"] >= cfg["warn_pct"]:
            alerts.append({"drive": d["root"], "usage_pct": d["usage_pct"],
                           "free_fmt": _fmt(d["free"]), "level": "warn"})
    stats = db.stats()
    return {
        "ok": True,
        "totals": {"total": total, "used": used, "free": free,
                   "total_fmt": _fmt(total), "used_fmt": _fmt(used),
                   "free_fmt": _fmt(free), "usage_pct": usage},
        "cleanable": cleanable, "cleanable_fmt": _fmt(cleanable),
        "score": score,
        "advice": advice,
        "alerts": alerts,
        "alert_enabled": bool(cfg.get("alert_enabled", True)),
        "index": stats,
    }


def api_system(top=10):
    """系统指标：内存 / CPU / 进程占用百分比。

    数据来自 system/sysinfo.py 的后台采样器（1s 一轮）——CPU% 与进程 CPU% 都是
    两次采样做差算出来的，不能在请求里现采，所以这里只读最近一次快照，接口秒回。
    采样器还没跑出第一轮时返回 ok=False，前端显示「采样中…」而不是编数字。
    """
    snap = sysinfo.snapshot(top=top)
    if not snap.get("ok"):
        return {"ok": False, "error": snap.get("error") or "系统指标采样中，请稍候…"}
    # 采样器的 top 是启动时定的，接口参数只在这里裁剪（别让旧采样器把 top 忽略掉）
    n = max(1, int(top or 10))
    snap["processes"] = (snap.get("processes") or [])[:n]
    snap["mem_processes"] = (snap.get("mem_processes") or [])[:n]
    return snap


def api_history(days):
    cfg = load_config()
    conn = db.conn_history()
    try:
        rows = conn.execute("SELECT DISTINCT drive FROM daily_snapshot").fetchall()
    finally:
        conn.close()
    drives = [r[0] for r in rows] or cfg.get("drives", [])
    out = {}
    for d in drives:
        out[d] = db.snapshots(d.rstrip("\\/") + "\\", min(days, 90))
    return {"ok": True, "series": out}


def api_categories(path, cat=None):
    conn = db.conn_index()
    try:
        if cat:
            rows = conn.execute(
                """SELECT path, size, mtime FROM files
                   WHERE is_dir=0 AND category=?
                   ORDER BY size DESC LIMIT 500""", (cat,)).fetchall()
            items = []
            for p, size, mtime in rows:
                items.append({"path": p, "bytes": size,
                              "bytes_fmt": _fmt(size),
                              "mtime": mtime,
                              "mtime_fmt": time.strftime("%Y-%m-%d",
                                                         time.localtime(mtime)) if mtime else "-"})
            return {"ok": True, "items": items, "category": cat}
        cats = classifier.category_aggregate(conn, root_prefix=path)
        # 根级也返回 tree（各盘符），作为目录下钻入口
        tree = classifier.dir_tree(conn, path)
        total_bytes = sum(c["bytes"] for c in cats)
        for c in cats:
            c["pct"] = round(c["bytes"] * 100 / total_bytes) if total_bytes else 0
            c["bytes_fmt"] = _fmt(c["bytes"])
        if tree:
            for t in tree:
                t["bytes_fmt"] = _fmt(t["bytes"])
    finally:
        conn.close()
    return {"ok": True, "path": path or "/", "categories": cats, "tree": tree}


def api_large_files(limit, min_mb):
    cfg = load_config()
    min_size = (min_mb or cfg.get("large_min_mb", 500)) * 1024 * 1024
    conn = db.conn_index()
    try:
        items = recognizer.large_files(conn, limit=min(limit or 100, 500),
                                       min_size=min_size)
    finally:
        conn.close()
    for it in items:
        it["bytes_fmt"] = _fmt(it["bytes"])
        it["mtime_fmt"] = time.strftime("%Y-%m-%d", time.localtime(it["mtime"])) if it["mtime"] else "-"
    return {"ok": True, "items": items, "min_size": min_size, "min_size_fmt": _fmt(min_size)}


def api_duplicates(limit):
    cfg = load_config()
    if not cfg.get("dup_enabled", True):
        return {"ok": True, "items": [], "disabled": True}
    conn = db.conn_index()
    try:
        groups = recognizer.duplicates(conn, limit=min(limit or 100, 200))
    finally:
        conn.close()
    for g in groups:
        g["size_fmt"] = _fmt(g["size"])
        g["extra_fmt"] = _fmt(g["extra_bytes"])
    return {"ok": True, "items": groups, "disabled": False}


def api_garbage(limit):
    conn = db.conn_index()
    try:
        items = recognizer.garbage(conn, limit=min(limit or 1000, 2000))
    finally:
        conn.close()
    for it in items:
        it["bytes_fmt"] = _fmt(it["bytes"])
    return {"ok": True, "items": items, "total": len(items),
            "total_fmt": _fmt(sum(i["bytes"] for i in items))}


def api_stale(limit):
    cfg = load_config()
    conn = db.conn_index()
    try:
        items = recognizer.stale(conn, days=cfg.get("stale_days", 180),
                                 min_size=10 * 1024 * 1024,
                                 limit=min(limit or 200, 500))
    finally:
        conn.close()
    for it in items:
        it["bytes_fmt"] = _fmt(it["bytes"])
    return {"ok": True, "items": items, "days": cfg.get("stale_days", 180)}


def api_clean_preview(body):
    cfg = load_config()
    paths = (body or {}).get("items") or []
    if not paths:
        return {"ok": False, "error": "未选择清理项"}
    res = cleaner.preview(paths, cfg)
    res["bytes_fmt"] = _fmt(res.get("bytes", 0))
    return res


def api_clean_execute(body):
    cfg = load_config()
    paths = (body or {}).get("items") or []
    mode = (body or {}).get("mode") or cfg.get("delete_mode", "recycle")
    category = (body or {}).get("category") or "其他"
    if mode not in ("recycle", "delete"):
        mode = "recycle"
    if not paths:
        return {"ok": False, "error": "未选择清理项"}
    # job=true：后台线程执行 + /api/clean/job 轮询真实进度（前端进度条用）
    if (body or {}).get("job"):
        return _start_clean_job(paths, mode, category)
    res = cleaner.execute(paths, cfg, mode=mode, category=category)
    if res["ok"]:
        res["freed_bytes_fmt"] = _fmt(res.get("freed_bytes", 0))
        cleaner.record_history(db, res["summary"])
        _recycle_cache["at"] = 0.0
        _recycle_cache["data"] = None
    return res


# ---------------------------------------------------------------- 后台清理任务（带真实进度）

_job_lock = threading.Lock()
_clean_job = {
    "running": False, "stage": "idle", "mode": "recycle", "job_id": 0,
    "total": 0, "processed": 0, "done": 0, "failed": 0,
    "freed_bytes": 0, "current": "", "started": 0.0, "elapsed": 0.0,
    "blocked": 0, "missing": 0, "error": "",
}


def _job_update(**kw):
    with _job_lock:
        _clean_job.update(kw)


def api_clean_job_status():
    with _job_lock:
        j = dict(_clean_job)
    if j["running"] and j["started"]:
        j["elapsed"] = round(time.time() - j["started"], 1)
    j["freed_fmt"] = _fmt(j.get("freed_bytes", 0))
    j["pct"] = int(round(j["processed"] * 100 / j["total"])) if j["total"] else (
        100 if j["stage"] == "done" else 0)
    return {"ok": True, "job": j}


def _run_clean_job(paths, mode, category, started):
    try:
        def cb(ev):
            _job_update(total=ev.get("total", 0), processed=ev.get("processed", 0),
                        done=ev.get("done", 0), failed=ev.get("failed", 0),
                        freed_bytes=ev.get("freed_bytes", 0),
                        current=ev.get("current", ""), stage=ev.get("stage", "cleaning"))

        res = cleaner.execute(paths, load_config(), mode=mode, category=category,
                              progress=cb)
        if res.get("ok"):
            cleaner.record_history(db, res["summary"])
            _job_update(running=False, stage="done", current="",
                        done=res.get("freed_items", 0),
                        processed=res.get("freed_items", 0) + len(res.get("failed") or []),
                        failed=len(res.get("failed") or []),
                        freed_bytes=res.get("freed_bytes", 0),
                        blocked=len(res.get("blocked") or []),
                        missing=len(res.get("missing") or []),
                        elapsed=round(time.time() - started, 1))
            _recycle_cache["at"] = 0.0
            _recycle_cache["data"] = None
        else:
            _job_update(running=False, stage="error",
                        error=res.get("error") or "清理失败",
                        elapsed=round(time.time() - started, 1))
    except Exception as e:  # noqa: BLE001
        logger.exception("后台清理任务异常")
        _job_update(running=False, stage="error", error=str(e),
                    elapsed=round(time.time() - started, 1))


def _start_clean_job(paths, mode, category):
    started = time.time()
    with _job_lock:
        if _clean_job["running"]:
            return {"ok": False, "error": "已有清理任务正在执行"}
        _clean_job.update({
            "running": True, "stage": "starting", "mode": mode,
            "job_id": _clean_job["job_id"] + 1, "total": len(paths),
            "processed": 0, "done": 0, "failed": 0, "freed_bytes": 0,
            "current": "", "started": started, "elapsed": 0.0,
            "blocked": 0, "missing": 0, "error": "",
        })
    threading.Thread(target=_run_clean_job,
                     args=(paths, mode, category, started), daemon=True).start()
    return {"ok": True, "job": True, "total": len(paths)}



def api_clean_history():
    items = db.clean_history()
    for h in items:
        h["bytes_fmt"] = _fmt(h.get("bytes", 0))
    return {"ok": True, "items": items}


# ---------------------------------------------------------------- 可清理审计

def api_audit(refresh):
    return audit.scan(load_config(), refresh=bool(refresh))


# ---------------------------------------------------------------- 审计异步任务（带进度条）
_audit_job = {
    "running": False, "stage": "idle", "pct": 0, "processed": 0, "total": 0,
    "current": "", "elapsed": 0.0, "error": "", "result": None,
}
_audit_lock = threading.Lock()


def _audit_worker(refresh):
    def _prog(p):
        with _audit_lock:
            for k in ("stage", "pct", "processed", "total", "current", "elapsed"):
                if k in p:
                    _audit_job[k] = p[k]
    try:
        data = audit.scan(load_config(), refresh=refresh, progress=_prog)
        with _audit_lock:
            _audit_job.update({"running": False, "stage": "done", "pct": 100,
                               "result": data, "current": ""})
    except Exception as e:  # noqa: BLE001
        with _audit_lock:
            _audit_job.update({"running": False, "stage": "error",
                               "error": str(e), "result": None})


def api_audit_start(body):
    """启动审计。缓存仍新鲜时直接返回结果，不跑后台任务。"""
    refresh = bool((body or {}).get("refresh"))
    with _audit_lock:
        if _audit_job["running"]:
            return {"ok": True, "running": True, "async": True}
        cached = audit.cached()
        if not refresh and cached:
            _audit_job.update({"running": False, "stage": "done", "pct": 100,
                               "result": cached, "error": ""})
            return {"ok": True, "running": False, "async": False, "result": cached}
        _audit_job.update({"running": True, "stage": "discover", "pct": 0,
                           "processed": 0, "total": 0, "current": "",
                           "elapsed": 0.0, "error": "", "result": None})
    threading.Thread(target=_audit_worker, args=(refresh,), daemon=True).start()
    return {"ok": True, "running": True, "async": True}


def api_audit_progress():
    with _audit_lock:
        job = dict(_audit_job)
    job["ok"] = True
    return job


def api_audit_preview(body):
    cfg = load_config()
    tier = (body or {}).get("tier") or ""
    item_id = (body or {}).get("item_id")
    paths = audit.cleanable_paths(cfg, tier, item_id)
    if not paths:
        return {"ok": False, "error": "该档暂无可清理项"}
    allow = audit.allowed_system_paths(cfg, tier, item_id)
    res = cleaner.preview(paths, cfg, allow_system=allow)
    res["bytes_fmt"] = _fmt(res.get("bytes", 0))
    return res


def api_audit_execute(body):
    cfg = load_config()
    tier = (body or {}).get("tier") or ""
    item_id = (body or {}).get("item_id")
    paths = audit.cleanable_paths(cfg, tier, item_id)
    if not paths:
        return {"ok": False, "error": "该档暂无可清理项"}
    allow = audit.allowed_system_paths(cfg, tier, item_id)
    mode = (body or {}).get("mode") or cfg.get("delete_mode", "recycle")
    if mode not in ("recycle", "delete"):
        mode = "recycle"
    category = "审计·" + tier + (("·" + item_id) if item_id else "")
    res = cleaner.execute(paths, cfg, mode=mode, category=category, allow_system=allow)
    if res["ok"]:
        res["freed_bytes_fmt"] = _fmt(res.get("freed_bytes", 0))
        cleaner.record_history(db, res["summary"])
        audit.invalidate()
    return res


# ---------------------------------------------------------------- 每日自动清理 A 档

_auto_lock = threading.Lock()
_auto_state = {"running": False, "last": None, "error": ""}
AUTO_TICK = 60          # 调度轮询间隔（秒）


def _auto_hour(cfg):
    try:
        h = int(cfg.get("auto_clean_hour", 3))
    except (TypeError, ValueError):
        h = 3
    return h if 0 <= h <= 23 else 3


def _auto_mode(cfg):
    m = cfg.get("auto_clean_mode") or "delete"
    return m if m in ("recycle", "delete") else "delete"


def _next_run_ts(hour):
    now = time.localtime()
    t = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, hour, 0, 0, 0, 0, -1))
    return t + 86400 if t <= time.time() else t


def auto_clean_info():
    cfg = load_config()
    hour = _auto_hour(cfg)
    nxt = _next_run_ts(hour)
    return {
        "ok": True,
        "enabled": bool(cfg.get("auto_clean_enabled")),
        "hour": hour,
        "mode": _auto_mode(cfg),
        "last": cfg.get("auto_clean_last") or "",
        "next_run": time.strftime("%Y-%m-%d %H:%M", time.localtime(nxt)),
        "running": _auto_state["running"],
        "last_result": _auto_state["last"],
        "error": _auto_state["error"],
    }


def api_auto_clean_save(body):
    body = body or {}
    patch = {}
    if "enabled" in body:
        patch["auto_clean_enabled"] = bool(body.get("enabled"))
    if "hour" in body:
        try:
            hour = int(body.get("hour"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "执行小时需为 0-23"}
        if not 0 <= hour <= 23:
            return {"ok": False, "error": "执行小时需为 0-23"}
        patch["auto_clean_hour"] = hour
    if "mode" in body:
        mode = body.get("mode")
        if mode not in ("recycle", "delete"):
            return {"ok": False, "error": "清理方式不合法"}
        patch["auto_clean_mode"] = mode
    res = save_config(patch)
    if not res["ok"]:
        return res
    return auto_clean_info()


def _run_auto_clean():
    """执行一次 A 档自动清理（只清零风险项，复用审计的活体测量 + cleaner）。"""
    cfg = load_config()
    started = time.time()
    mode = _auto_mode(cfg)
    result = {"freed_bytes": 0, "freed_fmt": "0 B", "items": 0, "failed": 0}
    _auto_state["running"] = True
    _auto_state["error"] = ""
    try:
        audit.scan(cfg, refresh=True)
        paths = audit.cleanable_paths(cfg, "safe")
        allow = audit.allowed_system_paths(cfg, "safe")
        if not paths:
            result["note"] = "无可清理项"
        else:
            res = cleaner.execute(paths, cfg, mode=mode, category="自动清理·A档",
                                  allow_system=allow)
            if res.get("ok"):
                cleaner.record_history(db, res["summary"])
            result.update({
                "freed_bytes": res.get("freed_bytes", 0),
                "freed_fmt": _fmt(res.get("freed_bytes", 0)),
                "items": res.get("freed_items", 0),
                "failed": len(res.get("failed") or []),
            })
        audit.invalidate()
        _recycle_cache["at"] = 0.0
        _recycle_cache["data"] = None
    except Exception as e:  # noqa: BLE001
        logger.exception("自动清理失败")
        _auto_state["error"] = str(e)
    finally:
        _auto_state["running"] = False
        _auto_state["last"] = dict(result, mode=mode, elapsed=round(time.time() - started, 1),
                                   at=time.strftime("%Y-%m-%d %H:%M"))
        save_config({"auto_clean_last": _auto_state["last"]["at"]})


def api_auto_clean_run():
    with _auto_lock:
        if _auto_state["running"]:
            return {"ok": False, "error": "自动清理正在执行"}
        with _job_lock:
            if _clean_job["running"]:
                return {"ok": False, "error": "已有清理任务正在执行"}
        _auto_state["running"] = True
    threading.Thread(target=_run_auto_clean, daemon=True).start()
    return {"ok": True, "running": True}


def _auto_clean_loop():
    """每天到点执行一次；错过时间（服务未运行）会在启动后补跑。"""
    while True:
        try:
            cfg = load_config()
            if cfg.get("auto_clean_enabled") and not _auto_state["running"]:
                now = time.localtime()
                today = time.strftime("%Y-%m-%d", now)
                last_day = (cfg.get("auto_clean_last") or "")[:10]
                if now.tm_hour >= _auto_hour(cfg) and last_day != today:
                    with _job_lock:
                        busy = _clean_job["running"]
                    if not busy:
                        _run_auto_clean()
        except Exception:  # noqa: BLE001
            logger.exception("自动清理调度异常")
        time.sleep(AUTO_TICK)


_recycle_cache = {"at": 0.0, "data": None}
RECYCLE_TTL = 60


def api_recycle_info():
    """回收站当前占用（查询本身较慢，带 60s 缓存）。"""
    now = time.time()
    if _recycle_cache["data"] and now - _recycle_cache["at"] < RECYCLE_TTL:
        return _recycle_cache["data"]
    info = cleaner.recycle_bin_info()
    info["ok"] = True
    info["bytes_fmt"] = _fmt(info.get("bytes", 0))
    _recycle_cache["at"] = time.time()
    _recycle_cache["data"] = info
    return info


def api_recycle_empty():
    res = cleaner.empty_recycle_bin()
    _recycle_cache["at"] = 0.0
    _recycle_cache["data"] = None
    if not res["ok"]:
        return {"ok": False, "error": "清空回收站失败 %s" % res.get("ret")}
    res["freed_bytes_fmt"] = _fmt(res.get("freed_bytes", 0))
    return res


def api_rules_get():
    cfg = load_config()
    return {"ok": True, "config": {
        k: cfg.get(k) for k in DEFAULT_CONFIG
    }, "defaults": DEFAULT_CONFIG}


def api_protect_get():
    cfg = load_config()
    return {"ok": True, "protect": cfg.get("protect", []),
            "system_prefixes": rules.SYSTEM_DIR_PREFIXES}


def api_protect_add(body):
    path = (body or {}).get("path")
    if not path:
        return {"ok": False, "error": "缺少 path"}
    path = os.path.normpath(path)
    cfg = load_config()
    lst = cfg.get("protect", [])
    if path not in lst:
        lst.append(path)
    res = save_config({"protect": lst})
    return {"ok": res["ok"], "protect": lst}


def api_protect_remove(body):
    path = os.path.normpath((body or {}).get("path") or "")
    cfg = load_config()
    nc = os.path.normcase
    lst = [p for p in cfg.get("protect", []) if nc(p) != nc(path)]
    res = save_config({"protect": lst})
    return {"ok": res["ok"], "protect": lst}


# ---------------------------------------------------------------- 路由

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".map": "application/json",
}


def _dispatch(method, path, params, body):
    if method == "GET" and path == "/api/health":
        return api_health()
    if method == "GET" and path == "/api/disks":
        return api_disks()
    if method == "GET" and path == "/api/overview":
        return api_overview()
    if method == "GET" and path == "/api/system":
        return api_system(int(params.get("top", 10)))
    if method == "GET" and path == "/api/history":
        return api_history(int(params.get("days", 30)))
    if method == "GET" and path == "/api/scan/status":
        st = scanner.status()
        st["bytes_scanned_fmt"] = _fmt(st.get("bytes_scanned", 0))
        return {"ok": True, "scan": st}
    if method == "POST" and path == "/api/scan/start":
        drives = (body or {}).get("drives") or load_config().get("drives", ["C:"])
        mode = (body or {}).get("mode") or load_config().get("scan_mode", "incremental")
        return scanner.start(drives, mode)
    if method == "POST" and path == "/api/scan/cancel":
        return scanner.cancel()
    if method == "GET" and path == "/api/categories":
        return api_categories(params.get("path") or None, params.get("cat") or None)
    if method == "GET" and path == "/api/large-files":
        return api_large_files(int(params.get("limit", 100)),
                               float(params.get("min_size", 0)))
    if method == "GET" and path == "/api/duplicates":
        return api_duplicates(int(params.get("limit", 100)))
    if method == "GET" and path == "/api/garbage":
        return api_garbage(int(params.get("limit", 1000)))
    if method == "GET" and path == "/api/stale":
        return api_stale(int(params.get("limit", 200)))
    if method == "POST" and path == "/api/clean/preview":
        return api_clean_preview(body)
    if method == "POST" and path == "/api/clean/execute":
        return api_clean_execute(body)
    if method == "GET" and path == "/api/clean/history":
        return api_clean_history()
    if method == "GET" and path == "/api/clean/job":
        return api_clean_job_status()
    if method == "GET" and path == "/api/audit":
        return api_audit(params.get("refresh"))
    if method == "POST" and path == "/api/audit/start":
        return api_audit_start(body)
    if method == "GET" and path == "/api/audit/progress":
        return api_audit_progress()
    if method == "POST" and path == "/api/audit/preview":
        return api_audit_preview(body)
    if method == "POST" and path == "/api/audit/execute":
        return api_audit_execute(body)
    if method == "GET" and path == "/api/auto-clean":
        return auto_clean_info()
    if method == "POST" and path == "/api/auto-clean":
        return api_auto_clean_save(body)
    if method == "POST" and path == "/api/auto-clean/run":
        return api_auto_clean_run()
    if method == "GET" and path == "/api/recycle":
        return api_recycle_info()
    if method == "POST" and path == "/api/recycle/empty":
        return api_recycle_empty()
    if method == "GET" and path == "/api/rules":
        return api_rules_get()
    if method == "POST" and path == "/api/rules":
        return save_config(body or {})
    if method == "GET" and path == "/api/protect":
        return api_protect_get()
    if method == "POST" and path == "/api/protect/add":
        return api_protect_add(body)
    if method == "POST" and path == "/api/protect/remove":
        return api_protect_remove(body)
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "SysMaster/0.2"
    protocol_version = "HTTP/1.1"

    def _send(self, code, ctype, payload):
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, str):
            payload = payload.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, code, obj):
        self._send(code, "application/json; charset=utf-8", obj)

    def _safe_join(self, rel):
        rel = urllib.parse.unquote(rel).lstrip("/")
        if not rel:
            rel = "index.html"
        target = os.path.normpath(os.path.join(APP_FRONTEND, rel))
        if os.path.commonpath([target, APP_FRONTEND]) != APP_FRONTEND:
            return None
        return target

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = None
        if raw:
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return self._send_json(400, {"ok": False, "error": "请求体不是合法 JSON"})

        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        try:
            result = _dispatch(self.command, path, params, body)
        except Exception as e:  # noqa: BLE001
            logger.exception("接口异常: %s %s", self.command, path)
            return self._send_json(500, {"ok": False, "error": "内部错误: %s" % e})
        if result is not None:
            return self._send_json(200, result)

        # ---- 静态文件
        target = self._safe_join(path)
        if not target or not os.path.isfile(target):
            return self._send_json(404, {"ok": False, "error": "not found"})
        with open(target, "rb") as f:
            data = f.read()
        ext = os.path.splitext(target)[1].lower()
        self._send(200, MIME.get(ext, "application/octet-stream"), data)

    do_GET = do_POST = do_DELETE = _handle

    def log_message(self, fmt, *args):
        pass


def main():
    os.chdir(BASE)
    load_config()
    threading.Thread(target=_auto_clean_loop, daemon=True).start()
    # 系统指标采样器（内存 / CPU / 进程占用）—— 后台 1s 一轮，接口只读快照
    sysinfo.get_sampler(top=15)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    logger.info("系统大师服务启动: http://127.0.0.1:%d", PORT)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
