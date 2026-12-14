# -*- coding: utf-8 -*-
"""登录中心：在工作台内完成各平台扫码登录，不用切到 Chrome 窗口里找二维码。

做法：后台用 CDP 在**发帖专用 Chrome profile**里打开平台登录页（窗口不抢焦点），
把页面里的二维码抠出来回传给工作台显示；你手机扫完，这边轮询 cookie 判定登录成功。
登录态因此落在专用 profile 里，发帖直接能用——这也是绿点的判定依据。

为什么不直接在工作台 iframe 里嵌登录页：平台普遍设了 X-Frame-Options /
CSP frame-ancestors 拒绝被嵌；而且即使嵌得进去，cookie 会落在浏览器当前 profile，
发帖读的是专用 profile，等于没登。

本模块由 server.py 以 exec 方式载入，直接复用同一命名空间里的
app / jsonify / request / open_in_chrome / get_chrome_pages / send_chrome_command /
PLATFORM_LOGIN_URLS / PLATFORM_NAMES / app_log。
"""

import threading

# 平台 -> (cookie 归属域, 关键登录 cookie)。关键 cookie 存在且未过期才算登录成功。
# 这里是登录态判定的权威定义：账号管理的绿点也按同一套规则（那边读 profile 的
# cookie 库磁盘快照，本模块走 CDP 实时读，不用等 Chrome 落盘）。
LOGIN_COOKIE_RULES = {
    "xiaohongshu":  ("https://www.xiaohongshu.com/", ("web_session",)),
    "toutiao":      ("https://mp.toutiao.com/", ("sessionid",)),
    "toutiao_micro": ("https://mp.toutiao.com/", ("sessionid",)),
    "weixin":       ("https://mp.weixin.qq.com/", ("slave_sid",)),
    "weixin_video": ("https://channels.weixin.qq.com/", ("sessionid",)),
    "baijiahao":    ("https://baijiahao.baidu.com/", ("BDUSS",)),
    "zhihu":        ("https://www.zhihu.com/", ("z_c0",)),
    "bilibili":     ("https://member.bilibili.com/", ("SESSDATA",)),
    "penguin":      ("https://om.qq.com/", ("skey",)),
    "wangyi":       ("https://mp.163.com/", ("NTES_SESS",)),
    "dayu":         ("https://mp.dayu.com/", ("cookie2",)),
    "youtube":      ("https://studio.youtube.com/", ("SAPISID",)),
    "x":            ("https://x.com/", ("auth_token",)),
    "instagram":    ("https://www.instagram.com/", ("sessionid",)),
    "threads":      ("https://www.threads.net/", ("sessionid",)),
    "tiktok":       ("https://www.tiktok.com/", ("sessionid",)),
    "facebook":     ("https://www.facebook.com/", ("c_user", "xs")),
    "linkedin":     ("https://www.linkedin.com/", ("li_at",)),
    "medium":       ("https://medium.com/", ("uid",)),
    "reddit":       ("https://www.reddit.com/", ("reddit_session",)),
}

# 扫码登录的平台（有二维码可抠）；其余平台只能开窗口自己输账密
LOGIN_QR_PLATFORMS = ("weixin", "xiaohongshu", "toutiao", "weixin_video", "bilibili", "zhihu")

# 二维码有效期与换码策略。
#
# 事故背景：公众号登录页的二维码是 <img src="/cgi-bin/scanloginqrcode?action=getqrcode&random=<毫秒时间戳>">，
# 页面自己有个定时器到点换码；但这个标签页是后台标签（visibilityState=hidden），
# Chrome 把定时器节流到几乎不跑，实测二维码能停在 8 分钟前不动。
# 结果是：打开面板拿到的是早就失效的老码，用户扫了手机没反应，只能一遍遍重扫
# （「我扫码好几次了，怎么打开又让我扫」就是这么来的）。
# 所以面板每次打开都先看二维码年龄，太老就重载登录页换一张新的。
QR_VALID_SECONDS = 300          # 微信二维码标称有效期，前端拿它算倒计时
QR_RELOAD_AGE_SECONDS = 180     # 超过这个年龄就重载换码（比有效期早，给扫码留时间）
QR_RELOAD_MIN_GAP = 12.0        # 两次重载的最小间隔，面板 3 秒轮询别把页面刷爆

