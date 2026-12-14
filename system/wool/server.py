# -*- coding: utf-8 -*-
"""羊毛看板（wool）· 独立服务入口 —— 纯标准库，零第三方依赖。

- 独立进程、独立端口（58029），前端 app/wool/ 由本服务托管
- 数据 data/wool/wool.db（SQLite WAL）
- 邮件采集：凭据只在运行时从工作台账号应用（:58003）内存取，**不落盘**
- 全部统计/打分/倒计时都在后端算，前端只渲染

运行: python server.py   （由工作台按 app/apps.json 拉起）
"""
import json
import logging
import os
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))          # system/wool
ROOT = os.path.dirname(os.path.dirname(BASE))              # gongzuotai
APP_FRONTEND = os.path.join(ROOT, "app", "wool")
PORT = int(os.environ.get("PORT", "58029"))

sys.path.insert(0, BASE)
import collector      # noqa: E402
import db             # noqa: E402
import deals          # noqa: E402
import mailer         # noqa: E402
import paste          # noqa: E402
import reminders      # noqa: E402
import summarize      # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("wool")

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
}


# ══════════════════════════════════════════════════════════════════════════════
# API
# ══════════════════════════════════════════════════════════════════════════════
def api_health(params, body, query):
    conn = db.connect()
    counts = conn.execute(
        "SELECT (SELECT COUNT(*) FROM deal WHERE deleted_at=''), "
        "(SELECT COUNT(*) FROM draft WHERE promoted=0), "
        "(SELECT COUNT(*) FROM mail_hit)").fetchone()
    return {"ok": True, "app": "wool", "port": PORT, "db": db.DB_PATH,
            "deals": counts[0], "drafts": counts[1], "mail_hits": counts[2]}, 200


def api_summary(params, body, query):
    conn = db.connect()
    month = (query.get("month") or "").strip()
    return summarize.summary(conn, month or None), 200


def api_deals(params, body, query):
    conn = db.connect()
    items, total = deals.list_deals(
        conn,
        status=query.get("status"), channel_kind=query.get("channel_kind"),
        channel_id=query.get("channel_id"), category=query.get("category"),
        reward_type=query.get("reward_type"), tag=query.get("tag"),
        verify_state=query.get("verify_state"), trust=query.get("trust"),
        q=query.get("q"), deadline_before=query.get("deadline_before"),
        sort=query.get("sort") or "priority",
        limit=int(query.get("limit") or 100), offset=int(query.get("offset") or 0))
    return {"ok": True, "items": items, "total": total, "as_of": db.now_iso()}, 200


def api_deal_detail(params, body, query):
    conn = db.connect()
    try:
        deal_id = int(query.get("id") or 0)
    except (TypeError, ValueError):
        return {"ok": False, "error": "id 必须是数字"}, 400
    item = deals.get_deal(conn, deal_id)
    if item is None:
        return {"ok": False, "error": "条目不存在"}, 404
    return {"ok": True, "item": item}, 200


def api_deal_create(params, body, query):
    conn = db.connect()
    try:
        deal_id = deals.create_deal(conn, body or {})
    except deals.DealError as exc:
        return {"ok": False, "error": str(exc)}, 400
    return {"ok": True, "id": deal_id}, 200


def api_deal_update(params, body, query):
    conn = db.connect()
    try:
        deal_id = int(query.get("id") or 0)
    except (TypeError, ValueError):
        return {"ok": False, "error": "id 必须是数字"}, 400
    try:
        ok = deals.update_deal(conn, deal_id, body or {})
    except deals.DealError as exc:
        return {"ok": False, "error": str(exc)}, 400
    if not ok:
        return {"ok": False, "error": "条目不存在或没有可改字段"}, 404
    return {"ok": True}, 200


def api_deal_verify(params, body, query):
    conn = db.connect()
    body = body or {}
    try:
        deal_id = int(query.get("id") or 0)
        ok = deals.verify_deal(conn, deal_id, body.get("verify_state"),
                               body.get("evidence_url"), body.get("verify_note"))
    except deals.DealError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except (TypeError, ValueError):
        return {"ok": False, "error": "id 必须是数字"}, 400
    if not ok:
        return {"ok": False, "error": "条目不存在"}, 404
    return {"ok": True}, 200


def api_deal_claim(params, body, query):
    conn = db.connect()
    body = body or {}
    try:
        deal_id = int(query.get("id") or 0)
        ok = deals.claim_deal(conn, deal_id, body.get("note", ""))
    except deals.DealError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except (TypeError, ValueError):
        return {"ok": False, "error": "id 必须是数字"}, 400
    if not ok:
        return {"ok": False, "error": "条目不存在"}, 404
    return {"ok": True}, 200


def api_deal_confirm(params, body, query):
    conn = db.connect()
    body = body or {}
    try:
        deal_id = int(query.get("id") or 0)
        ok = deals.confirm_deal(conn, deal_id, body.get("amount", 0),
                                body.get("happened_at"), body.get("note", ""))
    except deals.DealError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except (TypeError, ValueError):
        return {"ok": False, "error": "id 必须是数字"}, 400
    if not ok:
        return {"ok": False, "error": "条目不存在"}, 404
    return {"ok": True}, 200


