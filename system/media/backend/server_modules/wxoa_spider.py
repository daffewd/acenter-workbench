# 微信公众号快速抓取：封装 media/WechatOAApis（基于公众号后台 token+cookie 的官方 API）
# 通过 公众号名称 -> fakeid -> 全量文章列表 -> 文章详情 的链路快速抓取公众号内容。
# 模块按 server.py 的 _load_server_module 机制加载，可使用全局的 app / request / jsonify
import os
import re
import sys
import json
import threading
import traceback

# ⚠️ 同 xhs_spider.py：不能用 __file__ 算路径（exec 进共享 globals，__file__ 是 server.py 的），
# 否则 ../.. 会算到 gongzuotai/system 而不是 system/media。统一用 server.py 注入的 BASE_DIR。
_WXOA_BACKEND_DIR = os.path.abspath(globals().get("BASE_DIR") or os.path.dirname(os.path.abspath(__file__)))
WXOA_DIR = os.path.abspath(os.path.join(_WXOA_BACKEND_DIR, "..", "WechatOAApis"))
WXOA_ENV_PATH = os.path.join(WXOA_DIR, ".env")

_wxoa_lock = threading.Lock()
_wxoa_cache = {"api": None, "mtime": None, "error": ""}


def _wxoa_env_path():
    # 优先用 WechatOAApis 目录内的 .env；方便与上游仓库配置一致
    return WXOA_ENV_PATH


def _read_wxoa_cred():
    """从 .env 读取 TOKEN / COOKIE，返回 (token, cookie)。"""
    path = _wxoa_env_path()
    token, cookie = "", ""
    if os.path.exists(path):
        try:
            text = open(path, encoding="utf-8").read()
        except OSError:
            return "", ""
        m = re.search(r"WXOA_TOKEN\s*=\s*['\"]?(.*?)['\"]?\s*$", text, re.M)
        if m:
            token = m.group(1).strip()
        m = re.search(r"WXOA_COOKIE\s*=\s*['\"]?(.*?)['\"]?\s*$", text, re.M | re.S)
        if m:
            cookie = m.group(1).strip()
    return token, cookie


def _write_wxoa_cred(token, cookie):
    path = _wxoa_env_path()
    with open(path, "w", encoding="utf-8") as f:
        f.write("# 微信公众号后台凭证（mp.weixin.qq.com）\n")
        f.write("WXOA_TOKEN='%s'\n" % (token or "").strip())
        f.write("WXOA_COOKIE='%s'\n" % (cookie or "").strip().replace("'", ""))
    with _wxoa_lock:
        _wxoa_cache.update({"api": None, "mtime": None, "error": ""})


def _get_wxoa_api():
    """返回 (WX_Apis, token, cookie, err)。按 .env mtime 缓存实例。"""
    token, cookie = _read_wxoa_cred()
    if not token or not cookie:
        return None, "", "", "尚未配置微信公众号后台 TOKEN / COOKIE（请在弹窗中填写并保存）"
    mtime = os.path.getmtime(_wxoa_env_path()) if os.path.exists(_wxoa_env_path()) else 0
    with _wxoa_lock:
        if _wxoa_cache["api"] is not None and _wxoa_cache["mtime"] == mtime:
            return _wxoa_cache["api"], token, cookie, None
    if WXOA_DIR not in sys.path:
        sys.path.insert(0, WXOA_DIR)
    try:
        from apis.wx_apis import WX_Apis
    except Exception as e:
        err = "WechatOAApis 依赖不可用（%s），请确认已安装 requests/beautifulsoup4/lxml" % e
        with _wxoa_lock:
            _wxoa_cache["error"] = err
        return None, token, cookie, err
    api = WX_Apis()
    with _wxoa_lock:
        _wxoa_cache.update({"api": api, "mtime": mtime, "error": ""})
    return api, token, cookie, None


