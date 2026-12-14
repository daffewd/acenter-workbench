# 小红书快速抓取：封装 media/Spider_XHS 的搜索 / 笔记详情 / 用户笔记 / 扫码登录
# 模块按 server.py 的 _load_server_module 机制加载，可使用全局的 app / request / jsonify
import base64
import io
import os
import re
import sys
import threading
import time
import traceback

# ⚠️ 不能用 __file__ 算路径：本模块被 server.py 以 exec(code, globals()) 加载，
# __file__ 指向的是 server.py，../.. 会算到 gongzuotai/system 而不是 system/media，
# 结果 XHS_SPIDER_DIR 指向不存在的 system/Spider_XHS —— 2026-08-30 从 personal/media
# 迁进工作台后这个 bug 一直存在（迁移前 ../.. 恰好是对的），表现为「未配置 Cookie」。
# 统一用 server.py 注入的 BASE_DIR（= backend 目录）。
_XHS_BACKEND_DIR = os.path.abspath(globals().get("BASE_DIR") or os.path.dirname(os.path.abspath(__file__)))
XHS_SPIDER_DIR = os.path.abspath(os.path.join(_XHS_BACKEND_DIR, "..", "Spider_XHS"))
XHS_ENV_PATH = os.path.join(XHS_SPIDER_DIR, ".env")

_xhs_lock = threading.Lock()
_xhs_cache = {"spider": None, "cookie_mtime": None, "error": ""}

# 扫码登录状态（内存态，一次只有一个登录会话）
_xhs_login = {
    "state": "idle",  # idle | waiting | scanned | success | expired | failed
    "msg": "",
    "qr_png_b64": "",
    "started_at": 0,
    "session": None,  # {"login": XHSLoginApi, "cookies": dict, "qr": dict}
}
_xhs_login_lock = threading.Lock()


def _xhs_import_error(e):
    return "Spider_XHS 依赖不可用（%s），请在服务端 Python 安装 curl_cffi/PyExecJS/qrcode 后重启服务" % e


def _read_xhs_cookie():
    if not os.path.exists(XHS_ENV_PATH):
        return ""
    try:
        text = open(XHS_ENV_PATH, encoding="utf-8").read()
    except OSError:
        return ""
    m = re.search(r"COOKIES\s*=\s*['\"](.*?)['\"]", text, re.S)
    return m.group(1).strip() if m else ""


def _write_xhs_cookie(cookie_str):
    with open(XHS_ENV_PATH, "w", encoding="utf-8") as f:
        f.write("COOKIES='%s'\n" % cookie_str)
    _xhs_invalidate_cache()


def _xhs_invalidate_cache():
    with _xhs_lock:
        _xhs_cache.update({"spider": None, "cookie_mtime": None, "error": ""})


def _get_xhs_spider():
    """返回 (Data_Spider, err)；按 .env mtime 缓存，文件变化自动重建。"""
    cookie = _read_xhs_cookie()
    if not cookie:
        return None, "尚未登录小红书，请先扫码登录"
    mtime = os.path.getmtime(XHS_ENV_PATH)
    with _xhs_lock:
        if _xhs_cache["spider"] is not None and _xhs_cache["cookie_mtime"] == mtime:
            return _xhs_cache["spider"], None
    if XHS_SPIDER_DIR not in sys.path:
        sys.path.insert(0, XHS_SPIDER_DIR)
    try:
        from xhs_utils.xhs_pc.auth import XHSPcAuth
        from spider.spider import Data_Spider
    except Exception as e:
        err = _xhs_import_error(e)
        with _xhs_lock:
            _xhs_cache["error"] = err
        return None, err
    try:
        auth = XHSPcAuth.from_cookie(cookie)
        spider = Data_Spider(auth)
    except Exception as e:
        return None, "Cookie 已失效（%s），请重新扫码登录" % e
    with _xhs_lock:
        _xhs_cache.update({"spider": spider, "cookie_mtime": mtime, "error": ""})
    return _xhs_cache["spider"], None


def _xhs_simple_note(item):
    """搜索结果 / 用户笔记的轻量字段。"""
    card = item.get("note_card") or {}
    user = card.get("user") or {}
    interact = card.get("interact_info") or {}
    note_id = item.get("id") or card.get("note_id") or ""
    xsec_token = item.get("xsec_token") or card.get("xsec_token") or ""
    return {
        "note_id": note_id,
        "title": card.get("display_title") or card.get("title") or "无标题",
        "author": user.get("nickname") or "",
        "author_id": user.get("user_id") or "",
        "liked_count": str(interact.get("liked_count") or ""),
        "note_type": "视频" if card.get("type") == "video" else "图文",
        "cover": (card.get("cover") or {}).get("url_default", "") or (card.get("cover") or {}).get("url", ""),
        "url": f"https://www.xiaohongshu.com/explore/{note_id}?xsec_token={xsec_token}" if note_id else "",
    }