# 二维码 src 里带 `random=<毫秒时间戳>` 的平台，只有这几个能算年龄。
# 其他平台年龄恒为 None，不能靠「读不到年龄」去触发重载，否则会把页面反复刷白。
QR_TIMESTAMP_PLATFORMS = ("weixin", "weixin_video")
# 上面这几个平台万一读不到年龄（页面半渲染/CDP 抖动），隔这么久兜底重载一次，
# 免得卡在「读不到 → 判定不旧 → 永远不换码」的死角里让用户反复重扫。
QR_UNKNOWN_AGE_RELOAD_GAP = 45.0

# 判定用的页面域名片段：找已打开的哪个标签属于这个平台
LOGIN_PAGE_HOSTS = {
    "xiaohongshu": ("xiaohongshu.com",),
    "toutiao": ("toutiao.com",),
    "toutiao_micro": ("toutiao.com",),
    "weixin": ("mp.weixin.qq.com",),
    "weixin_video": ("channels.weixin.qq.com",),
    "baijiahao": ("baijiahao.baidu.com", "passport.baidu.com"),
    "zhihu": ("zhihu.com",),
    "bilibili": ("bilibili.com",),
    "penguin": ("om.qq.com",),
    "wangyi": ("mp.163.com",),
    "dayu": ("mp.dayu.com",),
    "youtube": ("youtube.com", "google.com"),
    "x": ("x.com", "twitter.com"),
    "instagram": ("instagram.com",),
    "threads": ("threads.net",),
    "tiktok": ("tiktok.com",),
    "facebook": ("facebook.com",),
    "linkedin": ("linkedin.com",),
    "medium": ("medium.com",),
    "reddit": ("reddit.com",),
}


_LC_CACHE_TTL = 3.0
_LC_PAGES_CACHE = {"t": 0.0, "v": []}


def _lc_page_list():
    """标签页清单，3 秒缓存。

    Chrome 没开时探测调试端口要等整个超时，而一次列表请求要判定十几个平台，
    不缓存就是十几次超时叠加（实测 6 个平台 24 秒）。
    """
    now = time.time()
    if now - _LC_PAGES_CACHE["t"] < _LC_CACHE_TTL:
        return _LC_PAGES_CACHE["v"]
    try:
        pages = get_chrome_pages() or []
    except Exception:
        pages = []
    _LC_PAGES_CACHE["t"] = now
    _LC_PAGES_CACHE["v"] = pages
    return pages


def _lc_pages(platform):
    """找出专用 Chrome 里属于该平台的标签页（按域名匹配）。"""
    pages = _lc_page_list()
    hosts = LOGIN_PAGE_HOSTS.get(platform) or ()
    out = []
    for p in pages:
        if p.get("type") != "page" or not p.get("webSocketDebuggerUrl"):
            continue
        url = p.get("url", "")
        if any(h in url for h in hosts):
            out.append(p)
    return out


def _lc_any_page():
    """任意一个可连的标签页。CDP 的 Network.getCookies 传 urls 读的是整个浏览器
    cookie jar，不要求当前页就在那个域——所以判定登录态不需要先打开对应平台的标签。"""
    for p in _lc_page_list():
        if p.get("type") == "page" and p.get("webSocketDebuggerUrl"):
            return p
    return None


_LC_DISK_CACHE = {"t": 0.0, "v": None}


def _lc_disk_rows():
    """profile cookie 库的全量 (host_key, name, 到期 Unix 秒) 快照，3 秒缓存。

    一次请求要判定十几个平台，不缓存就会把几 MB 的 SQLite 拷十几遍。
    """
    now = time.time()
    if now - _LC_DISK_CACHE["t"] < _LC_CACHE_TTL:
        return _LC_DISK_CACHE["v"]
    db = os.path.join(CHROME_USER_DATA_DIR, "Default", "Network", "Cookies")
    rows = None
    if os.path.exists(db):
        import shutil
        import sqlite3
        import tempfile
        tmp = os.path.join(tempfile.gettempdir(), "login_center_cookies.db")
        try:
            shutil.copy2(db, tmp)
            con = sqlite3.connect(tmp)
            try:
                rows = [((h or "").lstrip(".").lower(), n,
                         # WebKit 时间戳（1601 起算微秒）转 Unix 秒；会话 cookie 记 -1
                         (e / 1000000.0 - 11644473600) if x else -1)
                        for h, n, e, x in con.execute(
                            "SELECT host_key, name, expires_utc, has_expires FROM cookies")]
            finally:
                con.close()
        except Exception:
            rows = None
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    _LC_DISK_CACHE["t"] = now
    _LC_DISK_CACHE["v"] = rows
    return rows