def _fetch_works(api, fakeid, token, cookie, limit, max_retry=3):
    """获取公众号文章列表。返回 (ok, msg, items)。

    说明：微信后台 appmsgpublish 对“非当前登录账号”的 fakeid 会返回 freq control 风控，
    这是账号级限制而非临时限频，等待/重试无效，直接返回明确提示。
    传空 fakeid 表示抓当前登录账号自己的公众号（已验证可用）。
    """
    begin = 0
    items = []
    attempt = 0
    while True:
        ok, msg, res = api.get_shop_works(str(begin), fakeid, token, cookie)
        if not ok:
            if "freq control" in msg:
                return False, ("freq control（微信账号级风控：无法批量拉取非当前登录账号的文章列表，等待无效）。"
                               "可改用「按文章链接抓详情」逐篇获取（需先拿到文章 URL）"), items
            if attempt < max_retry:
                attempt += 1
                time.sleep(min(2 ** attempt, 8))
                continue
            return False, msg, items
        if not res:
            return True, "成功", items
        publish_list = res.get("publish_list") or []
        total = res.get("total_count") or 0
        for w in publish_list:
            it = _parse_article_item(w)
            if it:
                items.append(it)
            if len(items) >= limit:
                return True, "成功", items
        begin += 5
        if begin > total:
            break
        time.sleep(1)  # 每页间隔，降低频率
    return True, "成功", items


def _parse_article_item(publish_item):
    """从 get_shop_all_works 的 publish_list 单项中解析文章基础信息。"""
    try:
        publish_info = publish_item.get("publish_info") or "{}"
        if isinstance(publish_info, str):
            info = json.loads(publish_info)
        else:
            info = publish_info
        appmsgex = info.get("appmsgex") or []
        if not appmsgex:
            return None
        art = appmsgex[0]
        return {
            "title": art.get("title", "") or "",
            "url": art.get("link", "") or "",
            "digest": art.get("digest", "") or "",
            "cover": art.get("cover_url", "") or "",
            "author": art.get("author", "") or "",
            "create_time": art.get("create_time", "") or "",
            "fakeid": art.get("fakeid", "") or "",
        }
    except Exception:
        return None


@app.route("/api/wxoa/status", methods=["GET"])
def wxoa_status():
    token, cookie = _read_wxoa_cred()
    configured = bool(token and cookie)
    if not configured:
        return jsonify({"ok": True, "configured": False, "msg": "未配置 TOKEN / COOKIE", "token_mask": ""})
    mask = (token[:4] + "****" + token[-4:]) if len(token) > 8 else "****"
    # 轻量校验：搜索一个固定名称验证 token/cookie 是否有效
    api, tk, ck, err = _get_wxoa_api()
    valid = False
    info = "凭证已配置，未校验"
    if api:
        try:
            ok, msg, _ = api.get_fakeid("微信", tk, ck)
            valid = bool(ok)
            info = "凭证有效" if ok else ("凭证无效: %s" % msg)
        except Exception as e:
            info = "校验失败: %s" % e
    return jsonify({"ok": True, "configured": True, "valid": valid, "msg": info, "token_mask": mask})


@app.route("/api/wxoa/save_cred", methods=["POST"])
def wxoa_save_cred():
    data = request.get_json(force=True, silent=True) or {}
    token = (data.get("token") or "").strip()
    cookie = (data.get("cookie") or "").strip()
    if not token or not cookie:
        return jsonify({"ok": False, "msg": "TOKEN 与 COOKIE 均不能为空"}), 400
    _write_wxoa_cred(token, cookie)
    return jsonify({"ok": True, "msg": "凭证已保存（写入 WechatOAApis/.env）"})


@app.route("/api/wxoa/search", methods=["POST"])
def wxoa_search():
    data = request.get_json(force=True, silent=True) or {}
    query = (data.get("query") or "").strip()
    if not query:
        return jsonify({"ok": False, "msg": "请输入公众号名称"}), 400
    api, token, cookie, err = _get_wxoa_api()
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    try:
        ok, msg, res = api.get_fakeid(query, token, cookie)
        if not ok:
            return jsonify({"ok": False, "msg": "搜索失败: %s" % msg}), 400
        accounts = []
        for a in (res.get("list") or []):
            accounts.append({
                "fakeid": a.get("fakeid", ""),
                "nickname": a.get("nickname", ""),
                "alias": a.get("alias", ""),
                "round_head_img": a.get("round_head_img", ""),
                "signature": a.get("signature", ""),
            })
        return jsonify({"ok": True, "query": query, "total": len(accounts), "accounts": accounts})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"ok": False, "msg": "搜索异常: %s" % e}), 500


