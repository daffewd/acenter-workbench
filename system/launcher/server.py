# -*- coding: utf-8 -*-
"""程序启动器（launcher）· 独立服务入口 —— 纯标准库，零第三方依赖

- 独立进程、独立端口（58015），由工作台按 app/apps.json 拉起 / 启停
- 前端：app/launcher/（原生 JS，本服务直接托管）
- 数据：data/launcher/config.json（要扫哪些文件夹）、notes.json（手填用途）、icons/（抠出来的图标）
- 安全：只允许启动「本次索引里出现过的路径」，前端传 id，不传任意路径，避免被当成本地执行器

运行: python server.py
"""
import json
import logging
import os
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
APP_FRONTEND = os.path.join(ROOT, "app", "launcher")
PORT = int(os.environ.get("PORT", "58015"))

sys.path.insert(0, BASE)
import scan as sc  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("launcher")

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
}


# ══════════════════════════════════════════════════════════════════════════════
# API
# ══════════════════════════════════════════════════════════════════════════════
def api_health(params, body, query):
    return {"ok": True, "app": "launcher", "port": PORT}, 200


def api_list(params, body, query):
    force = str(query.get("force", "")).lower() in ("1", "true", "yes")
    cache = sc.scan(force=force)
    items = cache["items"]
    repos = [x for x in items if x.get("kind") == "repo"]
    return {
        "ok": True,
        "items": items,
        "dirs": cache["dirs"],
        "count": len(items),
        "elapsed_ms": cache.get("elapsed_ms", 0),
        "with_purpose": sum(1 for x in items if x.get("purpose")),
        "repos": len(repos),
        "repos_with_link": sum(1 for x in repos if x.get("url")),
        "repos_with_stars": sum(1 for x in repos if x.get("stars") is not None),
        "pending_meta": cache.get("pending_meta", 0),
        "ts": int(cache["ts"]),
    }, 200


def api_meta(params, body, query):
    """星数/简介的后台补全进度 + 已拿到的快照（前端轮询，拿完自己合并重绘）"""
    snap = sc.gh_snapshot()
    return {"ok": True, **snap}, 200


def api_copy(params, body, query):
    """复制条目的链接 / 本地路径（服务端写剪贴板）

    iframe 里 navigator.clipboard 经常被权限策略拒绝，所以复制在服务端做。
    只复制索引里已有条目的字段，不接受前端传任意文本。
    """
    body = body or {}
    iid = (body.get("id") or query.get("id") or "").strip()
    field = (body.get("field") or "url").strip()
    it = sc.get_item(iid)
    if not it:
        return {"ok": False, "error": "不在索引里"}, 404
    text = {"url": it.get("url") or "", "path": it.get("path") or ""}.get(field, "")
    if not text:
        return {"ok": False, "error": "这个条目没有可复制的%s" % ("链接" if field == "url" else "路径")}, 400
    if not sc.set_clipboard(text):
        return {"ok": False, "error": "写剪贴板失败（可能被其他程序占用），再点一次试试"}, 500
    logger.info("copy %s %s", field, text)
    return {"ok": True, "text": text}, 200


def api_site(params, body, query):
    """用系统默认浏览器打开条目的 GitHub 页面

    只认「索引里已有条目的 url」，不接受前端传任意网址 ——
    否则这个接口就是一个「让浏览器打开任意链接」的跳板。
    """
    iid = ((body or {}).get("id") or query.get("id") or "").strip()
    it = sc.get_item(iid)
    if not it:
        return {"ok": False, "error": "不在索引里"}, 404
    url = (it.get("url") or "").strip()
    if not url.startswith("https://github.com/"):
        return {"ok": False, "error": "这个条目没有可打开的 GitHub 链接"}, 400
    try:
        os.startfile(url)
    except Exception as exc:
        logger.exception("open url failed: %s", url)
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}, 500
    logger.info("open url %s", url)
    return {"ok": True, "url": url}, 200


def api_open(params, body, query):
    iid = ((body or {}).get("id") or query.get("id") or "").strip()
    if not iid:
        return {"ok": False, "error": "缺少 id"}, 400
    it = sc.get_item(iid)
    if not it:
        return {"ok": False, "error": "不在索引里（可能已被移动或删除），先刷新一下"}, 404
    path, name = it["path"], it["name"]
    # 仓库条目「启动」的是它编出来的那个应用；没有可启动的产物（或只有安装包）
    # 就打开仓库文件夹。注意：产物条目因为去重已经不在索引里了，所以只能用仓库
    # 自带的那份绝对路径，不能拿 app_id 回 get_item（会拿到 None，等于白点）
    if it.get("kind") == "repo" and it.get("can_launch") and it.get("app_path") \
            and os.path.exists(it["app_path"]):
        path, name = it["app_path"], (it.get("app_name") or name)
    if not os.path.exists(path):
        return {"ok": False, "error": "文件已不存在：%s" % path}, 404
    try:
        os.startfile(path)          # ShellExecute：.lnk / .bat / .url 都能正确处理
    except Exception as exc:
        logger.exception("open failed: %s", path)
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}, 500
    logger.info("open %s", path)
    return {"ok": True, "name": name, "path": path}, 200