@app.route("/api/xhs/spider/status", methods=["GET"])
def xhs_spider_status():
    cookie = _read_xhs_cookie()
    if not cookie:
        return jsonify({"ok": True, "cookie_configured": False, "nickname": "", "msg": "未配置 Cookie"})
    spider, err = _get_xhs_spider()
    if err:
        return jsonify({"ok": True, "cookie_configured": True, "nickname": "", "valid": False, "msg": err})
    nickname = ""
    try:
        ok, msg, res = spider.xhs_apis.get_user_me()
        if ok and res:
            data = res.get("data") or {}
            nickname = data.get("nickname") or (data.get("user_info") or {}).get("nickname") or ""
        valid = bool(ok)
        info = "Cookie 有效" if ok else "Cookie 校验失败: %s" % msg
    except Exception as e:
        valid = False
        info = "Cookie 校验失败: %s" % e
    return jsonify({"ok": True, "cookie_configured": True, "valid": valid, "nickname": nickname, "msg": info})


@app.route("/api/xhs/spider/search", methods=["POST"])
def xhs_spider_search():
    data = request.get_json(force=True, silent=True) or {}
    query = (data.get("query") or "").strip()
    limit = min(max(int(data.get("limit") or 10), 1), 50)
    sort_type = int(data.get("sort") or 0)
    note_type = int(data.get("note_type") or 0)
    note_time = int(data.get("note_time") or 0)
    if not query:
        return jsonify({"ok": False, "msg": "请输入搜索关键词"}), 400
    spider, err = _get_xhs_spider()
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    try:
        ok, msg, items = spider.xhs_apis.search_some_note(
            query, limit,
            sort_type_choice=sort_type,
            note_type=note_type,
            note_time=note_time,
        )
        if not ok:
            return jsonify({"ok": False, "msg": "搜索失败: %s" % msg}), 400
        notes = [_xhs_simple_note(it) for it in (items or []) if (it.get("model_type") or "note") == "note"]
        return jsonify({"ok": True, "query": query, "total": len(notes), "notes": notes})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"ok": False, "msg": "搜索异常: %s" % e}), 500


@app.route("/api/xhs/spider/note", methods=["POST"])
def xhs_spider_note():
    data = request.get_json(force=True, silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"ok": False, "msg": "请输入笔记链接"}), 400
    spider, err = _get_xhs_spider()
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    try:
        ok, msg, note = spider.spider_note(url)
        if not ok or not note:
            return jsonify({"ok": False, "msg": "获取笔记失败: %s" % msg}), 400
        result = {
            "note_id": note.get("note_id"),
            "title": note.get("title"),
            "desc": note.get("desc"),
            "type": note.get("note_type"),
            "nickname": note.get("nickname"),
            "avatar": note.get("avatar"),
            "home_url": note.get("home_url"),
            "liked_count": note.get("liked_count"),
            "collected_count": note.get("collected_count"),
            "comment_count": note.get("comment_count"),
            "share_count": note.get("share_count"),
            "ip_location": note.get("ip_location"),
            "upload_time": note.get("upload_time"),
            "tags": note.get("tags") or [],
            "images": note.get("image_list") or [],
            "video": note.get("video_addr") or "",
            "url": url,
        }
        return jsonify({"ok": True, "note": result})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"ok": False, "msg": "获取笔记异常: %s" % e}), 500


@app.route("/api/xhs/spider/user_notes", methods=["POST"])
def xhs_spider_user_notes():
    data = request.get_json(force=True, silent=True) or {}
    url = (data.get("url") or "").strip()
    limit = min(max(int(data.get("limit") or 10), 1), 90)
    if not url:
        return jsonify({"ok": False, "msg": "请输入用户主页链接"}), 400
    spider, err = _get_xhs_spider()
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    try:
        ok, msg, notes = spider.xhs_apis.get_user_all_notes(url)
        if not ok:
            return jsonify({"ok": False, "msg": "获取用户笔记失败: %s" % msg}), 400
        result = [_xhs_simple_note({"note_card": it, "id": it.get("note_id"), "xsec_token": it.get("xsec_token")})
                  for it in (notes or [])][:limit]
        return jsonify({"ok": True, "total": len(notes or []), "notes": result})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"ok": False, "msg": "获取用户笔记异常: %s" % e}), 500