@app.route("/api/wxoa/articles", methods=["POST"])
def wxoa_articles():
    data = request.get_json(force=True, silent=True) or {}
    fakeid = (data.get("fakeid") or "").strip()
    nickname = (data.get("nickname") or "").strip()
    limit = min(max(int(data.get("limit") or 10), 1), 200)
    if not fakeid:
        # 空 fakeid 表示抓取当前登录账号自己的公众号
        fakeid = ""
    api, token, cookie, err = _get_wxoa_api()
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    try:
        ok, msg, items = _fetch_works(api, fakeid, token, cookie, limit)
        if not ok:
            return jsonify({"ok": False, "msg": "获取文章失败: %s" % msg}), 400
        for it in items:
            it["account"] = nickname
        return jsonify({"ok": True, "fakeid": fakeid, "total": len(items), "articles": items})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"ok": False, "msg": "获取文章异常: %s" % e}), 500


@app.route("/api/wxoa/detail", methods=["POST"])
def wxoa_detail():
    data = request.get_json(force=True, silent=True) or {}
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"ok": False, "msg": "请输入文章链接"}), 400
    if WXOA_DIR not in sys.path:
        sys.path.insert(0, WXOA_DIR)
    try:
        from apis.wx_apis import WX_Apis
    except Exception as e:
        return jsonify({"ok": False, "msg": "WechatOAApis 依赖不可用: %s" % e}), 500
    try:
        api = WX_Apis()
        # 不带 cookie 直连文章页常命中微信「环境异常」验证页，携带后台 cookie 可稳定获取正文（2026-08 验证）
        _, cookie = _read_wxoa_cred()
        ok, msg, res = api.get_work_detail(url, cookies_str=cookie or None)
        if not ok or not res:
            return jsonify({"ok": False, "msg": "抓取详情失败: %s" % msg}), 400
        return jsonify({"ok": True, "detail": res})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"ok": False, "msg": "抓取详情异常: %s" % e}), 500


@app.route("/api/wxoa/quick_grab", methods=["POST"])
def wxoa_quick_grab():
    """一键抓取：输入公众号名称，自动搜索 -> 取第一个 -> 拉文章列表 ->（可选）抓首篇详情。
    若 self_only=true 则直接抓取当前登录账号自己的公众号（用空 fakeid，绕开微信对他人号的风控）。
    """
    data = request.get_json(force=True, silent=True) or {}
    query = (data.get("query") or "").strip()
    limit = min(max(int(data.get("limit") or 10), 1), 200)
    with_detail = bool(data.get("with_detail"))
    self_only = bool(data.get("self_only"))
    api, token, cookie, err = _get_wxoa_api()
    if err:
        return jsonify({"ok": False, "msg": err}), 400
    try:
        if self_only:
            ok2, msg2, items = _fetch_works(api, "", token, cookie, limit)
            if not ok2:
                return jsonify({"ok": False, "msg": "获取文章失败: %s" % msg2}), 400
            for it in items:
                it["account"] = query or "我的公众号"
            detail = None
            if with_detail and items:
                try:
                    dok, _, dres = api.get_work_detail(items[0]["url"], cookies_str=cookie or None)
                    detail = dres if dok and isinstance(dres, dict) else None
                except Exception:
                    detail = None
            return jsonify({
                "ok": True,
                "query": query,
                "account": {"fakeid": "", "nickname": query or "我的公众号", "signature": "当前登录账号"},
                "total": len(items),
                "articles": items,
                "detail": detail,
            })
        if not query:
            return jsonify({"ok": False, "msg": "请输入公众号名称"}), 400
        ok, msg, res = api.get_fakeid(query, token, cookie)
        if not ok:
            return jsonify({"ok": False, "msg": "搜索公众号失败: %s" % msg}), 400
        accounts = res.get("list") or []
        if not accounts:
            return jsonify({"ok": False, "msg": "未找到该名称的公众号"}), 404
        acc = accounts[0]
        fakeid = acc.get("fakeid", "")
        nickname = acc.get("nickname", "")
        ok2, msg2, items = _fetch_works(api, fakeid, token, cookie, limit)
        if not ok2:
            return jsonify({"ok": False, "msg": "获取文章失败: %s" % msg2}), 400
        for it in items:
            it["account"] = nickname
        detail = None
        if with_detail and items:
            try:
                dok, _, dres = api.get_work_detail(items[0]["url"], cookies_str=cookie or None)
                detail = dres if dok and isinstance(dres, dict) else None
            except Exception:
                detail = None
        return jsonify({
            "ok": True,
            "query": query,
            "account": {"fakeid": fakeid, "nickname": nickname, "signature": acc.get("signature", "")},
            "total": len(items),
            "articles": items,
            "detail": detail,
        })
    except Exception as e:
        traceback.print_exc()
        return jsonify({"ok": False, "msg": "抓取异常: %s" % e}), 500