def api_deal_delete(params, body, query):
    conn = db.connect()
    try:
        deal_id = int(query.get("id") or 0)
    except (TypeError, ValueError):
        return {"ok": False, "error": "id 必须是数字"}, 400
    deals.soft_delete(conn, deal_id)
    return {"ok": True}, 200


def api_deal_restore(params, body, query):
    conn = db.connect()
    try:
        deal_id = int(query.get("id") or 0)
    except (TypeError, ValueError):
        return {"ok": False, "error": "id 必须是数字"}, 400
    deals.restore(conn, deal_id)
    return {"ok": True}, 200


def api_actions(params, body, query):
    conn = db.connect()
    items = deals.list_actions(conn, query.get("from"), query.get("to"),
                               query.get("channel_id"))
    return {"ok": True, "items": items, "total": len(items)}, 200


def api_action_update(params, body, query):
    conn = db.connect()
    body = body or {}
    try:
        action_id = int(query.get("id") or 0)
        ok = deals.update_action(conn, action_id, body.get("amount"), body.get("note"))
    except deals.DealError as exc:
        return {"ok": False, "error": str(exc)}, 400
    except (TypeError, ValueError):
        return {"ok": False, "error": "id 必须是数字"}, 400
    if not ok:
        return {"ok": False, "error": "流水不存在"}, 404
    return {"ok": True}, 200


def api_channels(params, body, query):
    conn = db.connect()
    return {"ok": True, "items": deals.list_channels(conn)}, 200


def api_channel_create(params, body, query):
    conn = db.connect()
    body = body or {}
    try:
        cid = deals.create_channel(conn, body.get("name"), body.get("kind", "other"),
                                   body.get("alias", ""), body.get("note", ""))
    except deals.DealError as exc:
        return {"ok": False, "error": str(exc)}, 400
    return {"ok": True, "id": cid}, 200


def api_sources(params, body, query):
    conn = db.connect()
    return {"ok": True, "items": deals.list_sources(conn)}, 200


def api_source_create(params, body, query):
    conn = db.connect()
    body = body or {}
    try:
        sid = deals.create_source(conn, body.get("name"), body.get("url", ""),
                                  body.get("trust", "T3"), body.get("note", ""))
    except deals.DealError as exc:
        return {"ok": False, "error": str(exc)}, 400
    return {"ok": True, "id": sid}, 200


def api_drafts(params, body, query):
    conn = db.connect()
    return {"ok": True, "items": deals.list_drafts(conn, int(query.get("limit") or 100))}, 200


def api_draft_promote(params, body, query):
    conn = db.connect()
    body = body or {}
    try:
        draft_id = int(query.get("id") or 0)
    except (TypeError, ValueError):
        return {"ok": False, "error": "id 必须是数字"}, 400
    try:
        deal_id = deals.promote_draft(conn, draft_id, body)
    except deals.DealError as exc:
        return {"ok": False, "error": str(exc)}, 400
    if not deal_id:
        return {"ok": False, "error": "草稿不存在"}, 404
    return {"ok": True, "deal_id": deal_id}, 200


def api_draft_reject(params, body, query):
    conn = db.connect()
    body = body or {}
    try:
        draft_id = int(query.get("id") or 0)
    except (TypeError, ValueError):
        return {"ok": False, "error": "id 必须是数字"}, 400
    deals.reject_draft(conn, draft_id, body.get("note", ""))
    return {"ok": True}, 200


def api_draft_paste(params, body, query):
    """粘贴文本 → 草稿（银行 App / 微信群 / 短信里看到的活动）。

    产物照样是**草稿**，人工点「确认入库」才进 deal 表；
    mode=auto 时规则优先（本地、瞬时），认不出再问模型。
    """
    conn = db.connect()
    body = body or {}
    text = str(body.get("text") or "")
    if not text.strip():
        return {"ok": False, "error": "粘贴内容为空"}, 400
    mode = str(body.get("mode") or "auto").lower()
    if mode not in ("auto", "rule", "llm"):
        mode = "auto"
    items, used, err = paste.parse(text, mode=mode)
    if not items:
        return {"ok": False, "error": err or "没解析出优惠条目", "mode": used}, 200
    ids = []
    for item in items:
        try:
            ids.append(deals.save_draft(conn, item, origin="paste", raw=text[:4000]))
        except Exception as exc:
            logger.exception("save paste draft failed")
            return {"ok": False, "error": "存草稿失败：%s" % exc}, 500
    return {"ok": True, "mode": used, "count": len(ids), "ids": ids, "items": items}, 200


def api_collect(params, body, query):
    """跑一轮邮件采集（同步，可能几十秒）。"""
    conn = db.connect()
    body = body or {}
    try:
        stats = collector.collect(conn, source=body.get("source"),
                                  days=body.get("days"), limit=body.get("limit"),
                                  prefer_llm=body.get("prefer_llm"))
    except Exception as exc:
        logger.exception("collect failed")
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}, 500
    return stats, (200 if stats.get("ok") else 400)