def _lc_disk_cookies(platform):
    """兜底：专用 Chrome 没开时，直接读它 profile 的 cookie 库磁盘快照。

    只读（拷一份临时文件再查），拿不到就返回 None 交给调用方说明情况。
    """
    rule = LOGIN_COOKIE_RULES.get(platform)
    if not rule:
        return None
    try:
        from urllib.parse import urlsplit
        host = (urlsplit(rule[0]).hostname or "").lower()
    except Exception:
        return None
    rows = _lc_disk_rows()
    if not host or rows is None:
        return None
    return {name: exp for h, name, exp in rows
            if host == h or host.endswith("." + h)}



def _lc_cookies(platform, page=None):
    """用 CDP 读该平台域下的 cookie（含 HttpOnly），返回 {name: cookie}。

    走 Network.getCookies 而不是读 profile 的 Cookies 文件：Chrome 写盘有延迟，
    刚扫完码去读磁盘还看不到，CDP 是即时的。
    """
    rule = LOGIN_COOKIE_RULES.get(platform)
    if not rule:
        return {}
    url = rule[0]
    page = page or (_lc_pages(platform) or [None])[0] or _lc_any_page()
    if not page:
        return {}
    ws = page.get("webSocketDebuggerUrl")
    try:
        import websocket as _ws_mod
        sock = _ws_mod.create_connection(ws, timeout=15)
        try:
            # Network.enable 与 getCookies 必须在同一连接内按序执行
            sock.send(json.dumps({"id": 1, "method": "Network.enable", "params": {}}))
            sock.send(json.dumps({"id": 2, "method": "Network.getCookies",
                                  "params": {"urls": [url]}}))
            resp = None
            while True:
                msg = json.loads(sock.recv())
                if msg.get("id") == 2:
                    resp = msg
                    break
                if msg.get("id") == 1 and "error" in msg:
                    break
        finally:
            try:
                sock.close()
            except Exception:
                pass
        return {c.get("name"): c for c in ((resp or {}).get("result", {}).get("cookies") or [])}
    except Exception:
        return {}


# 页面级登录信号：cookie 只能当粗筛，真正的判定看平台页面自己怎么说。
#
# 为什么必须有这一层（2026-09-05 实测）:
#   小红书给游客也发 web_session，值非空、365 天不过期，于是「cookie 存在就算登录」
#   一直亮绿灯，而页面上弹的是扫码框。
#   我原本想用 /api/sns/web/v2/user/me 判定，实测**登录前后都返回 406 {"code":-1,"success":false}**
#   （edith 域要 x-s/x-t 签名头），拿它判会把已登录的也判成未登录，所以不能用。
#   页面文本反而干净地分开了两种状态：
#     未登录 → 有「登录探索更多内容 / 手机号登录 / 扫码」，有独立的「登录」按钮
#     已登录 → 上面这些全消失，出现「我」入口 + 一堆头像图（实测 32 个 avatar 元素）
LOGIN_PAGE_SIGNALS = {
    "xiaohongshu": {
        "logged_out": r"登录探索更多内容|手机号登录|新用户可直接登录",
        "logged_in": r"(^|\s)我(\s|$)|发布|通知",
    },
}


def _lc_page_signal(platform, page):
    """读页面文本判登录态。返回 True/False/None（None=信号不明，别下结论）。"""
    signals = LOGIN_PAGE_SIGNALS.get(platform)
    if not signals or not page:
        return None
    expression = """
    (() => {
      const body = String(document.body && document.body.innerText || '');
      if (!body.trim()) return null;
      const out = String(%s);
      const inn = String(%s);
      return {
        logged_out: new RegExp(out).test(body),
        logged_in: new RegExp(inn).test(body),
        avatars: document.querySelectorAll('img[src*="avatar"], img[class*="avatar"], .avatar').length,
      };
    })()
    """ % (json.dumps(signals["logged_out"]), json.dumps(signals["logged_in"]))
    try:
        result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": expression, "returnByValue": True}, timeout=15)
        value = result.get("result", {}).get("result", {}).get("value")
    except Exception:
        return None
    if not value:
        return None
    if value.get("logged_out"):
        return False
    if value.get("logged_in") and (value.get("avatars") or 0) > 0:
        return True
    return None


