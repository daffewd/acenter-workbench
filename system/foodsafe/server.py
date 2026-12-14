# -*- coding: utf-8 -*-
"""食品安全助手（foodsafe）· 独立服务入口 —— 纯标准库，零第三方依赖。

- 独立进程、独立端口（58030），前端 app/foodsafe/ 由本服务托管
- 数据 data/foodsafe/（SQLite WAL + 图片落盘 + 营养参考库 data_ref/）
- 三个能力：① 拉取食品安全新闻 ② 上传食品图识别 ③ 分析营养成分
- 统计/打分/换算全部在后端算，前端只渲染

运行: python server.py   （由工作台按 app/apps.json 拉起）
"""
import json
import logging
import os
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
APP_FRONTEND = os.path.join(ROOT, "app", "foodsafe")
PORT = int(os.environ.get("PORT", "58030"))

sys.path.insert(0, BASE)
import db            # noqa: E402
import llm           # noqa: E402
import news          # noqa: E402
import nutrition     # noqa: E402
import vision        # noqa: E402

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s",
                    datefmt="%Y-%m-%d %H:%M:%S")
logger = logging.getLogger("foodsafe")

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
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}

MAX_UPLOAD = 16 * 1024 * 1024


# ══════════════════════════════════════════════════════════════════════════════
# API
# ══════════════════════════════════════════════════════════════════════════════
def api_health(params, body, query):
    provider, model, err = llm.target("foodsafe_vision")
    t_provider, t_model, t_err = llm.target("foodsafe")
    meta = {}
    try:
        meta = nutrition.db_meta()
    except Exception as exc:
        meta = {"error": str(exc)}
    counts = db.counts()
    return {
        "ok": True, "app": "foodsafe", "port": PORT, "db": db.DB_PATH,
        "counts": counts,
        "vision": {"provider": provider, "model": model, "error": err},
        "text": {"provider": t_provider, "model": t_model, "error": t_err},
        "nutrition_db": meta,
    }, 200


def api_news(params, body, query):
    """拉取食品安全新闻。?q= 关键词 &refresh=1 强制刷新。"""
    keyword = (query.get("q") or "").strip()
    limit = int(query.get("limit") or 40)
    force = query.get("refresh") in ("1", "true", "yes")
    try:
        items, status, fetched_at = news.search(keyword, limit=limit, force=force)
    except Exception as exc:
        logger.exception("news fetch failed")
        return {"ok": False, "error": "新闻抓取失败：%s" % exc}, 502
    watch = db.watch_keywords()
    return {
        "ok": True,
        "items": items,
        "total": len(items),
        "keyword": keyword,
        "watch": watch,
        "sources": status,
        "fetched_at": fetched_at,
    }, 200


def api_news_watch_add(params, body, query):
    keyword = ((body or {}).get("keyword") or query.get("keyword") or "").strip()
    if not keyword:
        return {"ok": False, "error": "关键词不能为空"}, 400
    db.add_watch(keyword)
    return {"ok": True, "watchlist": db.list_watch()}, 200


def api_news_watch_list(params, body, query):
    return {"ok": True, "watchlist": db.list_watch()}, 200


def api_news_watch_del(params, body, query):
    watch_id = query.get("id")
    if not watch_id:
        return {"ok": False, "error": "缺少 id"}, 400
    ok = db.delete_watch(watch_id)
    return {"ok": ok, "watchlist": db.list_watch()}, (200 if ok else 404)


