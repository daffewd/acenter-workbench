#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一事件调度中心（:58024）

一个进程，四件事：
1) 任务调度：cron / interval / event / manual，带错过补跑与重试死信；
2) 事件总线：发布、去重、订阅 webhook、事件型任务；
3) 通用审批：L0-L5 风险分级、dry-run、TTL、执行与撤销；
4) 审计链：每次审批与执行都落链式哈希，可校验。

纯标准库，零第三方依赖。监听 127.0.0.1。
"""
import json
import os
import threading
import time
import traceback
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import engine
import store
from cron import validate as cron_validate

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
STATIC_DIR = os.path.join(ROOT, "app", "scheduler")
HOST = "127.0.0.1"
PORT = 58024
JOB_TYPES = ("cron", "interval", "event", "manual")
START_TS = time.time()
LAST_TICK = {"at": None, "count": 0}


def _iso_now():
    return store.iso()


def job_public(j):
    out = dict(j)
    out["payload"] = engine._json(j.get("payload"), {})
    out["enabled"] = bool(j.get("enabled"))
    out["risk"] = j.get("risk") or "L2"
    return out


def approval_public(a):
    out = dict(a)
    for k in ("payload", "dry_run", "undo"):
        out[k] = engine._json(a.get(k), {})
    return out


def validate_job(body, creating=True):
    typ = (body.get("type") or "cron").strip()
    if typ not in JOB_TYPES:
        return "type 必须是 %s" % "/".join(JOB_TYPES)
    if typ == "cron" and (creating or "schedule" in body):
        err = cron_validate(body.get("schedule") or "")
        if err:
            return "cron 无效: " + err
    if typ == "interval" and (creating or "schedule" in body):
        try:
            if int(body.get("schedule") or 0) < 30:
                return "interval 秒数需 >= 30"
        except (TypeError, ValueError):
            return "interval schedule 需为秒数"
    if typ == "event" and (creating or "schedule" in body):
        if not (body.get("schedule") or "").strip():
            return "事件型任务需要 schedule（事件 type，可用前缀 *）"
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "Scheduler/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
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
                 ".svg": "image/svg+xml"}.get(os.path.splitext(path)[1],
                                              "application/octet-stream")
        with open(path, "rb") as f:
            self._send(200, f.read(), ctype, cache="no-cache, must-revalidate")

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(n) if n > 0 else b""
        try:
            obj = json.loads(raw.decode("utf-8") or "{}")
            return obj if isinstance(obj, dict) else {}
        except Exception:                                      # noqa: BLE001
            return {}

    # ---- GET
    def do_GET(self):
        u = urlparse(self.path)
        path = unquote(u.path)
        q = parse_qs(u.query)

        def arg(k, d=""):
            return (q.get(k) or [d])[0]

        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path in ("/style.css", "/app.js"):
            return self._static(path.lstrip("/"))

        if path == "/api/health":
            return self._json({"ok": True, "service": "scheduler", "port": PORT,
                               "time": _iso_now(),
                               "jobs": store.scalar("SELECT COUNT(*) FROM jobs") or 0,
                               "pending_approvals": store.scalar(
                                   "SELECT COUNT(*) FROM approvals WHERE status='pending'") or 0,
                               "last_tick": LAST_TICK["at"],
                               "uptime_seconds": int(time.time() - START_TS)})
        if path == "/api/jobs":
            items = [job_public(j) for j in store.rows("SELECT * FROM jobs ORDER BY id")]
            return self._json({"ok": True, "count": len(items), "items": items})
        if path.startswith("/api/jobs/"):
            jid = _int_path(path, "/api/jobs/")
            job = store.one("SELECT * FROM jobs WHERE id=?", (jid,))
            if not job:
                return self._err("任务不存在", 404)
            return self._json({"ok": True, "job": job_public(job)})
        if path == "/api/runs":
            limit = max(1, min(200, int(arg("limit", "50") or 50)))
            jid = arg("job_id")
            if jid:
                items = store.rows("SELECT * FROM runs WHERE job_id=? ORDER BY id DESC LIMIT ?",
                                   (int(jid), limit))
            else:
                items = store.rows("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))
            return self._json({"ok": True, "items": items})
        if path == "/api/events":
            limit = max(1, min(200, int(arg("limit", "50") or 50)))
            items = store.rows("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
            for it in items:
                it["payload"] = engine._json(it.get("payload"), {})
            return self._json({"ok": True, "items": items})
        if path == "/api/subscriptions":
            return self._json({"ok": True, "items": store.rows(
                "SELECT * FROM subscriptions ORDER BY id")})
        if path == "/api/dead-letter":
            limit = max(1, min(200, int(arg("limit", "50") or 50)))
            return self._json({"ok": True, "items": store.rows(
                "SELECT * FROM dead_letter ORDER BY id DESC LIMIT ?", (limit,))})
        if path == "/api/approvals":
            status = arg("status")
            if status:
                items = store.rows(
                    "SELECT * FROM approvals WHERE status=? ORDER BY id DESC LIMIT 100",
                    (status,))
            else:
                items = store.rows("SELECT * FROM approvals ORDER BY id DESC LIMIT 100")
            return self._json({"ok": True,
                               "pending": store.scalar(
                                   "SELECT COUNT(*) FROM approvals WHERE status='pending'") or 0,
                               "items": [approval_public(a) for a in items]})
        if path.startswith("/api/approvals/"):
            ap = store.one("SELECT * FROM approvals WHERE id=?",
                           (path.rsplit("/", 1)[-1],))
            if not ap:
                return self._err("审批不存在", 404)
            return self._json({"ok": True, "approval": approval_public(ap)})
        if path == "/api/audit":
            limit = max(1, min(500, int(arg("limit", "100") or 100)))
            items = store.rows("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))
            for it in items:
                it["before_json"] = engine._json(it.get("before_json"), None)
                it["after_json"] = engine._json(it.get("after_json"), None)
            return self._json({"ok": True, "items": items})
        if path == "/api/audit/verify":
            return self._json(engine.verify_audit())
        return self._err("not found", 404)

    # ---- POST / PATCH / DELETE
    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        body = self._body()

        if path == "/api/jobs":
            err = validate_job(body, creating=True)
            if err:
                return self._err(err)
            t = _iso_now()
            typ = body.get("type") or "cron"
            payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
            jid = store.execute(
                """INSERT INTO jobs(name,type,schedule,target_url,method,payload,
                                    enabled,risk,note,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (body.get("name") or "未命名任务", typ,
                 str(body.get("schedule") or ""), body.get("target_url") or "",
                 (body.get("method") or "POST").upper(),
                 json.dumps(payload, ensure_ascii=False),
                 1 if body.get("enabled", True) else 0,
                 (body.get("risk") or "L2").upper(),
                 body.get("note") or "", t, t))
            engine.refresh_next(jid)
            return self._json({"ok": True, "id": jid, "job": job_public(
                store.one("SELECT * FROM jobs WHERE id=?", (jid,)))})
        m = _match(path, "/api/jobs/", "run")
        if m:
            res = engine.run_job(int(m), "manual")
            return self._json(res, 200 if res.get("ok") else 502)
        m = _match(path, "/api/jobs/", "pause")
        if m:
            store.execute("UPDATE jobs SET enabled=0,updated_at=? WHERE id=?",
                          (_iso_now(), int(m)))
            return self._json({"ok": True, "id": int(m), "enabled": False})
        m = _match(path, "/api/jobs/", "resume")
        if m:
            store.execute("UPDATE jobs SET enabled=1,updated_at=? WHERE id=?",
                          (_iso_now(), int(m)))
            engine.refresh_next(int(m))
            return self._json({"ok": True, "id": int(m), "enabled": True})

        if path == "/api/events/publish":
            res = engine.publish_event(body)
            return self._json(res, 200 if res.get("ok") else 400)
        if path == "/api/events/subscribe":
            name = (body.get("name") or "").strip()
            etype = (body.get("event_type") or "").strip()
            url = (body.get("url") or "").strip()
            if not (name and etype and url):
                return self._err("name / event_type / url 必填")
            sid = store.execute(
                "INSERT INTO subscriptions(name,event_type,url,active,created_at) "
                "VALUES(?,?,?,1,?)", (name, etype, url, _iso_now()))
            return self._json({"ok": True, "id": sid})

        if path == "/api/approvals":
            res = engine.create_approval(body)
            return self._json(res, 200 if res.get("ok") else 400)
        m = _match(path, "/api/approvals/", "decide")
        if m:
            return self._json(engine.decide_approval(
                m, body.get("decision") or "", body.get("note") or ""))
        m = _match(path, "/api/approvals/", "execute")
        if m:
            return self._json(engine.execute_approval(m))
        m = _match(path, "/api/approvals/", "undo")
        if m:
            return self._json(engine.undo_approval(m))

        return self._err("not found", 404)

    def do_PATCH(self):
        path = unquote(urlparse(self.path).path)
        body = self._body()
        if not path.startswith("/api/jobs/"):
            return self._err("not found", 404)
        jid = _int_path(path, "/api/jobs/")
        job = store.one("SELECT * FROM jobs WHERE id=?", (jid,))
        if not job:
            return self._err("任务不存在", 404)
        merged = dict(job)
        merged.update({k: v for k, v in body.items() if k in (
            "name", "type", "schedule", "target_url", "method", "payload",
            "enabled", "risk", "note")})
        err = validate_job(merged, creating=False)
        if err:
            return self._err(err)
        if isinstance(merged.get("payload"), dict):
            merged["payload"] = json.dumps(merged["payload"], ensure_ascii=False)
        store.execute(
            """UPDATE jobs SET name=?,type=?,schedule=?,target_url=?,method=?,payload=?,
                              enabled=?,risk=?,note=?,updated_at=? WHERE id=?""",
            (merged.get("name") or "未命名任务", merged.get("type") or "cron",
             merged.get("schedule") or "", merged.get("target_url") or "",
             merged.get("method") or "POST", merged.get("payload") or "{}",
             1 if merged.get("enabled") else 0, merged.get("risk") or "L2",
             merged.get("note") or "", _iso_now(), jid))
        engine.refresh_next(jid)
        return self._json({"ok": True, "job": job_public(
            store.one("SELECT * FROM jobs WHERE id=?", (jid,)))})

    def do_DELETE(self):
        path = unquote(urlparse(self.path).path)
        if path.startswith("/api/jobs/"):
            jid = _int_path(path, "/api/jobs/")
            store.execute("DELETE FROM runs WHERE job_id=?", (jid,))
            store.execute("DELETE FROM jobs WHERE id=?", (jid,))
            return self._json({"ok": True, "id": jid})
        return self._err("not found", 404)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Allow", "GET, POST, PATCH, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()