def _lc_state(platform, page=None):
    """登录态：{logged_in, txt, missing, source}。判定依据写进 txt，界面直接显示。"""
    rule = LOGIN_COOKIE_RULES.get(platform)
    if not rule:
        return {"logged_in": False, "txt": "未定义该平台的登录 cookie 规则",
                "missing": [], "source": ""}
    now = time.time()
    page = page or (_lc_pages(platform) or [None])[0] or _lc_any_page()
    if page:
        got = _lc_cookies(platform, page)
        expires_of = {n: (c.get("expires") if c.get("expires") is not None else -1)
                      for n, c in got.items()}
        source = "Chrome 实时"
    else:
        disk = _lc_disk_cookies(platform)
        if disk is None:
            return {"logged_in": False, "missing": list(rule[1]), "source": "",
                    "txt": "专用 Chrome 未运行、也读不到它的 cookie 库，登录态未知"}
        expires_of = disk
        source = "profile 磁盘快照（Chrome 未运行）"
    ok, missing = [], []
    for name in rule[1]:
        exp = expires_of.get(name)
        alive = exp is not None and (exp < 0 or exp > now)
        (ok if alive else missing).append(name)
    if missing:
        return {"logged_in": False, "missing": missing, "source": source,
                "txt": "尚未登录：缺 %s（该域现有 %d 条 cookie · 依据 %s）"
                       % ("、".join(missing), len(expires_of), source)}
    # cookie 齐了还要过页面这一关：只有页面明确否掉才推翻，信号不明就沿用 cookie 结论
    signal_pages = _lc_pages(platform) if LOGIN_PAGE_SIGNALS.get(platform) else []
    signal = None
    for candidate in (signal_pages or []):
        signal = _lc_page_signal(platform, candidate)
        if signal is not None:
            break
    if signal is False:
        return {"logged_in": False, "missing": [], "source": source + " + 页面信号",
                "txt": "cookie 在但页面还要求登录，判为未登录（%s 存在却无效 · 该平台给游客也发这个 cookie）"
                       % "、".join(ok)}
    if signal is True:
        return {"logged_in": True, "missing": [], "source": source + " + 页面信号",
                "txt": "已登录，可直接发帖（%s 有效 + 平台页面确认 · 依据 %s）" % ("、".join(ok), source)}
    tail = ""
    if LOGIN_PAGE_SIGNALS.get(platform):
        tail = "；没有可读的平台页面，仅按 cookie 判断，可能不准"
    return {"logged_in": True, "missing": [], "source": source,
            "txt": "已登录，可直接发帖（%s 有效 · 依据 %s%s）" % ("、".join(ok), source, tail)}



_LC_QR_LOCK = threading.Lock()
_LC_QR_LAST_RELOAD = {"t": 0.0}


def _lc_qr_age(page):
    """登录页上当前二维码的年龄（秒）；读不到返回 None。

    公众号登录页的二维码 src 里带 `random=<出码毫秒时间戳>`，直接拿它算年龄，
    比猜「页面加载了多久」可靠；其他平台的二维码没有这个参数，返回 None（调用方不折腾）。
    """
    ws = (page or {}).get("webSocketDebuggerUrl")
    if not ws:
        return None
    try:
        res = send_chrome_command(ws, "Runtime.evaluate", {
            "expression": """(() => {
                const el = document.querySelector('img[src*="getqrcode"], img[src*="qrcode"]');
                if (!el) return null;
                const m = /[?&]random=(\\d{10,})/.exec(el.getAttribute('src') || '');
                return m ? parseInt(m[1], 10) : null;
            })()""",
            "returnByValue": True,
        }, timeout=10)
        raw = res.get("result", {}).get("result", {}).get("value")
        if not raw:
            return None
        return max(0.0, time.time() - float(raw) / 1000.0)
    except Exception as exc:
        app_log("warn", "login_center.qr_age_read_failed", error=str(exc))
        return None


def _lc_page_asks_new_qr(page):
    """页面上是不是已经出了「失效/过期，点击刷新」这类提示。"""
    ws = (page or {}).get("webSocketDebuggerUrl")
    if not ws:
        return False
    try:
        res = send_chrome_command(ws, "Runtime.evaluate", {
            "expression": "(() => { const t = document.body ? document.body.innerText : '';"
                          " return /二维码(已)?(失效|过期)|点击刷新|重新获取/.test(t); })()",
            "returnByValue": True,
        }, timeout=10)
        return bool(res.get("result", {}).get("result", {}).get("value"))
    except Exception:
        return False


