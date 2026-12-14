# -*- coding: utf-8 -*-
"""
热榜聚合（hotlist）· 独立服务入口 —— 纯标准库，零第三方依赖

- 与工作台解耦：独立进程、独立端口（58011），可从工作台 设置 → 应用管理 启停
- 前端：app/hotlist/（Vue 3，本服务直接托管）
- 数据源：自带一个专属的 NewsNow 实例（Vite dev，默认 :5174），
  由 newsnow_client.py 按需拉起、退出时回收，不与 media 的 :5173 互相干扰
- 只读：不写入任何数据库，不含入队 / AI 成稿 / 发布逻辑

之所以不用 Flask：工作台可能用系统 Python（如 C:\\Python314）拉起子服务，
该解释器无第三方包；这里改为标准库 http.server，保证任何 Python 3 都能跑。

运行: python server.py   （由工作台按 app/apps.json 拉起）
"""
import json
import logging
import os
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))                     # system/hotlist
ROOT = os.path.dirname(os.path.dirname(BASE))                         # gongzuotai
APP_FRONTEND = os.path.join(ROOT, "app", "hotlist")                   # 前端目录
PORT = int(os.environ.get("PORT", "58011"))

sys.path.insert(0, BASE)
import newsnow_client as nn  # noqa: E402
# 热点推送：只推「新出现的」条目，状态在 data/hotlist/push_state.json
import pusher  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("hotlist")

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
}


# ══════════════════════════════════════════════════════════════════════════════
# API 处理
# ══════════════════════════════════════════════════════════════════════════════
def api_health(params, body, query):
    return {"ok": True, "app": "hotlist", "port": PORT}, 200


def api_status(params, body, query):
    return nn.status(), 200


def api_sources(params, body, query):
    items = nn.load_sources()
    return {
        "items": items,
        "count": len(items),
        "columns": [{"id": k, "label": v} for k, v in nn.COLUMN_LABELS.items()],
        "popular": [s for s in nn.POPULAR_SOURCES if s in {x["id"] for x in items}],
        "api_base": nn.API_BASE,
        "server_running": nn.status().get("server_running"),
    }, 200


def api_hot(params, body, query):
    source_id = (query.get("source") or "weibo").strip()
    try:
        limit = int(query.get("limit", 30))
    except (TypeError, ValueError):
        limit = 30
    force = str(query.get("force", "")).lower() in ("1", "true", "yes")
    try:
        return nn.fetch_hot(source_id, limit=limit, force=force), 200
    except Exception as exc:
        nn.log("error", "hot_fetch_failed", source=source_id, error=str(exc))
        # 上游挂了但本地还有上次成功的缓存时，返回旧数据并打 stale 标记，好过直接白屏
        try:
            _limit = max(1, min(nn.LIMIT_MAX, int(limit or 30)))
            cached = nn._hot_cache.get((source_id, _limit))
        except Exception:
            cached = None
        if cached:
            data = dict(cached["data"])
            data["stale"] = True
            data["stale_age_seconds"] = int(time.time() - cached.get("ts", 0))
            data["stale_reason"] = str(exc)
            return data, 200
        return {"detail": "获取热榜失败：" + str(exc)}, 502


def api_hot_batch(params, body, query):
    raw = (query.get("sources") or "").strip()
    source_ids = []
    for item in raw.split(","):
        item = item.strip()
        if item and item not in source_ids:
            source_ids.append(item)
    if not source_ids:
        return {"detail": "sources 参数不能为空"}, 400
    try:
        limit = int(query.get("limit", 30))
    except (TypeError, ValueError):
        limit = 30
    force = str(query.get("force", "")).lower() in ("1", "true", "yes")
    sort_mode = (query.get("sort") or "heat").strip()
    keyword = query.get("keyword") or ""
    return nn.fetch_hot_batch(source_ids, limit=limit, keyword=keyword,
                              sort_mode=sort_mode, force=force), 200


def api_warmup(params, body, query):
    """手动触发一次数据源启动（前端「启动数据源」按钮）。"""
    nn.start_warmup()
    try:
        nn.ensure_server(warmup=True, wait_seconds=25)
        ready = True
    except Exception as exc:
        nn.log("warn", "manual_warmup_failed", error=str(exc))
        ready = False
    return {"ok": True, "ready": ready, "status": nn.status()}, 200


def api_push_status(params, body, query):
    return pusher.status(), 200


def api_push_run(params, body, query):
    """手动推一次。

    放到后台线程里跑：一轮要依次拉几个源，冷启动时 Node 还在编译（约 50 秒），
    同步等会把界面卡死。界面按 status 轮询看结果。
    """
    threading.Thread(target=pusher.push_now, daemon=True).start()
    return {"ok": True, "started": True, "hint": "已在后台跑，稍后看 status"}, 200


