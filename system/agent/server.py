#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""个人智能体 Agent Runtime（:58022）

P0 形态：
- 域路由（健康/财富/职业/待办/信息/跨境/应用/综合）；
- 工具调用只走 DataHub 与 Scheduler，不直连业务库；
- 写入一律提交审批，未批准不执行；
- 有模型时润色，无模型时规则回答；
- SSE 推送；会话与记忆落 SQLite。

纯标准库，零第三方依赖。监听 127.0.0.1。
"""
import json
import os
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import graph
import llm
import mcp_client
import router
import skills
import store
import tools

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
STATIC_DIR = os.path.join(ROOT, "app", "agent")
HOST = "127.0.0.1"
PORT = 58022
START_TS = time.time()


class Handler(BaseHTTPRequestHandler):
    server_version = "Agent/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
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
            self._send(200, f.read(), ctype)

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

    def _proxy(self, method, url, payload=None):
        try:
            if method == "GET":
                return tools._http(url, timeout=15)
            return tools._http(url, payload if payload is not None else {}, method=method,
                               timeout=20)
        except Exception as exc:                               # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    # ---- GET
    def do_GET(self):
        u = urlparse(self.path)
        path = unquote(u.path)
        q = parse_qs(u.query)

        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path in ("/style.css", "/app.js"):
            return self._static(path.lstrip("/"))

        if path == "/api/health":
            return self._json({"ok": True, "service": "agent", "port": PORT,
                               "time": store.now_iso(),
                               "llm": llm.describe(),
                               "sessions": len(store.list_sessions(200)),
                               "skills": len(skills.list_skills()),
                               "engine": "langgraph" if graph.HAS_LANGGRAPH else "router",
                               "mcp_servers": len(mcp_client.enabled_servers()),
                               "uptime_seconds": int(time.time() - START_TS)})
        if path == "/api/tools":
            items = list(tools.TOOLS)
            try:
                for t in mcp_client.list_tools().get("items") or []:
                    items.append({
                        "name": "mcp.%s.%s" % (t["server"], t["name"]),
                        "title": t.get("title") or t["name"],
                        "risk": "L1" if t.get("read_only") else "L2",
                        "kind": "read" if t.get("read_only") else "write",
                        "desc": (t.get("description") or "MCP 工具")[:120],
                        "source": "mcp"})
            except Exception:                                  # noqa: BLE001
                pass
            return self._json({"ok": True, "items": items})
        if path == "/api/briefing":
            return self._json(router.briefing())
        if path == "/api/review":
            return self._json(router.review())
        if path == "/api/sessions":
            return self._json({"ok": True, "items": store.list_sessions()})
        if path.startswith("/api/sessions/"):
            sid = path.split("/")[3] if len(path.split("/")) > 3 else ""
            msgs = store.messages(sid)
            return self._json({"ok": True, "session_id": sid, "items": msgs})
        if path == "/api/approvals":
            status = (q.get("status") or [""])[0]
            return self._json(self._proxy("GET", "%s/api/approvals?status=%s"
                                          % (tools.SCHEDULER, status)))
        if path == "/api/audit":
            limit = (q.get("limit") or ["50"])[0]
            return self._json(self._proxy("GET", "%s/api/audit?limit=%s"
                                          % (tools.SCHEDULER, limit)))
        if path == "/api/memory":
            return self._json({"ok": True, "items": store.memory_list()})
        if path == "/api/memory/recall":
            kw = (q.get("q") or [""])[0]
            if not kw:
                return self._err("缺少 q")
            try:
                limit = max(1, min(20, int((q.get("limit") or ["5"])[0])))
            except ValueError:
                limit = 5
            return self._json({"ok": True, "query": kw,
                               "items": store.recall(kw, limit=limit)})
        if path == "/api/skills":
            return self._json({"ok": True, "items": skills.brief(),
                               "dirs": [skills.BUILTIN_DIR, skills.USER_DIR]})
        if path.startswith("/api/skills/"):
            want = unquote(path[len("/api/skills/"):])
            for s in skills.list_skills(refresh=True):
                if s["name"] == want:
                    return self._json({"ok": True, "skill": {
                        "name": s["name"], "description": s["description"],
                        "when": s["when"], "tags": s["tags"], "source": s["source"],
                        "body": s["body"], "path": s["path"]}})
            return self._err("skill not found", 404)
        if path == "/api/soul":
            return self._json({"ok": True, "text": skills.soul()})
        if path == "/api/graph":
            return self._json({"ok": True, **graph.status()})
        if path == "/api/mcp/servers":
            return self._json({"ok": True, "items": mcp_client.servers()})
        if path == "/api/mcp/tools":
            server = (q.get("server") or [""])[0]
            return self._json(mcp_client.list_tools(server))
        return self._err("not found", 404)

    # ---- POST
    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        body = self._body()

        if path == "/api/chat":
            try:
                res = graph.run(body.get("message"), body.get("session_id"))
                return self._json(res, 200 if res.get("ok") else 400)
            except Exception as exc:                           # noqa: BLE001
                traceback.print_exc()
                return self._err("Agent 处理失败: %s" % exc, 500)
        if path == "/api/mcp/call":
            res = mcp_client.call(body.get("tool"), body.get("arguments") or {})
            return self._json(res, 200 if res.get("ok") else 400)
        if path == "/api/chat/stream":
            return self._stream(body)
        if path == "/api/briefing":
            return self._json(router.briefing())
        if path == "/api/review":
            return self._json(router.review())
        if path.startswith("/api/approvals/"):
            parts = path.strip("/").split("/")
            # /api/approvals/<id>/<action>
            if len(parts) >= 4:
                ap_id, action = parts[2], parts[3]
                if action == "decide":
                    return self._json(self._proxy(
                        "POST", "%s/api/approvals/%s/decide"
                        % (tools.SCHEDULER, ap_id),
                        {"decision": body.get("decision") or "",
                         "note": body.get("note") or ""}))
                if action in ("execute", "undo"):
                    return self._json(self._proxy(
                        "POST", "%s/api/approvals/%s/%s"
                        % (tools.SCHEDULER, ap_id, action), {}))
        return self._err("not found", 404)

    def _stream(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        def emit(obj):
            self.wfile.write(("data: %s\n\n" % json.dumps(obj, ensure_ascii=False))
                             .encode("utf-8"))
            self.wfile.flush()

        try:
            emit({"type": "start", "at": store.now_iso()})
            res = graph.run(body.get("message"), body.get("session_id"))
            if not res.get("ok"):
                emit({"type": "error", "error": res.get("error")})
                return
            emit({"type": "route", "route": res["route"],
                  "label": res["route_label"], "session_id": res["session_id"]})
            for st in res.get("steps") or []:
                emit({"type": "tool", **st})
            text = res.get("reply") or ""
            for i in range(0, len(text), 40):
                emit({"type": "delta", "text": text[i:i + 40]})
                time.sleep(0.02)
            emit({"type": "final", "reply": text, "route": res["route"],
                  "route_label": res.get("route_label"),
                  "intent": res.get("intent"),
                  "reasoning": res.get("reasoning") or "",
                  "session_id": res["session_id"], "llm": res.get("llm"),
                  "approvals": res.get("approvals"), "used": res.get("used"),
                  "skills": res.get("skills"),
                  "recall": len(res.get("recall") or [])})
        except Exception as exc:                               # noqa: BLE001
            emit({"type": "error", "error": str(exc)})
        finally:
            emit({"type": "done"})
            self.close_connection = True

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()


def main():
    store.init_db()
    print("Agent: http://%s:%d" % (HOST, PORT), flush=True)
    print("  LLM: %s" % ("on · " + str(llm.describe().get("model"))
                         if llm.available() else "off（规则回答）"), flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