def _lc_ensure_fresh_qr(page, platform, force=False):
    """保证登录页上的二维码是新的，返回 (重载过?, 年龄秒或 None)。

    为什么要主动换码：页面自己的换码定时器在后台标签里被 Chrome 节流，
    二维码会一直停在出码那一刻（实测 8 分钟没动），面板再怎么刷新也是同一张老码，
    用户扫了没反应只能反复重扫。重载一次登录页立刻得到一张新码。
    重载条件：显式要求 / 二维码年龄超过 QR_RELOAD_AGE_SECONDS / 页面已提示失效。
    两次重载之间至少隔 QR_RELOAD_MIN_GAP 秒，避免 3 秒轮询把页面刷爆。
    """
    login_url = PLATFORM_LOGIN_URLS.get(platform) or ""
    if not login_url:
        return False, None
    age = _lc_qr_age(page)
    stale = (age is not None and age > QR_RELOAD_AGE_SECONDS) or _lc_page_asks_new_qr(page)
    if not stale and age is None and platform in QR_TIMESTAMP_PLATFORMS:
        # 读不到年龄是异常态（页面半渲染 / CDP 抖动）。这类平台本来一定算得出来，
        # 所以超过兜底间隔就重载一次，别让用户守着可能已经失效的老码。
        if time.time() - _LC_QR_LAST_RELOAD["t"] > QR_UNKNOWN_AGE_RELOAD_GAP:
            stale = True
    if not force and not stale:
        return False, age
    with _LC_QR_LOCK:
        now = time.time()
        if not force and now - _LC_QR_LAST_RELOAD["t"] < QR_RELOAD_MIN_GAP:
            return False, age            # 刚换过，读到的还是旧值也在可接受范围内
        _LC_QR_LAST_RELOAD["t"] = now
        try:
            send_chrome_command(page["webSocketDebuggerUrl"], "Page.reload",
                                {"ignoreCache": True}, timeout=15)
        except Exception as exc:
            app_log("warn", "login_center.qr_reload_failed", platform=platform, error=str(exc))
            return False, age
        app_log("info", "login_center.qr_reloaded", platform=platform,
                age=round(age, 1) if age is not None else None, force=bool(force))
        # 等新码出来：整页重载 + 二维码异步渲染，经验值 2~6 秒
        new_age = None
        for _ in range(20):
            time.sleep(0.5)
            new_age = _lc_qr_age(page)
            if new_age is not None and new_age < 25:
                break
        if new_age is None:
            time.sleep(1.0)
            new_age = _lc_qr_age(page)
        return True, new_age


def _lc_grab_qrcode(page):
    """把页面里的二维码抠出来返回 dataURL。

    先按「近正方形、边长 100~420px 的 img/canvas」定位，按元素范围截图（清晰、无杂物）；
    定位不到就退回整页截图，让人自己看。
    """
    ws = page.get("webSocketDebuggerUrl")
    rect = None
    try:
        res = send_chrome_command(ws, "Runtime.evaluate", {
            "expression": """
            (() => {
              const cands = Array.from(document.querySelectorAll('img,canvas'));
              const hit = [];
              for (const el of cands) {
                const r = el.getBoundingClientRect();
                if (r.width < 100 || r.width > 420) continue;
                if (Math.abs(r.width - r.height) > Math.max(24, r.width * 0.2)) continue;
                const key = ((el.src || '') + ' ' + (el.alt || '') + ' ' + (el.className || '') +
                             ' ' + (el.id || '')).toLowerCase();
                const scored = /qr|scan|code|login/.test(key) ? 2 : 1;
                hit.push({x: r.x, y: r.y, w: r.width, h: r.height, s: scored});
              }
              if (!hit.length) return null;
              hit.sort((a, b) => (b.s - a.s) || (b.w - a.w));
              const b = hit[0];
              return {x: b.x, y: b.y, w: b.w, h: b.h};
            })()
            """,
            "returnByValue": True,
        }, timeout=15)
        rect = res.get("result", {}).get("result", {}).get("value")
    except Exception:
        rect = None
    if rect:
        try:
            pad = 8
            shot = send_chrome_command(ws, "Page.captureScreenshot", {
                "format": "png",
                "captureBeyondViewport": False,
                "clip": {"x": max(0, rect["x"] - pad), "y": max(0, rect["y"] - pad),
                         "width": rect["w"] + pad * 2, "height": rect["h"] + pad * 2,
                         "scale": 2},
            }, timeout=20)
            data = shot.get("result", {}).get("data", "")
            if data:
                return "data:image/png;base64," + data, True
        except Exception:
            pass
    try:
        shot = send_chrome_command(ws, "Page.captureScreenshot",
                                   {"format": "png", "captureBeyondViewport": False}, timeout=20)
        data = shot.get("result", {}).get("data", "")
        if data:
            return "data:image/png;base64," + data, False
    except Exception:
        pass
    return "", False