# ── 扫码登录：复用项目 Chrome 调试端口，打开公众号后台扫码页 ──────────
WXOA_LOGIN_URL = "https://mp.weixin.qq.com/"


def _find_login_page():
    """在已打开的页面中定位公众号后台标签页（登录页或已登录后台）。"""
    try:
        pages = get_chrome_pages()
    except Exception:
        pages = []
    pages = [p for p in pages if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
    wx_pages = [p for p in pages if "mp.weixin.qq.com" in p.get("url", "")]
    return wx_pages[0] if wx_pages else None


def _extract_qrcode(page):
    """从公众号登录页提取二维码，优先取 <img> 的 dataURL，否则整页截图。"""
    ws = page.get("webSocketDebuggerUrl")
    try:
        # 优先：登录二维码通常是带 qrcode 关键字的 <img>，其 src 为 base64 或外链
        res = send_chrome_command(ws, "Runtime.evaluate", {
            "expression": """
            (() => {
              const imgs = Array.from(document.querySelectorAll('img'));
              const q = imgs.find(i => /qrcode|qr|scan|login/i.test(i.src + ' ' + (i.alt||'')));
              const target = q || imgs[0];
              return target ? (target.src || '') : '';
            })()
            """,
            "returnByValue": True,
        }, timeout=15)
        src = res.get("result", {}).get("result", {}).get("value") or ""
        if src and src.startswith("data:image"):
            return src
        if src and src.startswith("http"):
            # 外链二维码：转为截图，避免跨域取像素
            pass
    except Exception:
        pass
    # 兜底：整页截图
    try:
        shot = send_chrome_command(ws, "Page.captureScreenshot",
                                   {"format": "png", "captureBeyondViewport": False}, timeout=20)
        data = shot.get("result", {}).get("data", "")
        if data:
            return "data:image/png;base64," + data
    except Exception:
        pass
    return ""


def _is_logged_in(page):
    """判断公众号后台是否已登录（URL 含 token）。"""
    url = page.get("url", "") if page else ""
    if "token=" in url:
        return True
    try:
        state = _probe_weixin_page(page)
        return bool(state.get("needsLogin") is False and (
            state.get("hasContentManageEntry") or state.get("hasDraftEntry")
            or state.get("hasCreateEntry") or state.get("hasArticleEntry")))
    except Exception:
        return False


def _harvest_cred(page):
    """登录后从页面提取 token 与完整 Cookie，写入 .env。"""
    ws = page.get("webSocketDebuggerUrl")
    token = _weixin_token_from_url(page.get("url", ""))
    if not token:
        try:
            state = _probe_weixin_page(page)
            token = _weixin_token_from_url(state.get("url", ""))
        except Exception:
            token = ""
    # HttpOnly cookie 无法用 document.cookie 读取，改用 CDP Network.getCookies
    # 注意：Network.enable 与 getCookies 必须在同一 WebSocket 连接内顺序执行
    cookie = ""
    try:
        import websocket as _ws_mod
        sock = _ws_mod.create_connection(ws, timeout=15)
        try:
            sock.send(json.dumps({"id": 1, "method": "Network.enable", "params": {}}))
            # 跳过 enable 的响应（id=1），再发 getCookies（id=2）
            sock.send(json.dumps({"id": 2, "method": "Network.getCookies",
                                  "params": {"urls": ["https://mp.weixin.qq.com/"]}}))
            resp = None
            while True:
                msg = json.loads(sock.recv())
                if msg.get("id") == 2:
                    resp = msg
                    break
                if msg.get("id") == 1 and "error" in msg:
                    break
            cookies = (resp or {}).get("result", {}).get("cookies", []) or []
            if not cookies:
                sock.send(json.dumps({"id": 3, "method": "Network.getAllCookies", "params": {}}))
                while True:
                    msg = json.loads(sock.recv())
                    if msg.get("id") == 3:
                        cookies = msg.get("result", {}).get("cookies", []) or []
                        break
            parts = []
            for c in cookies:
                domain = c.get("domain", "")
                if "weixin.qq.com" in domain or "qq.com" in domain:
                    parts.append("%s=%s" % (c.get("name", ""), c.get("value", "")))
            cookie = "; ".join(parts)
        finally:
            try:
                sock.close()
            except Exception:
                pass
    except Exception:
        cookie = ""
    if not cookie:
        try:
            res = send_chrome_command(ws, "Runtime.evaluate", {
                "expression": "document.cookie",
                "returnByValue": True,
            }, timeout=15)
            cookie = res.get("result", {}).get("result", {}).get("value") or ""
        except Exception:
            cookie = ""
    if token and cookie:
        _write_wxoa_cred(token, cookie)
        return {"token": token, "cookie": cookie}
    raise RuntimeError("未能从已登录页面提取完整凭证(token=%s, cookieLen=%d)" % (bool(token), len(cookie)))


@app.route("/api/wxoa/login/start", methods=["POST"])
def wxoa_login_start():
    """打开公众号后台扫码页；若已登录则直接提取凭证。返回二维码或已登录态。"""
    force = bool((request.get_json(force=True, silent=True) or {}).get("force"))
    app_log("info", "wxoa.login_start", force=force)
    try:
        page = _find_login_page()
        if page and _is_logged_in(page):
            try:
                cred = _harvest_cred(page)
                return jsonify({"ok": True, "logged_in": True, "msg": "检测到已登录，已自动获取凭证"})
            except Exception as e:
                return jsonify({"ok": False, "msg": "已登录但提取凭证失败: %s" % e}), 500
        # 未登录：打开/刷新登录页
        if page and not force:
            # 已有标签页但不是登录状态，直接刷新到登录页
            try:
                send_chrome_command(page["webSocketDebuggerUrl"], "Page.navigate", {"url": WXOA_LOGIN_URL}, timeout=20)
            except Exception:
                pass
        else:
            open_in_chrome(WXOA_LOGIN_URL)
            page = _find_login_page()
        # 等待登录页二维码出现
        qr = ""
        deadline = time.time() + 20
        while time.time() < deadline:
            page = _find_login_page()
            if page:
                if _is_logged_in(page):
                    cred = _harvest_cred(page)
                    return jsonify({"ok": True, "logged_in": True, "msg": "已自动登录并获取凭证"})
                qr = _extract_qrcode(page)
                if qr:
                    break
            time.sleep(1.0)
        return jsonify({"ok": True, "logged_in": False, "qr": qr, "msg": qr and "请用微信扫码登录" or "登录页加载中，请稍候重试"})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"ok": False, "msg": "打开登录页失败: %s" % e}), 500


@app.route("/api/wxoa/login/status", methods=["GET"])
def wxoa_login_status():
    """轮询：是否已扫码登录并提取到凭证。"""
    try:
        page = _find_login_page()
        if not page:
            return jsonify({"ok": True, "logged_in": False, "msg": "未找到公众号后台页面"})
        if not _is_logged_in(page):
            return jsonify({"ok": True, "logged_in": False, "msg": "等待扫码登录..."})
        cred = _harvest_cred(page)
        refresh_result = {}
        try:
            api, _, _, err = _get_wxoa_api()
            if api:
                ok, msg, _ = api.get_fakeid("微信", cred["token"], cred["cookie"])
                refresh_result = {"valid": bool(ok), "msg": "凭证有效" if ok else msg}
        except Exception as e:
            refresh_result = {"valid": False, "msg": str(e)}
        return jsonify({"ok": True, "logged_in": True, "msg": "登录成功，已保存凭证",
                        "status": refresh_result})
    except Exception as e:
        traceback.print_exc()
        return jsonify({"ok": False, "msg": "提取凭证失败: %s" % e}), 500