def api_reveal(params, body, query):
    """在资源管理器里定位文件（含「打开所在文件夹」）"""
    iid = ((body or {}).get("id") or query.get("id") or "").strip()
    it = sc.get_item(iid)
    if not it:
        return {"ok": False, "error": "不在索引里"}, 404
    try:
        os.system('explorer /select,"%s"' % it["path"])
    except Exception as exc:
        return {"ok": False, "error": str(exc)}, 500
    return {"ok": True}, 200


def api_note(params, body, query):
    body = body or {}
    iid = (body.get("id") or "").strip()
    if not iid:
        return {"ok": False, "error": "缺少 id"}, 400
    if not sc.get_item(iid):
        return {"ok": False, "error": "不在索引里"}, 404
    note = sc.save_note(iid, body.get("note") or "")
    return {"ok": True, "id": iid, "note": note}, 200


def api_config(params, body, query):
    if params.get("_method") == "POST":
        body = body or {}
        dirs = body.get("dirs")
        if not isinstance(dirs, list):
            return {"ok": False, "error": "dirs 必须是数组"}, 400
        cfg = sc.save_config({"dirs": dirs, "max_depth": body.get("max_depth", 3)})
        sc.bust_cache()
        logger.info("config saved: %s", [d["path"] for d in cfg["dirs"]])
        return {"ok": True, "config": cfg}, 200
    cfg = sc.load_config()
    # 带上每个目录这次扫到几个 —— 弹层里直接显示，省得前端再对齐两份数据
    cache = sc.scan()
    counts = {d["id"]: d.get("count", 0) for d in cache["dirs"]}
    for d in cfg["dirs"]:
        d["count"] = counts.get(d["id"], 0)
    return {"ok": True, "config": cfg}, 200


ROUTES = [
    ("GET", "/api/health", api_health),
    ("GET", "/api/launcher/list", api_list),
    ("GET", "/api/launcher/meta", api_meta),
    ("POST", "/api/launcher/open", api_open),
    ("POST", "/api/launcher/reveal", api_reveal),
    ("POST", "/api/launcher/note", api_note),
    ("POST", "/api/launcher/copy", api_copy),
    ("POST", "/api/launcher/site", api_site),
    ("GET", "/api/launcher/config", api_config),
    ("POST", "/api/launcher/config", api_config),
]


# ══════════════════════════════════════════════════════════════════════════════
# HTTP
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
    server_version = "Launcher/1.0"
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
            self.send_header("Cache-Control", cache or
                             "no-store, no-cache, must-revalidate, max-age=0")
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _icon(self, iid):
        it = sc.get_item(iid)
        if not it:
            return self._send(404, "application/json; charset=utf-8",
                              {"ok": False, "error": "no such item"})
        path = sc.ensure_icon(it)
        if not path or not os.path.isfile(path):
            return self._send(404, "application/json; charset=utf-8",
                              {"ok": False, "error": "icon unavailable"})
        with open(path, "rb") as fh:
            data = fh.read()
        self._send(200, "image/png", data, cache="public, max-age=86400")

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

        # 图标：/api/launcher/icon/<id>.png
        if path.startswith("/api/launcher/icon/"):
            iid = path[len("/api/launcher/icon/"):]
            iid = iid[:-4] if iid.endswith(".png") else iid
            return self._icon(iid)

        if path.startswith("/api/"):
            try:
                result = None
                for method, route, fn in ROUTES:
                    if self.command == method and path == route:
                        result = fn({"_method": self.command}, body, query)
                        break
                if result is None:
                    return self._send(404, "application/json; charset=utf-8",
                                      {"ok": False, "error": "not found"})
                payload, code = result
                if code >= 400:
                    logger.warning("%s %s -> %s", self.command, self.path, code)
                return self._send(code, "application/json; charset=utf-8", payload)
            except Exception as exc:
                logger.exception("api error: %s", path)
                return self._send(500, "application/json; charset=utf-8",
                                  {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)})

        if path == "/favicon.ico":
            return self._send(204, "image/x-icon", b"")

        target = _safe_join(APP_FRONTEND, parsed.path)
        if not target:
            return self._send(403, "application/json; charset=utf-8",
                              {"ok": False, "error": "forbidden"})
        if os.path.isdir(target):
            target = os.path.join(target, "index.html")
        if not os.path.isfile(target):
            return self._send(404, "application/json; charset=utf-8",
                              {"ok": False, "error": "not found"})
        with open(target, "rb") as fh:
            data = fh.read()
        ext = os.path.splitext(target)[1].lower()
        self._send(200, MIME.get(ext, "application/octet-stream"), data)

    do_GET = do_POST = _handle

    def log_message(self, fmt, *args):
        pass


def main():
    os.chdir(BASE)
    if not os.path.isfile(os.path.join(APP_FRONTEND, "index.html")):
        logger.warning("前端目录缺失: %s", APP_FRONTEND)
    try:
        cache = sc.scan(force=True)
        logger.info("首次扫描完成: %d 个程序, %d ms", len(cache["items"]),
                    cache.get("elapsed_ms", 0))
    except Exception as exc:
        logger.warning("首次扫描失败: %s", exc)

    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    logger.info("程序启动器服务启动: http://127.0.0.1:%d", PORT)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