def api_analyze(params, body, query):
    """上传食品图 → 识别 → 算营养 → 落库。"""
    body = body or {}
    data_url = body.get("image") or ""
    hint = (body.get("hint") or "").strip()
    if not data_url:
        return {"ok": False, "error": "没有收到图片"}, 400
    if len(data_url) > MAX_UPLOAD:
        return {"ok": False, "error": "图片太大（超过 16MB）"}, 413

    try:
        normalized = llm.normalize_image(data_url)
    except llm.LlmError as exc:
        return {"ok": False, "error": str(exc)}, 400

    try:
        result, used, raw = vision.analyze(
            normalized, hint=hint,
            want_provider=(body.get("provider") or "").strip(),
            want_model=(body.get("model") or "").strip())
    except llm.LlmError as exc:
        logger.warning("vision failed: %s", exc)
        return {"ok": False, "error": str(exc),
                "hint": "视觉识别失败：检查设置 → 模型配置里「食品安全助手」的视觉模型渠道"}, 502
    except Exception as exc:
        logger.exception("vision error")
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}, 500

    if not result.get("is_food"):
        return {"ok": True, "is_food": False,
                "message": result.get("description") or "这张图里没认出食物",
                "dish_name": result.get("dish_name") or "",
                "confidence": result.get("confidence"),
                "model": {"provider": result.get("provider"), "model": result.get("model")},
                "elapsed_ms": result.get("elapsed_ms")}, 200

    try:
        analysis = nutrition.analyze_components(result.get("components") or [])
    except nutrition.NutritionError as exc:
        return {"ok": False, "error": str(exc)}, 500

    # 库里有正式条目时，用库里的过敏原/分类补齐模型给的不准字段
    for row in analysis["items"]:
        if row.get("source") == "db" and row.get("matched"):
            hit = nutrition.match(row["matched"])
            if hit:
                row["allergens"] = hit["allergens"] or row.get("allergens") or []
                row["category"] = hit["category"] or row.get("category") or ""

    image_file = db.save_image(normalized)
    record = {
        "created_at": db.now_iso(),
        "day": db.today(),
        "dish_name": result.get("dish_name") or "",
        "cuisine": result.get("cuisine") or "",
        "confidence": result.get("confidence"),
        "image_file": image_file,
        "totals": analysis["totals"],
        "items": analysis["items"],
        "risks": analysis["risks"],
        "advice": analysis["advice"],
        "allergens": analysis["allergens"],
        "dri": analysis["dri"],
        "completeness": analysis["completeness"],
        "provider": result.get("provider") or "",
        "model": result.get("model") or "",
        "elapsed_ms": result.get("elapsed_ms") or 0,
        "note": result.get("notes") or "",
    }
    try:
        scan_id = db.save_scan(record)
    except Exception as exc:
        logger.exception("save scan failed")
        scan_id = 0
    record["id"] = scan_id
    record["image_url"] = ("/api/image/%s" % image_file) if image_file else ""

    return {
        "ok": True,
        "is_food": True,
        "scan_id": scan_id,
        "dish": {
            "name": result.get("dish_name") or "",
            "cuisine": result.get("cuisine") or "",
            "confidence": result.get("confidence"),
            "description": result.get("description") or "",
            "notes": result.get("notes") or "",
        },
        "visible_issues": result.get("visible_issues") or [],
        "items": analysis["items"],
        "totals": analysis["totals"],
        "dri": analysis["dri"],
        "risks": analysis["risks"],
        "advice": analysis["advice"],
        "allergens": analysis["allergens"],
        "completeness": analysis["completeness"],
        "image_url": record["image_url"],
        "model": {"provider": result.get("provider"), "model": result.get("model")},
        "elapsed_ms": result.get("elapsed_ms"),
    }, 200


def api_nutrition(params, body, query):
    """按名称查营养成分。?q=名称 &grams=克数"""
    name = (query.get("q") or (body or {}).get("name") or "").strip()
    if not name:
        return {"ok": False, "error": "缺少查询词"}, 400
    grams = query.get("grams")
    try:
        grams = float(grams) if grams else 100.0
    except (TypeError, ValueError):
        grams = 100.0
    try:
        out = nutrition.lookup(name, grams=grams)
    except nutrition.NutritionError as exc:
        return {"ok": False, "error": str(exc)}, 500
    if not out.get("ok"):
        return {"ok": False, "error": out.get("error"), "matches": out.get("matches") or []}, 404
    out["query"] = name
    out["grams"] = grams
    return out, 200


def api_nutrition_search(params, body, query):
    q = (query.get("q") or "").strip()
    if not q:
        return {"ok": True, "matches": []}, 200
    hits = nutrition.search(q, limit=int(query.get("limit") or 15))
    return {"ok": True,
            "matches": [{"score": h["score"], "name": h["food"]["name"],
                         "category": h["food"]["category"],
                         "per100": h["food"]["per100"]} for h in hits]}, 200


def api_history(params, body, query):
    limit = int(query.get("limit") or 50)
    offset = int(query.get("offset") or 0)
    day = (query.get("day") or "").strip() or None
    items = db.list_scans(limit=limit, offset=offset, day=day)
    return {"ok": True, "items": items, "total": len(items)}, 200


def api_scan_detail(params, body, query):
    scan_id = query.get("id")
    if not scan_id:
        return {"ok": False, "error": "缺少 id"}, 400
    item = db.get_scan(scan_id)
    if item is None:
        return {"ok": False, "error": "记录不存在"}, 404
    return {"ok": True, "item": item}, 200


def api_scan_delete(params, body, query):
    scan_id = query.get("id")
    if not scan_id:
        return {"ok": False, "error": "缺少 id"}, 400
    ok = db.delete_scan(scan_id)
    return {"ok": ok}, (200 if ok else 404)


