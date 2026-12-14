#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""运维观测 + 自动备份 Ops（:58027）。

- 可观测：应用端口/服务健康、调度任务与死信、审计链、采集连接器、磁盘余量，
  汇总成一份可解释的 warnings 列表；
- 备份：SQLite 在线备份 + integrity_check + manifest + 保留代 + 恢复演练。

纯标准库，只监听 127.0.0.1；不修改任何业务库，不做破坏性恢复。
"""
import json
import os
import shutil
import socket
import threading
import time
import traceback
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import backup
import notify_bridge
import offsite

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
APPS_JSON = os.path.join(ROOT, "app", "apps.json")
STATIC_DIR = os.path.join(ROOT, "app", "ops")
HOST = "127.0.0.1"
PORT = 58027
TZ = timezone(timedelta(hours=8))
START_TS = time.time()
BACKUP_LOCK = threading.Lock()


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def fetch_json(url, timeout=2.5):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def load_apps():
    try:
        with open(APPS_JSON, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("apps") if isinstance(data, dict) else data
    except Exception:                                          # noqa: BLE001
        return []


def port_open(port, host="127.0.0.1", timeout=0.25):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except Exception:                                          # noqa: BLE001
        return False


def app_status(app):
    port = app.get("port")
    up = bool(port) and port_open(port)
    return {"id": app.get("id"), "name": app.get("name"), "port": port,
            "up": up, "enabled": bool(app.get("enabled", True)),
            "autostart": bool(app.get("autostart")),
            "url": app.get("open_url") or ""}


def collect_services():
    """并行探测四个基础服务；单点失败不影响其他。"""
    targets = {
        "datahub": "http://127.0.0.1:58023/api/health",
        "agent": "http://127.0.0.1:58022/api/health",
        "scheduler": "http://127.0.0.1:58024/api/health",
        "ingest": "http://127.0.0.1:58025/api/health",
    }

    def one(item):
        name, url = item
        t0 = time.time()
        try:
            data = fetch_json(url, timeout=2.5)
            return name, {"ok": True, "ms": int((time.time() - t0) * 1000),
                          "data": data, "error": ""}
        except Exception as exc:                              # noqa: BLE001
            return name, {"ok": False, "ms": int((time.time() - t0) * 1000),
                          "data": {}, "error": str(exc)[:160]}

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(one, targets.items()))


def collect_scheduler():
    base = "http://127.0.0.1:58024"
    out = {"ok": False, "jobs": 0, "pending_approvals": 0, "recent_runs": [],
           "dead_letters": 0, "audit": {}, "errors": []}
    try:
        jobs = fetch_json(base + "/api/jobs")
        items = jobs.get("items") if isinstance(jobs, dict) else jobs
        out["jobs"] = len(items or [])
        out["jobs_preview"] = [
            {"id": j.get("id"), "name": j.get("name"), "type": j.get("type"),
             "schedule": j.get("schedule"), "enabled": j.get("enabled"),
             "next_run_at": j.get("next_run_at"), "last_status": j.get("last_status"),
             "last_error": j.get("last_error")}
            for j in (items or [])][:8]
        out["ok"] = True
    except Exception as exc:                                  # noqa: BLE001
        out["errors"].append("jobs: " + str(exc)[:100])
    try:
        runs = fetch_json(base + "/api/runs?limit=10")
        out["recent_runs"] = [
            {"id": r.get("id"), "job_id": r.get("job_id"), "status": r.get("status"),
             "started_at": r.get("started_at"), "http_status": r.get("http_status"),
             "error": (r.get("error") or "")[:120]}
            for r in (runs.get("items") or [])]
    except Exception as exc:                                  # noqa: BLE001
        out["errors"].append("runs: " + str(exc)[:100])
    try:
        dl = fetch_json(base + "/api/dead-letter")
        items = dl.get("items") if isinstance(dl, dict) else dl
        out["dead_letters"] = len(items or [])
    except Exception as exc:                                  # noqa: BLE001
        out["errors"].append("dead_letter: " + str(exc)[:100])
    try:
        out["audit"] = fetch_json(base + "/api/audit/verify")
    except Exception as exc:                                  # noqa: BLE001
        out["errors"].append("audit: " + str(exc)[:100])
    return out


def collect_ingest():
    try:
        data = fetch_json("http://127.0.0.1:58025/api/ingest/health", timeout=3.0)
        bad = [s for s in (data.get("sources") or [])
               if (s.get("consecutive_fails") or 0) > 0]
        return {"ok": True, "stats": data.get("stats"), "last_run": data.get("last_run"),
                "bad_sources": [{"source": s.get("source"), "label": s.get("label"),
                                 "error": s.get("last_error")} for s in bad]}
    except Exception as exc:                                  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:160]}


def collect_disk():
    try:
        usage = shutil.disk_usage(ROOT)
        return {"total": usage.total, "used": usage.used, "free": usage.free,
                "percent": round(usage.used / usage.total * 100, 1) if usage.total else 0}
    except Exception:                                          # noqa: BLE001
        return {}


def collect_requests():
    """主进程请求级观测（P2-2）：近 5 分钟 QPS / P50 / P95 / 慢请求 / 4xx / 5xx。"""
    try:
        data = fetch_json("http://127.0.0.1:58990/api/obs/requests?window=300", timeout=2.5)
        data["ok"] = True
        return data
    except Exception as exc:                                  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:160]}


def overview():
    apps = load_apps()
    with ThreadPoolExecutor(max_workers=10) as pool:
        app_list = list(pool.map(app_status, apps))
    services = collect_services()
    scheduler = collect_scheduler()
    ingest = collect_ingest()
    requests = collect_requests()
    backups = backup.list_backups(8)
    archives = offsite.list_archives(6)
    offsite_cfg = offsite.config()
    disk = collect_disk()
    warnings = []

    down = [a for a in app_list if a["enabled"] and a["autostart"] and not a["up"]]
    if down:
        warnings.append("自启动应用未监听：%s" % "、".join(
            "%s(:%s)" % (a["name"], a["port"]) for a in down))
    for name, svc in services.items():
        if not svc.get("ok"):
            warnings.append("基础服务不可用：%s（%s）" % (name, svc.get("error")))
    if scheduler.get("dead_letters"):
        warnings.append("调度死信 %d 条，需人工处理" % scheduler["dead_letters"])
    if scheduler.get("audit") and not scheduler["audit"].get("ok"):
        warnings.append("审计链校验失败：%s" % scheduler["audit"].get("broken_at"))
    failed_runs = [r for r in scheduler.get("recent_runs") or []
                   if r.get("status") not in ("ok", "skipped", None, "")]
    if failed_runs:
        warnings.append("最近有 %d 次任务失败，见运行记录" % len(failed_runs))
    if ingest.get("bad_sources"):
        warnings.append("采集连接器失败：%s" % "、".join(
            s["source"] for s in ingest["bad_sources"]))
    if ingest.get("ok") and (ingest.get("stats") or {}).get("items_today", 0) == 0:
        warnings.append("今日情报库为 0 条，可能尚未采集")
    if requests.get("ok"):
        if requests.get("s5xx"):
            warnings.append("近 5 分钟出现 %d 个 5xx 错误" % requests["s5xx"])
        if (requests.get("p95_ms") or 0) >= 1000 and (requests.get("total") or 0) >= 10:
            warnings.append("近 5 分钟接口 P95 %.0f ms，存在明显慢请求" % requests["p95_ms"])
    if backups and backups[0].get("verified") is False:
        warnings.append("最近一次备份自动校验未通过，备份可能不可读，建议重新备份")
    old_backup = True
    if backups:
        try:
            latest = datetime.fromisoformat(backups[0].get("created_at") or "")
            old_backup = (datetime.now(TZ) - latest) > timedelta(hours=36)
        except Exception:                                      # noqa: BLE001
            old_backup = True
    if old_backup:
        warnings.append("超过 36 小时未备份（或尚无备份）")
    if (disk.get("percent") or 0) >= 90:
        warnings.append("磁盘使用率 %.1f%%，建议清理" % disk["percent"])

    return {"ok": True, "at": now_iso(), "uptime_seconds": int(time.time() - START_TS),
            "apps": {"total": len(app_list), "up": sum(1 for a in app_list if a["up"]),
                     "list": app_list},
            "services": services, "scheduler": scheduler, "ingest": ingest,
            "requests": requests,
            "backup": {"count": len(backups), "size": backup.backup_dir_size(),
                       "latest": backups[0] if backups else None, "runs": backups},
            "offsite": {"enabled": offsite_cfg["enabled"],
                        "sync_dir": offsite_cfg["sync_dir"],
                        "count": len(archives), "latest": archives[0] if archives else None,
                        "sync_ok": bool(archives and (archives[0].get("sync") or {}).get("ok")
                                        or not offsite_cfg["sync_dir"])},
            "disk": disk, "warnings": warnings}


class Handler(BaseHTTPRequestHandler):
    server_version = "Ops/1.0"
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

    def do_GET(self):
        u = urlparse(self.path)
        path = unquote(u.path)
        q = parse_qs(u.query)
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path in ("/style.css", "/app.js"):
            return self._static(path.lstrip("/"))
        if path == "/api/health":
            return self._json({"ok": True, "service": "ops", "port": PORT,
                               "time": now_iso(), "uptime_seconds": int(time.time() - START_TS)})
        if path == "/api/ops/overview":
            try:
                return self._json(overview())
            except Exception as exc:                          # noqa: BLE001
                traceback.print_exc()
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
        if path == "/api/ops/backups":
            try:
                limit = int((q.get("limit") or ["20"])[0] or 20)
            except ValueError:
                limit = 20
            return self._json({"ok": True, "items": backup.list_backups(limit),
                               "size": backup.backup_dir_size()})
        if path == "/api/ops/backup/offsite":
            cfg = offsite.config()
            return self._json({
                "ok": True, "items": offsite.list_archives(24),
                "config": {"enabled": cfg["enabled"], "sync_dir": cfg["sync_dir"],
                           "keep": cfg["keep"]},
                "archive_dir": offsite.ARCHIVE_DIR,
                "key_path": offsite.KEY_PATH})
        if path == "/api/ops/backup/offsite/download":
            name = (q.get("name") or [""])[0]
            target = offsite.archive_path(name)
            if not target:
                return self._err("归档不存在", 404)
            with open(target, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition",
                             'attachment; filename="%s"' % os.path.basename(name))
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        return self._err("not found", 404)

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        body = self._read_json()
        if path == "/api/ops/backup/run":
            if not BACKUP_LOCK.acquire(blocking=False):
                return self._json({"ok": False, "error": "备份正在进行中"}, 409)
            try:
                manifest = backup.run_backup(body.get("label") or "manual")
                # 备份结果投通知中枢（异步，失败不影响备份本身）
                try:
                    notify_bridge.notify_backup(manifest)
                except Exception:                              # noqa: BLE001
                    pass
                # P2-3：开了异地加密归档就随备份自动生成（失败只回报，不影响备份结果）
                offsite_result = None
                try:
                    if offsite.config().get("enabled"):
                        offsite_result = offsite.create_archive(manifest.get("id") or "")
                except Exception as exc:                       # noqa: BLE001
                    offsite_result = {"ok": False, "error": str(exc)[:160]}
                return self._json({"ok": manifest.get("ok"), "manifest": manifest,
                                   "offsite": offsite_result})
            except Exception as exc:                          # noqa: BLE001
                traceback.print_exc()
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
            finally:
                BACKUP_LOCK.release()
        if path == "/api/ops/backup/offsite":
            if not BACKUP_LOCK.acquire(blocking=False):
                return self._json({"ok": False, "error": "备份/归档正在进行中"}, 409)
            try:
                return self._json(offsite.create_archive(body.get("id") or ""))
            except Exception as exc:                          # noqa: BLE001
                traceback.print_exc()
                return self._json({"ok": False, "error": str(exc)[:200]}, 500)
            finally:
                BACKUP_LOCK.release()
        if path == "/api/ops/backup/offsite/verify":
            name = body.get("name") or ""
            if not name:
                return self._err("缺少归档文件名")
            return self._json(offsite.verify_archive(name))
        if path == "/api/ops/backup/verify":
            run_id = body.get("id") or ""
            if not run_id:
                return self._err("缺少备份 id")
            return self._json(backup.verify_backup(run_id))
        if path == "/api/ops/backup/restore_drill":
            run_id = body.get("id") or ""
            if not run_id:
                return self._err("缺少备份 id")
            return self._json(backup.restore_drill(run_id))
        return self._err("not found", 404)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()


def main():
    print("Ops: http://%s:%d" % (HOST, PORT), flush=True)
    print("  备份目录 %s" % backup.BACKUP_ROOT)
    print("  静态页 %s" % STATIC_DIR, flush=True)
    notify_bridge.ensure_worker(overview)      # 自检告警 → 通知中枢（15 分钟一轮）
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:                                         # noqa: BLE001
        traceback.print_exc()
