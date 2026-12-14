# -*- coding: utf-8 -*-
"""
息屏应用 · 独立服务入口（纯标准库，零第三方依赖）

- 与工作台解耦：独立进程、独立端口（58009），可从工作台 设置 → 应用管理 启停
- 前端：app/black/（原生 HTML 单页，本服务直接托管，无框架）
- 页面加载后通过 postMessage 请求工作台最大化窗口并隐藏标题栏（win-blackout），
  呈现整屏纯黑、基本不发光；任意按键退出（关闭窗口）。
- 之所以不用 Flask：工作台用系统 Python（如 C:\\Python314）拉起子服务，
  该解释器无第三方包；这里用标准库 http.server，保证任何 Python 3 都能跑。

运行: python server.py   （由工作台按 app/apps.json 拉起）
"""
import os
import json
import logging
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))                    # system/black
ROOT = os.path.dirname(os.path.dirname(BASE))                        # gongzuotai
APP_FRONTEND = os.path.join(ROOT, "app", "black")                     # 前端目录
PORT = int(os.environ.get("PORT", "58009"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("black")

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}

ROUTES = {
    ("GET", "/api/health"): lambda: ({"ok": True, "app": "black"}, 200),
}


class Handler(BaseHTTPRequestHandler):
    server_version = "BlackScreen/1.0"
    protocol_version = "HTTP/1.1"

    # ------------------------------------------------------------ 工具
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
        """把 URL 路径映射到前端目录，拒绝越权（../）。"""
        rel = urllib.parse.unquote(rel).lstrip("/")
        if not rel:
            rel = "index.html"
        target = os.path.normpath(os.path.join(APP_FRONTEND, rel))
        if os.path.commonpath([target, APP_FRONTEND]) != APP_FRONTEND:
            return None
        return target

    def _log(self, code):
        logger.info('%s %s -> %s', self.command, self.path, code)

    # ------------------------------------------------------------ 请求
    def _handle(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"

        fn = ROUTES.get((self.command, path))
        if fn is not None:
            payload, code = fn()
            self._log(code)
            return self._send_json(code, payload)

        # ---- 静态文件
        target = self._safe_join(parsed.path)
        if self.command != "GET" or not target or not os.path.isfile(target):
            self._log(404)
            return self._send_json(404, {"ok": False, "error": "not found"})
        with open(target, "rb") as f:
            data = f.read()
        ext = os.path.splitext(target)[1].lower()
        self._log(200)
        self._send(200, MIME.get(ext, "application/octet-stream"), data)

    do_GET = do_POST = _handle

    def log_message(self, fmt, *args):       # 静音默认访问日志，改用 logger
        pass


def main():
    os.chdir(BASE)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    logger.info("息屏服务启动: http://127.0.0.1:%d", PORT)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