def api_stats(params, body, query):
    """每日摄入统计：按日聚合扫描记录，对照 DRIs。"""
    days = int(query.get("days") or 30)
    records = db.scan_totals(limit=1000, days=None)
    summary = nutrition.daily_summary(records)
    return {"ok": True, **summary, "dri": nutrition.load_dri()}, 200


def api_dri(params, body, query):
    try:
        return {"ok": True, "dri": nutrition.load_dri()}, 200
    except nutrition.NutritionError as exc:
        return {"ok": False, "error": str(exc)}, 500


def api_summary(params, body, query):
    """桌面卡片用的概览：今日摄入 + 近期风险 + 最新资讯。"""
    day = db.today()
    today_rows = db.list_scans(limit=200, day=day)
    totals = {k: 0.0 for k in nutrition.NUTRIENTS}
    for row in today_rows:
        vals = row.get("totals") or {}
        for key in nutrition.NUTRIENTS:
            val = vals.get(key)
            if isinstance(val, (int, float)):
                totals[key] += val
    totals = {k: (round(v, 1) if v else 0) for k, v in totals.items()}
    try:
        dri = nutrition.load_dri()
        pct = nutrition.dri_percent(totals, dri)
    except nutrition.NutritionError:
        dri, pct = {}, {}

    recent = db.list_scans(limit=8)
    high_risk = 0
    for row in recent:
        for risk in row.get("risks") or []:
            if risk.get("level") == "high":
                high_risk += 1
                break

    news_latest = ""
    try:
        items, _, _ = news.collect(watch=db.watch_keywords())
        news_latest = items[0]["title"] if items else ""
    except Exception:
        pass

    return {
        "ok": True,
        "today": {"day": day, "scans": len(today_rows), "totals": totals},
        "dri_pct": pct,
        "high_risk_recent": high_risk,
        "recent": [{"id": r.get("id"), "dish_name": r.get("dish_name"),
                    "created_at": r.get("created_at"),
                    "kcal": (r.get("totals") or {}).get("kcal"),
                    "sodium_mg": (r.get("totals") or {}).get("sodium_mg"),
                    "risk": "high" if any(x.get("level") == "high" for x in (r.get("risks") or []))
                            else ("mid" if any(x.get("level") == "mid" for x in (r.get("risks") or []))
                                  else "ok")}
                   for r in recent],
        "news_latest": news_latest,
        "counts": db.counts(),
    }, 200


ROUTES = [
    ("GET", "/api/health", api_health),
    ("GET", "/api/summary", api_summary),
    ("GET", "/api/news", api_news),
    ("POST", "/api/news/watch", api_news_watch_add),
    ("GET", "/api/news/watchlist", api_news_watch_list),
    ("GET", "/api/news/watch/delete", api_news_watch_del),
    ("POST", "/api/analyze", api_analyze),
    ("GET", "/api/nutrition", api_nutrition),
    ("GET", "/api/nutrition/search", api_nutrition_search),
    ("GET", "/api/history", api_history),
    ("GET", "/api/scan/detail", api_scan_detail),
    ("GET", "/api/scan/delete", api_scan_delete),
    ("GET", "/api/stats", api_stats),
    ("GET", "/api/dri", api_dri),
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
    server_version = "FoodSafe/1.0"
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
                self.send_header("Cache-Control",
                                 "no-store, no-cache, must-revalidate, max-age=0")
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
            if path.startswith("/api/image/"):
                return self._send_image(path[len("/api/image/"):])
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
            logger.info("%s %s -> %s", self.command, path, code)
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
                              "<meta charset=utf-8><h3>404 · 食品安全助手</h3>")
        with open(target, "rb") as fh:
            data = fh.read()
        ext = os.path.splitext(target)[1].lower()
        self._send(200, MIME.get(ext, "application/octet-stream"), data)

    def _send_image(self, name):
        path = db.image_path(name)
        if not path:
            return self._send(404, "application/json; charset=utf-8",
                              {"ok": False, "error": "图片不存在"})
        with open(path, "rb") as fh:
            data = fh.read()
        self._send(200, "image/jpeg", data, cache="public, max-age=604800")

    do_GET = do_POST = do_PATCH = do_DELETE = _handle

    def log_message(self, fmt, *args):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False      # Windows 下不设会被悄悄劫持已占端口


def main():
    os.chdir(BASE)
    db.init()
    try:
        nutrition.load_db()
    except nutrition.NutritionError as exc:
        logger.warning("营养成分库未就绪：%s", exc)
    if not os.path.isfile(os.path.join(APP_FRONTEND, "index.html")):
        logger.warning("前端目录缺失: %s", APP_FRONTEND)
    srv = Server(("127.0.0.1", PORT), Handler)
    logger.info("食品安全助手启动: http://127.0.0.1:%d  (db: %s)", PORT, db.DB_PATH)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