def api_sources_list(params, body, query):
    return {"ok": True, "items": mailer.list_sources()}, 200


def api_config(params, body, query):
    if body:
        return {"ok": True, "config": collector.save_config(body)}, 200
    return {"ok": True, "config": collector.load_config()}, 200


def api_scan(params, body, query):
    conn = db.connect()
    try:
        result = reminders.scan(conn, notify=True)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 500
    return {"ok": True, "result": result}, 200


def api_llm_status(params, body, query):
    import llm
    provider, model, err = llm.target("wool")
    return {"ok": True, "provider": provider, "model": model, "error": err}, 200


ROUTES = [
    ("GET", "/api/health", api_health),
    ("GET", "/api/summary", api_summary),
    ("GET", "/api/deals", api_deals),
    ("POST", "/api/deals", api_deal_create),
    ("GET", "/api/deals/detail", api_deal_detail),
    ("PATCH", "/api/deals/update", api_deal_update),
    ("POST", "/api/deals/verify", api_deal_verify),
    ("POST", "/api/deals/claim", api_deal_claim),
    ("POST", "/api/deals/confirm", api_deal_confirm),
    ("POST", "/api/deals/delete", api_deal_delete),
    ("POST", "/api/deals/restore", api_deal_restore),
    ("GET", "/api/actions", api_actions),
    ("PATCH", "/api/actions/update", api_action_update),
    ("GET", "/api/channels", api_channels),
    ("POST", "/api/channels", api_channel_create),
    ("GET", "/api/sources", api_sources),
    ("POST", "/api/sources", api_source_create),
    ("GET", "/api/drafts", api_drafts),
    ("POST", "/api/drafts/promote", api_draft_promote),
    ("POST", "/api/drafts/reject", api_draft_reject),
    ("POST", "/api/collect", api_collect),
    ("GET", "/api/mailsources", api_sources_list),
    ("GET", "/api/config", api_config),
    ("POST", "/api/config", api_config),
    ("POST", "/api/drafts/paste", api_draft_paste),
    ("POST", "/api/scan", api_scan),
    ("GET", "/api/llm", api_llm_status),
]


# ══════════════════════════════════════════════════════════════════════════════
# HTTP Handler
# ══════════════════════════════════════════════════════════════════════════════
def _safe_join(root, rel):
    rel = urllib.parse.unquote(rel).lstrip("/")
    target = os.path.normpath(os.path.join(root, rel))
    try:
        if os.path.commonpath([target, root]) != root:
            return None
    except ValueError:
        return None
    return target


class Handler(BaseHTTPRequestHandler):
    server_version = "Wool/1.0"
    protocol_version = "HTTP/1.1"

    def _send(self, code, ctype, payload, cache=None):
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, str):
            payload = payload.encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(payload)))
            if cache:
                self.send_header("Cache-Control", cache)
            else:
                self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            self.close_connection = True

    def _dispatch(self, path, query, body):
        for method, route, fn in ROUTES:
            if self.command == method and path == route:
                return fn({}, body, query)
        return None

    def _handle(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = None
        if raw:
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return self._send(400, "application/json; charset=utf-8",
                                  {"ok": False, "error": "请求体不是合法 JSON"})

        if path.startswith("/api/"):
            try:
                result = self._dispatch(path, query, body)
            except Exception as exc:
                logger.exception("api error: %s", path)
                return self._send(500, "application/json; charset=utf-8",
                                  {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)})
            if result is None:
                return self._send(404, "application/json; charset=utf-8",
                                  {"ok": False, "error": "not found"})
            payload, code = result
            logger.info("%s %s -> %s", self.command, self.path, code)
            return self._send(code, "application/json; charset=utf-8", payload)

        if path == "/favicon.ico":
            self._send(204, "image/x-icon", b"", cache="public, max-age=86400")
            return

        target = _safe_join(APP_FRONTEND, parsed.path)
        if not target:
            return self._send(403, "application/json; charset=utf-8",
                              {"ok": False, "error": "forbidden"})
        if os.path.isdir(target):
            target = os.path.join(target, "index.html")
        if not os.path.isfile(target):
            return self._send(404, "text/html; charset=utf-8",
                              "<meta charset=utf-8><h3>404 · 羊毛看板</h3>")
        with open(target, "rb") as fh:
            data = fh.read()
        ext = os.path.splitext(target)[1].lower()
        self._send(200, MIME.get(ext, "application/octet-stream"), data)

    do_GET = do_POST = do_PATCH = do_DELETE = _handle

    def log_message(self, fmt, *args):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False      # Windows 下不设会被悄悄劫持已占端口


def main():
    os.chdir(BASE)
    db.init_db()
    if not os.path.isfile(os.path.join(APP_FRONTEND, "index.html")):
        logger.warning("前端目录缺失: %s", APP_FRONTEND)
    srv = Server(("127.0.0.1", PORT), Handler)
    logger.info("羊毛看板服务启动: http://127.0.0.1:%d  (db: %s)", PORT, db.DB_PATH)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
