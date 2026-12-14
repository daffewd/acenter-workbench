# -*- coding: utf-8 -*-
"""
密码生成器应用 · 独立服务入口（纯标准库，零第三方依赖）

- 与工作台解耦：独立进程、独立端口（58008），可从工作台 设置 → 应用管理 启停
- 前端：app/password/（Vue 3，本服务直接托管）
- 后端：password_api.py（/api/generate、/api/encrypt、/api/decrypt、/api/history …）
- 数据：gongzuotai/data/password/password.db（密钥永不下盘）
- 移植自 D:/code/<project>\\passwordgenrate.py，加密结果与原脚本逐字节一致
- 之所以不用 Flask：工作台可能用系统 Python（如 C:\\Python314）拉起子服务，
  该解释器无第三方包；这里改为标准库 http.server，保证任何 Python 3 都能跑。

运行: python server.py   （由工作台按 app/apps.json 拉起）
"""
import os
import sys
import json
import logging
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))                    # system/password
ROOT = os.path.dirname(os.path.dirname(BASE))                        # gongzuotai
APP_FRONTEND = os.path.join(ROOT, "app", "password")                 # 前端目录
PORT = int(os.environ.get("PORT", "58008"))

sys.path.insert(0, BASE)
import password_api  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("password")

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}

# 路由表：(方法, 路径) -> 处理函数
ROUTES = [
    ("GET", "/api/health", lambda params, body: ({"ok": True, "app": "password"}, 200)),
    ("GET", "/api/info", lambda params, body: password_api.do_info()),
    ("POST", "/api/generate", lambda params, body: password_api.do_generate(body or {})),
    ("POST", "/api/encrypt", lambda params, body: password_api.do_encrypt(body or {})),
    ("POST", "/api/decrypt", lambda params, body: password_api.do_decrypt(body or {})),
    ("GET", "/api/history", lambda params, body: password_api.do_history(params)),
    ("POST", "/api/history/clear", lambda params, body: _clear_history()),
    # 密码本：4/6 位数字密码加密留存 + 手机端二次验证码查看
    ("GET", "/api/vault", lambda params, body: password_api.do_vault_list()),
    ("POST", "/api/vault", lambda params, body: password_api.do_vault_add(body or {})),
    ("GET", "/api/vault/pending", lambda params, body: password_api.do_vault_pending()),
    ("POST", "/api/vault/reveal-request", lambda params, body: password_api.do_vault_reveal_request(body or {})),
    ("POST", "/api/vault/reveal", lambda params, body: password_api.do_vault_reveal(body or {})),
    # 查看原值前置：30 分钟行测验证（公考助手真题）
    ("POST", "/api/vault/exam/start", lambda params, body: password_api.do_vault_exam_start(body or {})),
    ("POST", "/api/vault/exam/submit", lambda params, body: password_api.do_vault_exam_submit(body or {})),
]

# 行测题里的图表：题库图片由公考助手目录提供，本服务只读转发
ASSET_DIRS = {
    "/bankimg/": os.path.join(ROOT, "app", "gongkao", "bankimg"),
    "/anno/": os.path.join(ROOT, "app", "gongkao", "anno"),
}


def _clear_history():
    password_api.clear_records()
    return {"ok": True}, 200


class Handler(BaseHTTPRequestHandler):
    server_version = "PasswordGen/1.0"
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
    def _dispatch(self, body):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        for method, route, fn in ROUTES:
            if self.command == method and path == route:
                return fn(params, body)
        # DELETE /api/history/<id>
        if self.command == "DELETE" and path.startswith("/api/history/"):
            rid = path.rsplit("/", 1)[-1]
            try:
                password_api.delete_record(int(rid))
            except ValueError:
                return {"ok": False, "error": "无效的记录 ID"}, 400
            return {"ok": True}, 200

        # DELETE /api/vault/<id>
        if self.command == "DELETE" and path.startswith("/api/vault/"):
            return password_api.do_vault_delete({"id": path.rsplit("/", 1)[-1]})

        return None                                  # 交给静态文件处理

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = None
        if raw:
            try:
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return self._send_json(400, {"ok": False, "error": "请求体不是合法 JSON"})

        result = self._dispatch(body)
        if result is not None:
            payload, code = result
            self._log(code)
            return self._send_json(code, payload)

        # ---- 静态文件
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        for prefix, base in ASSET_DIRS.items():
            if path.startswith(prefix):
                name = os.path.basename(urllib.parse.unquote(path[len(prefix):]))
                target = os.path.join(base, name)
                if not name or not os.path.isfile(target):
                    self._log(404)
                    return self._send_json(404, {"ok": False, "error": "not found"})
                with open(target, "rb") as f:
                    data = f.read()
                self._log(200)
                return self._send(200, MIME.get(os.path.splitext(target)[1].lower(),
                                                "application/octet-stream"), data)

        target = self._safe_join(parsed.path)
        if not target or not os.path.isfile(target):
            self._log(404)
            return self._send_json(404, {"ok": False, "error": "not found"})
        with open(target, "rb") as f:
            data = f.read()
        ext = os.path.splitext(target)[1].lower()
        self._log(200)
        self._send(200, MIME.get(ext, "application/octet-stream"), data)

    do_GET = do_POST = do_DELETE = _handle

    def log_message(self, fmt, *args):       # 静音默认访问日志，改用 logger
        pass


def main():
    os.chdir(BASE)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    logger.info("密码生成器服务启动: http://127.0.0.1:%d  (crypto backend: %s)",
                PORT, password_api.CRYPTO_BACKEND)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
