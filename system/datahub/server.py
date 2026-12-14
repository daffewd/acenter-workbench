#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一数据访问层 DataHub（:58023）

Agent / 手机端 / 云端同步的**唯一只读取数入口**。源数据仍归各应用，这里不写库、
不复制数据，只做「指标目录 + 统一响应包 + TTL 缓存」。

统一响应包：
  {ok, metric, title, as_of, source, stale, ttl, data, missing, error}

纯标准库，零第三方依赖。监听 127.0.0.1。
"""
import json
import os
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import adapters
from cache import TTLCache

BASE = os.path.dirname(os.path.abspath(__file__))          # system/datahub
ROOT = os.path.dirname(os.path.dirname(BASE))              # gongzuotai
STATIC_DIR = os.path.join(ROOT, "app", "datahub")
CATALOG_PATH = os.path.join(BASE, "catalog.json")
HOST = "127.0.0.1"
PORT = 58023
TZ = timezone(timedelta(hours=8))
MAX_BATCH = 10

adapters.ROOT = ROOT

with open(CATALOG_PATH, "r", encoding="utf-8") as f:
    CATALOG = json.load(f)
METRICS = {m["name"]: m for m in CATALOG.get("metrics") or []}

CACHE = TTLCache()
POOL = ThreadPoolExecutor(max_workers=4)
STATS = {}                     # name -> {calls, ok, fail, last_ms, last_error, last_as_of}
START_TS = time.time()


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def _stat(name):
    return STATS.setdefault(name, {"calls": 0, "ok": 0, "fail": 0,
                                   "last_ms": None, "last_error": None,
                                   "last_as_of": None})


def _is_stale(as_of, seconds):
    if not as_of or not seconds:
        return False
    try:
        dt = datetime.fromisoformat(as_of)
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return (datetime.now(TZ) - dt).total_seconds() > seconds


def fetch(name, days=30, fresh=False):
    """取单个指标，永远返回统一包，不向外抛异常。"""
    meta = METRICS.get(name)
    if not meta:
        return {"ok": False, "metric": name, "title": "", "as_of": None,
                "source": "", "stale": False, "ttl": 0, "data": None,
                "missing": [], "error": "unknown_metric"}
    ttl = int(meta.get("ttl") or 60)
    key = "%s|days=%s" % (name, days)
    if not fresh:
        hit = CACHE.get(key)
        if hit is not None:
            return hit

    stat = _stat(name)
    stat["calls"] += 1
    t0 = time.time()
    adapter = adapters.ADAPTERS.get(name)
    try:
        if not adapter:
            raise RuntimeError("adapter_missing")
        res = adapter(days, {})
        envelope = {
            "ok": True,
            "metric": name,
            "title": meta.get("title") or name,
            "as_of": res.get("as_of") or now_iso(),
            "source": res.get("source") or meta.get("source") or "",
            "stale": _is_stale(res.get("as_of"), meta.get("stale_seconds")),
            "ttl": ttl,
            "data": res.get("data"),
            "missing": res.get("missing") or [],
            "error": None,
        }
        stat["ok"] += 1
        stat["last_error"] = None
        stat["last_as_of"] = envelope["as_of"]
    except Exception as exc:                                  # noqa: BLE001
        envelope = {
            "ok": False,
            "metric": name,
            "title": meta.get("title") or name,
            "as_of": now_iso(),
            "source": meta.get("source") or "",
            "stale": False,
            "ttl": ttl,
            "data": None,
            "missing": [],
            "error": "%s: %s" % (type(exc).__name__, exc),
        }
        stat["fail"] += 1
        stat["last_error"] = envelope["error"]
        print("[datahub] %s 失败: %s" % (name, envelope["error"]), flush=True)

    stat["last_ms"] = int((time.time() - t0) * 1000)
    # 失败结果只缓存 15s，避免源应用刚恢复时仍一直报错
    CACHE.set(key, envelope, ttl if envelope["ok"] else min(15, ttl))
    return envelope


def batch(names, days, fresh=False):
    names = [n for n in (names or []) if n][:MAX_BATCH]
    futures = {n: POOL.submit(fetch, n, days, fresh) for n in names}
    results = {}
    for n, fut in futures.items():
        try:
            results[n] = fut.result(timeout=15)
        except Exception as exc:                              # noqa: BLE001
            results[n] = {"ok": False, "metric": n, "data": None,
                          "error": "batch_timeout: %s" % exc,
                          "as_of": now_iso(), "missing": [], "stale": False}
    ok = sum(1 for v in results.values() if v.get("ok"))
    return {"ok": True, "as_of": now_iso(), "days": days,
            "results": results,
            "summary": {"requested": len(results), "ok": ok,
                        "failed": len(results) - ok,
                        "max_batch": MAX_BATCH}}


def health_payload():
    items = []
    for name, meta in METRICS.items():
        s = _stat(name)
        items.append({"metric": name, "title": meta.get("title"),
                      "source": meta.get("source"),
                      "ok": (s["fail"] == 0 and s["calls"] > 0) or s["ok"] > 0,
                      "calls": s["calls"], "fail": s["fail"],
                      "last_ms": s["last_ms"], "last_error": s["last_error"],
                      "last_as_of": s["last_as_of"]})
    up = sum(1 for x in items if x["ok"])
    return {"ok": True, "service": "datahub", "port": PORT,
            "uptime_seconds": int(time.time() - START_TS),
            "catalog_count": len(items), "metrics_ok": up,
            "never_called": sum(1 for x in items if x["calls"] == 0),
            "cache": CACHE.stats(), "adapters": items}


class Handler(BaseHTTPRequestHandler):
    server_version = "DataHub/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):                        # 减少噪音
        pass

    # ---- 输出
    def _send(self, code, body, ctype="application/json; charset=utf-8",
              cache="no-store"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, obj)

    def _err(self, msg, code=400):
        self._json({"ok": False, "error": msg}, code)

    def _static(self, name):
        path = os.path.join(STATIC_DIR, name)
        if not os.path.isfile(path):
            return self._err("not found", 404)
        ctype = {".html": "text/html; charset=utf-8",
                 ".css": "text/css; charset=utf-8",
                 ".js": "application/javascript; charset=utf-8",
                 ".json": "application/json; charset=utf-8",
                 ".svg": "image/svg+xml"}.get(os.path.splitext(path)[1],
                                              "application/octet-stream")
        with open(path, "rb") as f:
            self._send(200, f.read(), ctype, cache="no-cache, must-revalidate")

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(n) if n > 0 else b""
        try:
            obj = json.loads(raw.decode("utf-8") or "{}")
            return obj if isinstance(obj, dict) else {}
        except Exception:                                     # noqa: BLE001
            return {}

    # ---- 路由
    def do_GET(self):
        u = urlparse(self.path)
        path = unquote(u.path)
        q = parse_qs(u.query)

        def arg(k, default=""):
            return (q.get(k) or [default])[0]

        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path in ("/style.css", "/app.js", "/favicon.svg"):
            return self._static(path.lstrip("/"))

        if path == "/api/health":
            return self._json({"ok": True, "service": "datahub", "port": PORT,
                               "time": now_iso()})
        if path == "/api/data/health":
            return self._json(health_payload())
        if path == "/api/data/catalog":
            return self._json({"ok": True, "version": CATALOG.get("version"),
                               "updated_at": CATALOG.get("updated_at"),
                               "count": len(CATALOG.get("metrics") or []),
                               "metrics": CATALOG.get("metrics") or [],
                               "adapters_loaded": sorted(adapters.ADAPTERS)})
        if path.startswith("/api/data/metric/"):
            name = path[len("/api/data/metric/"):].strip("/")
            try:
                days = int(arg("days", "30") or 30)
            except ValueError:
                days = 30
            fresh = arg("fresh").lower() in ("1", "true", "yes")
            return self._json(fetch(name, days, fresh))

        return self._err("not found", 404)

    def do_POST(self):
        u = urlparse(self.path)
        path = unquote(u.path)
        if path == "/api/data/batch":
            body = self._read_json()
            names = body.get("metrics") or []
            if not isinstance(names, list):
                return self._err("metrics 必须是数组")
            try:
                days = int(body.get("days") or 30)
            except (TypeError, ValueError):
                days = 30
            fresh = bool(body.get("fresh"))
            return self._json(batch(names, days, fresh))
        return self._err("not found", 404)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()


def main():
    print("DataHub: http://%s:%d" % (HOST, PORT), flush=True)
    print("  指标 %d 个，静态页 %s" % (len(METRICS), STATIC_DIR), flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:                                         # noqa: BLE001
        traceback.print_exc()
