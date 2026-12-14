# -*- coding: utf-8 -*-
"""金融助手（:58028）—— finacal 行情 tab 的 Vue 复刻版后端。

只做两件事：
1. 托管 app/finhelper/ 的纯静态 Vue 页面；
2. 把 /api/* **服务端反向代理**到 finacal :58006。

为什么代理而不是直连：
- finacal 的 Flask app 没开 CORS，浏览器从 :58028 直连 :58006 会被拦；
- 行情实时价/指数/K线不落盘，只在 finacal 的 core 里现拉（新浪/东财/腾讯），
  另起进程自己算 = 把 finacal 后端搬一遍，违背「原代码保留、不重复造轮子」。

本服务零状态、无数据库。原 finacal 代码一行未改。

依赖：finacal 服务（:58006）必须先起来；没起时 /api/* 返回可读 502 detail，
前端据此提示「行情数据源未启动」。
"""
import os
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
APP_FRONTEND = os.path.join(ROOT, "app", "finhelper")
PORT = int(os.environ.get("PORT", "58028"))

UPSTREAM = os.environ.get("FINHELPER_UPSTREAM", "http://127.0.0.1:58006").rstrip("/")
# 本机请求一律绕代理：agent shell 里的 HTTP_PROXY 会把 127.0.0.1 劫持到沙箱代理
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_HEALTH_CACHE = {"ts": 0.0, "ok": False}
_HEALTH_TTL = 5.0

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


_UP = urllib.parse.urlsplit(UPSTREAM)
_UP_HOST = _UP.hostname or "127.0.0.1"
_UP_PORT = _UP.port or 80


def _upstream_ok():
    """探活 = 直接 TCP 连上游端口。

    以前探 /api/indices：那个接口要现拉新浪/腾讯行情，偶尔 3~4s 才返回，
    2.5s 超时就会误判「数据源离线」（日志里 11:30:34 那次 503 就是它），
    而且「端口没起」这件事本质就是 TCP 连不上，用 TCP 判断既准又快。
    """
    now = time.time()
    if now - _HEALTH_CACHE["ts"] < _HEALTH_TTL:
        return _HEALTH_CACHE["ok"]
    ok = False
    try:
        with socket.create_connection((_UP_HOST, _UP_PORT), timeout=1.5):
            ok = True
    except Exception:
        ok = False
    _HEALTH_CACHE.update(ts=now, ok=ok)
    return ok


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "finhelper/1.0"

    def log_message(self, fmt, *args):
        # 保留访问日志到 stderr（工作台会把 stdout/stderr 收进 logs/finhelper.log）
        super().log_message(fmt, *args)

    # ---------- 基础响应 ----------
    def _send(self, code, ctype, body, extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(code, "application/json; charset=utf-8",
                   json.dumps(obj, ensure_ascii=False))

    def _read_body(self):
        """无条件按 Content-Length 吃干净请求体（HTTP/1.1 keep-alive 必须）。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        raw = self.rfile.read(n) if n > 0 else b""
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return raw.decode("utf-8", "ignore")

    # ---------- 路由 ----------
    def _dispatch(self, method):
        body = self._read_body()          # 统一先读完，后面的 handler 不再读 rfile
        parts = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parts.path)
        query = parts.query

        if path == "/api/health":
            ok = _upstream_ok()
            return self._json({"ok": True, "service": "finhelper", "upstream": UPSTREAM,
                               "upstream_ok": ok, "ts": time.strftime("%Y-%m-%d %H:%M:%S")},
                              200 if ok else 503)

        if path.startswith("/api/"):
            return self._proxy(method, path + ("?" + query if query else ""), body,
                               self.headers.get("Content-Type", "application/json"))

        if method == "GET":
            return self._static(path)
        return self._json({"detail": "method not allowed"}, 405)

    def _proxy(self, method, path_and_query, body, ctype):
        """把请求原样转发到 finacal :58006，响应原样回传。"""
        url = UPSTREAM + path_and_query
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"User-Agent": "finhelper/1.0"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        # 只透传两个无关安全的头；不转发 Cookie，行情接口本来也不需要登录态
        for h in ("Accept",):
            if self.headers.get(h):
                headers[h] = self.headers.get(h)
        try:
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            with _OPENER.open(req, timeout=20) as resp:
                payload = resp.read()
                ctype_out = resp.headers.get("Content-Type", "application/json; charset=utf-8")
                self._send(resp.status, ctype_out, payload)
        except urllib.error.HTTPError as e:
            # 上游 4xx/5xx 原样回传，让前端看到真实错误
            payload = e.read()
            self._send(e.code, "application/json; charset=utf-8",
                       payload or json.dumps({"detail": "upstream error"}).encode())
        except Exception as e:
            # 上游端口没在监听（finacal 冷启/重启的窗口）抛 ConnectionRefusedError，
            # str(e) = "[WinError 10061] 由于目标计算机积极拒绝，无法连接。" —— 这行原文
            # 直接甩到页面横幅上没人看得懂，还会被误当成「程序崩了」。这里统一换成一句人话，
            # 并带 upstream_down 标记，前端据此显示「数据源启动中」+ 自动重试。
            reason = getattr(e, "reason", e)
            txt = str(e)
            label = "行情数据源（%s:%d）" % (_UP_HOST, _UP_PORT)
            if isinstance(reason, ConnectionRefusedError) or "10061" in txt:
                detail = label + "还没开始监听，正在启动或重启中"
            elif isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in txt:
                detail = label + "响应超时，可能正在忙（冷启动要预拉全市场行情）"
            else:
                detail = "行情数据源连接失败：%s" % reason
            self._json({"detail": detail, "upstream_down": True,
                        "upstream": UPSTREAM, "retry_after": 5}, 502)

    def _static(self, path):
        if path in ("/", ""):
            path = "/index.html"
        if path == "/favicon.ico":
            return self._send(204, "image/x-icon", b"")

        target = os.path.abspath(os.path.join(APP_FRONTEND, path.lstrip("/")))
        # 防 ../ 越权
        try:
            if os.path.commonpath([target, APP_FRONTEND]) != APP_FRONTEND:
                return self._json({"detail": "forbidden"}, 403)
        except ValueError:
            return self._json({"detail": "forbidden"}, 403)
        if not os.path.isfile(target):
            return self._json({"detail": "not found"}, 404)

        ext = os.path.splitext(target)[1].lower()
        with open(target, "rb") as f:
            payload = f.read()
        self._send(200, MIME.get(ext, "application/octet-stream"), payload)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_PUT(self):
        self._dispatch("PUT")


class SafeServer(ThreadingHTTPServer):
    # Windows 下 SO_REUSEADDR 会让已占端口被悄悄劫持（bind 成功但请求进旧进程），
    # 必须在 bind 之前关掉 —— 所以写成类属性，不能实例化后再改。
    allow_reuse_address = False


def main():
    os.chdir(BASE)
    srv = SafeServer(("127.0.0.1", PORT), Handler)
    print(f"[finhelper] listening on http://127.0.0.1:{PORT} -> {UPSTREAM}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