ROUTES = [
    ("GET", "/api/health", api_health),
    ("GET", "/api/newsnow/status", api_status),
    ("GET", "/api/newsnow/sources", api_sources),
    ("GET", "/api/newsnow/hot", api_hot),
    ("GET", "/api/newsnow/hot/batch", api_hot_batch),
    ("POST", "/api/newsnow/warmup", api_warmup),
    ("GET", "/api/newsnow/push/status", api_push_status),
    ("POST", "/api/newsnow/push/run", api_push_run),
]


# ══════════════════════════════════════════════════════════════════════════════
# HTTP Handler
# ══════════════════════════════════════════════════════════════════════════════
def _safe_join(root, rel):
    """把 URL 路径映射到某个目录下，拒绝越权（../）。"""
    rel = urllib.parse.unquote(rel).lstrip("/")
    target = os.path.normpath(os.path.join(root, rel))
    try:
        if os.path.commonpath([target, root]) != root:
            return None
    except ValueError:
        return None
    return target


class Handler(BaseHTTPRequestHandler):
    server_version = "Hotlist/1.0"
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
            # 前端轮询很密，切页/关页时浏览器会主动断连（WinError 10053），
            # 属于正常现象，不该在 stderr 里刷 traceback。
            self.close_connection = True

    def _dispatch(self, path, query, body):
        for method, route, fn in ROUTES:
            if self.command == method and path == route:
                return fn({}, body, query)
        # 平台图标：直出 NewsNow 的 public/icons（按文件名固定，可长缓存）
        if path.startswith("/newsnow-icons/"):
            name = path[len("/newsnow-icons/"):]
            if "/" in name or "\\" in name or not name:
                return {"detail": "bad icon name"}, 400
            target = os.path.join(nn.ICON_DIR, name)
            if not os.path.isfile(target):
                target = os.path.join(nn.ICON_DIR, "default.png")
                if not os.path.isfile(target):
                    return {"detail": "icon not found"}, 404
            with open(target, "rb") as fh:
                data = fh.read()
            ext = os.path.splitext(target)[1].lower()
            self._send(200, MIME.get(ext, "application/octet-stream"), data,
                       cache="public, max-age=604800")
            return None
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

        # 图标走非 /api 前缀，单独放行
        if path.startswith("/newsnow-icons/"):
            result = self._dispatch(path, query, body)
            if result is not None:
                payload, code = result
                return self._send(code, "application/json; charset=utf-8", payload)
            return

        # ---- 静态文件（前端）
        if path == "/favicon.ico":
            self._send(204, "image/x-icon", b"", cache="public, max-age=86400")
            return
        target = _safe_join(APP_FRONTEND, parsed.path)
        if not target:
            return self._send(403, "application/json; charset=utf-8", {"ok": False, "error": "forbidden"})
        if os.path.isdir(target):
            target = os.path.join(target, "index.html")
        if not os.path.isfile(target):
            return self._send(404, "application/json; charset=utf-8", {"ok": False, "error": "not found"})
        with open(target, "rb") as fh:
            data = fh.read()
        ext = os.path.splitext(target)[1].lower()
        self._send(200, MIME.get(ext, "application/octet-stream"), data)

    do_GET = do_POST = _handle

    def log_message(self, fmt, *args):
        pass


class Server(ThreadingHTTPServer):
    """连接被浏览器掐断（10053/10054）不算错误，别打 traceback。"""

    daemon_threads = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (BrokenPipeError, ConnectionResetError,
                            ConnectionAbortedError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def main():
    os.chdir(BASE)
    if not os.path.isfile(os.path.join(APP_FRONTEND, "index.html")):
        logger.warning("前端目录缺失: %s", APP_FRONTEND)
    # 后台预热：拉起自带 NewsNow + 预取常用源（失败不影响主服务）
    try:
        nn.start_warmup()
    except Exception as exc:
        logger.warning("预热启动失败: %s", exc)
    # 热点推送线程：默认关闭（notify.json 的 hotlist.enabled=false），
    # 但**线程照常起**——这样在设置页打开开关后不用重启本应用就生效。
    try:
        pusher.start()
    except Exception as exc:
        logger.warning("热点推送线程启动失败: %s", exc)

    srv = Server(("127.0.0.1", PORT), Handler)
    logger.info("热榜聚合服务启动: http://127.0.0.1:%d  (NewsNow: %s, dir: %s)",
                PORT, nn.API_BASE, nn.NEWSNOW_DIR)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        nn.shutdown()


if __name__ == "__main__":
    main()