def _xhs_qr_login_worker(session):
    login = session["login"]
    cookies = session["cookies"]
    qr = session["qr"]
    deadline = time.time() + 280
    errs = 0
    while time.time() < deadline:
        time.sleep(4)
        try:
            ok, msg, new_cookies = login.check_qrcode_status(qr["qr_id"], qr["code"], cookies)
            errs = 0
        except Exception as e:
            # ⚠️ 单次网络抖动/超时**不能**把整张二维码判死。实测 XHS 的状态轮询会偶发
            # `curl: (28) Operation timed out after 15008ms`（SDK 的 REQUEST_TIMEOUT=15s），
            # 一次就 abort 会让「刚把二维码推到手机就被告知登录失败」。连续 3 次才认输。
            errs += 1
            if errs >= 3:
                with _xhs_login_lock:
                    if _xhs_login["session"] is session:
                        _xhs_login.update({"state": "failed",
                                           "msg": "登录轮询连续 %d 次异常: %s" % (errs, e)})
                return
            with _xhs_login_lock:
                if _xhs_login["session"] is session:
                    _xhs_login.update({"msg": "网络抖动，重试中（%d/3）…" % errs})
            continue
        with _xhs_login_lock:
            if _xhs_login["session"] is not session:
                return  # 已被新会话取代
            if ok:
                _xhs_login.update({"state": "success", "msg": "登录成功"})
                session["final_cookies"] = new_cookies
        if ok:
            try:
                cookie_str = login.cookies_to_str(session["final_cookies"])
                _write_xhs_cookie(cookie_str)
            except Exception as e:
                with _xhs_login_lock:
                    _xhs_login.update({"state": "failed", "msg": "Cookie 保存失败: %s" % e})
            return
        if msg == "请确认登录":
            with _xhs_login_lock:
                if _xhs_login["session"] is session:
                    _xhs_login.update({"state": "scanned", "msg": "已扫码，请在手机上确认登录"})
        elif msg == "二维码已过期":
            with _xhs_login_lock:
                if _xhs_login["session"] is session:
                    _xhs_login.update({"state": "expired", "msg": "二维码已过期，请重新生成"})
            return
    with _xhs_login_lock:
        if _xhs_login["session"] is session:
            _xhs_login.update({"state": "expired", "msg": "等待扫码超时，请重新生成"})


def _xhs_login_begin():
    """生成一张新的登录二维码并启动轮询线程。返回 (ok, err, png_b64)。

    抽成独立函数是为了让**别的模块也能发起扫码登录**（xhs_fav 的「登录过期 →
    把二维码推到飞书」就复用它），不必再走一次 HTTP 路由。
    """
    if XHS_SPIDER_DIR not in sys.path:
        sys.path.insert(0, XHS_SPIDER_DIR)
    try:
        from apis.xhs_pc_login_apis import XHSLoginApi
        import qrcode as qrcode_lib
    except Exception as e:
        return False, _xhs_import_error(e), ""
    try:
        login = XHSLoginApi()
        cookies = login.generate_init_cookies()
        ok, msg, qr = login.generate_qrcode(cookies)
        if not ok or not qr:
            return False, "生成二维码失败: %s" % msg, ""
        img = qrcode_lib.make(qr["qr_url"])
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        png_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception as e:
        traceback.print_exc()
        return False, "生成二维码异常: %s" % e, ""
    session = {"login": login, "cookies": cookies, "qr": qr}
    with _xhs_login_lock:
        _xhs_login.update({
            "state": "waiting",
            "msg": "请使用小红书 APP 扫码",
            "qr_png_b64": png_b64,
            "started_at": time.time(),
            "session": session,
        })
    threading.Thread(target=_xhs_qr_login_worker, args=(session,), daemon=True).start()
    return True, "", png_b64


def _xhs_login_snapshot():
    """当前扫码登录会话的状态快照（供其它模块观察）。"""
    with _xhs_login_lock:
        return {k: _xhs_login.get(k) for k in ("state", "msg", "qr_png_b64", "started_at")}


@app.route("/api/xhs/spider/login/start", methods=["POST"])
def xhs_spider_login_start():
    ok, err, png_b64 = _xhs_login_begin()
    if not ok:
        return jsonify({"ok": False, "msg": err}), 500
    return jsonify({"ok": True, "qr_png_b64": png_b64, "msg": "二维码已生成，请扫码"})


@app.route("/api/xhs/spider/login/status", methods=["GET"])
def xhs_spider_login_status():
    with _xhs_login_lock:
        payload = {k: _xhs_login.get(k) for k in ("state", "msg", "qr_png_b64")}
    return jsonify({"ok": True, **payload})
