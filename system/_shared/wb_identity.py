# -*- coding: utf-8 -*-
"""子应用身份桥 —— 把工作台登录态暴露给子应用。

背景：工作台主进程（:58990）和子应用（:580xx）同 host 不同端口，浏览器发 Cookie
**不看端口**，所以子应用照样能收到 `wb_session`。于是子应用不必自己维护账号，
拿这条 Cookie 去问主进程「现在是谁」就够了。

用法（子应用 server.py，三行）：

    ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.path.insert(0, os.path.join(ROOT, "system", "_shared"))
    from wb_identity import register as register_identity
    register_identity(app)              # 挂 GET /identity

前端（同源，无需 CORS）：

    const { user } = await (await fetch('/identity')).json();
    // user = {id, username, role, last_login_at, totp_enabled} 或 null（未登录）

口径：
1. 先问主进程 `/api/auth/me`（唯一权威；1.5s 超时、绕系统代理）；
2. 主进程没起 / 超时，才回落到只读 `data/auth/auth.db`（sha256(token) 正查会话，不写库）；
3. 主进程明确回 401 = 会话已失效，直接判未登录，不做无谓兜底；
4. 同一 token 的结果缓存 `ttl` 秒（默认 30），切 tab 不重复打。

安全：只回传展示所需字段，绝不回传 token / pw_hash；本模块不写 auth.db。
"""
import os
import json
import time
import hashlib
import sqlite3
import threading
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
AUTH_DB = os.path.join(ROOT, "data", "auth", "auth.db")
WB_BASE = os.environ.get("WB_BASE_URL", "http://127.0.0.1:58990").rstrip("/")
SESSION_COOKIE = "wb_session"

# 127.0.0.1 必须绕系统代理：这台机器的代理带域名白名单，走代理会把本机请求打成 502
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_cache = {}                       # token 指纹 -> (时间戳, 用户dict|None, 来源)
_lock = threading.Lock()


def _from_api(token, timeout=1.5):
    """问主进程要身份。返回 (用户dict | None, 主进程是否应答)。"""
    req = urllib.request.Request(WB_BASE + "/api/auth/me",
                                 headers={"Cookie": SESSION_COOKIE + "=" + token})
    try:
        with _opener.open(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError:
        return None, True          # 401：会话无效，结论明确
    except Exception:              # noqa: BLE001 —— 连不上 / 超时 / 不是 JSON
        return None, False
    if not d.get("username"):      # 引导态：一个用户都没建
        return None, True
    return {"id": d.get("id"), "username": d["username"],
            "role": d.get("role") or "user",
            "last_login_at": d.get("last_login_at") or "",
            "totp_enabled": bool(d.get("totp_enabled"))}, True


def _from_db(token):
    """主进程没应答时的兜底：只读 auth.db（不写、不加锁、不影响主进程）。"""
    if not os.path.exists(AUTH_DB):
        return None
    conn = sqlite3.connect(AUTH_DB, timeout=3)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT u.id, u.username, u.role, u.enabled, u.last_login_at, s.expires_at"
            " FROM sessions s JOIN users u ON u.id = s.uid WHERE s.token_hash=?",
            (hashlib.sha256(token.encode("utf-8")).hexdigest(),)).fetchone()
    finally:
        conn.close()
    if not row or not row["enabled"] or row["expires_at"] < time.time():
        return None
    return {"id": row["id"], "username": row["username"], "role": row["role"],
            "last_login_at": row["last_login_at"] or "", "totp_enabled": False}


def current_identity(token, ttl=30):
    """token → (用户dict | None, 来源)。来源：workbench | auth.db | none。"""
    if not token:
        return None, "none"
    key = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
    now = time.time()
    with _lock:
        hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1], hit[2]

    user, answered, source = None, False, "none"
    try:
        user, answered = _from_api(token)
        source = "workbench" if answered else "none"
    except Exception:              # noqa: BLE001
        answered = False
    if not answered:
        try:
            user, source = _from_db(token), "auth.db"
        except Exception:          # noqa: BLE001 —— 兜底也失败就当作未登录
            user, source = None, "none"

    with _lock:
        _cache[key] = (now, user, source)
        if len(_cache) > 64:       # 兜底：别让缓存无限涨
            for k in [k for k, v in _cache.items() if now - v[0] > ttl * 10]:
                _cache.pop(k, None)
    return user, source


def register(app, path="/identity", ttl=30):
    """把 GET <path> 挂到给定 Flask app 上，返回该 Blueprint（便于测试）。

    Flask 在这里才 import：http.server 类应用不会装 Flask，模块本身仍要能加载。
    """
    from flask import Blueprint, jsonify, request

    bp = Blueprint("wb_identity_%d" % (id(app) % 100000), __name__)

    @bp.route(path, methods=["GET"])
    def identity():
        token = (request.cookies.get(SESSION_COOKIE) or "").strip()
        user, source = current_identity(token, ttl=ttl)
        return jsonify({"ok": True, "user": user, "source": source})

    app.register_blueprint(bp)
    return bp


# ---------------------------------------------------------------- 纯标准库 http.server
# 工作台里多数子应用是 http.server，不是 Flask。用法（do_GET 第一行）：
#     if wb_identity.serve(self): return
def serve(handler, path="/identity", ttl=30):
    """若本次请求是 <path>，就地写响应并返回 True；否则返回 False 什么都不做。"""
    if (handler.path or "").split("?")[0].rstrip("/") != path.rstrip("/"):
        return False
    cookie = ""
    try:
        from http.cookies import SimpleCookie
        raw = handler.headers.get("Cookie") or ""
        jar = SimpleCookie()
        jar.load(raw)
        if SESSION_COOKIE in jar:
            cookie = jar[SESSION_COOKIE].value
    except Exception:          # noqa: BLE001 —— Cookie 解析失败就当未登录
        cookie = ""
    user, source = current_identity(cookie, ttl=ttl)
    body = json.dumps({"ok": True, "user": user, "source": source},
                      ensure_ascii=False).encode("utf-8")
    try:
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(body)
    except Exception:          # noqa: BLE001 —— 客户端已断开
        pass
    return True