def _lc_platform_out(platform, with_state=True):
    st = _lc_state(platform) if with_state else {}
    return {
        "platform": platform,
        "name": PLATFORM_NAMES.get(platform, platform),
        "login_url": PLATFORM_LOGIN_URLS.get(platform, ""),
        "qr": platform in LOGIN_QR_PLATFORMS,
        "logged_in": bool(st.get("logged_in")),
        "state_txt": st.get("txt", ""),
    }


@app.route("/api/login-center/platforms")
def api_login_center_platforms():
    """平台清单 + 当前登录态（工作台内的登录面板用这个渲染）。"""
    only_qr = request.args.get("qr") == "1"
    names = [p for p in PLATFORM_NAMES if not only_qr or p in LOGIN_QR_PLATFORMS]
    items = [_lc_platform_out(p) for p in names]
    on = sum(1 for x in items if x["logged_in"])
    return jsonify({"ok": True, "items": items, "logged_in_count": on,
                    "total": len(items),
                    "sum_txt": "%d/%d 个平台当前是登录态" % (on, len(items))})


@app.route("/api/login-center/status")
def api_login_center_status():
    platform = (request.args.get("platform") or "").strip()
    if platform not in LOGIN_COOKIE_RULES:
        return jsonify({"ok": False, "msg": "未知平台: %s" % platform}), 400
    st = _lc_state(platform)
    return jsonify({"ok": True, "platform": platform,
                    "name": PLATFORM_NAMES.get(platform, platform), **st})


def lc_open_login_qrcode(platform, force=False):
    """在专用 Chrome 里打开该平台登录页并把二维码抠回来（已登录则直接告知）。

    参数:
        platform: 平台 id。
        force: True 时强制换一张新码（面板上的「换一张」按钮）。

    返回值:
        (payload, status)：payload 是给前端的 JSON 体，status 是想给出去的 HTTP 状态码。
        之所以摊平返回而不是直接 jsonify：定时任务发布时「登录失效 → 拉起扫码」也要用
        同一套逻辑（daily_pipeline._dp_wait_platform_login），那边不在 HTTP 上下文里。
    """
    if platform not in LOGIN_COOKIE_RULES:
        return {"ok": False, "msg": "未知平台: %s" % platform}, 400
    login_url = PLATFORM_LOGIN_URLS.get(platform)
    if not login_url:
        return {"ok": False, "msg": "该平台没有配置登录页地址"}, 400

    pages = _lc_pages(platform)
    if not pages:
        try:
            open_in_chrome(login_url)      # 已在跑就是毫秒级开个标签
        except Exception as exc:
            return {"ok": False, "msg": "打开登录页失败: %s" % exc}, 502
        for _ in range(20):               # 等标签页出现并加载出二维码
            time.sleep(0.4)
            _LC_PAGES_CACHE["t"] = 0.0    # 刚开的标签要立刻看得到，别吃缓存
            pages = _lc_pages(platform)
            if pages:
                break
    if not pages:
        return {"ok": False, "msg": "登录页没能打开，请重试"}, 502

    page = pages[0]
    st = _lc_state(platform, page)
    if st["logged_in"]:
        return {"ok": True, "platform": platform, "logged_in": True,
                "qrcode": "", "precise": False, "txt": st["txt"]}, 200
    # 后台标签里的二维码不会自己换（定时器被节流），太老就重载登录页换一张新的，
    # 否则用户拿到的是已经失效的码，扫多少次都没反应
    refreshed, qr_age = _lc_ensure_fresh_qr(page, platform, force=force)
    if refreshed:
        page = (_lc_pages(platform) or [page])[0]
    time.sleep(0.8)                       # 二维码通常异步渲染，稍等一下再抠
    qrcode, precise = _lc_grab_qrcode(page)
    if not qrcode:
        return {"ok": False, "msg": "没抓到二维码，可以点「打开登录页」用窗口登录"}, 502
    app_log("info", "login_center.qrcode", platform=platform, precise=precise,
            refreshed=refreshed, age=round(qr_age, 1) if qr_age is not None else None)
    return {"ok": True, "platform": platform, "logged_in": False,
            "qrcode": qrcode, "precise": precise,
            "refreshed": refreshed,
            "qr_age": int(qr_age) if qr_age is not None else None,
            "qr_valid_seconds": QR_VALID_SECONDS,
            "txt": "用手机扫码" + ("" if precise else "（没定位到二维码，这是整页截图）"),
            "state_txt": st["txt"]}, 200


