# -*- coding: utf-8 -*-
"""请求级可观测（P2-2）。

主进程只做**轻量记账**：每个请求结束时往内存环形缓冲塞一条
（时间、方法、路由、状态码、耗时）。不落盘、不采样、不加锁竞争，
默认保留最近 2000 条，够算「近 5 分钟」的 P95 / 慢请求 / 错误率。

设计取舍：
- 环形缓冲而不是计数器分桶：保留原始样本才能算分位数（P95），
  计数器只能算平均，遇到「一次 30s 拖死一片」看不出长尾；
- 路由做模板化（数字段替换成 :n），否则 /api/x/1、/api/x/2 会各占一行；
- 静态资源不记：/static 下的请求会淹没真正的接口耗时。
"""
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
MAX_SAMPLES = 2000
DEFAULT_WINDOW = 300          # 近 5 分钟
SLOW_MS = 1000                # 慢请求阈值

_lock = threading.Lock()
_samples = deque(maxlen=MAX_SAMPLES)
_totals = {"count": 0, "s4xx": 0, "s5xx": 0}

_NUM = re.compile(r"/\d+(?=/|$)")


def normalize(path):
    """把 /api/foo/123/bar 收敛成 /api/foo/:n/bar，避免高基数路由把统计打散。"""
    path = _NUM.sub("/:n", path or "/")
    return path if len(path) <= 120 else path[:117] + "..."


def skip(path):
    """静态资源与观测接口自身不记账（否则会自我放大、并淹没真实接口）。"""
    return path.startswith("/static/") or path == "/api/obs/requests"


def record(method, path, status, ms):
    """记账一次请求；任何异常都吞掉——监控不能影响业务。"""
    try:
        status = int(status or 0)
    except (TypeError, ValueError):
        status = 0
    sample = {"t": time.time(), "method": (method or "GET")[:8],
              "route": normalize(path), "status": status,
              "ms": round(float(ms or 0), 1)}
    with _lock:
        _samples.append(sample)
        _totals["count"] += 1
        if 400 <= status < 500:
            _totals["s4xx"] += 1
        elif status >= 500:
            _totals["s5xx"] += 1


def _pct(sorted_vals, q):
    if not sorted_vals:
        return 0
    idx = int(len(sorted_vals) * q) - 1
    if idx < 0:
        idx = 0
    return sorted_vals[idx]


def snapshot(window=DEFAULT_WINDOW):
    """近 window 秒的聚合结果（只读，直接给 Ops / 前端展示）。"""
    window = max(30, int(window or DEFAULT_WINDOW))
    now = time.time()
    cutoff = now - window
    with _lock:
        rows = [s for s in _samples if s["t"] >= cutoff]
        totals = dict(_totals)
    if not rows:
        return {"ok": True, "at": _iso(), "window_seconds": window, "total": 0,
                "rps": 0, "avg_ms": 0, "p50_ms": 0, "p95_ms": 0,
                "slow": 0, "s4xx": 0, "s5xx": 0, "slowest": [],
                "top_routes": [], "totals": totals}

    durs = sorted(r["ms"] for r in rows)
    groups = {}
    for r in rows:
        key = (r["method"], r["route"])
        g = groups.setdefault(key, {"method": r["method"], "route": r["route"],
                                    "count": 0, "ms": [], "errors": 0})
        g["count"] += 1
        g["ms"].append(r["ms"])
        if r["status"] >= 400:
            g["errors"] += 1
    top = []
    for g in groups.values():
        ds = sorted(g["ms"])
        top.append({"method": g["method"], "route": g["route"],
                    "count": g["count"], "avg_ms": round(sum(ds) / len(ds), 1),
                    "p95_ms": _pct(ds, 0.95), "max_ms": ds[-1],
                    "errors": g["errors"]})
    top.sort(key=lambda x: (-x["count"], -x["max_ms"]))

    slowest = sorted(rows, key=lambda r: r["ms"], reverse=True)[:6]
    return {
        "ok": True, "at": _iso(), "window_seconds": window,
        "total": len(rows), "rps": round(len(rows) / float(window), 2),
        "avg_ms": round(sum(durs) / len(durs), 1),
        "p50_ms": _pct(durs, 0.50), "p95_ms": _pct(durs, 0.95),
        "slow": sum(1 for r in rows if r["ms"] >= SLOW_MS),
        "s4xx": sum(1 for r in rows if 400 <= r["status"] < 500),
        "s5xx": sum(1 for r in rows if r["status"] >= 500),
        "slowest": [{"method": r["method"], "route": r["route"],
                     "status": r["status"], "ms": r["ms"],
                     "ago_seconds": int(now - r["t"])} for r in slowest],
        "top_routes": top[:8], "totals": totals,
    }


def _iso():
    return datetime.now(TZ).isoformat(timespec="seconds")
