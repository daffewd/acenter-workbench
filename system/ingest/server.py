#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""信息采集管线 Ingest（:58025）

抓取 → 归一化 → 去重/聚类 → 分类/实体 → 主题相关度 → FTS5 索引 → 情报摘要。

约束（对应方案 2.7）：
- 只存「标题 + 摘要 + 链接 + 必要正文片段」，正文设保留期；
- 每个连接器独立失败隔离，失败写入 connector_state，不阻塞其他源；
- 打分公式可解释：0.35 主题 + 0.20 来源可信 + 0.20 时效 + 0.15 可行动 + 0.10 新颖；
- 不做登录态抓取、不绕付费墙、不高频请求。

纯标准库，监听 127.0.0.1。
"""
import json
import os
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import classify
import connectors
import dedupe
import intel_notify
import normalize
import relevance
import store

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
STATIC_DIR = os.path.join(ROOT, "app", "ingest")
HOST = "127.0.0.1"
PORT = 58025
TZ = timezone(timedelta(hours=8))
START_TS = time.time()
CONFIG = connectors.CONFIG
RUN_LOCK = threading.Lock()


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def run_ingest(sources=None, trigger="manual"):
    """跑一轮采集。返回本轮统计；任何单源失败都不抛。"""
    if not RUN_LOCK.acquire(blocking=False):
        return {"ok": False, "error": "采集正在进行中", "busy": True}
    t_start = time.time()
    try:
        names = [s for s in (sources or list(connectors.CONNECTORS))
                 if s in connectors.CONNECTORS]
        if not names:
            return {"ok": False, "error": "没有可用的连接器"}

        recent = store.recent_clusters(72)
        topic_filter = store.active_topic_filter() or list(CONFIG.get("default_topics") or [])
        high_threshold = float(CONFIG.get("high_score") or 0.8)
        high_items = []
        added = skipped = new_clusters = 0
        errors = []
        per_source = {}

        for name in names:
            meta = connectors.CONNECTORS[name]
            t0 = time.time()
            try:
                raws = meta["fetch"]() or []
            except Exception as exc:                       # noqa: BLE001
                msg = "%s: %s" % (type(exc).__name__, exc)
                errors.append({"source": name, "error": msg[:300]})
                store.set_connector_fail(name, msg, int((time.time() - t0) * 1000))
                print("[ingest] %s 失败: %s" % (name, msg[:200]), flush=True)
                per_source[name] = {"fetched": 0, "added": 0, "error": msg[:200]}
                continue

            n_added = 0
            for raw in raws:
                if not raw.get("title"):
                    skipped += 1
                    continue
                if store.exists_raw_id(raw["raw_id"]):
                    skipped += 1
                    continue

                raw["simhash"] = dedupe.simhash(
                    (raw.get("title") or "") + " " + (raw.get("summary") or ""))
                raw["topics"] = classify.classify(
                    " ".join([raw.get("summary", ""), raw.get("content", "")]),
                    title=raw.get("title", ""))
                raw["entities"] = classify.entities(
                    " ".join([raw.get("title", ""), raw.get("summary", "")]))
                # 无发布时间的来源（部分热榜）退回抓取时间，保证簇 id 带日期
                if not raw.get("published_at"):
                    raw["published_at"] = raw.get("fetched_at") or now_iso()
                cluster_id, is_new = dedupe.pick_cluster(raw, recent)
                raw["cluster_id"] = cluster_id
                raw["cluster_new"] = is_new
                sc = relevance.score_item(raw, topic_filter)
                raw.update(sc)
                raw["relevance"] = sc["score"]

                at = raw.get("published_at") or raw.get("fetched_at") or now_iso()
                if is_new:
                    store.insert_cluster(cluster_id, raw["title"],
                                         raw.get("title_norm", ""), raw["simhash"],
                                         raw["topics"], raw["source"], at)
                    recent.append({"cluster_id": cluster_id, "title": raw["title"],
                                   "title_norm": raw.get("title_norm", ""),
                                   "simhash": raw["simhash"], "last_at": at})
                    new_clusters += 1
                store.update_cluster(cluster_id, raw["topics"], raw["source"],
                                     raw["relevance"], at)

                if store.save_item(raw) is None:
                    skipped += 1
                else:
                    added += 1
                    n_added += 1
                    # 高分新簇 → 汇总成一张「情报高分速递」卡片（在整轮结束后投递）
                    if is_new and float(raw.get("relevance") or 0) >= high_threshold:
                        high_items.append({
                            "title": raw.get("title") or "",
                            "source": meta.get("label") or raw.get("source") or "情报",
                            "url": raw.get("url") or "",
                            "score": round(float(raw.get("relevance") or 0), 3),
                            "cluster_id": cluster_id,
                        })

            store.set_connector_ok(name, n_added, int((time.time() - t0) * 1000))
            per_source[name] = {"fetched": len(raws), "added": n_added, "error": None}

        high_notified = 0
        if high_items:
            try:
                ok, _msg = intel_notify.emit(high_items, trigger)
                high_notified = len(high_items) if ok else 0
            except Exception:                                  # noqa: BLE001
                pass          # 通知失败不影响采集结果

        ms = int((time.time() - t_start) * 1000)
        run_id = store.log_run(trigger, names, added, skipped, new_clusters, errors, ms)
        return {"ok": True, "run_id": run_id, "trigger": trigger,
                "sources": names, "fetched": sum(v["fetched"] for v in per_source.values()),
                "added": added, "skipped": skipped, "new_clusters": new_clusters,
                "high_score": len(high_items), "high_notified": high_notified,
                "errors": errors, "ms": ms, "per_source": per_source}
    finally:
        RUN_LOCK.release()


def health_payload():
    stats = store.stats()
    states = {s["source"]: s for s in store.connector_states()}
    sources = []
    for key, meta in connectors.CONNECTORS.items():
        st = states.get(key) or {}
        sources.append({
            "source": key, "label": meta["label"], "type": meta["type"],
            "trust": meta["trust"], "note": meta["note"],
            "last_ok_at": st.get("last_ok_at") or "",
            "last_fail_at": st.get("last_fail_at") or "",
            "last_error": st.get("last_error") or "",
            "consecutive_fails": st.get("consecutive_fails") or 0,
            "last_added": st.get("last_added") or 0,
            "last_ms": st.get("last_ms") or 0,
        })
    runs = store.recent_runs(3)
    return {"ok": True, "service": "ingest", "port": PORT,
            "time": now_iso(), "uptime_seconds": int(time.time() - START_TS),
            "stats": stats, "sources": sources,
            "last_run": runs[0] if runs else None,
            "busy": RUN_LOCK.locked(),
            "config": {"default_topics": CONFIG.get("default_topics"),
                       "purge_days": CONFIG.get("purge_days"),
                       "rss_feeds": len(CONFIG.get("rss_feeds") or [])}}


class Handler(BaseHTTPRequestHandler):
    server_version = "Ingest/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):                        # 减少噪音
        pass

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

    # ---- GET
    def do_GET(self):
        u = urlparse(self.path)
        path = unquote(u.path)
        q = parse_qs(u.query)

        def arg(k, default=""):
            return (q.get(k) or [default])[0]

        def num(k, default):
            try:
                return int(arg(k, str(default)) or default)
            except ValueError:
                return default

        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path in ("/style.css", "/app.js", "/favicon.svg"):
            return self._static(path.lstrip("/"))

        if path == "/api/health":
            return self._json({"ok": True, "service": "ingest", "port": PORT,
                               "time": now_iso(), "busy": RUN_LOCK.locked()})
        if path == "/api/ingest/health":
            return self._json(health_payload())
        if path == "/api/ingest/sources":
            return self._json(health_payload())
        if path == "/api/ingest/items":
            return self._json(store.list_items(
                topic=arg("topic"), source=arg("source"), q=arg("q"),
                hours=num("hours", 0), limit=num("limit", 30), offset=num("offset", 0)))
        if path == "/api/ingest/clusters":
            return self._json(store.list_clusters(
                hours=num("hours", 24), limit=num("limit", 20),
                min_score=float(arg("min_score", "0") or 0)))
        if path == "/api/ingest/digest":
            return self._json(store.digest(
                hours=num("hours", 24), limit=num("limit", 12),
                min_score=float(arg("min_score", "0") or 0)))
        if path == "/api/ingest/search":
            return self._json(store.search_items(arg("q"), num("limit", 30)))
        if path == "/api/ingest/stats":
            return self._json({"ok": True, **store.stats()})
        if path == "/api/ingest/runs":
            return self._json({"ok": True, "items": store.recent_runs(num("limit", 10))})
        if path == "/api/ingest/subscriptions":
            return self._json({"ok": True, "items": store.subscriptions(),
                               "active_topics": store.active_topic_filter()})

        return self._err("not found", 404)

    # ---- POST
    def do_POST(self):
        u = urlparse(self.path)
        path = unquote(u.path)
        body = self._read_json()

        if path == "/api/ingest/run":
            names = body.get("sources") if isinstance(body.get("sources"), list) else None
            trigger = body.get("trigger") or "manual"
            return self._json(run_ingest(names, trigger))
        if path == "/api/ingest/subscriptions":
            topics = body.get("topics") if isinstance(body.get("topics"), list) else []
            if not topics and not body.get("keywords"):
                return self._err("订阅至少需要一个主题或关键词")
            sid = store.add_subscription(
                body.get("name") or "订阅", topics, body.get("keywords") or "",
                float(body.get("min_score") or 0.6), int(body.get("max_per_day") or 12),
                body.get("channel") or "desktop")
            return self._json({"ok": True, "id": sid})
        if path.startswith("/api/ingest/subscriptions/"):
            rest = path[len("/api/ingest/subscriptions/"):].strip("/")
            parts = rest.split("/")
            try:
                sid = int(parts[0])
            except (IndexError, ValueError):
                return self._err("订阅 id 无效")
            action = parts[1] if len(parts) > 1 else "toggle"
            if action == "delete":
                store.delete_subscription(sid)
            elif action == "toggle":
                store.set_subscription_enabled(sid, bool(body.get("enabled")))
            else:
                return self._err("不支持的操作")
            return self._json({"ok": True, "id": sid})
        if path == "/api/ingest/purge":
            days = int(body.get("days") or CONFIG.get("purge_days") or 180)
            return self._json({"ok": True, "purged": store.purge_older_than(days),
                               "days": days})
        return self._err("not found", 404)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()


def main():
    store.init_db()
    print("Ingest: http://%s:%d" % (HOST, PORT), flush=True)
    print("  连接器 %d 个，数据库 %s" % (len(connectors.CONNECTORS), store.DB_PATH))
    print("  静态页 %s" % STATIC_DIR, flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:                                         # noqa: BLE001
        traceback.print_exc()