@app.route("/api/login-center/qrcode", methods=["POST"])
def api_login_center_qrcode():
    """在专用 Chrome 里打开该平台登录页并把二维码抠回来（已登录则直接告知）。

    body 里可以带 force=true 强制换一张新码（面板上的「换一张」按钮）。
    """
    body = request.get_json(silent=True) or {}
    platform = (body.get("platform") or "").strip()
    payload, status = lc_open_login_qrcode(platform, force=bool(body.get("force")))
    return jsonify(payload), status


# ── 账号身份（头像 + 昵称 + 平台 id）─────────────────────────────────────────
# 登录判定只看 cookie/页面文本，拿不到「这号到底是谁」。这里在已登录的标签页里
# 用同源 fetch 去平台自己的接口取，字段路径都是 2026-09-06 在专用 Chrome 里实测的：
#   头条   GET /mp/agw/media/get_media_info → data.user.screen_name / https_avatar_url / id
#   百家号 GET /builder/app/appinfo        → data.user.name / avatar(//开头) / app_id
#   公众号 window.wx.commonData.data       → nick_name / head_img / user_name(gh_ 原始ID)
# 其他平台（小红书/知乎/B站/视频号/海外）还没找到稳定来源，先留空不瞎猜。
PLATFORM_PROFILE_SOURCES = {
    "toutiao": {
        "host": "mp.toutiao.com",
        "expr": """(async () => { try {
            let u = {};
            try {
                const r = await fetch('/mp/agw/media/get_media_info', {credentials: 'include'});
                const t = await r.text();
                if (t) u = ((JSON.parse(t).data) || {}).user || {};
            } catch (e) { /* 编辑器等页面上这个接口会返回空，走下面的 DOM 兜底 */ }
            let nick = u.screen_name || '';
            let uid = String(u.id || '');
            let av = u.https_avatar_url || u.avatar_url || '';
            if (!nick) {
                const el = document.querySelector('.auth-name, .user-name, [class*=account-name]');
                if (el) nick = (el.innerText || '').trim();
            }
            if (!av) {
                const im = document.querySelector('.auth-avator-img, img[class*=avatar]');
                if (im) av = im.src || '';
            }
            return JSON.stringify({ok: !!(nick && av), nickname: nick, uid: uid, avatar: av});
        } catch (e) { return JSON.stringify({ok: false, err: String(e)}); } })()""",
    },
    "baijiahao": {
        "host": "baijiahao.baidu.com",
        "expr": """(async () => { try {
            const r = await fetch('/builder/app/appinfo', {credentials: 'include'});
            const j = await r.json();
            const u = (j.data || {}).user || {};
            let av = u.avatar || u.avatar_unify || '';
            if (av.indexOf('//') === 0) av = 'https:' + av;
            return JSON.stringify({ok: !!u.name, nickname: u.name || '',
                                   uid: String(u.app_id || u.userid || ''), avatar: av});
        } catch (e) { return JSON.stringify({ok: false, err: String(e)}); } })()""",
    },
    "weixin": {
        "host": "mp.weixin.qq.com",
        "expr": """(() => { try {
            const w = (window.wx && window.wx.commonData) ? (window.wx.commonData.data || window.wx.commonData) : {};
            const nick = w.nick_name_decode || w.nick_name ||
                         ((document.querySelector('.acount_box-nickname') || {}).innerText || '').trim();
            const img = w.head_img ||
                        ((document.querySelector('.weui-desktop-account__thumb') || {}).src || '');
            return JSON.stringify({ok: !!nick, nickname: nick, uid: w.user_name || '', avatar: img});
        } catch (e) { return JSON.stringify({ok: false, err: String(e)}); } })()""",
    },
}
# 微头条和头条文章是同一个账号，直接借用头条那份
PLATFORM_PROFILE_SOURCES["toutiao_micro"] = PLATFORM_PROFILE_SOURCES["toutiao"]

PLATFORM_PROFILE_KEY = "platform_profiles"