def _int_path(path, prefix):
    tail = path[len(prefix):].strip("/")
    try:
        return int(tail)
    except ValueError:
        return 0


def _match(path, prefix, suffix):
    """匹配 /api/jobs/<id>/run 这类路径，返回 id 字符串。"""
    if not (path.startswith(prefix) and path.endswith("/" + suffix)):
        return None
    mid = path[len(prefix):-len("/" + suffix)].strip("/")
    return mid or None


def tick_loop():
    while True:
        try:
            engine.tick()
            LAST_TICK["at"] = _iso_now()
            LAST_TICK["count"] += 1
        except Exception:                                      # noqa: BLE001
            traceback.print_exc()
        time.sleep(10)


def main():
    store.init_db()
    engine.expire_approvals()
    for j in store.rows("SELECT * FROM jobs WHERE type IN ('cron','interval')"):
        if not j.get("next_run_at"):
            engine.refresh_next(j["id"])
    threading.Thread(target=tick_loop, name="tick", daemon=True).start()
    print("Scheduler: http://%s:%d" % (HOST, PORT), flush=True)
    print("  任务 %d · 审批待办 %d" % (
        store.scalar("SELECT COUNT(*) FROM jobs") or 0,
        store.scalar("SELECT COUNT(*) FROM approvals WHERE status='pending'") or 0),
        flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