def _lc_read_profiles():
    try:
        with get_db() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key=?", (PLATFORM_PROFILE_KEY,)).fetchone()
        if row:
            data = json.loads(row["value"])
            if isinstance(data, dict):
                return data
    except Exception as exc:
        app_log("warn", "login_center.profile_load_failed", error=str(exc))
    return {}


def _lc_write_profiles(data):
    with get_db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value, updated_at)"
            " VALUES (?,?,datetime('now','localtime'))",
            (PLATFORM_PROFILE_KEY, json.dumps(data, ensure_ascii=False)),
        )
        conn.commit()


def _lc_profile_eval(platform, source):
    """在该平台的标签页里跑一段 JS，取回 JSON。

    专用 Chrome 里同一个域常常开着好几个标签（编辑器、素材库、后台首页），
    只有后台首页那个才带得出账号信息（公众号的 wx.commonData、头条的 media_info
    在编辑页里取不到），所以这里把该域的标签全试一遍，取第一个成功的。

    没有该域的标签时**自己开创作者页**再等它加载。注意不能借用
    `_platform_page_eval`：它底层的 `get_target_chrome_page` 匹配不到时会退回
    随便一个标签页，结果这段 JS 会跑在别的平台的页面上（比如在百家号页里 fetch
    头条接口，拿到 404 HTML，只会得到一个假的 ok=false）。
    """
    host = source["host"]
    expr = source["expr"]
    last = {}
    opened = False
    for attempt in range(8):
        pages = [p for p in _lc_page_list() if host in (p.get("url") or "")]
        if not pages and not opened:
            opened = True
            open_in_chrome(PLATFORM_CREATOR_URLS.get(platform) or ("https://%s/" % host))
            time.sleep(3)
            continue
        for page in pages:
            try:
                res = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": expr, "returnByValue": True, "awaitPromise": True,
                }, timeout=30)
                detail = res.get("result", {})
                if detail.get("exceptionDetails"):
                    continue
                data = json.loads(detail.get("result", {}).get("value") or "{}")
            except Exception:
                continue
            if data.get("ok"):
                return data
            last = data or last
        time.sleep(2)
    return last


def fetch_platform_profile(platform):
    """取一个平台当前登录账号的头像/昵称/id，成功就写进缓存。"""
    source = PLATFORM_PROFILE_SOURCES.get(platform)
    if not source:
        return {"ok": False, "platform": platform, "reason": "该平台还没有可用的账号信息来源"}
    try:
        data = {}
        # 标签页可能是刚被打开的，DOM/接口还没就绪；ok=false 时多等几轮再判失败
        for attempt in range(6):
            data = _lc_profile_eval(platform, source)
            if data.get("ok"):
                break
            time.sleep(2.5)
    except Exception as exc:
        app_log("warn", "login_center.profile_failed", platform=platform, error=str(exc))
        return {"ok": False, "platform": platform, "reason": str(exc)[:160]}
    if not data.get("ok"):
        return {"ok": False, "platform": platform,
                "reason": data.get("err") or "接口没返回账号信息，可能是登录态过期"}
    profile = {"nickname": data.get("nickname") or "", "uid": data.get("uid") or "",
               "avatar": data.get("avatar") or "",
               "synced_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    cache = _lc_read_profiles()
    cache[platform] = profile
    _lc_write_profiles(cache)
    app_log("info", "login_center.profile_ok", platform=platform,
            nickname=profile["nickname"], uid=profile["uid"])
    return dict({"ok": True, "platform": platform}, **profile)


@app.route("/api/accounts/profiles", methods=["GET"])
def api_account_profiles():
    """读缓存里的账号身份（不碰 Chrome，页面渲染用这个）。"""
    return jsonify({"ok": True, "profiles": _lc_read_profiles(),
                    "supported": sorted(PLATFORM_PROFILE_SOURCES.keys())})


@app.route("/api/accounts/profiles/refresh", methods=["POST"])
def api_account_profiles_refresh():
    """去平台页里现拉一遍；带 platform 就只拉那一个。"""
    data = request.get_json(silent=True) or {}
    platform = str(data.get("platform") or "").strip()
    targets = [platform] if platform else sorted(PLATFORM_PROFILE_SOURCES.keys())
    results = [fetch_platform_profile(p) for p in targets]
    return jsonify({"ok": any(r.get("ok") for r in results), "results": results,
                    "profiles": _lc_read_profiles()})

