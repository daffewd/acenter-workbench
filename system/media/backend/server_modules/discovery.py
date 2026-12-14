# -*- coding: utf-8 -*-
# Loaded by backend/server.py into the shared Flask runtime namespace.

def _chrome_http_open(req, timeout=5):
    """访问本机 Chrome 调试端口的统一入口：强制直连，绝不走系统 HTTP 代理
    （HTTP_PROXY 会把 127.0.0.1:9222 劫持成 502/10061）。惰性建 opener。"""
    if "_chrome_no_proxy_opener" not in globals():
        globals()["_chrome_no_proxy_opener"] = urllib.request.build_opener(
            urllib.request.ProxyHandler({}))
    return globals()["_chrome_no_proxy_opener"].open(req, timeout=timeout)


def _find_chrome_binary():
    if os.name == "nt":
        candidates = [
            os.path.join(os.environ.get("ProgramFiles", "C:\\Program Files"), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)"), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("LOCALAPPDATA", "C:\\Users"), os.environ.get("USERNAME", ""), "AppData", "Local", "Google", "Chrome", "Application", "chrome.exe"),
        ]
        for p in candidates:
            if os.path.isfile(p):
                return p
        raise RuntimeError("未找到 Google Chrome，请确认已安装")
    elif sys.platform == "darwin":
        p = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        if os.path.isfile(p):
            return p
        raise RuntimeError("未找到 Google Chrome，请确认已安装")
    else:
        for p in ["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/local/bin/google-chrome"]:
            if os.path.isfile(p):
                return p
        raise RuntimeError("未找到 Google Chrome，请确认已安装")

def discovery_platform_items():
    items = []
    for key, url in PLATFORM_DISCOVERY_URLS.items():
        if key not in PLATFORM_NAMES:
            continue
        group = PLATFORM_GROUPS.get(key, "overseas")
        items.append({
            "value": key,
            "label": PLATFORM_NAMES.get(key, key),
            "group": group,
            "group_label": PLATFORM_GROUP_LABELS.get(group, group),
            "discover_url": url,
            "login_url": PLATFORM_LOGIN_URLS.get(key, url),
            "creator_url": PLATFORM_CREATOR_URLS.get(key, url),
            "icon_url": PLATFORM_ICON_URLS.get(key),
        })
    items.sort(key=lambda item: (
        0 if item["group"] == "domestic" else 1,
        item["label"],
        item["value"],
    ))
    return items


DISCOVERY_JOB_TTL_SECONDS = 1800
DISCOVERY_JOBS = {}
DISCOVERY_JOBS_LOCK = threading.Lock()


def _new_discovery_job_id():
    raw = "%s-%s-%s" % (time.time(), random.random(), threading.get_ident())
    return hashlib.md5(raw.encode("utf-8")).hexdigest()[:16]


def _trim_discovery_jobs():
    cutoff = time.time() - DISCOVERY_JOB_TTL_SECONDS
    with DISCOVERY_JOBS_LOCK:
        for job_id in list(DISCOVERY_JOBS.keys()):
            if DISCOVERY_JOBS.get(job_id, {}).get("updated_at", 0) < cutoff:
                DISCOVERY_JOBS.pop(job_id, None)


def _discovery_job_update(job_id, **updates):
    if not job_id:
        return
    now = time.time()
    with DISCOVERY_JOBS_LOCK:
        job = DISCOVERY_JOBS.get(job_id)
        if not job:
            return
        for key, value in updates.items():
            if key == "progress" and isinstance(value, list):
                job[key] = copy.deepcopy(value)
            elif key == "posts" and isinstance(value, list):
                job[key] = copy.deepcopy(value)
                job["actual_count"] = len(value)
            else:
                job[key] = copy.deepcopy(value)
        job["updated_at"] = now


def _discovery_job_snapshot(job_id):
    with DISCOVERY_JOBS_LOCK:
        job = DISCOVERY_JOBS.get(job_id)
        return copy.deepcopy(job) if job else None


def _discovery_progress_snapshot(progress, extra_step=None):
    steps = copy.deepcopy(progress or [])
    if extra_step:
        keys = [step.get("key") for step in steps if isinstance(step, dict)]
        if extra_step.get("key") in keys:
            for step in steps:
                if isinstance(step, dict) and step.get("key") == extra_step.get("key"):
                    step.update(copy.deepcopy(extra_step))
                    break
        else:
            steps.append(copy.deepcopy(extra_step))
    return steps


def _discovery_job_live_update(job_id, progress=None, posts=None, platform=None, msg=None, target_count=None, **extra):
    if not job_id:
        return
    updates = {}
    if progress is not None:
        updates["progress"] = _discovery_progress_snapshot(progress)
    if posts is not None:
        live_posts = list(posts or [])
        if platform:
            live_posts = sort_discovery_posts_for_display(live_posts, platform=platform)
        updates["posts"] = live_posts
    if msg:
        updates["msg"] = msg
    if target_count is not None:
        updates["target_count"] = target_count
    updates.update(extra)
    _discovery_job_update(job_id, **updates)


# ── 抓取历史：每跑完一轮留一份快照（重启不丢、不会被下一轮覆盖）───────────────
# 以前只有内存 job + 前端 localStorage 的「每平台一份」，重跑一次上一轮就没了。
def _discovery_snapshot_summary(result, posts):
    """列表里要显示的小字段（不含 posts 全量）。"""
    try:
        first_titles = [str((p or {}).get("title") or "")[:80] for p in (posts or [])[:3]]
    except Exception:
        first_titles = []
    media_count = 0
    comment_count = 0
    for p in posts or []:
        if not isinstance(p, dict):
            continue
        media_count += len(p.get("media_items") or [])
        comment_count += len(p.get("top_comments") or [])
    return {
        "msg": str((result or {}).get("msg") or ""),
        "target_count": (result or {}).get("target_count"),
        "actual_count": (result or {}).get("actual_count"),
        "shortfall": (result or {}).get("shortfall"),
        "filter_result": (result or {}).get("filter_result") or None,
        "warnings": ((result or {}).get("warnings") or [])[:5],
        "titles": first_titles,
        "media_count": media_count,
        "comment_count": comment_count,
    }


def _discovery_snapshot_form(data):
    """抓取参数（回看时要能知道当时用的风控/条数/筛选）。"""
    form = {}
    for key in ("platform", "post_limit", "risk_level", "browser_mode",
                "content_filter", "exclude_author_badges", "translate_foreign"):
        if isinstance(data, dict) and data.get(key) is not None:
            form[key] = data.get(key)
    return form


def _save_discovery_snapshot(job_id, data, result, started_at, finished_at):
    """把一次抓取的完整结果落库。失败只记日志，绝不影响抓取结果本身。"""
    try:
        import zlib
        posts = list((result or {}).get("posts") or [])
        platform = str((result or {}).get("platform") or (data or {}).get("platform") or "").strip()
        if not platform or not posts:
            return None
        summary = _discovery_snapshot_summary(result, posts)
        form = _discovery_snapshot_form(data)
        raw = json.dumps(posts, ensure_ascii=False).encode("utf-8")
        blob = zlib.compress(raw, 6)
        duration_ms = int(max(0.0, (finished_at or time.time()) - (started_at or time.time())) * 1000)
        with get_db() as conn:
            cur = conn.execute(
                """
                INSERT INTO discovery_snapshots
                    (job_id, platform, platform_name, browser_mode, risk_level,
                     target_count, actual_count, post_count, media_count, comment_count,
                     duration_ms, form_json, summary_json, posts_z)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    str(job_id or ""),
                    platform,
                    PLATFORM_NAMES.get(platform, platform),
                    str(form.get("browser_mode") or ""),
                    str(form.get("risk_level") or ""),
                    int(summary.get("target_count") or len(posts)),
                    int(summary.get("actual_count") or len(posts)),
                    len(posts),
                    int(summary.get("media_count") or 0),
                    int(summary.get("comment_count") or 0),
                    duration_ms,
                    json.dumps(form, ensure_ascii=False),
                    json.dumps(summary, ensure_ascii=False),
                    blob,
                ),
            )
            snapshot_id = cur.lastrowid
            conn.commit()
        app_log("info", "discovery.snapshot_saved", snapshot_id=snapshot_id, platform=platform,
                posts=len(posts), raw_bytes=len(raw), z_bytes=len(blob))
        return snapshot_id
    except Exception as exc:
        app_log("warn", "discovery.snapshot_save_failed", error=str(exc)[:200])
        return None


def _discovery_snapshot_row_to_item(row):
    summary = {}
    try:
        summary = json.loads(row["summary_json"] or "{}")
    except Exception:
        summary = {}
    form = {}
    try:
        form = json.loads(row["form_json"] or "{}")
    except Exception:
        form = {}
    return {
        "id": row["id"],
        "job_id": row["job_id"] or "",
        "platform": row["platform"],
        "platform_name": row["platform_name"] or PLATFORM_NAMES.get(row["platform"], row["platform"]),
        "browser_mode": row["browser_mode"] or "",
        "risk_level": row["risk_level"] or "",
        "target_count": row["target_count"] or 0,
        "actual_count": row["actual_count"] or 0,
        "post_count": row["post_count"] or 0,
        "media_count": row["media_count"] or 0,
        "comment_count": row["comment_count"] or 0,
        "duration_ms": row["duration_ms"] or 0,
        "created_at": row["created_at"] or "",
        "msg": summary.get("msg") or "",
        "titles": summary.get("titles") or [],
        "warnings": summary.get("warnings") or [],
        "filter_result": summary.get("filter_result") or None,
        "shortfall": summary.get("shortfall"),
        "form": form,
    }


def _run_discovery_job(job_id, data):
    started_at = time.time()
    _discovery_job_update(job_id, status="running", started_at=started_at, msg="抓取任务已启动")
    try:
        with app.app_context():
            result, status_code = _run_discovery_browse(data, job_id=job_id)
        if status_code >= 400 or not result.get("ok"):
            _discovery_job_update(
                job_id,
                status="error",
                error=result.get("detail") or result.get("msg") or "抓取失败",
                result=result,
                finished_at=time.time(),
                msg=result.get("detail") or "抓取失败",
            )
            return
        finished_at = time.time()
        if isinstance(result, dict):
            result["analysis_payload"] = build_discovery_analysis_payload(
                result,
                started_at=started_at,
                finished_at=finished_at,
                job_id=job_id,
            )
        _discovery_job_update(
            job_id,
            status="done",
            result=result,
            posts=result.get("posts") or [],
            progress=result.get("progress") or [],
            actual_count=result.get("actual_count") or len(result.get("posts") or []),
            target_count=result.get("target_count"),
            shortfall=result.get("shortfall"),
            finished_at=finished_at,
            msg=result.get("msg") or "抓取完成",
        )
        # 每轮结果都留档（重启不丢、不覆盖历史）
        snapshot_id = _save_discovery_snapshot(job_id, data, result, started_at, finished_at)
        if snapshot_id:
            _discovery_job_update(job_id, snapshot_id=snapshot_id)
    except Exception as exc:
        app_log("error", "discovery.job_failed", job_id=job_id, error=str(exc))
        _discovery_job_update(
            job_id,
            status="error",
            error=str(exc),
            finished_at=time.time(),
            msg="抓取任务异常: %s" % str(exc),
        )


def find_chrome_page_by_url(url, timeout=12, exclude_ids=None):
    return find_chrome_page_by_url_on_port(url, timeout=timeout, port=CHROME_REMOTE_DEBUGGING_PORT, exclude_ids=exclude_ids)


def get_chrome_pages_for_port(port):
    url = "http://127.0.0.1:%d/json" % int(port)
    try:
        with _chrome_http_open(url, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError("无法连接 Chrome 调试端口 %s: %s" % (port, exc))


def wait_for_chrome_debug_port_for(port, timeout=15):
    deadline = time.time() + timeout
    last_error = None
    while time.time() < deadline:
        try:
            pages = get_chrome_pages_for_port(port)
            return pages
        except RuntimeError as exc:
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(str(last_error or "Chrome 调试端口 %s 启动超时" % port))


def find_chrome_page_by_url_on_port(url, timeout=12, port=CHROME_REMOTE_DEBUGGING_PORT, exclude_ids=None):
    started_at = time.time()
    deadline = time.time() + timeout
    target = urllib.parse.urlparse(url)
    target_host = target.netloc
    target_path = (target.path or "/").rstrip("/") or "/"
    exclude_ids = set(exclude_ids or [])
    last_page = None
    path_page = None
    fallback_last_page = None
    fallback_path_page = None
    while time.time() < deadline:
        pages = [p for p in get_chrome_pages_for_port(port) if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
        for page in pages:
            page_url = page.get("url") or ""
            is_excluded = page.get("id") in exclude_ids
            if page_url.rstrip("/") == url.rstrip("/"):
                if is_excluded:
                    fallback_path_page = fallback_path_page or page
                    continue
                return page
            parsed = urllib.parse.urlparse(page_url)
            if target_host and parsed.netloc == target_host:
                page_path = (parsed.path or "/").rstrip("/") or "/"
                if is_excluded:
                    if page_path == target_path:
                        fallback_path_page = fallback_path_page or page
                    fallback_last_page = fallback_last_page or page
                    continue
                if page_path == target_path:
                    path_page = page
                last_page = page
        if path_page and time.time() - started_at >= 0.8:
            return path_page
        if last_page and time.time() - started_at >= 2.0:
            return last_page
        time.sleep(0.5)
    if path_page:
        return path_page
    if last_page:
        return last_page
    if fallback_path_page:
        return fallback_path_page
    if fallback_last_page:
        return fallback_last_page
    raise RuntimeError("未找到可控制的发现页，请确认 Chrome 已打开")


def create_chrome_page_on_port(url, port):
    create_url = "http://127.0.0.1:%d/json/new?%s" % (int(port), urllib.parse.quote(url, safe=""))
    request_obj = urllib.request.Request(create_url, method="PUT")
    try:
        with _chrome_http_open(request_obj, timeout=8) as response:
            page = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError("无法在 Chrome 调试端口创建页面: " + str(exc))
    if not page.get("webSocketDebuggerUrl"):
        raise RuntimeError("Chrome 已启动但未返回可控制页面")
    return page


def hide_chrome_page_window(page):
    try:
        bounds = send_chrome_command(page["webSocketDebuggerUrl"], "Browser.getWindowForTarget", {}, timeout=5)
        window_id = bounds.get("result", {}).get("windowId")
        if window_id is None:
            return {"ok": False, "reason": "missing_window_id"}
        send_chrome_command(page["webSocketDebuggerUrl"], "Browser.setWindowBounds", {
            "windowId": window_id,
            "bounds": {
                "left": -32000,
                "top": -32000,
                "width": 1365,
                "height": 900,
                "windowState": "normal",
            },
        }, timeout=5)
        return {"ok": True, "windowId": window_id, "mode": "offscreen"}
    except Exception as exc:
        return {"ok": False, "reason": "hide_failed", "error": str(exc)[:220]}


def show_chrome_page_window_for_capture(page):
    try:
        bounds = send_chrome_command(page["webSocketDebuggerUrl"], "Browser.getWindowForTarget", {}, timeout=5)
        window_id = bounds.get("result", {}).get("windowId")
        if window_id is None:
            return {"ok": False, "reason": "missing_window_id"}
        send_chrome_command(page["webSocketDebuggerUrl"], "Browser.setWindowBounds", {
            "windowId": window_id,
            "bounds": {
                "left": 0,
                "top": 0,
                "width": 1365,
                "height": 900,
                "windowState": "normal",
            },
        }, timeout=5)
        return {"ok": True, "windowId": window_id, "mode": "capture_visible"}
    except Exception as exc:
        return {"ok": False, "reason": "show_failed", "error": str(exc)[:220]}


def _find_available_local_port(start=9335, span=200):
    import socket
    for _ in range(30):
        port = start + random.randint(0, span)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
            return port
        except Exception:
            pass
        finally:
            try:
                sock.close()
            except Exception:
                pass
    return start + random.randint(span + 1, span + 400)


def open_discovery_headless_chrome(url):
    chrome_binary = _find_chrome_binary()
    port = _find_available_local_port()
    user_data_dir = os.path.join(DATA_DIR, "discovery-headless-profile-%s-%s" % (os.getpid(), int(time.time() * 1000)))
    os.makedirs(user_data_dir, exist_ok=True)
    chrome_args = [
        chrome_binary,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--window-size=1365,900",
        "--user-data-dir=" + user_data_dir,
        "--remote-debugging-port=%d" % port,
        "--remote-allow-origins=*",
        "--disable-blink-features=AutomationControlled",
        url,
    ]
    try:
        proc = subprocess.Popen(chrome_args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise RuntimeError("无法启动无头 Chrome: " + str(exc))
    return {
        "ok": True,
        "browser": "Google Chrome Headless",
        "url": url,
        "user_data_dir": user_data_dir,
        "remote_debugging_port": port,
        "headless": True,
    }, proc, port


def open_discovery_hidden_chrome(url):
    chrome_binary = _find_chrome_binary()
    port = _find_available_local_port()
    user_data_dir = os.path.join(DATA_DIR, "discovery-hidden-profile-%s-%s" % (os.getpid(), int(time.time() * 1000)))
    os.makedirs(user_data_dir, exist_ok=True)
    chrome_args = [
        chrome_binary,
        "--disable-gpu",
        "--no-sandbox",
        "--window-size=1365,900",
        "--window-position=-32000,-32000",
        "--user-data-dir=" + user_data_dir,
        "--remote-debugging-port=%d" % port,
        "--remote-allow-origins=*",
        "--disable-blink-features=AutomationControlled",
        "--new-window",
        url,
    ]
    try:
        proc = subprocess.Popen(chrome_args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise RuntimeError("无法启动隐藏有头 Chrome: " + str(exc))
    return {
        "ok": True,
        "browser": "Google Chrome Hidden",
        "url": url,
        "user_data_dir": user_data_dir,
        "remote_debugging_port": port,
        "headless": False,
        "hidden": True,
    }, proc, port


def close_discovery_headless_chrome(proc, open_result=None):
    if not proc:
        return {"ok": False, "reason": "missing_process"}
    try:
        proc.terminate()
        proc.wait(timeout=3)
        try:
            import shutil
            shutil.rmtree((open_result or {}).get("user_data_dir") or "", ignore_errors=True)
        except Exception:
            pass
        reason = "hidden_done" if (open_result or {}).get("hidden") else "headless_done"
        return {"ok": True, "reason": reason, "remote_debugging_port": (open_result or {}).get("remote_debugging_port")}
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            import shutil
            shutil.rmtree((open_result or {}).get("user_data_dir") or "", ignore_errors=True)
        except Exception:
            pass
        reason = "hidden_killed" if (open_result or {}).get("hidden") else "headless_killed"
        return {"ok": False, "reason": reason, "remote_debugging_port": (open_result or {}).get("remote_debugging_port")}


# ── 账号管理里粘的那份 Cookie，注入给发现/抓取用的浏览器 ───────────────────
# 为什么需要：发现/抓取从来只靠自己开的浏览器——
#   headed/hidden = 专用发帖 Chrome 的 profile 登录态；
#   headless      = 每次全新临时 profile（**必然未登录**）。
# 用户在账号管理粘好的 Cookie 完全没被用上，于是「粘了 Cookie 还是未登录」。
# 这里把那份 Cookie 实测有效后注入当前页面，再重载，让发现流真的带登录态。
#
# 域映射只能手工给：Cookie 串是从 DevTools 整行复制的，没有 domain/path 信息，
# 而 setCookies 必须给域。给错域等于没注入，给宽了（如 .com）会污染别的站点。
DISCOVERY_COOKIE_DOMAINS = {
    "xiaohongshu": ".xiaohongshu.com",
    "toutiao":     ".toutiao.com",
    "zhihu":       ".zhihu.com",
    "bilibili":    ".bilibili.com",
    "baijiahao":   ".baidu.com",
}


def _discovery_saved_cookie(platform):
    """取账号管理里存的那份 Cookie，并且**先实测有效**才返回。

    无效 / 判不出来一律不用：专用 Chrome 里可能本来是登录的，
    拿一份过期 Cookie 覆盖同名项只会把好的登录态弄坏。
    """
    if platform not in DISCOVERY_COOKIE_DOMAINS:
        return "", "no_domain"
    try:
        cookie = (platform_cookie_text(platform) or "").strip()
    except Exception as exc:                           # noqa: BLE001
        app_log("warn", "discovery.cookie_read_failed", platform=platform, error=str(exc)[:160])
        return "", "read_failed"
    if not cookie:
        return "", "empty"
    probe = COOKIE_PROBE_FUNCS.get(platform)
    if not probe:
        return "", "no_probe"
    try:
        res = probe(cookie) or {}
    except Exception as exc:                           # noqa: BLE001
        app_log("warn", "discovery.cookie_probe_failed", platform=platform, error=str(exc)[:160])
        return "", "probe_error"
    if res.get("valid") is not True:
        app_log("info", "discovery.cookie_not_used", platform=platform,
                why=str(res.get("msg") or "")[:120])
        return "", "invalid"
    return cookie, "ok"


def _discovery_apply_saved_cookie(page, platform, job_id=None):
    """把有效的已存 Cookie 灌进当前标签页并重载。返回 {ok, reason/count, domain}。"""
    if not page:
        return {"ok": False, "reason": "no_page"}
    cookie, why = _discovery_saved_cookie(platform)
    if not cookie:
        return {"ok": False, "reason": why}
    domain = DISCOVERY_COOKIE_DOMAINS[platform]
    pairs = platform_cookie_pairs(cookie)
    items = [{"name": n, "value": v, "domain": domain, "path": "/"}
             for n, v in pairs.items() if n and v]
    if not items:
        return {"ok": False, "reason": "no_pairs"}
    ws_url = page.get("webSocketDebuggerUrl") or ""
    try:
        # setCookies 一次批量下发；注意此时页面可能已加载完成，必须紧跟一次 reload
        send_chrome_command(ws_url, "Network.setCookies", {"cookies": items}, timeout=20)
        send_chrome_command(ws_url, "Page.reload", {"ignoreCache": False}, timeout=15)
    except Exception as exc:                           # noqa: BLE001
        app_log("warn", "discovery.cookie_inject_failed", platform=platform,
                error=str(exc)[:180])
        return {"ok": False, "reason": "cdp_error"}
    try:
        wait_for_discovery_page_ready(page, PLATFORM_DISCOVERY_URLS.get(platform, ""), timeout=15)
    except Exception:
        pass
    # reload 只是 readyState 就绪：小红书首屏瀑布流是异步拉的，DOM 里卡片还空着就开抓 = 抓到 0 条。
    # 这里盯「正文文字量」当渲染完成信号，最多等 18 秒，等不到也照旧往下走（交给上层报 0 条）。
    deadline = time.time() + 18
    while time.time() < deadline:
        try:
            info = send_chrome_command(ws_url, "Runtime.evaluate", {
                "expression": ("(() => { const t = document.body.innerText || '';"
                               " return JSON.stringify({ tl: t.length,"
                               " cards: document.querySelectorAll('.note-item, section.note-item').length,"
                               " ready: document.readyState }); })()"),
                "returnByValue": True, "awaitPromise": True,
            }, timeout=10).get("result", {}).get("result", {}).get("value") or "{}"
            info = json.loads(info)
            if info.get("tl", 0) > 800 and int(info.get("cards") or 0) >= 3:
                break
        except Exception:
            break
        time.sleep(1.5)
    app_log("info", "discovery.cookie_injected", platform=platform,
            count=len(items), domain=domain)
    try:
        state = send_chrome_command(ws_url, "Runtime.evaluate", {
            "expression": ("(() => { const s = window.__INITIAL_STATE__ || {};"
                           " const u = s.user || {};"
                           " return JSON.stringify({ loggedIn: u.loggedIn,"
                           " nick: (u.userInfo && u.userInfo.nickname) || '',"
                           " text_len: (document.body.innerText || '').length,"
                           " note_links: document.querySelectorAll('a[href*=\"/explore/\"]').length,"
                           " note_items: document.querySelectorAll('.note-item, section.note-item').length,"
                           " url: location.href.slice(0, 60) }); })()"),
            "returnByValue": True, "awaitPromise": True,
        }, timeout=15).get("result", {}).get("result", {}).get("value")
        app_log("info", "discovery.cookie_state", platform=platform, state=str(state)[:300])
    except Exception:
        pass
    return {"ok": True, "count": len(items), "domain": domain}


def discovery_page_state(page):
    return send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": "(() => ({title: document.title, url: location.href, readyState: document.readyState, scrollY: Math.round(window.scrollY || document.documentElement.scrollTop || 0), w: window.innerWidth || 1280, h: window.innerHeight || 800}))()",
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=10).get("result", {}).get("result", {}).get("value") or {}


def wait_for_discovery_page_ready(page, expected_url="", timeout=12):
    deadline = time.time() + timeout
    expected_host = urllib.parse.urlparse(expected_url or "").netloc
    last_state = {}
    while time.time() < deadline:
        try:
            state = discovery_page_state(page)
            last_state = state
            current_url = state.get("url") or ""
            if current_url and current_url != "about:blank":
                if not expected_host or expected_host in current_url:
                    if state.get("readyState") in ("interactive", "complete"):
                        return state
        except Exception:
            pass
        time.sleep(0.4)
    return last_state


def _to_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "y", "on")


def _clean_discovery_text(value, limit=500):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if limit and len(text) > limit:
        return text[:limit].rstrip() + "..."
    return text


def _is_text_heavy_image_item(item):
    if not isinstance(item, dict):
        return False
    if str(item.get("type") or "").strip().lower() != "image":
        return False
    text = _clean_discovery_text(" ".join(str(item.get(key) or "") for key in (
        "alt",
        "title",
        "aria_label",
        "description",
        "ocr_text",
        "text",
    )), limit=400)
    compact = re.sub(r"\s+", "", text)
    if len(compact) >= 45:
        return True
    if len(re.findall(r"[\u4e00-\u9fff]", compact)) >= 24:
        return True
    return bool(re.search(r"(长按|扫码|二维码|关注|全文|截图|聊天记录|声明|通知|公告|第[一二三四五六七八九十0-9]+条)", compact))


def _clean_discovery_media_items(value, limit=30, drop_text_heavy_images=False):
    result = []
    if not isinstance(value, list):
        return result
    for item in value[:limit]:
        if not isinstance(item, dict):
            continue
        media_type = str(item.get("type") or "").strip().lower()
        if media_type not in ("image", "video"):
            continue
        if drop_text_heavy_images and _is_text_heavy_image_item(item):
            continue
        url = _clean_discovery_text(item.get("url"), 1000)
        poster = _clean_discovery_text(item.get("poster"), 1000)
        if media_type == "image" and (
            url.startswith("data:image/svg")
            or url.startswith("data:image/gif")
            or url == "about:blank"
        ):
            continue
        # blob:/data: 是抓取时页面内的临时对象，保存下来必然裂图
        if url.startswith("blob:") or (url.startswith("data:") and media_type == "video"):
            continue
        if poster.startswith("blob:") or poster.startswith("data:"):
            poster = ""
        if not url and not poster:
            continue
        frame_data_url = str(item.get("frame_data_url") or "")
        if frame_data_url and (not frame_data_url.startswith("data:image/") or len(frame_data_url) > 900000):
            frame_data_url = ""
        result.append({
            "type": media_type,
            "url": url,
            "poster": poster,
            "frame_data_url": frame_data_url,
            "alt": _clean_discovery_text(item.get("alt"), 160),
            "width": item.get("width") if isinstance(item.get("width"), int) else None,
            "height": item.get("height") if isinstance(item.get("height"), int) else None,
        })
    return [item for item in result if item.get("url") or item.get("poster") or item.get("frame_data_url")]


def _clean_discovery_string_list(value, limit=8, text_limit=80):
    result = []
    if not isinstance(value, list):
        return result
    seen = set()
    for item in value:
        text = _clean_discovery_text(item, text_limit)
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
        if len(result) >= limit:
            break
    return result


def _clean_discovery_source_text(value, limit=5000):
    text = str(value or "").replace("\u00a0", " ")
    if not text.strip():
        return ""
    text = re.split(
        r"(?:查看全部\s*\d*\s*条评论|请先\s*登录\s*后发表评论|热门评论|全部评论|相关推荐|"
        r"TA的热门作品|相关视频|更多精彩|最新评论|写下你的评论|发表评论|打开今日头条)",
        text,
        maxsplit=1,
    )[0]
    text = re.sub(r"\r\n?", "\n", text)
    lines = []
    seen = set()
    noisy_patterns = [
        r"^(登录|注册|搜索|首页|推荐|关注|热榜|视频|图片|问答|发布|消息|反馈|下载|顶部|打开)$",
        r"^(赞|点赞|评论|收藏|分享|举报|阅读|浏览|播放|粉丝|关注者)\s*[\d.,万亿kKmMwW-]*$",
        r"^(查看全部.*评论|请先.*登录.*评论|热门评论|全部评论|相关推荐|TA的热门作品|相关视频|更多精彩|最新评论)$",
        r"^(收起|展开|复制链接|举报|不感兴趣|写评论|发表评论|回复|热评|置顶)$",
        r"^(官方账号|官方帐号|已认证|认证|关注|已关注|粉丝\s*[\d.,万亿kKmMwW]+)$",
    ]
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        if len(line) <= 1:
            continue
        if any(re.search(pattern, line, re.IGNORECASE) for pattern in noisy_patterns):
            continue
        if re.match(r"^[\d.,万亿kKmMwW]+\s*(赞|评论|收藏|分享|阅读|浏览|播放)$", line):
            continue
        if len(line) <= 28 and re.search(r"(评论|收藏|分享|举报|点赞|关注|粉丝|认证|官方账号|官方帐号|相关推荐|热门评论)", line):
            continue
        key = line.lower()
        if key in seen:
            continue
        seen.add(key)
        lines.append(line)
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > limit:
        text = text[:limit].rstrip()
    return text


def _is_blocked_xiaohongshu_post(post):
    if not isinstance(post, dict):
        return False
    if str(post.get("platform") or "").strip().lower() != "xiaohongshu":
        return False
    text = _clean_discovery_text(" ".join([
        str(post.get("title") or ""),
        str(post.get("snippet") or ""),
        str(post.get("source_text") or ""),
        str(post.get("raw_text") or ""),
    ]), 3000)
    if not text:
        return False
    blocked_markers = (
        "当前笔记暂时无法浏览",
        "请打开小红书App扫码查看",
        "小红书如何扫码",
        "返回首页",
    )
    if not any(marker in text for marker in blocked_markers):
        return False
    meaningful = re.sub(r"(网页版|创作中心|业务合作|发现|RED|直播|发布|通知|登录|问题反馈|返回首页|活动)", "", text)
    meaningful = re.sub(r"沪ICP[^|。]*|营业执照|增值电信业务经营许可证|违法不良信息举报电话|©\s*2014-2026|行吟信息科技.*", "", meaningful)
    return "当前笔记暂时无法浏览" in text or len(re.sub(r"\s+", "", meaningful)) < 80


def _is_blocked_weixin_video_post(post):
    if not isinstance(post, dict):
        return False
    if str(post.get("platform") or "").strip().lower() != "weixin_video":
        return False
    url = str(post.get("url") or "")
    text = _clean_discovery_text(" ".join([
        str(post.get("title") or ""),
        str(post.get("snippet") or ""),
        str(post.get("source_text") or ""),
        str(post.get("raw_text") or ""),
    ]), 2000)
    login_markers = (
        "多人运营",
        "可邀请设置20个运营者微信号",
        "共同发表和管理视频号",
        "扫码登录",
        "视频号助手",
    )
    if "channels.weixin.qq.com/login" in url:
        return True
    return any(marker in text for marker in login_markers) and not (
        post.get("author") or post.get("media_items") or post.get("score") is not None or post.get("comments") is not None
    )


def _clean_tiktok_source_text(value, author="", title="", limit=5000):
    text = str(value or "").replace("\u00a0", " ")
    if not text.strip():
        return ""
    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r"\n\s+", "\n", text).strip()
    # TikTok often renders caption, translation button, music, progress and
    # metrics inside one DOM text block. Keep the caption; drop UI chrome.
    cut_patterns = [
        r"\s*(?:查看翻译|See translation|View translation)\b.*$",
        r"\s*(?:original sound|sonido original|som original|son original|原声|原创音乐)\s*[-–—].*$",
        r"\s*\d{1,2}:\d{2}\s*/\s*\d{1,2}:\d{2}.*$",
    ]
    for pattern in cut_patterns:
        text = re.sub(pattern, "", text, flags=re.I | re.S).strip()
    text = re.sub(
        r"(?:\s+[\d.,]+[kKmMbBwW万亿]?){2,}\s*(?:收起|展开|展开全文|more|less)?\s*$",
        "",
        text,
        flags=re.I,
    ).strip()
    text = re.sub(r"\s*(?:收起|展开|展开全文|more|less)\s*$", "", text, flags=re.I).strip()

    author_candidates = []
    for raw in (author,):
        raw_text = _clean_discovery_text(raw, 160)
        if raw_text:
            author_candidates.extend([
                raw_text,
                raw_text.lstrip("@"),
                "@" + raw_text.lstrip("@"),
            ])
    cleaned_author_candidates = []
    for item in author_candidates:
        item = re.sub(r"\s+", " ", item or "").strip()
        if item and item not in cleaned_author_candidates:
            cleaned_author_candidates.append(item)
    for item in sorted(cleaned_author_candidates, key=len, reverse=True):
        escaped = re.escape(item)
        text = re.sub(r"^%s\s+" % escaped, "", text, flags=re.I).strip()

    lines = []
    seen = set()
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        if re.search(r"(?:查看翻译|See translation|View translation|original sound|sonido original)", line, re.I):
            line = re.split(r"(?:查看翻译|See translation|View translation|original sound|sonido original)", line, maxsplit=1, flags=re.I)[0].strip()
        if not line:
            continue
        if re.match(r"^\d{1,2}:\d{2}\s*/\s*\d{1,2}:\d{2}", line):
            continue
        if re.match(r"^(?:收起|展开|展开全文|more|less)$", line, re.I):
            continue
        if re.match(r"^[\d.,]+[kKmMbBwW万亿]?$", line):
            continue
        if re.match(r"^[\d.,kKmMbBwW万亿]+\s*(?:likes?|comments?|shares?|views?|plays?|赞|评论|分享|播放)$", line, re.I):
            continue
        key = line.lower()
        if key in seen:
            continue
        seen.add(key)
        lines.append(line)
    text = "\n".join(lines).strip()
    if not text:
        return ""
    text = _clean_discovery_source_text(text, limit)
    if len(text) > limit:
        text = text[:limit].rstrip()
    return text


def _title_from_discovery_text(*values):
    for value in values:
        text = _clean_discovery_source_text(value, 600)
        if not text:
            continue
        for line in text.splitlines():
            line = _clean_discovery_text(line, 180)
            if len(line) >= 2 and line.lower() not in ("tiktok", "tiktok video"):
                return line
        compact = _clean_discovery_text(text, 180)
        if compact and compact.lower() not in ("tiktok", "tiktok video"):
            return compact
    return ""


def wait_for_discovery_text_signal(page, pattern, timeout=5):
    deadline = time.time() + max(0.5, float(timeout or 5))
    expression = """
(() => {
  const text = String(document.body && (document.body.innerText || document.body.textContent) || '').replace(/\\s+/g, ' ').trim();
  const pattern = new RegExp(%s);
  return { ok: pattern.test(text), text_len: text.length, title: document.title, url: location.href };
})()
""" % json.dumps(str(pattern or "."))
    last = {}
    while time.time() < deadline:
        try:
            last = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=4).get("result", {}).get("result", {}).get("value") or {}
            if last.get("ok"):
                return last
        except Exception:
            pass
        time.sleep(0.35)
    return last


def wait_for_tiktok_feed_ready(page, timeout=28, min_video_links=1):
    deadline = time.time() + max(3.0, float(timeout or 28))
    last = {}
    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const anchors = Array.from(document.querySelectorAll('a[href]'));
  const videoLinks = anchors
    .map(a => a.href || a.getAttribute('href') || '')
    .filter(href => /tiktok\.com\/@[^/]+\/video\/\d+/.test(href) || /\/@[^/]+\/video\/\d+/.test(href));
	  const videos = Array.from(document.querySelectorAll('video'));
	  const descNodes = Array.from(document.querySelectorAll('[data-e2e*="video-desc"], [class*="video-desc"], [class*="DivVideoDesc"]'));
	  const bodyText = clean(document.body && (document.body.innerText || document.body.textContent) || '');
	  const scriptText = Array.from(document.scripts || []).map(s => s && s.textContent || '').join('\n').slice(0, 900000);
	  const structuredItems = (
	    /ItemModule|itemStruct|aweme_id|awemeId|diggCount|playCount|commentCount|shareCount|uniqueId/.test(scriptText) ||
	    /\/@[^/]+\/video\/\d{8,25}/.test(scriptText) ||
	    Boolean(window.SIGI_STATE || window.__SIGI_STATE__)
	  );
	  const title = document.title || '';
	  const url = location.href;
	  const challenge = /captcha|challenge|verify|验证|机器人|稍后再试|Too many requests/i.test(bodyText + ' ' + url + ' ' + title);
	  const login = /Log in|Sign up|登录|注册/i.test(bodyText) && !videoLinks.length && !videos.length;
		  const ok = videoLinks.length >= %d || videos.length > 0 || descNodes.length >= 1 || structuredItems;
	  return {
	    ok,
	    video_links: videoLinks.length,
	    videos: videos.length,
	    desc_nodes: descNodes.length,
	    structured_items: Boolean(structuredItems),
	    body_len: bodyText.length,
    title,
    url,
    readyState: document.readyState,
    challenge,
    login,
    sample: bodyText.slice(0, 180),
  };
})()
""" % max(1, int(min_video_links or 1))
    while time.time() < deadline:
        try:
            last = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=6).get("result", {}).get("result", {}).get("value") or {}
            if last.get("ok"):
                return last
            if last.get("challenge"):
                return last
        except Exception as exc:
            last = {"ok": False, "error": str(exc)[:220]}
        time.sleep(0.75)
    return last


def reset_tiktok_to_home(page, timeout=18):
    home_url = PLATFORM_DISCOVERY_URLS.get("tiktok") or "https://www.tiktok.com/"
    result = {"ok": False, "target_url": home_url}
    if not page or not page.get("webSocketDebuggerUrl"):
        result["error"] = "missing_page"
        return result
    try:
        before = discovery_page_state(page)
        result["before"] = before
    except Exception as exc:
        result["before_error"] = str(exc)[:180]
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Page.navigate", {"url": home_url}, timeout=10)
    except Exception as exc:
        result["navigate_error"] = str(exc)[:180]
    deadline = time.time() + max(3.0, float(timeout or 18))
    last = {}
    expression = r"""
(() => {
  const url = String(location.href || '');
  const path = String(location.pathname || '');
  const links = Array.from(document.querySelectorAll('a[href]')).map(a => a.href || a.getAttribute('href') || '');
  const videoLinks = links.filter(href => /tiktok\.com\/@[^/]+\/video\/\d+/.test(href) || /\/@[^/]+\/video\/\d+/.test(href));
  const hasSidebar = !!document.querySelector('[data-e2e="nav-profile"], [data-e2e="nav-home"], nav, aside');
  const hasVideo = document.querySelectorAll('video').length > 0;
  const onVideoDetail = /\/@[^/]+\/video\/\d+/.test(path) || /\/video\/\d+/.test(path);
  return {
    ok: !onVideoDetail && (/^\/(foryou)?\/?$/.test(path) || url === 'https://www.tiktok.com/' || url === 'https://www.tiktok.com') && (hasSidebar || hasVideo || videoLinks.length > 0),
    url,
    path,
    onVideoDetail,
    hasSidebar,
    hasVideo,
    videoLinks: videoLinks.length,
    readyState: document.readyState,
    title: document.title || ''
  };
})()
"""
    while time.time() < deadline:
        try:
            last = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=4).get("result", {}).get("result", {}).get("value") or {}
            if last.get("ok"):
                result.update(last)
                result["ok"] = True
                return result
        except Exception as exc:
            last = {"error": str(exc)[:180]}
        time.sleep(0.4)
    result.update(last if isinstance(last, dict) else {})
    return result


def capture_tiktok_visible_frame(page, max_bytes=900000, browser_mode="headed"):
    if not page or not page.get("webSocketDebuggerUrl"):
        return ""
    hidden = str(browser_mode or "").strip().lower() == "hidden"
    try:
        canvas_frame = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": r"""
(() => {
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width >= 120 && r.height >= 160 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const videos = Array.from(document.querySelectorAll('video')).filter(visible).map(video => {
    const r = video.getBoundingClientRect();
    const area = Math.max(0, Math.min(r.right, window.innerWidth) - Math.max(r.left, 0)) * Math.max(0, Math.min(r.bottom, window.innerHeight) - Math.max(r.top, 0));
    return {video, area};
  }).sort((a, b) => b.area - a.area);
  const video = videos[0] && videos[0].video;
  if (!video || video.readyState < 2) return '';
  try {
    const r = video.getBoundingClientRect();
    const sourceW = video.videoWidth || Math.round(r.width) || 360;
    const sourceH = video.videoHeight || Math.round(r.height) || 640;
    const scale = Math.min(1, 640 / Math.max(sourceW, sourceH));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(sourceW * scale));
    canvas.height = Math.max(1, Math.round(sourceH * scale));
    const ctx = canvas.getContext('2d');
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/jpeg', 0.72);
  } catch (_) {
    return '';
  }
})()
""",
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=8).get("result", {}).get("result", {}).get("value") or ""
        if isinstance(canvas_frame, str) and canvas_frame.startswith("data:image/") and len(canvas_frame) <= max_bytes:
            return canvas_frame
        box = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": r"""
(() => {
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width >= 120 && r.height >= 160 && s.display !== 'none' && s.visibility !== 'hidden' && r.bottom > 0 && r.right > 0 && r.top < window.innerHeight && r.left < window.innerWidth;
  };
  const videos = Array.from(document.querySelectorAll('video')).filter(visible).map(video => {
    const r = video.getBoundingClientRect();
    const area = Math.max(0, Math.min(r.right, window.innerWidth) - Math.max(r.left, 0)) * Math.max(0, Math.min(r.bottom, window.innerHeight) - Math.max(r.top, 0));
    return {x: Math.max(0, r.left), y: Math.max(0, r.top), width: Math.min(r.width, window.innerWidth), height: Math.min(r.height, window.innerHeight), area};
  }).sort((a, b) => b.area - a.area);
  const first = videos[0];
  if (!first) return {ok: false, reason: 'no_visible_video'};
  const scale = Math.min(1, 640 / Math.max(first.width, first.height));
  return {
    ok: true,
    clip: {
      x: Math.max(0, first.x),
      y: Math.max(0, first.y),
      width: Math.max(80, first.width),
      height: Math.max(80, first.height),
      scale
    }
  };
})()
""",
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=5).get("result", {}).get("result", {}).get("value") or {}
        clip = box.get("clip") if isinstance(box, dict) else None
        if not (box.get("ok") and isinstance(clip, dict)):
            return ""
        shot = send_chrome_command(page["webSocketDebuggerUrl"], "Page.captureScreenshot", {
            "format": "jpeg",
            "quality": 72,
            "clip": {
                "x": max(0, float(clip.get("x") or 0)),
                "y": max(0, float(clip.get("y") or 0)),
                "width": max(80, float(clip.get("width") or 320)),
                "height": max(80, float(clip.get("height") or 480)),
                "scale": max(0.1, min(1.0, float(clip.get("scale") or 1))),
            },
            "fromSurface": True,
            "captureBeyondViewport": False,
        }, timeout=8).get("result", {})
        data = shot.get("data") if isinstance(shot, dict) else ""
        if not data:
            return ""
        data_url = "data:image/jpeg;base64," + data
        return data_url if len(data_url) <= max_bytes else ""
    except Exception as exc:
        app_log("warn", "discovery.tiktok_frame_capture_failed", browser_mode=browser_mode, hidden=hidden, error=str(exc)[:180])
        return ""


def wait_for_tiktok_sidebar_ready(page, timeout=24):
    deadline = time.time() + max(2.0, float(timeout or 24))
    last = {}
    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 28 && r.height > 18 && s.display !== 'none' && s.visibility !== 'hidden' && r.left < Math.max(360, window.innerWidth * 0.36);
  };
  const navNodes = Array.from(document.querySelectorAll('nav, aside, [role="navigation"], [data-e2e*="nav"], [data-e2e*="sidebar"], [class*="Side"], [class*="side"], [class*="Nav"], [class*="nav"]'))
    .filter(visible);
  const linkNodes = Array.from(document.querySelectorAll('a[href], button, [role="button"]')).filter(visible);
  const text = clean(navNodes.map(el => el.innerText || el.textContent || '').join(' ') || document.body && (document.body.innerText || document.body.textContent) || '');
  const leftText = clean(linkNodes
    .filter(el => {
      const r = el.getBoundingClientRect();
      return r.left < Math.max(340, window.innerWidth * 0.34);
    })
    .map(el => el.innerText || el.textContent || el.getAttribute('aria-label') || el.getAttribute('title') || '')
    .join(' '));
  const source = clean(text + ' ' + leftText);
  const hasNavText = /(For You|Following|Friends|Explore|LIVE|Profile|More|Home|推荐|关注|朋友|探索|直播|个人资料|更多|首页)/i.test(source);
  const videoCount = document.querySelectorAll('video').length;
  const ok = navNodes.length > 0 && hasNavText;
  return {
    ok,
    nav_count: navNodes.length,
    left_link_count: linkNodes.length,
    video_count: videoCount,
    title: document.title || '',
    url: location.href,
    readyState: document.readyState,
    sample: source.slice(0, 240),
  };
})()
"""
    while time.time() < deadline:
        try:
            last = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=5).get("result", {}).get("result", {}).get("value") or {}
            if last.get("ok"):
                return last
        except Exception as exc:
            last = {"ok": False, "error": str(exc)[:220]}
        time.sleep(0.45)
    return last


def wait_for_tiktok_video_info_ready(page, timeout=18):
    deadline = time.time() + max(2.0, float(timeout or 18))
    last = {}
    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
  ].filter(Boolean).join(' '));
  const descNodes = Array.from(document.querySelectorAll('[data-e2e*="video-desc"], [class*="video-desc"], [class*="DivVideoDesc"], h1, h2, p'))
    .filter(visible)
    .map(textOf)
    .filter(text => text && text.length >= 2 && !/^(For You|Following|LIVE|Explore|Friends|Upload|Log in|Sign up|Search|Home|Profile|Inbox)$/i.test(text));
  const metricNodes = Array.from(document.querySelectorAll('[data-e2e*="like"], [data-e2e*="comment"], [data-e2e*="share"], button[aria-label], strong, span'))
    .filter(visible)
    .map(textOf)
    .filter(Boolean);
  const metricText = clean(metricNodes.join(' '));
  const hasMetrics = /(\d[\d.,]*\s*([kKmMwW万亿])?|[点赞评论分享喜欢]|likes?|comments?|shares?)/i.test(metricText);
  const anchors = Array.from(document.querySelectorAll('a[href]')).map(a => a.href || a.getAttribute('href') || '');
  const videoLinks = anchors.filter(href => /tiktok\.com\/@[^/]+\/video\/\d{8,25}/.test(href) || /\/@[^/]+\/video\/\d{8,25}/.test(href));
  const scriptText = Array.from(document.scripts || []).map(s => s && s.textContent || '').join('\n').slice(0, 900000);
  const structuredItems = /ItemModule|itemStruct|aweme_id|awemeId|diggCount|playCount|commentCount|shareCount|uniqueId/.test(scriptText) || /\/@[^/]+\/video\/\d{8,25}/.test(scriptText) || Boolean(window.SIGI_STATE || window.__SIGI_STATE__);
  const videos = Array.from(document.querySelectorAll('video')).filter(visible);
	  const ok = videos.length > 0;
  return {
    ok,
    videos: videos.length,
    desc_nodes: descNodes.length,
    has_metrics: hasMetrics,
    video_links: videoLinks.length,
    structured_items: Boolean(structuredItems),
    title: document.title || '',
    url: location.href,
    readyState: document.readyState,
    sample: clean(descNodes.concat(metricNodes).join(' ')).slice(0, 260),
  };
})()
"""
    while time.time() < deadline:
        try:
            last = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=5).get("result", {}).get("result", {}).get("value") or {}
            if last.get("ok"):
                return last
        except Exception as exc:
            last = {"ok": False, "error": str(exc)[:220]}
        time.sleep(0.45)
    return last


def _looks_foreign_text(text):
    text = str(text or "")
    if not text.strip():
        return False
    latin = len(re.findall(r"[A-Za-z]", text))
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    return latin >= 24 and latin > cjk * 2


def translate_discovery_posts(posts, platform=""):
    targets = []
    for idx, item in enumerate(posts[:20]):
        source = " ".join([
            str(item.get("title") or ""),
            str(item.get("snippet") or item.get("raw_text") or ""),
        ]).strip()
        if _looks_foreign_text(source):
            targets.append({"idx": idx, "text": _clean_discovery_text(source, 900)})
    if not targets:
        return {"ok": True, "translated_count": 0, "skipped": True}
    try:
        raw = call_glm_chat([
            {
                "role": "system",
                "content": "你是社媒内容翻译助手。把外文社媒帖子译成自然中文，只翻译用户提供文本，不扩写，不添加观点。",
            },
            {
                "role": "user",
                "content": (
                    "平台：" + (PLATFORM_NAMES.get(platform, platform) or platform) + "\n"
                    "请严格输出 JSON，且仅输出 JSON，结构为 {\"items\":[{\"idx\":0,\"translation\":\"中文翻译\"}]}。\n"
                    "待翻译文本：\n" + json.dumps(targets, ensure_ascii=False)
                ),
            },
        ], temperature=0.2, max_tokens=2200, response_format={"type": "json_object"})
        obj = parse_glm_article_json(raw, context="发现外文翻译")
        translated = 0
        for row in obj.get("items") or []:
            if not isinstance(row, dict):
                continue
            try:
                idx = int(row.get("idx"))
            except Exception:
                continue
            if 0 <= idx < len(posts):
                text = _clean_discovery_text(row.get("translation"), 700)
                if text:
                    posts[idx]["translation"] = text
                    translated += 1
        return {"ok": True, "translated_count": translated}
    except Exception as exc:
        app_log("warn", "discovery.translate_failed", platform=platform, error=str(exc))
        return {"ok": False, "translated_count": 0, "error": str(exc)}


def warmup_login_page(page, risk_level="balanced"):
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Page.bringToFront", {}, timeout=10)
    except Exception:
        pass
    first_pause = human_pause(risk_level, "step_pause")
    state = discovery_page_state(page)
    width = max(640, int(state.get("w") or 1280))
    height = max(520, int(state.get("h") or 800))
    x = random.randint(int(width * 0.42), int(width * 0.58))
    y = random.randint(int(height * 0.36), int(height * 0.62))
    hover = human_chrome_hover(page, x, y, risk_level)
    second_pause = human_pause(risk_level, "step_pause")
    return {
        "ok": True,
        "state": state,
        "hover": hover,
        "pause_seconds": round(first_pause + second_pause, 3),
    }


def extract_discovery_posts(page, platform, limit=20):
    limit = max(1, min(50, int(limit or 20)))
    expression = r"""
(() => {
  const platform = %s;
  const limit = %d;
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 24 && r.height > 16 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const absUrl = (href) => {
    try { return href ? new URL(href, location.href).href : ''; } catch (_) { return href || ''; }
  };
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    if (!raw) return null;
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const metricFromText = (text, patterns) => {
    for (const pattern of patterns) {
      const m = clean(text).match(pattern);
      if (m) {
        const n = parseNum(m[1]);
        if (n !== null) return n;
      }
    }
    return null;
  };
  const firstText = (root, selectors) => {
    for (const selector of selectors) {
      const el = root.querySelector(selector);
      const text = clean(el && (el.innerText || el.textContent));
      if (text) return text;
    }
    return '';
  };
  const firstHref = (root, selectors) => {
    for (const selector of selectors) {
      const el = root.querySelector(selector);
      const href = el && (el.href || el.getAttribute('href'));
      if (href) return absUrl(href);
    }
    return '';
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const metricFromElements = (root, names, patterns) => {
    const scope = root || document;
    const selectors = [];
    (names || []).forEach(name => {
      selectors.push(`[data-e2e="${name}"]`);
      selectors.push(`[data-e2e*="${name}"]`);
      selectors.push(`[aria-label*="${name}" i]`);
      selectors.push(`[title*="${name}" i]`);
    });
    const nodes = [];
    selectors.forEach(selector => {
      try { nodes.push(...Array.from(scope.querySelectorAll(selector))); } catch (_) {}
    });
    for (const el of nodes) {
      const direct = parseNum(textOf(el));
      if (direct !== null) return direct;
      const parentText = textOf(el.parentElement || el);
      const fromParent = metricFromText(parentText, patterns);
      if (fromParent !== null) return fromParent;
    }
    const attrText = Array.from(scope.querySelectorAll('[aria-label], [title], [data-e2e]')).slice(0, 220)
      .map(el => textOf(el))
      .join(' ');
    const fromAttrs = metricFromText(attrText, patterns);
    if (fromAttrs !== null) return fromAttrs;
    return metricFromText(textOf(scope), patterns);
  };
  const tiktokMetricRoot = (seed) => {
    let best = seed || document.body;
    let cur = seed;
    for (let depth = 0; cur && depth < 12; depth += 1, cur = cur.parentElement) {
      const rect = cur.getBoundingClientRect ? cur.getBoundingClientRect() : { width: 0, height: 0 };
      const hasVideo = !!cur.querySelector && !!cur.querySelector('video');
      const hasMetrics = !!cur.querySelector && !!cur.querySelector('[data-e2e*="like"], [data-e2e*="comment"], [data-e2e*="share"], [aria-label*="like" i], [aria-label*="comment" i], [aria-label*="share" i]');
      if (hasVideo && hasMetrics && rect.width >= 240 && rect.height >= 220) return cur;
      if (hasVideo && rect.width >= 240 && rect.height >= 220) best = cur;
    }
    return best || document.body;
  };
  const tiktokMetrics = (root, fallbackText) => {
    const scope = root || document;
    const metricText = clean([
      fallbackText || '',
      textOf(scope),
      Array.from(scope.querySelectorAll('[aria-label], [title], [data-e2e]')).slice(0, 220).map(el => textOf(el)).join(' '),
    ].join(' '));
    const scorePatterns = [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:likes?|赞|点赞)/i,
      /(?:likes?|赞|点赞)\s*([\d.,]+[kKmMwW万亿]?)/i,
    ];
    const commentPatterns = [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:comments?|评论)/i,
      /(?:comments?|评论)\s*([\d.,]+[kKmMwW万亿]?)/i,
    ];
    const sharePatterns = [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:shares?|分享)/i,
      /(?:shares?|分享)\s*([\d.,]+[kKmMwW万亿]?)/i,
    ];
    const readPatterns = [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:views?|plays?|播放|观看)/i,
      /(?:views?|plays?|播放|观看)\s*([\d.,]+[kKmMwW万亿]?)/i,
    ];
    return {
      score: metricFromElements(scope, ['like-count', 'like', 'digg'], scorePatterns) ?? metricFromText(metricText, scorePatterns),
      comments: metricFromElements(scope, ['comment-count', 'comment'], commentPatterns) ?? metricFromText(metricText, commentPatterns),
      shares: metricFromElements(scope, ['share-count', 'share'], sharePatterns) ?? metricFromText(metricText, sharePatterns),
      reads: metricFromElements(scope, ['play-count', 'view-count', 'views', 'plays'], readPatterns) ?? metricFromText(metricText, readPatterns),
    };
  };
  const mediaFromRoot = (root) => {
    const items = [];
    const add = (item) => {
      if (!item || !item.url) return;
      const key = item.type + '|' + item.url;
      if (items.some(v => (v.type + '|' + v.url) === key)) return;
      items.push(item);
    };
	    Array.from(root.querySelectorAll('img')).slice(0, 30).forEach(img => {
	      const r = img.getBoundingClientRect();
	      const src = img.currentSrc || img.src || img.getAttribute('src') || '';
	      if (!src || r.width < 40 || r.height < 40) return;
	      if (/^data:image\/gif/i.test(src)) return;
	      add({
        type: 'image',
        url: absUrl(src),
        alt: clean(img.alt || img.getAttribute('aria-label') || img.title || ''),
        width: Math.round(r.width),
        height: Math.round(r.height),
      });
    });
    Array.from(root.querySelectorAll('video')).slice(0, 4).forEach(video => {
      const r = video.getBoundingClientRect();
      const src = video.currentSrc || video.src || (video.querySelector('source') && video.querySelector('source').src) || '';
      const poster = video.poster || '';
      let frameDataUrl = '';
      try {
        if (r.width >= 40 && r.height >= 40 && video.readyState >= 2) {
          const canvas = document.createElement('canvas');
          canvas.width = Math.min(640, Math.max(1, Math.round(video.videoWidth || r.width)));
          canvas.height = Math.min(640, Math.max(1, Math.round(video.videoHeight || r.height)));
          const ctx = canvas.getContext('2d');
          ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
          frameDataUrl = canvas.toDataURL('image/jpeg', 0.72);
        }
      } catch (_) {
        frameDataUrl = '';
      }
      add({
        type: 'video',
        url: absUrl(src || poster || location.href),
        poster: poster ? absUrl(poster) : '',
        frame_data_url: frameDataUrl && frameDataUrl.length < 900000 ? frameDataUrl : '',
        width: Math.round(r.width),
        height: Math.round(r.height),
      });
    });
    return items.slice(0, 8);
  };
  const identityText = (value) => clean(String(value || '').replace(/[\u200b-\u200f\u202a-\u202e]/g, '')).toLowerCase();
  const tiktokItemKey = (item) => {
    if (!item) return '';
    const candidates = [item.identity_key, item.url];
    for (const value of candidates) {
      const text = String(value || '');
      let m = text.match(/\/@([^/]+)\/video\/(\d{8,25})/);
      if (m) return 'video:' + identityText(m[1]).replace(/^@/, '') + ':' + m[2];
      m = text.match(/tiktok-video:([^:|]+):(\d{8,25})/i);
      if (m) return 'video:' + identityText(m[1]).replace(/^@/, '') + ':' + m[2];
    }
    const title = identityText(item.title || item.source_text || item.snippet);
    const author = identityText(item.author || '').replace(/^@/, '');
    if (title && !title.startsWith('pc_web_') && author) return 'author-title:' + author + ':' + title;
    const source = String(item.identity_key || item.url || '');
    const marker = '#tiktok-';
    const idx = source.indexOf(marker);
    if (idx >= 0) {
      const parts = decodeURIComponent(source.slice(idx + marker.length)).split('|')
        .map(part => identityText(part))
        .filter(part => part && !/^(blob:|https?:\/\/|data:)/i.test(part) && !part.startsWith('pc_web_'));
      if (parts.length >= 2 && parts[1].length <= 80) return 'author-title:' + parts[1].replace(/^@/, '') + ':' + parts[0];
      if (parts[0]) return 'title:' + parts[0];
    }
    if (title && !title.startsWith('pc_web_')) return 'title-metrics:' + title + ':' + [item.score, item.comments, item.shares, item.reads].map(v => Number.isInteger(v) ? v : '-').join(':');
    return identityText(item.identity_key || item.url || item.title || '');
  };
	  const uniq = (items) => {
	    const seen = new Set();
	    return items.filter(item => {
	      const key = platform === 'tiktok' ? tiktokItemKey(item) : clean(item.identity_key || item.url || item.title || '').toLowerCase();
	      if (!key || seen.has(key)) return false;
	      seen.add(key);
	      return true;
	    });
	  };
	  const reddit = () => {
	    let nodes = Array.from(document.querySelectorAll('shreddit-post')).filter(visible);
    if (!nodes.length) {
      nodes = Array.from(document.querySelectorAll('article[data-testid="post-container"], [data-testid="post-container"], article')).filter(visible);
    }
    nodes = nodes.slice(0, limit * 3);
    const cleanRedditBody = (value, title) => {
      const titleKey = clean(title).toLowerCase();
      const seen = new Set();
      const badLine = /^(Because you['’]ve shown interest|Because you visited|Similar to|Popular on Reddit|Trending now|Promoted|Sponsored|Join|Joined|Share|Award|Reply|Vote|Upvote|Downvote|Log in|Sign up|Open menu|More options|Skip to|Sort by|Add a comment|View community info|See more)$/i;
      const metricLine = /^(\d[\d.,]*\s*)?(upvotes?|comments?|points?|replies|awards?)$/i;
      const out = [];
      String(value || '').split(/\n+/).forEach(line => {
        const text = clean(line);
        if (!text || text.length < 2) return;
        if (titleKey && text.toLowerCase() === titleKey) return;
        if (badLine.test(text)) return;
        if (metricLine.test(text)) return;
        if (/^r\/[A-Za-z0-9_]{2,30}$/.test(text) || /^u\/[A-Za-z0-9_-]{2,30}$/.test(text)) return;
        const key = text.toLowerCase();
        if (seen.has(key)) return;
        seen.add(key);
        out.push(text);
      });
      return out.join('\n').trim();
    };
    const redditBodyText = (el, title) => {
      const selectors = [
        '[slot="text-body"]',
        'div[slot="text-body"]',
        '[data-testid="post-content"]',
        '[data-post-click-location="text-body"]',
        'shreddit-post-body',
        '.md',
      ];
      for (const selector of selectors) {
        const texts = Array.from(el.querySelectorAll(selector))
          .filter(visible)
          .map(node => clean(node.innerText || node.textContent))
          .filter(Boolean);
        const body = cleanRedditBody(texts.join('\n'), title);
        if (body) return body;
      }
      const paragraphs = Array.from(el.querySelectorAll('p'))
        .filter(visible)
        .filter(node => !node.closest('a[slot="title"], [slot="title"], a[href*="/comments/"]'))
        .map(node => clean(node.innerText || node.textContent))
        .filter(Boolean);
      return cleanRedditBody(paragraphs.join('\n'), title);
    };
    return uniq(nodes.map((el, idx) => {
      const allText = clean(el.innerText || el.textContent);
      const title = clean(
        el.getAttribute('post-title') ||
        firstText(el, ['a[slot="title"]', '[slot="title"]', 'h1', 'h2', 'h3', 'a[data-click-id="body"]', 'a[href*="/comments/"]'])
      );
      const url = absUrl(
        el.getAttribute('permalink') ||
        firstHref(el, ['a[slot="title"]', 'a[href*="/comments/"]', 'a[data-click-id="body"]']) ||
        el.getAttribute('content-href')
      );
      let score = parseNum(el.getAttribute('score') || el.getAttribute('upvote-count') || '');
      let comments = parseNum(el.getAttribute('comment-count') || '');
      if (score === null) {
        score = metricFromText(allText, [
          /([\d.,]+[kKmM万亿]?)\s*(?:upvotes?|points?|赞|点赞)/i,
          /(?:upvotes?|points?|赞|点赞)\s*([\d.,]+[kKmM万亿]?)/i,
        ]);
      }
      if (comments === null) {
        comments = metricFromText(allText, [
          /([\d.,]+[kKmM万亿]?)\s*(?:comments?|评论|条评论)/i,
          /(?:comments?|评论|条评论)\s*([\d.,]+[kKmM万亿]?)/i,
        ]);
      }
      let community = clean(el.getAttribute('subreddit-prefixed-name') || '');
      if (!community) {
        const m = allText.match(/\br\/[A-Za-z0-9_]{2,30}\b/);
        community = m ? m[0] : '';
      }
      const author = clean(
        el.getAttribute('author') ||
        firstText(el, ['a[href^="/user/"]', 'a[href*="/user/"]', 'a[href^="/u/"]'])
      );
      const bodyText = redditBodyText(el, title);
      const snippet = bodyText.slice(0, 420);
      return {
        platform,
        rank: idx + 1,
        title,
        url,
        community,
        author,
        score,
        comments,
        created_at: clean(el.getAttribute('created-timestamp') || ''),
        snippet,
        source_text: bodyText.slice(0, 5000),
        raw_text: bodyText.slice(0, 5000),
        media_items: mediaFromRoot(el),
      };
	    }).filter(item => item.title || item.snippet)).slice(0, limit);
	  };
		  const toutiao = () => {
		    const isArticleHref = (href) => {
	      const url = absUrl(href);
	      if (!url) return false;
	      try {
	        const u = new URL(url, location.href);
	        if (!/(\.|^)toutiao\.com$/.test(u.hostname)) return false;
	        const path = u.pathname || '';
	        return /\/(article|group|video|w)\//.test(path) || /\/a\d+/.test(path) || /group\/\d+/.test(path);
	      } catch (_) {
	        return /toutiao\.com\/(article|group|video|w|a\d+)/.test(url);
	      }
	    };
	    const meaningfulTitle = (text) => {
	      const value = clean(text);
	      if (value.length < 8 || value.length > 120) return '';
	      if (/^(登录|注册|搜索|发布|首页|视频|图片|问答|热榜|更多|推荐|关注)$/.test(value)) return '';
	      return value;
	    };
	    const containerFor = (anchor) => {
	      if (anchor.closest('li')) return anchor.closest('li');
	      let cur = anchor;
	      for (let depth = 0; cur && depth < 5; depth += 1, cur = cur.parentElement) {
	        const text = clean(cur.innerText || cur.textContent);
	        const rect = cur.getBoundingClientRect();
	        if (rect.width >= 160 && rect.height >= 24 && text.length >= 8 && text.length <= 700) {
	          const linkCount = cur.querySelectorAll('a[href]').length;
	          if (linkCount <= 4 || /feed|card|item|article|cell|media/i.test(String(cur.className || ''))) return cur;
	        }
	      }
	      return anchor.parentElement || anchor;
	    };
	    const candidates = [];
	    Array.from(document.querySelectorAll('a[href]')).forEach(anchor => {
	      const href = anchor.href || anchor.getAttribute('href') || '';
	      if (!isArticleHref(href)) return;
	      const container = containerFor(anchor);
	      const allText = clean(container.innerText || container.textContent);
	      const anchorText = meaningfulTitle(anchor.innerText || anchor.textContent);
	      const title = meaningfulTitle(
	        anchorText ||
	        firstText(container, ['h1', 'h2', 'h3', '[class*="title"]', '[class*="Title"]', 'a[href*="/article/"]', 'a[href*="/group/"]'])
	      );
	      if (!title && allText.length < 24) return;
	      const url = absUrl(anchor.href || anchor.getAttribute('href'));
	      const author = firstText(container, ['[class*="source"]', '[class*="author"]', '[class*="user"]', '[class*="name"]']);
	      const comments = metricFromText(allText, [
	        /([\d.,]+[kKmMwW万亿]?)\s*(?:评论|条评论|回复)/i,
	        /(?:评论|条评论|回复)\s*([\d.,]+[kKmMwW万亿]?)/i,
	      ]);
	      const score = metricFromText(allText, [
	        /([\d.,]+[kKmMwW万亿]?)\s*(?:赞|点赞|喜欢)/i,
	        /(?:赞|点赞|喜欢)\s*([\d.,]+[kKmMwW万亿]?)/i,
	      ]);
	      const reads = metricFromText(allText, [
	        /([\d.,]+[kKmMwW万亿]?)\s*(?:阅读|浏览|播放|展现)/i,
	        /(?:阅读|浏览|播放|展现)\s*([\d.,]+[kKmMwW万亿]?)/i,
	      ]);
	      candidates.push({
	        platform,
	        rank: candidates.length + 1,
	        title: title || meaningfulTitle(allText.slice(0, 80)),
	        url,
	        community: '今日头条',
	        author: clean(author),
	        score,
	        comments,
	        reads,
	        created_at: firstText(container, ['time', '[class*="time"]', '[class*="date"]']),
	        snippet: (allText === title ? '' : allText).slice(0, 420),
	        raw_text: allText.slice(0, 5000),
	        media_items: mediaFromRoot(container),
	      });
		    });
		    return uniq(candidates.filter(item => item.title || item.snippet)).slice(0, limit);
		  };
		  const tiktok = () => {
		    const isVideoHref = (href) => {
		      const url = absUrl(href);
		      if (!url) return false;
		      try {
		        const u = new URL(url, location.href);
		        return /(^|\.)tiktok\.com$/.test(u.hostname) && /\/@[^/]+\/video\/\d+/.test(u.pathname);
		      } catch (_) {
		        return /tiktok\.com\/@[^/]+\/video\/\d+/.test(url);
		      }
		    };
		    const meaningfulText = (text) => {
		      const value = clean(text);
		      if (!value || value.length < 2) return '';
		      if (/^(For You|Following|LIVE|Explore|Friends|Upload|Log in|Sign up|TikTok|Search|Home|Profile|Inbox|Share|Copy link|Report)$/i.test(value)) return '';
		      return value;
		    };
		    const cleanDescription = (value) => {
		      const seen = new Set();
		      const lines = String(value || '')
		        .split(/\n+/)
		        .map(meaningfulText)
		        .filter(Boolean)
		        .filter(line => {
		          if (/^(Like|Comment|Share|收藏|点赞|评论|分享|Follow|Following)$/i.test(line)) return false;
		          if (/^[\d.,kKmMwW万亿]+\s*(likes?|comments?|shares?|views?|赞|评论|分享|播放)$/i.test(line)) return false;
		          const key = line.toLowerCase();
		          if (seen.has(key)) return false;
		          seen.add(key);
		          return true;
		        });
		      return lines.join('\n').trim();
		    };
		    const meta = (...names) => {
		      for (const name of names) {
		        const el = document.querySelector(`meta[property="${name}"], meta[name="${name}"]`);
		        const value = clean(el && el.getAttribute('content'));
		        if (value) return value;
		      }
		      return '';
		    };
		    const decodeMaybeJson = (value) => {
		      const raw = String(value || '');
		      try { return JSON.parse('"' + raw.replace(/"/g, '\\"') + '"'); } catch (_) { return raw; }
		    };
		    const scriptDescriptionHints = () => {
		      const text = Array.from(document.scripts || []).map(s => s && s.textContent || '').join('\n').slice(0, 700000);
		      const out = [];
		      const patterns = [
		        /"desc"\s*:\s*"([^"]{2,500})"/g,
		        /"description"\s*:\s*"([^"]{2,500})"/g,
		        /"shareDesc"\s*:\s*"([^"]{2,500})"/g,
		        /"text"\s*:\s*"([^"]{2,500})"/g
		      ];
		      for (const pattern of patterns) {
		        let m;
		        while ((m = pattern.exec(text)) && out.length < 8) {
		          const value = cleanDescription(decodeMaybeJson(m[1]));
		          if (value && !out.includes(value)) out.push(value);
		        }
		      }
		      return out;
		    };
		    const titleFromSources = (...values) => {
		      for (const value of values) {
		        const cleaned = cleanDescription(value)
		          .replace(/^TikTok video from [^:：]+[:：]\s*/i, '')
		          .replace(/\s*\|\s*TikTok.*$/i, '')
		          .replace(/^["“]|["”]$/g, '')
		          .trim();
		        if (!cleaned) continue;
		        const line = cleaned.split(/\n+/).map(meaningfulText).find(text =>
		          text &&
		          text.length >= 2 &&
		          !/^(TikTok|TikTok video|Make Your Day|TikTok - Make Your Day)$/i.test(text) &&
		          !/^(For You|Following|LIVE|Explore|Friends|Upload|Log in|Sign up|Search|Home|Profile|Inbox)$/i.test(text)
		        );
		        if (line) return line.slice(0, 180);
		      }
		      return '';
		    };
		    const videoIdFromUrl = (url) => {
		      const m = String(url || '').match(/\/@([^/]+)\/video\/(\d+)/);
		      return m ? ('tiktok-video:' + decodeURIComponent(m[1]) + ':' + m[2]) : '';
		    };
		    const videoIdValue = (...values) => {
		      for (const value of values) {
		        if (Array.isArray(value)) {
		          const nested = videoIdValue(...value);
		          if (nested) return nested;
		          continue;
		        }
		        if (value && typeof value === 'object') continue;
		        const text = String(value || '').trim();
		        if (!text) continue;
		        const fromUrl = text.match(/\/video\/(\d{8,25})/);
		        if (fromUrl) return fromUrl[1];
		        if (/^\d{8,25}$/.test(text)) return text;
		      }
		      return '';
		    };
		    const identityFor = (parts) => {
		      const joined = (parts || []).map(v => clean(v)).filter(Boolean).join('|').slice(0, 480);
		      return joined || ('tiktok-position:' + Math.round(window.scrollY || document.documentElement.scrollTop || 0));
		    };
		    const firstString = (...values) => {
		      for (const value of values) {
		        if (Array.isArray(value)) {
		          const nested = firstString(...value);
		          if (nested) return nested;
		        } else if (typeof value === 'string' || typeof value === 'number') {
		          const text = clean(value);
		          if (text) return text;
		        }
		      }
		      return '';
		    };
			    const structuredNum = (...values) => {
			      for (const value of values) {
			        if (value === 0) return 0;
			        if (typeof value === 'number' && Number.isFinite(value)) return Math.round(value);
		        if (typeof value === 'string') {
		          const parsed = parseNum(value);
		          if (parsed !== null) return parsed;
		        }
			      }
			      return null;
			    };
			    const firstStructuredNum = (...values) => {
			      for (const value of values) {
			        const parsed = structuredNum(value);
			        if (parsed !== null) return parsed;
			      }
			      return null;
			    };
		    const collectMediaValues = (value, out) => {
		      if (!value || out.length >= 8) return;
		      if (typeof value === 'string') {
		        const text = value.trim();
		        if (/^(https?:)?\/\//.test(text) || /^data:image\//.test(text)) out.push(absUrl(text));
		        return;
		      }
		      if (Array.isArray(value)) {
		        value.forEach(item => collectMediaValues(item, out));
		        return;
		      }
		      if (typeof value === 'object') {
		        ['url', 'uri', 'src', 'cover', 'originCover', 'dynamicCover', 'playAddr', 'downloadAddr'].forEach(key => collectMediaValues(value[key], out));
		        if (value.urlList) collectMediaValues(value.urlList, out);
		      }
		    };
		    const structuredMedia = (item) => {
		      const urls = [];
		      collectMediaValues(item && item.video, urls);
		      collectMediaValues(item && item.imagePost, urls);
		      collectMediaValues(item && item.cover, urls);
		      const seen = new Set();
		      return urls
		        .filter(url => url && !/^data:image\/gif/i.test(url))
		        .filter(url => {
		          const key = url.split('#')[0];
		          if (seen.has(key)) return false;
		          seen.add(key);
		          return true;
		        })
		        .slice(0, 6)
		        .map(url => ({
		          type: /\.(mp4|m3u8)(\?|$)/i.test(url) || /playAddr|video/i.test(url) ? 'video' : 'image',
		          url,
		          alt: clean(item && (item.desc || item.description || item.title) || ''),
		        }));
		    };
		    const normalizeStructuredItem = (value) => {
		      if (!value || typeof value !== 'object') return null;
		      const item = value.itemStruct && typeof value.itemStruct === 'object' ? value.itemStruct : value;
			      const stats = item.stats || item.statsV2 || item.statistics || item.statsInfo || item.statisticsInfo || {};
			      const author = item.author || item.authorInfo || item.user || {};
			      const authorStats = item.authorStats || item.authorStatsV2 || author.stats || author.statsV2 || {};
			      const video = item.video || item.videoInfo || item.videoData || {};
		      const id = videoIdValue(
		        item.id,
		        item.itemId,
		        item.videoId,
		        item.awemeId,
		        item.aweme_id,
		        item.groupId,
		        item.item_id,
		        item.url,
		        item.shareUrl,
		        item.share_url,
		        video.id
		      );
		      const rawDesc = firstString(item.desc, item.description, item.title, item.shareTitle, item.shareDesc, item.caption, item.text);
		      const title = titleFromSources(rawDesc);
		      const authorUnique = firstString(author.uniqueId, author.unique_id, author.username, author.id, item.authorId, item.author_id);
		      const authorName = firstString(author.nickname, author.nickName, author.name, authorUnique);
		      const hasSignal = Boolean(
		        value.itemStruct ||
		        item.video ||
		        item.stats ||
		        item.statsV2 ||
		        item.statistics ||
		        item.author ||
		        item.authorInfo ||
		        item.awemeId ||
		        item.aweme_id
		      );
		      if (!id) return null;
		      if ((!title && !rawDesc) || !hasSignal) return null;
		      const mediaItems = structuredMedia(item);
		      const authorPath = authorUnique ? ('/@' + String(authorUnique).replace(/^@/, '')) : '';
		      const url = authorPath ? absUrl(authorPath + '/video/' + id) : location.href;
		      return {
		        platform,
		        rank: 0,
		        identity_key: 'tiktok-video:' + (authorUnique || authorName || 'home-feed') + ':' + id,
		        title: title || firstString(authorName, authorUnique, 'TikTok video'),
		        url: url || location.href,
		        community: 'TikTok',
		        author: authorName ? (String(authorName).startsWith('@') ? authorName : authorName) : (authorUnique ? '@' + String(authorUnique).replace(/^@/, '') : ''),
		        author_url: authorPath ? absUrl(authorPath) : '',
			        author_followers: firstStructuredNum(author.followerCount, author.follower_count, author.followers, author.followersCount, author.followers_count, author.fans, author.fansCount, author.fans_count, authorStats.followerCount, authorStats.follower_count, authorStats.followers, authorStats.followersCount, authorStats.followers_count, authorStats.fans, authorStats.fansCount, authorStats.fans_count),
			        author_badge: author.verified ? 'Verified account' : '',
			        author_certification: author.verified ? 'Verified account' : '',
			        author_badge_kinds: author.verified ? ['official'] : [],
			        score: firstStructuredNum(stats.diggCount, stats.digg_count, stats.likeCount, stats.like_count, stats.likes, stats.like, item.diggCount, item.likeCount),
			        comments: firstStructuredNum(stats.commentCount, stats.comment_count, stats.comments, stats.comment, item.commentCount),
			        shares: firstStructuredNum(stats.shareCount, stats.share_count, stats.shares, stats.share, item.shareCount),
			        reads: firstStructuredNum(stats.playCount, stats.play_count, stats.viewCount, stats.view_count, stats.views, stats.plays, item.playCount, item.viewCount),
		        content_type: 'video',
		        created_at: firstString(item.createTime, item.create_time),
		        snippet: (title || rawDesc).slice(0, 420),
		        source_text: (title || rawDesc).slice(0, 5000),
		        raw_text: (title || rawDesc).slice(0, 5000),
		        post_tags: ((title || rawDesc).match(/#[^\s#.,!?，。！？:：;；]{2,40}/g) || []).map(tag => tag.replace(/^#/, '')).slice(0, 8),
		        media_items: mediaItems,
		      };
		    };
		    const collectStructuredCandidates = () => {
		      const roots = [];
		      const pushRoot = (value) => {
		        if (value && typeof value === 'object' && !roots.includes(value)) roots.push(value);
		      };
		      [
		        window.SIGI_STATE,
		        window.__SIGI_STATE__,
		        window.__UNIVERSAL_DATA_FOR_REHYDRATION__,
		        window.__DEFAULT_SCOPE__,
		        window.__INIT_PROPS__,
		        window.__NEXT_DATA__
		      ].forEach(pushRoot);
		      Array.from(document.querySelectorAll('script')).forEach(script => {
		        const text = (script && script.textContent || '').trim();
		        if (!text || text.length < 20) return;
		        const scriptId = script.id || '';
		        if (/SIGI_STATE|UNIVERSAL_DATA|NEXT_DATA|REHYDRATION|INIT_PROPS/i.test(scriptId) || /^[{\[]/.test(text)) {
		          try { pushRoot(JSON.parse(text)); } catch (_) {}
		        }
		      });
		      const out = [];
		      const seenObjects = new Set();
		      const seenItems = new Set();
		      const addItem = (item) => {
		        if (!item) return;
		        const key = item.identity_key || item.url || item.title;
		        if (!key || seenItems.has(key)) return;
		        seenItems.add(key);
		        item.rank = out.length + 1;
		        out.push(item);
		      };
		      const visit = (node, depth) => {
		        if (!node || depth > 12 || out.length >= limit * 4) return;
		        if (typeof node !== 'object') return;
		        if (seenObjects.has(node)) return;
		        seenObjects.add(node);
		        if (Array.isArray(node)) {
		          node.forEach(item => visit(item, depth + 1));
		          return;
		        }
		        if (node.ItemModule && typeof node.ItemModule === 'object') {
		          Object.keys(node.ItemModule).forEach(key => addItem(normalizeStructuredItem(node.ItemModule[key])));
		        }
		        if (node.itemModule && typeof node.itemModule === 'object') {
		          Object.keys(node.itemModule).forEach(key => addItem(normalizeStructuredItem(node.itemModule[key])));
		        }
		        addItem(normalizeStructuredItem(node));
		        Object.keys(node).slice(0, 80).forEach(key => {
		          if (out.length >= limit * 4) return;
		          const child = node[key];
		          if (child && typeof child === 'object') visit(child, depth + 1);
		        });
		      };
		      roots.forEach(root => visit(root, 0));
		      return out.slice(0, limit);
		    };
		    const containerFor = (anchor) => {
		      let cur = anchor;
		      for (let depth = 0; cur && depth < 8; depth += 1, cur = cur.parentElement) {
		        const text = clean(cur.innerText || cur.textContent);
		        const rect = cur.getBoundingClientRect();
		        const hasVideo = !!cur.querySelector('video, [data-e2e*="video"], img');
		        if (rect.width >= 180 && rect.height >= 120 && (hasVideo || text.length >= 8)) return cur;
		      }
		      return anchor.parentElement || anchor;
		    };
		    const candidates = collectStructuredCandidates();
		    Array.from(document.querySelectorAll('a[href]')).forEach(anchor => {
		      if (candidates.length >= limit) return;
		      const href = anchor.href || anchor.getAttribute('href') || '';
		      if (!isVideoHref(href)) return;
		      const url = absUrl(href);
		      const container = containerFor(anchor);
		      const allText = cleanDescription(container.innerText || container.textContent || anchor.innerText || anchor.textContent);
		      const desc = meaningfulText(
		        firstText(container, [
		          '[data-e2e="video-desc"]',
		          '[data-e2e="browse-video-desc"]',
		          '[data-e2e*="video-desc"]',
		          '[class*="DivVideoDesc"]',
		          '[class*="video-desc"]',
		          'h1',
		          'h2',
		          'p'
		        ]) || anchor.getAttribute('title') || anchor.getAttribute('aria-label') || allText
		      );
		      const scriptHints = scriptDescriptionHints();
		      const title = titleFromSources(
		        desc,
		        allText,
		        meta('og:description', 'description', 'twitter:description'),
		        meta('og:title', 'twitter:title'),
		        document.title,
		        scriptHints[0]
		      );
		      const authorFromUrl = (() => {
		        try {
		          const m = new URL(url).pathname.match(/\/@([^/]+)/);
		          return m ? '@' + decodeURIComponent(m[1]) : '';
		        } catch (_) {
		          const m = String(url).match(/\/@([^/]+)/);
		          return m ? '@' + decodeURIComponent(m[1]) : '';
		        }
		      })();
		      const authorText = meaningfulText(firstText(container, [
		        '[data-e2e="browse-username"]',
		        '[data-e2e="video-author-uniqueid"]',
		        '[data-e2e="user-title"]',
		        'a[href^="/@"]',
		        'a[href*="tiktok.com/@"]'
		      ]));
		      const authorUrl = firstHref(container, ['a[href^="/@"]', 'a[href*="tiktok.com/@"]']) || (authorFromUrl ? absUrl('/' + authorFromUrl) : '');
		      const metrics = tiktokMetrics(tiktokMetricRoot(container), allText);
		      candidates.push({
		        platform,
		        rank: candidates.length + 1,
		        identity_key: videoIdFromUrl(url) || identityFor([title, authorText || authorFromUrl, url]),
		        title: title || authorFromUrl || 'TikTok video',
		        url,
		        community: 'TikTok',
		        author: authorText || authorFromUrl,
		        author_url: authorUrl,
		        score: metrics.score,
		        comments: metrics.comments,
		        shares: metrics.shares,
		        reads: metrics.reads,
		        content_type: 'video',
		        created_at: firstText(container, ['time', '[datetime]', '[class*="time"]']),
		        snippet: (allText || title).slice(0, 420),
		        source_text: (allText || title).slice(0, 5000),
		        raw_text: clean(container.innerText || container.textContent || '').slice(0, 5000),
			        media_items: mediaFromRoot(container),
			      });
			    });
			    const addVisibleVideoCandidates = () => {
			      const seenKeys = new Set(candidates.map(item => item && (item.identity_key || item.url || item.title)).filter(Boolean));
			      Array.from(document.querySelectorAll('video')).filter(visible).slice(0, 3).forEach((video) => {
			        let container = tiktokMetricRoot(video);
			        const rawText = clean(container.innerText || container.textContent || '');
			        const allText = cleanDescription(rawText);
		        const desc = meaningfulText(firstText(container, [
		          '[data-e2e="video-desc"]',
		          '[data-e2e="browse-video-desc"]',
		          '[data-e2e*="video-desc"]',
			          '[class*="DivVideoDesc"]',
			          '[class*="video-desc"]',
			          'h1',
			          'h2',
		          'p'
		        ]) || allText);
		        const mediaItems = mediaFromRoot(container);
			        const mediaUrl = (mediaItems[0] && (mediaItems[0].url || mediaItems[0].poster || mediaItems[0].frame_data_url)) || video.currentSrc || video.src || video.poster || '';
			        const videoHref = firstHref(container, ['a[href*="/video/"]', 'a[href^="/@"][href*="/video/"]', 'a[href*="tiktok.com/@"][href*="/video/"]']);
		        const scriptHints = scriptDescriptionHints();
		        const title = titleFromSources(
		          desc,
		          allText,
		          video.getAttribute('aria-label'),
		          video.getAttribute('title'),
		          meta('og:description', 'description', 'twitter:description'),
		          meta('og:title', 'twitter:title'),
		          document.title,
		          scriptHints[0]
		        );
		        if (!title && !allText) return;
		        const authorText = meaningfulText(firstText(container, [
			          '[data-e2e="browse-username"]',
			          '[data-e2e="video-author-uniqueid"]',
			          '[data-e2e="user-title"]',
			          'a[href^="/@"]',
			          'a[href*="tiktok.com/@"]'
			        ]));
			        const authorUrl = firstHref(container, ['a[href^="/@"]', 'a[href*="tiktok.com/@"]']);
			        const metrics = tiktokMetrics(container, rawText);
		        const titleForIdentity = title || allText || mediaUrl;
			        const identityKey = videoIdFromUrl(videoHref || '') || identityFor([titleForIdentity, authorText, videoHref, mediaUrl, Math.round(window.scrollY || document.documentElement.scrollTop || 0)]);
			        const url = videoHref ? absUrl(videoHref) : absUrl(location.href + '#tiktok-' + encodeURIComponent(identityKey).slice(0, 80));
			        if (seenKeys.has(identityKey) || seenKeys.has(url)) return;
			        seenKeys.add(identityKey);
			        seenKeys.add(url);
			        candidates.push({
			          platform,
			          rank: candidates.length + 1,
			          identity_key: identityKey,
			          title: (title || 'TikTok video').slice(0, 180),
			          url,
				          community: 'TikTok',
			          author: authorText,
			          author_url: authorUrl,
			          score: metrics.score,
			          comments: metrics.comments,
			          shares: metrics.shares,
			          reads: metrics.reads,
			          content_type: 'video',
			          created_at: firstText(container, ['time', '[datetime]', '[class*="time"]']),
		          snippet: (allText || title).slice(0, 420),
		          source_text: (allText || title).slice(0, 5000),
			          raw_text: rawText.slice(0, 5000),
			          media_items: mediaItems,
				        });
				      });
			    };
			    addVisibleVideoCandidates();
			    return uniq(candidates.filter(item => {
			      if (!item || !item.url) return false;
			      const hasRealText = item.title && !/^pc_web_/i.test(item.title);
			      const hasMetric = item.score !== null || item.comments !== null || item.shares !== null || item.reads !== null;
			      const hasAuthor = !!(item.author || item.author_url);
			      const hasRealVideoUrl = /\/@[^/]+\/video\/\d+/.test(item.url || '');
			      return hasRealText || hasMetric || hasAuthor || hasRealVideoUrl;
			    })).slice(0, limit);
			  };
		  const xiaohongshu = () => {
		    const isNoteHref = (href) => {
		      const url = absUrl(href);
		      if (!url) return false;
		      try {
		        const u = new URL(url, location.href);
		        return /(^|\.)xiaohongshu\.com$/.test(u.hostname) && /\/(explore|discovery\/item|search_result)\/[A-Za-z0-9]+/.test(u.pathname);
		      } catch (_) {
		        return /xiaohongshu\.com\/(explore|discovery\/item|search_result)\//.test(url);
		      }
		    };
		    const meaningful = (text) => {
		      const value = clean(text);
		      if (!value || value.length < 2) return '';
		      if (/^(首页|发现|发布|消息|我|登录|注册|搜索|展开|收起|赞|评论|分享|收藏|更多|小红书)$/i.test(value)) return '';
		      return value;
		    };
		    const noteId = (url) => {
		      const m = String(url || '').match(/\/(?:explore|discovery\/item|search_result)\/([A-Za-z0-9]+)/);
		      return m ? m[1] : '';
		    };
		    const containerFor = (anchor) => {
		      let cur = anchor;
		      for (let depth = 0; cur && depth < 8; depth += 1, cur = cur.parentElement) {
		        const rect = cur.getBoundingClientRect ? cur.getBoundingClientRect() : {width:0,height:0};
		        const text = clean(cur.innerText || cur.textContent);
		        const hasImage = !!cur.querySelector && !!cur.querySelector('img, video');
		        if (rect.width >= 120 && rect.height >= 90 && (hasImage || text.length >= 8)) return cur;
		      }
		      return anchor.parentElement || anchor;
		    };
		    const candidates = [];
		    // 同一篇笔记在卡片里挂了多个 a[href]，只有带 xsec_token 的那个能直开详情
		    const tokenHrefMap = {};
		    Array.from(document.querySelectorAll('a[href]')).forEach(a => {
		      const h = a.href || a.getAttribute('href') || '';
		      if (!isNoteHref(h)) return;
		      const nid = noteId(absUrl(h));
		      if (!nid) return;
		      const withToken = /xsec_token=/.test(h);
		      if (!tokenHrefMap[nid] || (withToken && !tokenHrefMap[nid].withToken)) {
		        tokenHrefMap[nid] = {href: absUrl(h), withToken};
		      }
		    });
		    Array.from(document.querySelectorAll('a[href]')).forEach(anchor => {
		      const href = anchor.href || anchor.getAttribute('href') || '';
		      if (!isNoteHref(href)) return;
		      const url = absUrl(href);
		      const nidForUrl = noteId(url);
		      const plainUrl = url.split('?')[0].split('#')[0];
		      const tokenUrl = (tokenHrefMap[nidForUrl] && tokenHrefMap[nidForUrl].withToken) ? tokenHrefMap[nidForUrl].href : '';
		      const root = containerFor(anchor);
		      const allText = clean(root.innerText || root.textContent || anchor.innerText || anchor.textContent);
		      const title = meaningful(
		        firstText(root, ['[class*="title" i]', '[class*="name" i]', '[class*="desc" i]', 'h1', 'h2', 'h3', 'p']) ||
		        anchor.getAttribute('title') ||
		        anchor.getAttribute('aria-label') ||
		        anchor.innerText ||
		        allText.split(/\n+/)[0]
		      );
		      if (!title && allText.length < 8) return;
			      const authorRaw = meaningful(firstText(root, ['[class*="author" i]', '[class*="user" i]', '[class*="name" i]', 'a[href*="/user/profile/"]']));
			      const authorMetricMatch = authorRaw.match(/^(.+?)\s+([\d.,]+[kKmMwW万亿]?)$/);
			      const author = authorMetricMatch ? meaningful(authorMetricMatch[1]) : authorRaw;
			      const authorMetric = authorMetricMatch ? parseNum(authorMetricMatch[2]) : null;
			      const authorUrl = firstHref(root, ['a[href*="/user/profile/"]', 'a[href*="/user/"]']);
			      const score = authorMetric ?? metricFromText(allText, [
			        /([\d.,]+[kKmMwW万亿]?)\s*(?:赞|点赞|喜欢|收藏)/i,
			        /(?:赞|点赞|喜欢|收藏)\s*([\d.,]+[kKmMwW万亿]?)/i,
			      ]);
		      const comments = metricFromText(allText, [
		        /([\d.,]+[kKmMwW万亿]?)\s*(?:评论|回复)/i,
		        /(?:评论|回复)\s*([\d.,]+[kKmMwW万亿]?)/i,
		      ]);
		      const tags = (allText.match(/#[^\s#，。,.!?！？:：;；]{2,40}/g) || []).map(tag => tag.replace(/^#/, '')).slice(0, 8);
		      candidates.push({
		        platform,
		        rank: candidates.length + 1,
		        identity_key: 'xiaohongshu-note:' + (noteId(url) || url),
		        title: (title || allText.slice(0, 80)).slice(0, 180),
		        url: plainUrl || url,
		        detail_url: tokenUrl,
		        community: '小红书',
		        author,
		        author_url: authorUrl,
		        score,
		        comments,
		        content_type: root.querySelector('video') ? 'video' : 'image_text',
		        created_at: firstText(root, ['time', '[datetime]', '[class*="time" i]', '[class*="date" i]']),
		        snippet: allText.slice(0, 420),
		        source_text: allText.slice(0, 5000),
		        raw_text: allText.slice(0, 5000),
		        post_tags: tags,
		        media_items: mediaFromRoot(root),
		      });
		    });
		    return uniq(candidates.filter(item => item.title || item.snippet || item.media_items.length)).slice(0, limit);
		  };
		  const weixinArticle = () => {
		    const isArticleHref = (href) => {
		      const url = absUrl(href);
		      if (!url) return false;
		      try {
		        const u = new URL(url, location.href);
		        if (/(^|\.)mp\.weixin\.qq\.com$/.test(u.hostname) && /\/s/.test(u.pathname)) return true;
		        if (/(^|\.)weixin\.sogou\.com$/.test(u.hostname) && /(\/link|\/websearch\/art\.jsp|\/weixin)/.test(u.pathname)) return true;
		        return false;
		      } catch (_) {
		        return /mp\.weixin\.qq\.com\/s|weixin\.sogou\.com\/(link|websearch\/art\.jsp|weixin)/.test(url);
		      }
		    };
		    const meaningful = (text) => {
		      const value = clean(text);
		      if (!value || value.length < 2) return '';
		      if (/^(微信|微信公众平台|搜狗搜索|搜索|登录|注册|更多|阅读原文)$/i.test(value)) return '';
		      return value;
		    };
		    const extractSogouMeta = (root, allText) => {
		      const lines = clean(allText).split(/\s*\n+\s*|\s{2,}/).map(meaningful).filter(Boolean);
		      const timeLine = lines.find(line => /\d+\s*(?:秒|分钟|小时|天)前|\d{4}[-/年]\d{1,2}|\d{1,2}[-/月]\d{1,2}/.test(line)) || '';
		      const account = meaningful(
		        firstText(root, ['.s-p', '.account', '.source', '[class*="account" i]', '[class*="source" i]', '[class*="author" i]', '[class*="name" i]'])
		      );
		      if (account) {
		        return { author: account, createdAt: timeLine };
		      }
		      if (timeLine) {
		        const withoutTime = timeLine.replace(/\d+\s*(?:秒|分钟|小时|天)前.*$/, '').replace(/\d{4}[-/年]\d{1,2}.*$/, '').trim();
		        if (withoutTime) return { author: meaningful(withoutTime), createdAt: timeLine.replace(withoutTime, '').trim() };
		      }
		      const titleCandidate = lines[0] || '';
		      const tail = lines.slice(1).reverse().find(line => (
		        line !== titleCandidate &&
		        !line.includes('...') &&
		        line.length <= 40 &&
		        !/[。！？!?]/.test(line)
		      )) || '';
		      return { author: meaningful(tail), createdAt: timeLine };
		    };
		    const candidates = [];
		    const resultRoots = Array.from(document.querySelectorAll('.news-box, .txt-box, li, article, section, .results > *, .vrwrap, .wx-rb'))
		      .filter(visible);
		    const anchors = resultRoots.length
		      ? resultRoots.flatMap(root => Array.from(root.querySelectorAll('a[href]')))
		      : Array.from(document.querySelectorAll('a[href]'));
		    anchors.forEach(anchor => {
		      const href = anchor.href || anchor.getAttribute('href') || '';
		      if (!isArticleHref(href)) return;
		      const url = absUrl(href);
		      let root = anchor.closest('.news-box, .txt-box, li, article, section, .weui_msg_card, .appmsg_card, .vrwrap, .wx-rb') || anchor.parentElement || anchor;
		      const allText = clean(root.innerText || root.textContent || anchor.innerText || anchor.textContent);
		      const title = meaningful(firstText(root, ['h1', 'h2', 'h3', '[class*="title" i]', 'a[href]']) || anchor.innerText || anchor.getAttribute('title') || allText.split(/\n+/)[0]);
		      if (!title && allText.length < 10) return;
		      const metaInfo = extractSogouMeta(root, allText);
		      const author = metaInfo.author;
		      const reads = metricFromText(allText, [
		        /([\d.,]+[kKmMwW万亿]?)\s*(?:阅读|浏览)/i,
		        /(?:阅读|浏览)\s*([\d.,]+[kKmMwW万亿]?)/i,
		      ]);
		      const score = metricFromText(allText, [
		        /([\d.,]+[kKmMwW万亿]?)\s*(?:赞|点赞|在看|喜欢)/i,
		        /(?:赞|点赞|在看|喜欢)\s*([\d.,]+[kKmMwW万亿]?)/i,
		      ]);
		      candidates.push({
		        platform,
		        rank: candidates.length + 1,
		        identity_key: 'weixin-article:' + url.split('#')[0],
		        title: (title || allText.slice(0, 80)).slice(0, 180),
		        url,
		        community: '微信公众号',
		        author,
		        author_domain: '公众号',
		        score,
		        comments: null,
		        reads,
		        content_type: 'article',
		        created_at: metaInfo.createdAt || firstText(root, ['time', '[datetime]', '[class*="time" i]', '[class*="date" i]']),
		        snippet: allText.slice(0, 420),
		        source_text: allText.slice(0, 5000),
		        raw_text: allText.slice(0, 5000),
		        media_items: mediaFromRoot(root),
		      });
		    });
		    if (!candidates.length && /mp\.weixin\.qq\.com\/s/.test(location.href)) {
		      const meta = (name) => clean((document.querySelector(`meta[property="${name}"], meta[name="${name}"]`) || {}).content);
		      const title = firstText(document, ['#activity-name', 'h1', '.rich_media_title']) || meta('og:title') || document.title;
		      const author = firstText(document, ['#js_name', '.rich_media_meta_text', '.account_nickname']) || meta('author');
		      const body = firstText(document, ['#js_content', '.rich_media_content', 'article']) || clean(document.body && document.body.innerText);
		      candidates.push({
		        platform,
		        rank: 1,
		        identity_key: 'weixin-article:' + location.href.split('#')[0],
		        title: clean(title).slice(0, 180),
		        url: location.href,
		        community: '微信公众号',
		        author: clean(author),
		        author_domain: '公众号',
		        score: null,
		        comments: null,
		        reads: null,
		        content_type: 'article',
		        created_at: firstText(document, ['#publish_time', '#js_publish_time', 'time', '[datetime]']),
		        snippet: clean(body).slice(0, 420),
		        source_text: clean(body).slice(0, 5000),
		        raw_text: clean(body).slice(0, 5000),
		        media_items: mediaFromRoot(document.body || document),
		      });
		    }
		    return uniq(candidates.filter(item => item.title || item.snippet)).slice(0, limit);
		  };
		  const weixinVideo = () => {
		    const candidates = [];
		    const nodes = Array.from(document.querySelectorAll('article, [role="article"], [class*="feed" i], [class*="card" i], [class*="video" i], section, li'))
		      .filter(visible)
		      .filter(el => {
		        const text = clean(el.innerText || el.textContent);
		        return text.length >= 6 || !!el.querySelector('video,img');
		      })
		      .slice(0, limit * 6);
		    nodes.forEach((root) => {
		      const allText = clean(root.innerText || root.textContent);
		      const media = mediaFromRoot(root);
		      if (!allText && !media.length) return;
		      const title = firstText(root, ['[class*="title" i]', '[class*="desc" i]', '[class*="content" i]', 'h1', 'h2', 'h3', 'p']) || allText.split(/\n+/)[0] || '视频号内容';
		      const url = firstHref(root, ['a[href]']) || location.href + '#wxvideo-' + candidates.length;
		      const author = firstText(root, ['[class*="author" i]', '[class*="nickname" i]', '[class*="name" i]']);
		      const score = metricFromText(allText, [
		        /([\d.,]+[kKmMwW万亿]?)\s*(?:赞|点赞|喜欢)/i,
		        /(?:赞|点赞|喜欢)\s*([\d.,]+[kKmMwW万亿]?)/i,
		      ]);
		      const comments = metricFromText(allText, [
		        /([\d.,]+[kKmMwW万亿]?)\s*(?:评论|回复)/i,
		        /(?:评论|回复)\s*([\d.,]+[kKmMwW万亿]?)/i,
		      ]);
		      candidates.push({
		        platform,
		        rank: candidates.length + 1,
		        identity_key: 'weixin-video:' + clean(url).split('#')[0] + ':' + clean(title).slice(0, 80),
		        title: clean(title).slice(0, 180),
		        url,
		        community: '微信视频号',
		        author: clean(author),
		        score,
		        comments,
		        content_type: media.some(item => item.type === 'video') ? 'video' : 'image_text',
		        created_at: firstText(root, ['time', '[datetime]', '[class*="time" i]', '[class*="date" i]']),
		        snippet: allText.slice(0, 420),
		        source_text: allText.slice(0, 5000),
		        raw_text: allText.slice(0, 5000),
		        media_items: media,
		      });
		    });
		    return uniq(candidates.filter(item => item.title || item.snippet || item.media_items.length)).slice(0, limit);
		  };
		  const generic = () => {
    const nodes = Array.from(document.querySelectorAll('article, [role="article"], [data-testid*="post"], .feed-card, .post, section'))
      .filter(visible)
      .slice(0, limit * 4);
    return uniq(nodes.map((el, idx) => {
      const allText = clean(el.innerText || el.textContent);
      if (allText.length < 12) return null;
      const title = firstText(el, ['h1', 'h2', 'h3', 'h4', 'a']);
      const url = firstHref(el, ['a[href]']);
      const score = metricFromText(allText, [/([\d.,]+[kKmM万亿]?)\s*(?:赞|点赞|喜欢|likes?|upvotes?)/i]);
      const comments = metricFromText(allText, [/([\d.,]+[kKmM万亿]?)\s*(?:评论|回复|comments?)/i]);
      return {
        platform,
        rank: idx + 1,
        title: clean(title || allText.slice(0, 80)),
        url,
        community: '',
        author: '',
        score,
        comments,
        created_at: '',
        snippet: allText.slice(0, 420),
        raw_text: allText.slice(0, 5000),
        media_items: mediaFromRoot(el),
      };
    }).filter(Boolean).filter(item => item.title || item.snippet)).slice(0, limit);
  };
		  const posts = platform === 'reddit'
		    ? reddit()
		    : (platform === 'toutiao'
		      ? toutiao()
		      : (platform === 'tiktok'
		        ? tiktok()
		        : (platform === 'xiaohongshu'
		          ? xiaohongshu()
		          : (platform === 'weixin'
		            ? weixinArticle()
		            : (platform === 'weixin_video' ? weixinVideo() : generic())))));
  return {
    ok: true,
    platform,
    count: posts.length,
    posts,
    state: {
      title: document.title,
      url: location.href,
      scrollY: Math.round(window.scrollY || document.documentElement.scrollTop || 0),
    },
  };
})()
""" % (json.dumps(platform), limit)
    result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
        "expression": expression,
        "returnByValue": True,
        "awaitPromise": True,
    }, timeout=15).get("result", {}).get("result", {}).get("value") or {}
    posts = result.get("posts") if isinstance(result, dict) else []
    clean_posts = []
    for idx, item in enumerate(posts or []):
        if not isinstance(item, dict):
            continue
        author = _clean_discovery_text(item.get("author"), 120)
        if platform == "tiktok":
            source_text = _clean_tiktok_source_text(
                item.get("source_text") or item.get("snippet") or item.get("title"),
                author=author,
                title=item.get("title"),
                limit=5000,
            )
            title = _clean_discovery_text(_clean_tiktok_source_text(item.get("title"), author=author, limit=180), 180)
            snippet = _clean_discovery_text(source_text or item.get("snippet"), 500)
        else:
            title = _clean_discovery_text(item.get("title"), 180)
            snippet = _clean_discovery_text(item.get("snippet"), 500)
            source_text = _clean_discovery_source_text(item.get("source_text") or item.get("snippet"), 5000)
        raw_text = _clean_discovery_text(item.get("raw_text"), 5000)
        media_items = _clean_discovery_media_items(item.get("media_items"), drop_text_heavy_images=(platform == "tiktok"))
        if not title:
            title = _title_from_discovery_text(source_text, snippet, raw_text)
        if platform == "xiaohongshu" and _is_blocked_xiaohongshu_post({
            "platform": platform,
            "title": title,
            "snippet": snippet,
            "source_text": source_text,
            "raw_text": raw_text,
        }):
            continue
        if platform == "weixin_video" and _is_blocked_weixin_video_post({
            "platform": platform,
            "title": title,
            "url": item.get("url"),
            "author": author,
            "score": item.get("score"),
            "comments": item.get("comments"),
            "media_items": media_items,
            "snippet": snippet,
            "source_text": source_text,
            "raw_text": raw_text,
        }):
            continue
        if platform == "tiktok" and not title and not snippet and not source_text:
            continue
        if not title and not snippet and not media_items:
            continue
        clean_posts.append({
            "platform": platform,
            "rank": idx + 1,
            "identity_key": _clean_discovery_text(item.get("identity_key"), 500),
            "title": title,
            "url": _clean_discovery_text(item.get("url"), 500),
            # 带 xsec_token 的详情地址（直开笔记页用，token 会过期，只用于当次抓取）
            "detail_url": _clean_discovery_text(item.get("detail_url"), 800),
            "community": _clean_discovery_text(item.get("community"), 120),
            "author": author,
            "author_url": _clean_discovery_text(item.get("author_url"), 500),
            "author_followers": item.get("author_followers") if isinstance(item.get("author_followers"), int) else None,
            "author_domain": _clean_discovery_text(item.get("author_domain"), 120),
            "author_badge": _clean_discovery_text(item.get("author_badge"), 120),
            "author_certification": _clean_discovery_text(item.get("author_certification"), 120),
            "author_badge_kinds": _clean_discovery_filter_badges(item.get("author_badge_kinds") or []),
            "content_type": _clean_discovery_text(item.get("content_type"), 40) or "unknown",
            "score": item.get("score") if isinstance(item.get("score"), int) else None,
            "comments": item.get("comments") if isinstance(item.get("comments"), int) else None,
            "shares": item.get("shares") if isinstance(item.get("shares"), int) else None,
            "reads": item.get("reads") if isinstance(item.get("reads"), int) else None,
            "created_at": _clean_discovery_text(item.get("created_at"), 80),
            "snippet": snippet,
            "source_text": source_text,
            "raw_text": raw_text,
            "post_tags": _clean_discovery_string_list(item.get("post_tags")),
            "detail_fetched": bool(item.get("detail_fetched")),
            "media_items": media_items,
        })
    result["posts"] = clean_posts[:limit]
    result["count"] = len(result["posts"])
    return result


def enrich_reddit_post_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed"):
    candidates = []
    for idx, item in enumerate(posts or []):
        url = (item or {}).get("url") or ""
        if not url or "reddit.com/" not in url:
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\u00a0/g, ' ').replace(/[ \t\r\f\v]+/g, ' ').replace(/\n\s+/g, '\n').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const absUrl = (href) => {
    try { return href ? new URL(href, location.href).href : ''; } catch (_) { return href || ''; }
  };
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const firstText = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const text = textOf(el);
      if (text) return text;
    }
    return '';
  };
  const firstHref = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const href = el && (el.href || el.getAttribute('href'));
      if (href) return absUrl(href);
    }
    return '';
  };
  const meta = (...names) => {
    for (const name of names) {
      const el = document.querySelector(`meta[property="${name}"], meta[name="${name}"]`);
      const value = clean(el && el.getAttribute('content'));
      if (value) return value;
    }
    return '';
  };
  const metricFromText = (text, patterns) => {
    const source = clean(text);
    for (const pattern of patterns) {
      const m = source.match(pattern);
      if (m) {
        const n = parseNum(m[1]);
        if (n !== null) return n;
      }
    }
    return null;
  };
  const badLine = /^(Because you['’]ve shown interest|Because you visited|Similar to|Popular on Reddit|Trending now|Promoted|Sponsored|Join|Joined|Share|Award|Reply|Vote|Upvote|Downvote|Log in|Sign up|Open menu|More options|Skip to|Sort by|Add a comment|View community info|See more|View all comments|Top|Best|New|Old|Q&A|Reddit Rules|Privacy Policy|User Agreement|Accessibility|GAMES ON REDDIT|CUSTOM FEEDS)$/i;
  const metricLine = /^(\d[\d.,]*\s*)?(upvotes?|comments?|points?|replies|awards?)$/i;
  const cleanBody = (value, title) => {
    const titleKey = clean(title).toLowerCase();
    const seen = new Set();
    const out = [];
    String(value || '').split(/\n+/).forEach(line => {
      const text = clean(line);
      if (!text || text.length < 2) return;
      if (titleKey && text.toLowerCase() === titleKey) return;
      if (titleKey && /^r\/[A-Za-z0-9_]{2,30}\s*-\s*/.test(text) && text.toLowerCase().includes(titleKey)) return;
      if (badLine.test(text) || metricLine.test(text)) return;
      if (/Reddit Rules\s+Privacy Policy\s+User Agreement\s+Accessibility/i.test(text)) return;
      if (/^Reddit,\s*Inc\.\s*©/i.test(text)) return;
      if (/^[\d.,]+\s+members$/i.test(text)) return;
      if (/^r\/[A-Za-z0-9_]{2,30}$/.test(text) || /^u\/[A-Za-z0-9_-]{2,30}$/.test(text)) return;
      if (/^https?:\/\/\S+$/.test(text)) return;
      const key = text.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      out.push(text);
    });
    return out.join('\n').trim();
  };
  const looksLikeGeneratedImageAlt = (text) => {
    const value = clean(text);
    if (!value) return true;
    if (/^r\/[A-Za-z0-9_]{2,30}\s*-\s*/.test(value)) return true;
    if (/^u\/[A-Za-z0-9_-]{2,30}\s*-\s*/.test(value)) return true;
    if (/^(image|photo|preview|post image|reddit image)$/i.test(value)) return true;
    return false;
  };
  const unique = (items, max) => {
    const seen = new Set();
    const out = [];
    for (const item of items || []) {
      const text = clean(item);
      if (!text || seen.has(text.toLowerCase())) continue;
      seen.add(text.toLowerCase());
      out.push(text);
      if (out.length >= max) break;
    }
    return out;
  };
  const title = clean(
    document.querySelector('shreddit-title')?.getAttribute('title') ||
    firstText(['h1[slot="title"]', 'h1', '[slot="title"]', '[data-testid="post-title"]']) ||
    meta('og:title', 'twitter:title') ||
    document.title
  ).replace(/\s*:\s*r\/[^|]+.*$/i, '').replace(/\s*\|\s*Reddit.*$/i, '');
  const root = document.querySelector('shreddit-post') || document.querySelector('article') || document.body;
  const queryPost = (selector) => Array.from((root || document).querySelectorAll(selector))
    .filter(visible)
    .filter(el => !el.closest('shreddit-comment, [slot="comment"], aside, nav, header, footer, faceplate-hovercard'));
  const bodySelectors = [
    '[slot="text-body"]',
    'div[slot="text-body"]',
    'shreddit-post-body',
    '[data-testid="post-content"]',
    '[data-post-click-location="text-body"]',
    '.md',
    '[id*="post-content"]',
  ];
  const bodyChunks = [];
  for (const selector of bodySelectors) {
    queryPost(selector).forEach(el => {
      const text = cleanBody(el.innerText || el.textContent, title);
      if (text) bodyChunks.push(text);
    });
  }
  const paragraphText = bodyChunks.length ? '' : queryPost('p, li')
    .filter(el => !el.closest('a, button'))
    .map(el => clean(el.innerText || el.textContent))
    .filter(Boolean)
    .join('\n');
  const sourceText = cleanBody(bodyChunks.concat([paragraphText]).join('\n'), title);
  const captionSelectors = [
    'figcaption',
    '[data-testid*="caption"]',
    '[class*="caption" i]',
    '[slot*="caption" i]',
    '[aria-label*="caption" i]',
  ];
  const captions = [];
  captionSelectors.forEach(selector => {
    try {
      queryPost(selector).forEach(el => {
        const text = cleanBody(el.innerText || el.textContent || el.getAttribute('aria-label') || el.getAttribute('title'), title);
        if (text) captions.push(text);
      });
    } catch (_) {}
  });
  queryPost('img').forEach(img => {
    const alt = cleanBody(img.alt || img.getAttribute('aria-label') || img.title || '', title);
    if (alt && !looksLikeGeneratedImageAlt(alt)) captions.push(alt);
  });
  const allText = clean(document.body && (document.body.innerText || document.body.textContent) || '');
  const score = parseNum(root && (root.getAttribute('score') || root.getAttribute('upvote-count') || '')) ?? metricFromText(allText, [
    /([\d.,]+[kKmMwW万亿]?)\s*(?:upvotes?|points?)/i,
    /(?:upvotes?|points?)\s*([\d.,]+[kKmMwW万亿]?)/i,
  ]);
  const comments = parseNum(root && (root.getAttribute('comment-count') || '')) ?? metricFromText(allText, [
    /([\d.,]+[kKmMwW万亿]?)\s*(?:comments?|replies)/i,
    /(?:comments?|replies)\s*([\d.,]+[kKmMwW万亿]?)/i,
  ]);
  const community = clean(root && root.getAttribute('subreddit-prefixed-name')) || (allText.match(/\br\/[A-Za-z0-9_]{2,30}\b/) || [])[0] || '';
  const author = clean(root && root.getAttribute('author')) || firstText(['a[href^="/user/"]', 'a[href*="/user/"]', 'a[href^="/u/"]']);
  const authorUrl = firstHref(['a[href^="/user/"]', 'a[href*="/user/"]', 'a[href^="/u/"]']);
  const mediaItems = [];
  const addMedia = (item) => {
    if (!item || !item.url) return;
    const key = item.type + '|' + item.url;
    if (mediaItems.some(v => (v.type + '|' + v.url) === key)) return;
    mediaItems.push(item);
  };
  queryPost('img').slice(0, 12).forEach(img => {
    const rect = img.getBoundingClientRect();
    const src = img.currentSrc || img.src || img.getAttribute('src') || '';
    if (!src || rect.width < 80 || rect.height < 80) return;
    const alt = cleanBody(img.alt || img.getAttribute('aria-label') || img.title || '', title);
    addMedia({ type: 'image', url: absUrl(src), alt: looksLikeGeneratedImageAlt(alt) ? '' : alt, width: Math.round(rect.width), height: Math.round(rect.height) });
  });
  queryPost('video').slice(0, 4).forEach(video => {
    const rect = video.getBoundingClientRect();
    const src = video.currentSrc || video.src || (video.querySelector('source') && video.querySelector('source').src) || video.poster || '';
    if (!src || rect.width < 80 || rect.height < 80) return;
    addMedia({ type: 'video', url: absUrl(src), poster: video.poster ? absUrl(video.poster) : '', alt: clean(video.getAttribute('aria-label') || video.title || ''), width: Math.round(rect.width), height: Math.round(rect.height) });
  });
  const cleanCaptions = unique(captions.filter(item => !looksLikeGeneratedImageAlt(item)), 8);
  const captionText = cleanCaptions.join('\n');
  const combinedText = cleanBody([sourceText, captionText].filter(Boolean).join('\n'), title);
  return {
    ok: Boolean(title || combinedText || mediaItems.length),
    title: title.slice(0, 180),
    url: location.href,
    community,
    author,
    author_url: authorUrl,
    score,
    comments,
    source_text: combinedText.slice(0, 5000),
    raw_text: combinedText.slice(0, 5000),
    image_captions: cleanCaptions,
    media_items: mediaItems.slice(0, 8),
  };
})()
"""

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"
    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        try:
            navigate_chrome_page(page, url)
            wait_for_discovery_page_ready(page, url, timeout=10 if headless else 14)
            wait_for_discovery_text_signal(page, "Reddit|comment|upvote|r/|u/", timeout=4 if headless else 6)
            if headless:
                send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": "window.scrollBy(0, Math.round(window.innerHeight * 0.28)); true",
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=4)
            else:
                human_pause(risk_level, "step_pause")
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": url}
            if detail.get("ok"):
                title = _clean_discovery_text(detail.get("title"), 180)
                if title and len(title) >= 2:
                    post["title"] = title
                for key in ("score", "comments"):
                    if isinstance(detail.get(key), int):
                        post[key] = detail.get(key)
                for key in ("community", "author", "author_url"):
                    text = _clean_discovery_text(detail.get(key), 500 if key == "author_url" else 120)
                    if text:
                        post[key] = text
                source_text = _clean_discovery_source_text(detail.get("source_text"), 5000)
                if source_text:
                    post["source_text"] = source_text
                    post["snippet"] = _clean_discovery_text(source_text, 500)
                raw_text = _clean_discovery_text(detail.get("raw_text"), 5000)
                if raw_text and len(raw_text) > len(post.get("raw_text") or ""):
                    post["raw_text"] = raw_text
                captions = _clean_discovery_string_list(detail.get("image_captions"), limit=8, text_limit=180)
                if captions:
                    post["image_captions"] = captions
                media_items = _clean_discovery_media_items(detail.get("media_items"), limit=30)
                if media_items:
                    post["media_items"] = media_items
                post["detail_fetched"] = True
            items.append({"rank": post.get("rank"), "url": url, "detail": detail})
            app_log("info", "discovery.reddit_detail_done", rank=post.get("rank"), url=url, ok=bool(detail.get("ok")), text_len=len(post.get("source_text") or ""))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.reddit_detail_failed", rank=post.get("rank"), url=url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("reddit")
    try:
        if original_url:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
    except Exception:
        pass
    return {"ok": True, "count": len(items), "items": items}


def _xiaohongshu_note_id_from_url(url):
    m = re.search(r"/(?:explore|discovery/item|search_result)/([A-Za-z0-9]+)", str(url or ""))
    return m.group(1) if m else ""


def _xiaohongshu_find_card_center(page, note_id, max_scrolls=6):
    """在当前 explore 页面查找指定 noteId 的卡片，返回其可点区域中心坐标。找不到返回 None。

    🔴 两个坑（都踩过）：
    1. 卡片里同一个 note 挂了 3 个 a[href]，第一个是 display:none 的占位，rect 是 0x0；
       直接 querySelector('a[href*=id]') 必然拿到隐藏那个 → 永远找不到坐标。
    2. explore 是瀑布流，图片加载后卡片高度会变，算好的坐标会落到隔壁卡片上
       → 用 elementFromPoint 校验落点，确认压着的还是同一张卡才返回。
    """
    if not note_id:
        return None
    find_expr = r"""
(async () => {
  const noteId = %r;
  const settle = () => new Promise(r => setTimeout(r, 300));
  const visible = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    if (r.width < 40 || r.height < 40) return null;
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return null;
    return r;
  };
  const cardOf = (el) => (el && el.closest ? el.closest('section, [class*="note-item" i], li, [data-note-id]') : null);
  // 页面上可能同时存在同一篇笔记的多份卡片（预渲染副本 / 隐藏列），
  // 必须逐份试：滚动到视口内 → 等一帧 → 落点校验，通过的那份才算数。
  const cards = Array.from(document.querySelectorAll('section[data-note-id="' + noteId + '"], [data-note-id="' + noteId + '"]'));
  const tried = [];
  for (const card of cards) {
    card.scrollIntoView({behavior: 'instant', block: 'center'});
    await settle();
    const anchors = Array.from(card.querySelectorAll('a[href*="' + noteId + '"]'));
    const target = anchors.find(a => visible(a)) || card;
    const r = visible(target) || card.getBoundingClientRect();
    if (!r || r.width < 20 || r.height < 20) { tried.push('rect0'); continue; }
    const x = Math.round(r.x + r.width / 2);
    const y = Math.round(r.y + r.height / 2);
    if (y < 40 || y > innerHeight - 10) { tried.push('offscreen:' + y); continue; }
    const hitCard = cardOf(document.elementFromPoint(x, y));
    const ownCard = cardOf(target) || card;
    if (!hitCard || !ownCard) { tried.push('nocard'); continue; }
    if (!(hitCard === ownCard || hitCard.contains(ownCard) || ownCard.contains(hitCard))) {
      tried.push('hit:' + String(hitCard.getAttribute('data-note-id') || '').slice(0, 8));
      continue;
    }
    return {x, y, w: Math.round(r.width), h: Math.round(r.height), ok: true,
            href: (target.getAttribute && target.getAttribute('href') || '').slice(0, 120)};
  }
  // 兜底：没有任何 data-note-id 卡片时，退回可见锚点
  const anchors = Array.from(document.querySelectorAll(
    'a[href*="/explore/' + noteId + '"], a[href*="/discovery/item/' + noteId + '"], a[href*="/search_result/' + noteId + '"]'
  ));
  for (const a of anchors) {
    if (!visible(a)) continue;
    a.scrollIntoView({behavior: 'instant', block: 'center'});
    await settle();
    const r = visible(a);
    if (!r) continue;
    const x = Math.round(r.x + r.width / 2);
    const y = Math.round(r.y + r.height / 2);
    if (y < 40 || y > innerHeight - 10) continue;
    return {x, y, w: Math.round(r.width), h: Math.round(r.height), ok: true, href: 'anchor-fallback'};
  }
  return {ok: false, diag: {
    reason: 'no_usable_card',
    cards: cards.length,
    tried: tried.slice(0, 4),
    allCards: document.querySelectorAll('[data-note-id]').length,
    firstIds: Array.from(document.querySelectorAll('[data-note-id]')).slice(0, 3).map(x => String(x.getAttribute('data-note-id') || '').slice(0, 8)),
    vw: innerWidth, vh: innerHeight, sy: Math.round(scrollY),
    anchorsById: anchors.length,
  }};
})()
""" % note_id

    last_diag = None
    for attempt in range(max_scrolls + 1):
        try:
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": find_expr,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=5).get("result", {}).get("result", {}).get("value")
            if isinstance(value, dict):
                if value.get("ok") and value.get("x") and value.get("y"):
                    return value
                last_diag = value.get("diag") or last_diag
        except Exception:
            pass
        if attempt < max_scrolls:
            try:
                send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": "window.scrollBy(0, Math.round(window.innerHeight * 0.7)); true",
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=3)
                time.sleep(0.4)
            except Exception:
                pass
    return {"ok": False, "diag": last_diag} if last_diag else None


def _xiaohongshu_click_card(page, card_center, risk_level="balanced", note_id=None):
    """模拟鼠标点击卡片：hover 到中心位置 → mousePressed → mouseReleased。

    note_id 给了就在按下前再校验一次落点——explore 是瀑布流，
    图片加载完会重新排版，早期算好的坐标很容易落到隔壁卡片上。
    """
    x = int(card_center.get("x") or 0)
    y = int(card_center.get("y") or 0)
    if x <= 0 or y <= 0:
        return False
    if note_id:
        verify_expr = r"""
(() => {
  const noteId = %r;
  const cardOf = (el) => (el && el.closest ? el.closest('section, [class*="note-item" i], li, [data-note-id]') : null);
  const hit = cardOf(document.elementFromPoint(%d, %d));
  if (!hit) return false;
  const hitId = String(hit.getAttribute('data-note-id') || '');
  if (hitId) return hitId === noteId;
  const a = hit.querySelector && hit.querySelector('a[href*="' + noteId + '"]');
  return !!a;
})()
""" % (note_id, x, y)
        try:
            same_card = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": verify_expr,
                "returnByValue": True,
            }, timeout=4).get("result", {}).get("result", {}).get("value")
            if same_card is False:
                return False
        except Exception:
            pass
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Page.bringToFront", {}, timeout=3)
    except Exception:
        pass
    try:
        human_chrome_hover(page, x, y, risk_level)
    except Exception:
        pass
    time.sleep(0.1)
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
            "type": "mousePressed",
            "x": x,
            "y": y,
            "button": "left",
            "clickCount": 1,
        }, timeout=5)
        time.sleep(random.uniform(0.04, 0.09))
        send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
            "type": "mouseReleased",
            "x": x,
            "y": y,
            "button": "left",
            "clickCount": 1,
        }, timeout=5)
        return True
    except Exception as exc:
        app_log("warn", "discovery.xhs_click_failed", x=x, y=y, error=str(exc)[:180])
        return False


def _xiaohongshu_close_modal(page, risk_level="balanced"):
    """关闭笔记详情弹窗：优先 Escape，兜底点击关闭按钮。"""
    try:
        send_chrome_key(page, "Escape", code="Escape")
    except Exception:
        pass
    time.sleep(0.2)
    # 兜底：点击关闭按钮
    try:
        close_expr = r"""
(() => {
  const candidates = document.querySelectorAll('[class*="close" i], [class*="Close" i], [aria-label*="close" i], [aria-label*="关闭" i], svg[class*="close" i]');
  for (const el of candidates) {
    const r = el.getBoundingClientRect();
    if (r.width > 0 && r.height > 0 && r.x >= 0 && r.y >= 0) {
      el.click();
      return {clicked: true, x: Math.round(r.x + r.width/2), y: Math.round(r.y + r.height/2)};
    }
  }
  return null;
})()
"""
        result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": close_expr,
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=3).get("result", {}).get("result", {}).get("value")
        if not result:
            # 再试一次 Escape
            try:
                send_chrome_key(page, "Escape", code="Escape")
            except Exception:
                pass
    except Exception:
        pass
    time.sleep(0.3)


def _xiaohongshu_open_note_direct(page, detail_url, note_id, timeout=14):
    """用卡片里带 xsec_token 的地址直开笔记页（比点卡片稳得多）。

    🔴 不带 token 的 /explore/<id> 会 404（「当前笔记暂时无法浏览」），带 token 才正常渲染，
    而且 SSR 里就带 noteDetailMap —— 图片、正文、评论首屏全在，不用管瀑布流坐标和弹窗关闭。
    """
    if not detail_url or not note_id:
        return False
    try:
        navigate_chrome_page(page, detail_url)
        wait_for_discovery_page_ready(page, detail_url, timeout=8)
    except Exception:
        return False
    check_expr = r"""
(() => {
  const st = window.__INITIAL_STATE__ || {};
  const ndm = (st.note && st.note.noteDetailMap) || {};
  const entry = ndm[%r];
  const note = entry && entry.note;
  if (note && ((note.imageList || []).length || String(note.desc || '').length >= 10)) return true;
  const mask = document.querySelector('.note-detail-mask');
  if (!mask) return false;
  const r = mask.getBoundingClientRect();
  return r.width > 300 && r.height > 300 && (mask.innerText || '').trim().length > 30;
})()
"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            ready = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": check_expr % (note_id,),
                "returnByValue": True,
            }, timeout=4).get("result", {}).get("result", {}).get("value")
            if ready:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _xiaohongshu_expand_comments(page, rounds=3):
    """把评论多滚几屏：首屏只有 ~10 条，滚动会继续加载（DOM 会累积）。"""
    expr = r"""
(() => {
  const canScroll = (el) => el && el.scrollHeight > el.clientHeight + 40;
  const nodes = Array.from(document.querySelectorAll('.comment-item, [class*="comment-item" i], [class*="commentItem" i]'));
  const hit = [];
  for (const n of nodes) {
    let p = n.parentElement;
    for (let d = 0; d < 8 && p; d++, p = p.parentElement) {
      if (canScroll(p)) { p.scrollTop = p.scrollHeight; hit.push(String(p.className || p.tagName).slice(0, 28)); break; }
    }
    if (hit.length >= 2) break;
  }
  if (!hit.length) {
    const mask = document.querySelector('.note-detail-mask');
    if (mask && canScroll(mask)) { mask.scrollTop = mask.scrollHeight; hit.push('mask'); }
    else { window.scrollTo(0, document.body.scrollHeight); hit.push('window'); }
  }
  return hit;
})()
"""
    for _ in range(max(1, int(rounds or 1))):
        try:
            send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expr, "returnByValue": True,
            }, timeout=5)
        except Exception:
            pass
        time.sleep(1.2)


def enrich_xiaohongshu_post_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed"):
    candidates = []
    for idx, item in enumerate(posts or []):
        url = (item or {}).get("url") or ""
        if not url or "xiaohongshu.com/" not in url:
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\u00a0/g, ' ').replace(/[ \t\r\f\v]+/g, ' ').replace(/\n\s+/g, '\n').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const absUrl = (href) => {
    try { return href ? new URL(href, location.href).href : ''; } catch (_) { return href || ''; }
  };
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const firstText = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const text = textOf(el);
      if (text) return text;
    }
    return '';
  };
  const firstHref = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const href = el && (el.href || el.getAttribute('href'));
      if (href) return absUrl(href);
    }
    return '';
  };
  const metric = (text, names) => {
    for (const name of names) {
      const patterns = [
        new RegExp('([\\\\d.,]+[kKmMwW万亿]?)\\\\s*' + name, 'i'),
        new RegExp(name + '\\\\s*([\\\\d.,]+[kKmMwW万亿]?)', 'i'),
      ];
      for (const pattern of patterns) {
        const m = clean(text).match(pattern);
        if (m) {
          const n = parseNum(m[1]);
          if (n !== null) return n;
        }
      }
    }
    return null;
  };
  const meta = (...names) => {
    for (const name of names) {
      const el = document.querySelector(`meta[property="${name}"], meta[name="${name}"]`);
      const value = clean(el && el.getAttribute('content'));
      if (value) return value;
    }
    return '';
  };
	  // 优先查找笔记详情弹窗容器（点击打开详情后存在），避免抓到列表页背景图片
	  // 小红书 explore 页点击卡片后，会在 body 末尾插入一个全屏遮罩+详情容器
	  // 选择器覆盖多种命名：note-detail-mask / detail-container / note-content / interaction-container / note-container
	  // 额外兜底：查找 position:fixed 且面积大的遮罩层
	  const detailCandidates = [];
	  document.querySelectorAll(
	    '.note-detail-mask, [class*="note-detail" i]:not([class*="note-item" i]), [class*="detail-container" i], [class*="note-content" i], .interaction-container, [class*="note-container" i], [class*="mask" i]'
	  ).forEach(el => {
	    const r = el.getBoundingClientRect();
	    const s = getComputedStyle(el);
	    const cls = String(el.className || '');
	    // 🔴 排除图标/贴纸类遮罩（如 <i class="reds-mask">）：曾把这种元素当详情根，抓到一堆空数据
	    if (/^(I|SVG|IMG)$/i.test(el.tagName)) return;
	    if (/reds-|icon|sticker|_mask-icon/i.test(cls)) return;
	    if (!el.querySelector('img, video') && (el.innerText || '').trim().length < 12) return;
	    if (r.width > 400 && r.height > 300 && s.display !== 'none' && s.visibility !== 'hidden') {
	      detailCandidates.push({el, w: r.width, h: r.height, cls: cls.slice(0, 80)});
	    }
	  });
	  detailCandidates.sort((a, b) => (b.w * b.h) - (a.w * a.h));
	  const detailRoot = detailCandidates[0] && detailCandidates[0].el;
	  const root = detailRoot || document.querySelector('article, main') || document.body;
	  const allText = clean(root.innerText || root.textContent || document.body.innerText || '');
	  // 标题/作者只在 root 内查找（避免匹配到列表页第一个卡片）
	  const firstTextIn = (rootEl, selectors) => {
	    for (const selector of selectors) {
	      const el = rootEl && rootEl.querySelector(selector);
	      const text = textOf(el);
	      if (text) return text;
	    }
	    return '';
	  };
	  const firstHrefIn = (rootEl, selectors) => {
	    for (const selector of selectors) {
	      const el = rootEl && rootEl.querySelector(selector);
	      const href = el && (el.href || el.getAttribute('href'));
	      if (href) return absUrl(href);
	    }
	    return '';
	  };
	  let title = firstTextIn(root, ['[class*="title" i]', '#detail-title', 'h1', 'h2']) || meta('og:title', 'twitter:title') || document.title;
	  // 作者名提取：小红书详情页作者名常与"关注"按钮在同一容器，需去除"关注"/"已关注"等噪声后缀
	  const rawAuthor = firstTextIn(root, ['[class*="author" i]', '[class*="username" i]', '[class*="nickname" i]', 'a[href*="/user/profile/"]']);
	  let author = rawAuthor.replace(/\s*(关注|已关注|Follow|关注Ta)\s*$/i, '').trim();
	  const authorUrl = firstHrefIn(root, ['a[href*="/user/profile/"]', 'a[href*="/user/"]']);
	  let content = firstTextIn(root, ['[class*="desc" i]', '[class*="content" i]', '[class*="note-text" i]', 'article']) || allText;
	  const blocked = /当前笔记暂时无法浏览|请打开小红书App扫码查看|小红书如何扫码|返回首页/.test([title, content, allText].join(' '));
	  let tags = (content.match(/#[^\s#，。,.!?！？:：;；]{2,40}/g) || []).map(tag => tag.replace(/^#/, '')).slice(0, 12);
  const mediaItems = [];
  const add = (item) => {
    if (!item || !item.url) return;
    // blob:/data: 是页面内临时对象，存进结果换个页面就打不开了（之前「图片裂开」就是它）
    if (/^(blob|data):/i.test(String(item.url))) return;
    if (item.poster && /^(blob|data):/i.test(String(item.poster))) item = Object.assign({}, item, {poster: ''});
    if (!/^(https?:)?\/\//i.test(String(item.url))) return;
    const key = item.type + '|' + item.url;
    if (mediaItems.some(v => (v.type + '|' + v.url) === key)) return;
    mediaItems.push(item);
  };
  const fixUrl = (u) => {
    const s = String(u || '');
    if (!s) return '';
    if (s.startsWith('//')) return 'https:' + s;
    // 状态里的图片地址常是 http://sns-webpic-qc.xhscdn.com/...，统一升到 https
    if (/^http:\/\//i.test(s) && /xhscdn\.com/i.test(s)) return s.replace(/^http:/i, 'https:');
    return s;
  };
  // ---- 1) 优先读页面全局状态 __INITIAL_STATE__.note.noteDetailMap ----
  // 小红书详情弹窗里只有当前一张图真实存在于 DOM（轮播懒加载），
  // 其它图片、视频地址、评论首屏全在 Vue 状态里，必须从这里取才拿得全。
  const stateNoteInfo = (() => {
    try {
      const st = window.__INITIAL_STATE__ || {};
      const ndm = (st.note && st.note.noteDetailMap) || {};
      // 小红书会把「当前笔记」塞到 key='undefined' 下，真实 id 才是另一个 key，必须排掉
      const ids = Object.keys(ndm || {}).filter(k => k && k !== 'undefined');
      if (!ids.length) return null;
      const hrefM = String(location.href || '').match(/\/(?:explore|discovery\/item|search_result|note)\/([0-9a-zA-Z]{24})/);
      const urlId = (hrefM && hrefM[1]) || '';
      const summary = ids.map(k => {
        const e = ndm[k] || {};
        const n = e.note || {};
        const imgs = (n.imageList || []).length;
        const descLen = clean(n.desc || '').length;
        return {
          k,
          noteId: String(n.noteId || ''),
          imgs,
          descLen,
          hasInteract: !!n.interactInfo,
          // 选「填得最全」的那条：图多、有正文、有互动数据
          score: imgs * 10 + (descLen ? 5 : 0) + (n.interactInfo ? 3 : 0),
        };
      });
      let pick = null;
      if (urlId) pick = summary.find(s => s.k === urlId) || summary.find(s => s.noteId === urlId) || null;
      if (!pick) {
        const curId = (st.note && st.note.currentNoteId) || '';
        if (curId) pick = summary.find(s => s.k === curId) || summary.find(s => s.noteId === curId) || null;
      }
      if (!pick) pick = summary.slice().sort((a, b) => b.score - a.score)[0];
      if (!pick) return null;
      const entry = ndm[pick.k] || {};
      return {key: pick.k, urlId, ids: summary.map(s => s.k + ':' + s.noteId + ':' + s.imgs), entries: summary.map(s => s.k.slice(0, 10) + '|' + s.noteId.slice(0, 10) + '|i' + s.imgs + '|d' + s.descLen + '|' + (s.hasInteract ? 'it' : '-')), note: entry.note || {}, comments: entry.comments || null, entryKeys: Object.keys(entry).slice(0, 24)};    } catch (e) { return null; }
  })();
  const stateNote = (stateNoteInfo && stateNoteInfo.note) || {};
  const stateImageUrl = (obj) => {
    if (!obj) return '';
    const info = obj.infoList || obj.info_list || [];
    let first = '';
    for (const it of info) {
      const scene = String((it && (it.imageScene || it.image_scene)) || '');
      const u = fixUrl((it && it.url) || '');
      if (!u) continue;
      if (/DFT/i.test(scene)) return u;          // WB_DFT = 原图
      if (!first) first = u;
    }
    return first || fixUrl(obj.urlDefault || obj.url_default || obj.urlPre || obj.url_pre || obj.url || '');
  };
  if (stateNoteInfo) {
    (stateNote.imageList || stateNote.image_list || []).forEach(it => {
      const u = stateImageUrl(it);
      if (!u) return;
      add({type:'image', url:u, alt:'', width:Number(it.width) || 0, height:Number(it.height) || 0});
    });
    const v = stateNote.video || {};
    const streams = ((v.media || {}).stream) || {};
    const videoCands = [];
    const pushV = (u) => { if (u && /\.(mp4|m3u8|mov|webm)(\?|$)/i.test(String(u))) videoCands.push(fixUrl(u)); };
    ['h264', 'h265', 'h266', 'av1'].forEach(codec => {
      (streams[codec] || []).forEach(s => {
        pushV(s && (s.masterUrl || s.master_url || s.url));
        ((s && (s.backupUrls || s.backup_urls)) || []).forEach(pushV);
      });
    });
    if (!videoCands.length && v.consumer && v.consumer.originVideoKey) {
      pushV('https://sns-video-bd.xhscdn.com/' + v.consumer.originVideoKey);
    }
    if (videoCands.length) add({type:'video', url:videoCands[0], poster: stateImageUrl((stateNote.imageList || [])[0]) || '', alt:'', width:0, height:0});
  }
  // ---- 状态里的正文 / 作者 / 互动数 / 评论（比 DOM 稳，不受滚动懒加载影响）----
  const stateUser = stateNote.user || stateNote.userInfo || {};
  if (stateNoteInfo) {
    const sTitle = clean(stateNote.title || '');
    const sDesc = clean(stateNote.desc || stateNote.description || '');
    if (sTitle) title = sTitle;
    if (sDesc && sDesc.length > (content || '').length) content = sDesc;
    const sAuthor = clean(stateUser.nickname || stateUser.nickName || stateUser.name || '');
    if (sAuthor) author = sAuthor;
    const sTags = (Array.isArray(stateNote.tagList) ? stateNote.tagList : []).map(t => clean((t && (t.name || t.title)) || '')).filter(Boolean);
    if (sTags.length) tags = sTags.slice(0, 12);
    else if (sDesc) tags = (sDesc.match(/#[^\s#，。,.!?！？:：;；]{2,40}/g) || []).map(t => t.replace(/^#/, '')).slice(0, 12);
  }
  const stateInteract = stateNote.interactInfo || stateNote.interact_info || {};
  // 注意：interactInfo 里的数字是字符串（"1031"），早期按 typeof number 判断导致全部落空
  const toNum = (v) => {
    if (typeof v === 'number') return isFinite(v) ? v : null;
    const s = clean(v);
    if (!s) return null;
    const m = s.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const sLikes = toNum(stateInteract.likedCount != null ? stateInteract.likedCount : stateInteract.liked_count);
  const sFavorites = toNum(stateInteract.collectedCount != null ? stateInteract.collectedCount : stateInteract.collected_count);
  const sCommentCount = toNum(stateInteract.commentCount != null ? stateInteract.commentCount : stateInteract.comment_count);
  const sShares = toNum(stateInteract.shareCount != null ? stateInteract.shareCount : (stateInteract.sharedCount != null ? stateInteract.sharedCount : stateInteract.shared_count));
  // viewCount 一般没有；有就顺带用（浏览在弹窗里不展示）
  const sReads = toNum(stateInteract.viewCount != null ? stateInteract.viewCount : stateInteract.view_count);
  const stateComments = [];
  const commentDebug = {listPath: '', raw: 0, hasSub: 0};
  if (stateNoteInfo && stateNoteInfo.comments) {
    const cRoot = stateNoteInfo.comments || {};
    let list = cRoot.list || cRoot.comments || [];
    if (!Array.isArray(list)) list = [];
    commentDebug.raw = list.length;
    list.forEach(c => {
      if (!c) return;
      const text = clean(c.content || c.text || '');
      if (!text) return;
      const ui = c.userInfo || c.user_info || {};
      const subs = c.subComments || c.sub_comments || [];
      if (Array.isArray(subs) && subs.length) commentDebug.hasSub += subs.length;
      stateComments.push({
        author: clean(ui.nickname || ui.nickName || c.nickname || ''),
        text: text.slice(0, 400),
        likes: toNum(c.likeCount != null ? c.likeCount : c.like_count),
      });
      // 楼中楼也带上（作者回复常有信息量），最多 3 条
      (Array.isArray(subs) ? subs : []).slice(0, 3).forEach(sc => {
        const st = clean(sc && (sc.content || sc.text) || '');
        if (!st) return;
        const sui = (sc && (sc.userInfo || sc.user_info)) || {};
        stateComments.push({
          author: clean(sui.nickname || sui.nickName || ''),
          text: ('回复：' + st).slice(0, 400),
          likes: toNum(sc && (sc.likeCount != null ? sc.likeCount : sc.like_count)),
        });
      });
    });
  }
  // ---- 2) DOM 兜底：状态取不到图时才扫详情弹窗里的 img ----
  // 图片/视频只从详情弹窗容器内提取，避免抓到列表页背景的其他卡片
  if (!mediaItems.some(m => m.type === 'image')) {
    Array.from(root.querySelectorAll('img')).filter(visible).slice(0, 30).forEach(img => {
      const r = img.getBoundingClientRect();
      const src = img.currentSrc || img.getAttribute('data-src') || img.src || img.getAttribute('src') || '';
      if (!src || r.width < 80 || r.height < 80 || /^data:/i.test(src) || /^blob:/i.test(src)) return;
      add({type:'image', url:absUrl(src), alt:clean(img.alt || img.title || img.getAttribute('aria-label')), width:Math.round(r.width), height:Math.round(r.height)});
    });
  }
  // 视频提取：优先 video 标签的 currentSrc/src，再查 source 标签，最后查 data-src 属性
  const videoDebug = {videoTags: 0, videoWithSrc: 0, stateFound: false, stateUrls: [], videoInfo: []};
  const videoTags = Array.from(root.querySelectorAll('video'));
  videoDebug.videoTags = videoTags.length;
  videoTags.slice(0, 4).forEach(video => {
    const r = video.getBoundingClientRect();
    const src = video.currentSrc || video.src || (video.querySelector('source') && video.querySelector('source').src) || video.getAttribute('data-src') || '';
    const poster = video.poster || video.getAttribute('data-poster') || '';
    videoDebug.videoInfo.push({src: String(src).slice(0, 80), poster: String(poster).slice(0, 80), w: Math.round(r.width), h: Math.round(r.height)});
    if (!src && !poster) return;
    // 放宽尺寸过滤：视频可能因为容器尺寸为0而误判，只要有 src/poster 就保留
    if (r.width < 40 && r.height < 40 && !src) return;
    if (src) videoDebug.videoWithSrc++;
    add({type:'video', url:absUrl(src), poster: poster ? absUrl(poster) : '', alt:clean(video.getAttribute('aria-label') || video.title), width:Math.round(r.width), height:Math.round(r.height)});
  });
  // 兜底1：小红书视频可能通过 video 元素外的 source/data 属性承载，查找带 video 信号的容器
  if (!mediaItems.some(m => m.type === 'video')) {
    const videoContainers = root.querySelectorAll('[class*="video" i], [class*="player" i], [data-video-id], [class*="media-wrapper" i]');
    Array.from(videoContainers).filter(visible).slice(0, 3).forEach(container => {
      const v = container.querySelector('video');
      if (v) return; // 已在上方处理
      const src = container.getAttribute('data-src') || container.getAttribute('data-video') || '';
      const poster = container.querySelector('img') ? (container.querySelector('img').currentSrc || container.querySelector('img').src) : '';
      if (!src && !poster) return;
      const r = container.getBoundingClientRect();
      if (r.width < 80 && r.height < 80) return;
      add({type:'video', url:absUrl(src), poster: poster ? absUrl(poster) : '', alt:clean(container.getAttribute('aria-label') || container.title), width:Math.round(r.width), height:Math.round(r.height)});
    });
  }
  // 兜底2：从页面 JS 全局状态提取视频 URL（小红书视频笔记的 video 标签常无 src，URL 存在 __INITIAL_STATE__）
  let stateFound = null;
  if (!mediaItems.some(m => m.type === 'video')) {
    try {
      const stateKeys = ['__INITIAL_STATE__', '__INITIAL_SSR_STATE__', '__NEXT_DATA__', '__NUXT__'];
      for (const key of stateKeys) {
        if (window[key]) { stateFound = window[key]; break; }
      }
      if (stateFound) {
        videoDebug.stateFound = true;
        // 用 JSON.stringify 序列化整个 state（避免 Vue reactive proxy 导致遍历失败）
        // 然后用正则提取所有视频 CDN URL
        // Vue reactive proxy 可能含循环引用导致 JSON.stringify 抛异常，用 try/catch + 兜底
        let stateJson = '';
        try {
          stateJson = JSON.stringify(stateFound);
        } catch(_) {
          // 循环引用兜底：用自定义序列化（限制深度）
          try {
            const seen = new WeakSet();
            const safeStr = (obj, depth) => {
              if (depth > 6) return '...';
              if (obj === null || typeof obj !== 'object') return JSON.stringify(obj);
              if (seen.has(obj)) return '"[Circular]"';
              seen.add(obj);
              if (Array.isArray(obj)) {
                return '[' + obj.slice(0, 20).map(i => safeStr(i, depth + 1)).join(',') + ']';
              }
              const keys = Object.keys(obj).slice(0, 30);
              return '{' + keys.map(k => JSON.stringify(k) + ':' + safeStr(obj[k], depth + 1)).join(',') + '}';
            };
            stateJson = safeStr(stateFound, 0);
          } catch(__) { stateJson = ''; }
        }
        videoDebug.stateJsonLen = stateJson.length;
        // 匹配视频 URL：只认真正的视频流（带视频后缀 / sns-video 域名）。
        // 旧版把 xhscdn 上任意 URL 都当视频，结果 .js / .zip 静态资源被当成两条「视频」。
        const isVideoUrl = (u) => {
          const s = String(u || '');
          if (!/^https?:/i.test(s)) return false;
          if (/\.(js|css|zip|json|png|jpe?g|webp|gif|svg|ico)(\?|$)/i.test(s)) return false;
          return /\.(mp4|m3u8|mov|webm|flv)(\?|$)/i.test(s) || /sns-video|video\.xhscdn|video\.bd/.test(s);
        };
        const urlRegex = /"(https?:\\?\/\\?\/[^"\\]{20,})"/gi;
        const videoUrls = [];
        let m;
        while ((m = urlRegex.exec(stateJson)) !== null) {
          const u = m[1].replace(/\\\//g, '/');
          if (!isVideoUrl(u)) continue;
          if (!videoUrls.includes(u)) videoUrls.push(u);
          if (videoUrls.length >= 6) break;
        }
        // 兜底：如果以上没匹配到，匹配 video / stream 命名空间附近的 URL 值
        if (videoUrls.length === 0) {
          const nsRegex = /"(?:video|stream|masterUrl|backupUrls|mediaUrl|playUrl|originVideoKey)"\s*:\s*"(https?:\\?\/\\?\/[^"\\]{20,})"/gi;
          while ((m = nsRegex.exec(stateJson)) !== null) {
            const u = m[1].replace(/\\\//g, '/');
            if (!isVideoUrl(u)) continue;
            if (!videoUrls.includes(u)) videoUrls.push(u);
            if (videoUrls.length >= 6) break;
          }
        }
        videoDebug.stateUrls = videoUrls.slice(0, 3);
        videoUrls.slice(0, 2).forEach(vurl => {
          add({type:'video', url:absUrl(vurl), poster:'', alt:'', width:0, height:0});
        });
      }
    } catch (_) {}
  }
  // 点赞/收藏/评论数：从交互区按钮提取数字
  // 小红书详情页右侧有一列交互按钮（赞、收藏、评论、分享），每个按钮含 count 文本
  const interactBar = root.querySelector('[class*="interact" i], [class*="interaction" i], [class*="operator" i], [class*="operate" i], [class*="engage" i]');
  const interactRoot = interactBar || root;
  const countFromBtn = (keywords) => {
    const btns = interactRoot.querySelectorAll('button, [class*="btn" i], [class*="item" i], [class*="like" i], [class*="collect" i], [class*="chat" i], [class*="comment" i], [class*="share" i]');
    for (const btn of btns) {
      const txt = clean(btn.innerText || btn.textContent || '');
      const aria = clean(btn.getAttribute('aria-label') || '');
      const haystack = txt + ' ' + aria;
      for (const kw of keywords) {
        if (haystack.includes(kw)) {
          const n = parseNum(txt.replace(kw, '').trim());
          if (n !== null) return n;
        }
      }
    }
    return null;
  };
  const likes = sLikes != null ? sLikes : countFromBtn(['赞', '点赞', '喜欢']);
  const favorites = sFavorites != null ? sFavorites : countFromBtn(['收藏', 'star', '星标']);
  const commentsCount = sCommentCount != null ? sCommentCount : (countFromBtn(['评论', '回复']) || metric(allText, ['评论', '回复']));
  const sharesCount = sShares != null ? sShares : (countFromBtn(['分享', '转发']) || metric(allText, ['分享', '转发']));
  // DOM 评论：状态里只有首屏一页，展开更多之后靠 DOM 补齐（按正文去重合并）
  {
    const seen = new Set(stateComments.map(c => clean(c.text).slice(0, 24)));
    const nodes = root.querySelectorAll('.comment-item, [class*="comment-item" i], [class*="commentItem" i], [class*="comment-inner" i], [class*="comment-content" i], [class*="commentContent" i]');
    let added = 0;
    Array.from(nodes).slice(0, 120).forEach(el => {
      const txt = clean(el.innerText || el.textContent || '');
      if (!txt) return;
      const lines = txt.split('\n').map(v => v.trim()).filter(Boolean);
      const body = lines.length > 1 ? lines.slice(1).join(' ') : lines[0];
      if (!body || body.length < 2) return;
      const key = body.slice(0, 24);
      if (seen.has(key)) return;
      seen.add(key);
      stateComments.push({author: lines.length > 1 ? lines[0].slice(0, 40) : '', text: body.slice(0, 400), likes: null});
      added += 1;
    });
    commentDebug.domAdded = added;
  }
  // 调试：记录所有交互按钮的文本，用于诊断 countFromBtn 匹配问题
  const interactBtnTexts = [];
  interactRoot.querySelectorAll('button, [class*="btn" i], [class*="item" i], [class*="like" i], [class*="collect" i], [class*="chat" i], [class*="comment" i], [class*="share" i]').forEach(btn => {
    const txt = clean(btn.innerText || btn.textContent || '').slice(0, 30);
    if (txt) interactBtnTexts.push(txt);
  });
	  return {
	    ok: !blocked && Boolean(stateNoteInfo || detailRoot) && Boolean(title || content || mediaItems.length),
	    blocked,
	    title: clean(title).replace(/\s*-\s*小红书.*$/i, '').slice(0, 180),
    url: location.href,
    community: '小红书',
    author,
    author_url: authorUrl,
    score: likes,
    likes: likes,
    favorites: favorites,
    comments: commentsCount,
    shares: sharesCount,
    reads: sReads != null ? sReads : metric(allText, ['浏览', '阅读']),
    source_text: clean(content).slice(0, 5000),
    raw_text: clean(allText).slice(0, 5000),
    post_tags: tags,
    top_comments: stateComments.slice(0, 50),
    media_items: mediaItems.slice(0, 30),
    _debug: {
      detailFound: !!detailRoot,
      detailClass: detailRoot ? String(detailRoot.className || '').slice(0, 120) : '',
      detailCandidates: detailCandidates.slice(0, 3).map(c => ({cls: c.cls, w: Math.round(c.w), h: Math.round(c.h)})),
      rootTag: root ? root.tagName : '',
      rootClass: root ? String(root.className || '').slice(0, 120) : '',
      video: videoDebug,
      interactBtns: interactBtnTexts.slice(0, 12),
      stateNote: stateNoteInfo ? {
        key: stateNoteInfo.key,
        urlId: stateNoteInfo.urlId,
        href: String(location.href || '').slice(0, 120),
        ids: stateNoteInfo.ids,
        entries: stateNoteInfo.entries,
        entryKeys: stateNoteInfo.entryKeys,
        noteKeys: Object.keys(stateNote).slice(0, 30),
        imageCount: (stateNote.imageList || []).length,
        hasVideo: !!stateNote.video,
        interact: stateInteract,
        commentsPath: stateNoteInfo.comments ? Object.keys(stateNoteInfo.comments).slice(0, 10) : [],
        commentDebug: commentDebug,
        finalComments: stateComments.length,
        finalImages: mediaItems.filter(m => m.type === 'image').length,
        firstImage: (mediaItems.find(m => m.type === 'image') || {}).url || '',
      } : null,
      stateSnippet: (function(){ try { const s = JSON.stringify(stateFound || {}).slice(0, 800); return s; } catch(_) { return ''; } })(),
    },
  };
})()
"""

    # 确保在 explore 页面上（点击模式的前提）
    explore_url = PLATFORM_DISCOVERY_URLS.get("xiaohongshu") or "https://www.xiaohongshu.com/explore"
    try:
        current_state = discovery_page_state(page)
        current_url = str(current_state.get("url") or "")
        if "xiaohongshu.com" not in current_url:
            navigate_chrome_page(page, explore_url)
            wait_for_discovery_page_ready(page, explore_url, timeout=10)
    except Exception:
        try:
            navigate_chrome_page(page, explore_url)
            wait_for_discovery_page_ready(page, explore_url, timeout=10)
        except Exception:
            pass

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"

    # 瀑布流图片没加载完时卡片高度会跳，鼠标坐标跟着漂 → 先等一次图片+高度稳定再开始点
    try:
        settle_expr = r"""
(() => {
  const imgs = Array.from(document.images || []);
  return {pending: imgs.filter(i => !i.complete).length, total: imgs.length, h: document.body.scrollHeight};
})()
"""
        last_h = None
        settle_deadline = time.time() + 5
        while time.time() < settle_deadline:
            info = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": settle_expr,
                "returnByValue": True,
            }, timeout=4).get("result", {}).get("result", {}).get("value") or {}
            pending = int(info.get("pending") or 0)
            height = info.get("h")
            if pending == 0 and height == last_h:
                break
            last_h = height
            time.sleep(0.35)
    except Exception:
        pass

    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        note_id = _xiaohongshu_note_id_from_url(url)
        clicked_open = False
        direct_opened = False
        try:
            # ① 优先：用卡片链接里带 xsec_token 的地址直开笔记页。
            #    不带 token 的 /explore/<id> 会 404；带 token 的 SSR 里就带 noteDetailMap
            #    （图片、正文、评论首屏全在），且不受瀑布流坐标漂移 / 弹窗残留影响。
            detail_url = str(post.get("detail_url") or "").strip()
            if note_id and detail_url and "xiaohongshu.com" in detail_url:
                if not headless:
                    human_pause(risk_level, "step_pause")
                if _xiaohongshu_open_note_direct(page, detail_url, note_id):
                    clicked_open = True
                    direct_opened = True
                    app_log("info", "discovery.xhs_open_direct", rank=post.get("rank"), note_id=note_id)
                else:
                    app_log("warn", "discovery.xhs_open_direct_failed", rank=post.get("rank"), note_id=note_id)
                    try:
                        navigate_chrome_page(page, explore_url)
                        wait_for_discovery_page_ready(page, explore_url, timeout=10)
                        time.sleep(0.8)
                    except Exception:
                        pass

            # ② 直开没成：退回模拟鼠标点击卡片打开详情弹窗
            if note_id and not clicked_open:
                # 瀑布流会在图片加载后重新排版，坐标点歪就点到隔壁去了 → 重定位重试
                for click_attempt in range(3):
                    card_center = _xiaohongshu_find_card_center(page, note_id, max_scrolls=6)
                    if not card_center or not card_center.get("ok"):
                        app_log("warn", "discovery.xhs_card_not_found", rank=post.get("rank"),
                                note_id=note_id, attempt=click_attempt,
                                diag=(card_center or {}).get("diag"))
                        time.sleep(0.5)
                        continue
                    if not headless and click_attempt == 0:
                        human_pause(risk_level, "step_pause")
                    if _xiaohongshu_click_card(page, card_center, risk_level, note_id=note_id):
                        clicked_open = True
                        break
                    app_log("warn", "discovery.xhs_click_retry", rank=post.get("rank"), attempt=click_attempt, note_id=note_id)
                    time.sleep(0.6)
                if clicked_open:
                    # 轮询等待笔记详情弹窗容器出现再提取（避免抓到列表页背景）
                    detail_ready_expr = r"""
(() => {
  const el = document.querySelector('.note-detail-mask, [class*="note-detail" i]:not([class*="note-item" i]), [class*="detail-container" i], [class*="note-content" i], .interaction-container, [class*="note-container" i]');
  if (!el) return false;
  const r = el.getBoundingClientRect();
  const s = getComputedStyle(el);
  return r.width > 300 && r.height > 300 && s.display !== 'none' && s.visibility !== 'hidden';
})()
"""
                    deadline = time.time() + (5 if headless else 8)
                    while time.time() < deadline:
                        try:
                            ready = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                                "expression": detail_ready_expr,
                                "returnByValue": True,
                                "awaitPromise": True,
                            }, timeout=4).get("result", {}).get("result", {}).get("value")
                            if ready:
                                break
                        except Exception:
                            pass
                        time.sleep(0.35)
                    # 详情容器就绪后再等一下让图片加载
                    time.sleep(0.4)
                    if not headless:
                        human_pause(risk_level, "step_pause")
                    # 评论首屏只带 ~10 条，滚动几屏让评论区继续加载（DOM 累积，提取时去重合并）
                    _xiaohongshu_expand_comments(page, rounds=3)

            # 兜底：直连 /explore/<id> 会 404（缺 xsec_token，token 只在卡片链接里），
            # 所以点不到时只能回列表页重新定位，不能拿 url 硬导航。
            if not clicked_open:
                app_log("warn", "discovery.xhs_click_failed_recover", rank=post.get("rank"), note_id=note_id)
                try:
                    navigate_chrome_page(page, explore_url)
                    wait_for_discovery_page_ready(page, explore_url, timeout=10)
                    time.sleep(1.0)
                    retry_center = _xiaohongshu_find_card_center(page, note_id, max_scrolls=4)
                    if retry_center and retry_center.get("ok") and _xiaohongshu_click_card(page, retry_center, risk_level, note_id=note_id):
                        clicked_open = True
                        time.sleep(1.2)
                except Exception as exc:
                    app_log("warn", "discovery.xhs_recover_failed", error=str(exc)[:160])
                if not clicked_open:
                    app_log("warn", "discovery.xhs_skip_post", rank=post.get("rank"), note_id=note_id)

            # 视频笔记：点击播放按钮触发视频加载（video 标签在播放前通常没有 src）
            try:
                play_click_expr = r"""
(() => {
  const candidates = document.querySelectorAll('[class*="play" i], [class*="player" i] [class*="btn" i], [class*="video" i] [class*="play" i], button[aria-label*="play" i], [class*="play-btn" i]');
  for (const el of candidates) {
    const r = el.getBoundingClientRect();
    if (r.width > 10 && r.height > 10) {
      el.click();
      return {clicked: true, cls: String(el.className || '').slice(0, 60)};
    }
  }
  return null;
})()
"""
                play_result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": play_click_expr,
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=4).get("result", {}).get("result", {}).get("value")
                if play_result:
                    time.sleep(1.2)  # 等待视频开始加载
            except Exception:
                pass

            value = {}
            # 弹窗内容/接口可能比容器慢（首屏懒加载），取不到东西时再等一轮重取
            for attempt in range(4):
                value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": expression,
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
                if isinstance(value, dict) and value.get("ok") and (value.get("media_items") or value.get("source_text")):
                    total_comments = value.get("comments")
                    loaded = len(value.get("top_comments") or [])
                    # 有评论数却没抓到评论（评论接口还在路上）→ 再等一轮
                    if isinstance(total_comments, int) and total_comments > 0 and loaded == 0 and attempt < 3:
                        time.sleep(1.6)
                        continue
                    break
                if attempt < 3:
                    time.sleep(1.4)
            detail = value if isinstance(value, dict) else {"ok": False, "url": url}
            detail["clicked_open"] = clicked_open
            # 打开的可能不是这条笔记（点偏 / 弹窗没关干净），状态里的 note id 会对不上。
            # 对不上就关掉弹窗、重新定位卡片再点一次；直连 URL 走不通（SSR 不带详情，状态是空的）。
            got_note_id = str(((detail.get("_debug") or {}).get("stateNote") or {}).get("key") or "")
            if note_id and got_note_id and got_note_id != note_id:
                app_log("warn", "discovery.xhs_detail_mismatch", rank=post.get("rank"),
                        want=note_id, got=got_note_id, images=len(detail.get("media_items") or []))
                try:
                    _xiaohongshu_close_modal(page, risk_level)
                    time.sleep(0.4)
                    retry_center = _xiaohongshu_find_card_center(page, note_id, max_scrolls=6)
                    if retry_center and _xiaohongshu_click_card(page, retry_center, risk_level):
                        clicked_open = True
                        time.sleep(1.2)
                        for attempt in range(3):
                            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                                "expression": expression,
                                "returnByValue": True,
                                "awaitPromise": True,
                            }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
                            new_id = str((((value or {}).get("_debug") or {}).get("stateNote") or {}).get("key") or "")
                            if isinstance(value, dict) and new_id == note_id:
                                break
                            time.sleep(1.2)
                        if isinstance(value, dict) and new_id == note_id:
                            detail = value
                            detail["clicked_open"] = True
                            detail["retried"] = True
                        else:
                            # 还是没打开对的笔记：宁可不写详情，也不能把别人的图/评论贴上去
                            app_log("warn", "discovery.xhs_note_still_mismatch", rank=post.get("rank"),
                                    want=note_id, got=new_id)
                            detail = {"ok": False, "url": url, "skipped": "note_mismatch"}
                except Exception as exc:
                    app_log("warn", "discovery.xhs_retry_failed", rank=post.get("rank"), error=str(exc)[:160])
            if detail.get("ok"):
                title = _clean_discovery_text(detail.get("title"), 180)
                if title:
                    post["title"] = title
                for key in ("score", "likes", "favorites", "comments", "shares", "reads"):
                    if isinstance(detail.get(key), int):
                        post[key] = detail.get(key)
                for key in ("community", "author", "author_url"):
                    text = _clean_discovery_text(detail.get(key), 500 if key == "author_url" else 120)
                    if text:
                        post[key] = text
                source_text = _clean_discovery_source_text(detail.get("source_text"), 5000)
                if source_text:
                    post["source_text"] = source_text
                    post["snippet"] = _clean_discovery_text(source_text, 500)
                raw_text = _clean_discovery_text(detail.get("raw_text"), 5000)
                if raw_text and len(raw_text) > len(post.get("raw_text") or ""):
                    post["raw_text"] = raw_text
                tags = _clean_discovery_string_list(detail.get("post_tags"), limit=12, text_limit=60)
                if tags:
                    post["post_tags"] = tags
                media_items = _clean_discovery_media_items(detail.get("media_items"), limit=30)
                if media_items:
                    post["media_items"] = media_items
                cleaned_comments = []
                for c in (detail.get("top_comments") or []):
                    if not isinstance(c, dict):
                        continue
                    text = _clean_discovery_text(c.get("text"), 400)
                    if not text:
                        continue
                    likes = c.get("likes")
                    cleaned_comments.append({
                        "author": _clean_discovery_text(c.get("author"), 60),
                        "text": text,
                        "likes": likes if isinstance(likes, int) else None,
                    })
                if cleaned_comments:
                    post["top_comments"] = cleaned_comments
                post["content_type"] = "video" if any(m.get("type") == "video" for m in (post.get("media_items") or [])) else "image_text"
                post["detail_fetched"] = True
            items.append({"rank": post.get("rank"), "url": url, "detail": detail})
            dbg = detail.get("_debug") or {}
            vdbg = dbg.get("video") or {}
            app_log("info", "discovery.xiaohongshu_detail_done", rank=post.get("rank"), url=url, ok=bool(detail.get("ok")), clicked=clicked_open, text_len=len(post.get("source_text") or ""), title=post.get("title","")[:40], author=post.get("author","")[:30], likes=post.get("likes"), favorites=post.get("favorites"), comments=post.get("comments"), media_count=len(post.get("media_items") or []), media_types=[m.get("type") for m in (post.get("media_items") or [])][:3], comment_kept=len(post.get("top_comments") or []), state_note=dbg.get("stateNote"), detail_found=dbg.get("detailFound"), detail_cls=dbg.get("detailClass","")[:60], root_tag=dbg.get("rootTag"), root_cls=dbg.get("rootClass","")[:60], video_tags=vdbg.get("videoTags"), video_with_src=vdbg.get("videoWithSrc"), video_info=vdbg.get("videoInfo",[])[:2], state_found=vdbg.get("stateFound"), state_json_len=vdbg.get("stateJsonLen"), state_urls=vdbg.get("stateUrls",[])[:2], interact_btns=dbg.get("interactBtns",[])[:8])
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.xiaohongshu_detail_failed", rank=post.get("rank"), url=url, error=error)
        finally:
            # 关闭笔记详情弹窗，回到 explore 列表页
            if clicked_open:
                _xiaohongshu_close_modal(page, risk_level)
            # 直开的是一条独立笔记页（不是弹窗），关不掉 → 显式回列表
            if direct_opened:
                try:
                    navigate_chrome_page(page, explore_url)
                    wait_for_discovery_page_ready(page, explore_url, timeout=10)
                except Exception:
                    pass
            # 弹窗没关干净时（还在详情页），下一条会点歪 → 直接回列表页
            try:
                still_detail = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": r"""
(() => {
  const el = document.querySelector('.note-detail-mask, [class*="note-detail" i]:not([class*="note-item" i])');
  if (!el) return false;
  const r = el.getBoundingClientRect();
  const s = getComputedStyle(el);
  return r.width > 300 && r.height > 300 && s.display !== 'none' && s.visibility !== 'hidden';
})()
""",
                    "returnByValue": True,
                }, timeout=4).get("result", {}).get("result", {}).get("value")
                if still_detail:
                    navigate_chrome_page(page, explore_url)
                    wait_for_discovery_page_ready(page, explore_url, timeout=10)
            except Exception:
                pass
            wait_for_post_rate_limit()

    # 如果最后不在 explore 页面，导航回去
    try:
        current_state = discovery_page_state(page)
        current_url = str(current_state.get("url") or "")
        if explore_url not in current_url:
            navigate_chrome_page(page, explore_url)
            wait_for_discovery_page_ready(page, explore_url, timeout=6)
    except Exception:
        pass
    # xsec_token 只在当次会话有效，抓完就丢掉，别跟着结果落库
    for _post in (posts or []):
        if isinstance(_post, dict):
            _post.pop("detail_url", None)
    return {"ok": True, "count": len(items), "items": items}


def fetch_weixin_hot_posts_from_newsnow(limit=20):
    """从 NewsNow 的 weixin-hot 源拉取微信公众号 24h 热文，转为 discovery post 格式。

    NewsNow 返回的每条都带真实 mp.weixin.qq.com/s 文章 URL，
    可直接作为候选列表，后续由 enrich_weixin_article_details 用 Chrome 逐个抓取详情。
    """
    limit = max(1, min(50, int(limit or 20)))
    try:
        fetcher = globals().get("fetch_newsnow_hot_items")
        if not fetcher:
            return {"ok": False, "count": 0, "posts": [], "error": "newsnow 模块未加载"}
        # discovery 需新鲜热文，使用独立的短缓存(3 分钟)，与热点 tab 的 12h 缓存解耦
        data = fetcher("weixin-hot", limit=limit, latest=True, ttl=180)
    except Exception as exc:
        app_log("warn", "discovery.weixin_newsnow_failed", error=str(exc)[:220])
        return {"ok": False, "count": 0, "posts": [], "error": str(exc)[:220]}

    raw_items = (data or {}).get("items") or []
    posts = []
    for idx, item in enumerate(raw_items[:limit], 1):
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not url or "mp.weixin.qq.com/" not in url:
            continue
        heat = item.get("heat_score")
        try:
            heat = int(heat) if heat is not None else None
        except Exception:
            heat = None
        posts.append({
            "platform": "weixin",
            "rank": idx,
            "identity_key": "weixin-article:" + url.split("#")[0],
            "title": title[:180],
            "url": url,
            "community": "微信公众号",
            "author": "",
            "author_domain": "公众号",
            "score": heat,
            "comments": None,
            "reads": None,
            "content_type": "article",
            "created_at": item.get("pub_date") or "",
            "snippet": "",
            "source_text": "",
            "raw_text": "",
            "media_items": [],
            "source_label": item.get("source_label") or "微信公众号 · 24h 热文",
        })
    return {"ok": bool(posts), "count": len(posts), "posts": posts}


def enrich_weixin_article_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed"):
    candidates = []
    for idx, item in enumerate(posts or []):
        url = (item or {}).get("url") or ""
        if not url or not ("mp.weixin.qq.com/" in url or "weixin.sogou.com/" in url):
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\u00a0/g, ' ').replace(/[ \t\r\f\v]+/g, ' ').replace(/\n\s+/g, '\n').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const absUrl = (href) => {
    try { return href ? new URL(href, location.href).href : ''; } catch (_) { return href || ''; }
  };
  const meta = (...names) => {
    for (const name of names) {
      const el = document.querySelector(`meta[property="${name}"], meta[name="${name}"]`);
      const value = clean(el && el.getAttribute('content'));
      if (value) return value;
    }
    return '';
  };
  const firstText = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const text = clean(el && (el.innerText || el.textContent));
      if (text) return text;
    }
    return '';
  };
  // 过滤微信文章页面的辅助元素噪声（喜欢作者、收录于、作者提示、地域标签等）
  const filterNoise = (text) => {
    const lines = String(text || '').split(/\n/);
    const provinceRegex = /^(北京|上海|天津|重庆|江苏|浙江|广东|山东|河南|河北|山西|陕西|湖南|湖北|四川|安徽|福建|江西|云南|贵州|辽宁|吉林|黑龙江|内蒙古|新疆|西藏|宁夏|青海|甘肃|广西|海南|香港|澳门|台湾)$/;
    const noiseRegex = [
      /^喜欢作者$/,
      /^你的支持就是对我最大的鼓励$/,
      /^收录于$/,
      /^作者提示[:：]/,
      /内容剧情演绎[，,]?仅供娱乐/,
      /^已关注$/,
      /^关注公众号$/,
      /^长按识别/,
      /^分享到/,
      /^微信扫一扫/,
      /^赞赏$/,
      /^分享$/,
      /^收藏$/,
      /^点赞$/,
      /^在看$/,
      /^写留言$/,
      /^写评论$/,
      /^继续滑动看下一个$/,
      /^滑动查看/,
      /^点赞\s*[\d]+$/,
      /^在看\s*[\d]+$/,
      /^已赞过$/,
    ];
    const filtered = lines.filter(line => {
      const t = clean(line);
      if (!t) return false;
      if (provinceRegex.test(t)) return false;
      for (const r of noiseRegex) {
        if (r.test(t)) return false;
      }
      return true;
    });
    return filtered.join('\n').replace(/\n{3,}/g, '\n\n');
  };
  const mediaItems = [];
  const add = (item) => {
    if (!item || !item.url) return;
    const key = item.type + '|' + item.url;
    if (mediaItems.some(v => (v.type + '|' + v.url) === key)) return;
    mediaItems.push(item);
  };
  const root = document.querySelector('#js_content, .rich_media_content, article') || document.body;
  // 图片提取：优先 data-src（微信 lazy-loading），渲染尺寸为 0 时回退到 naturalWidth/naturalHeight
  Array.from(root.querySelectorAll('img')).slice(0, 24).forEach(img => {
    const r = img.getBoundingClientRect();
    const naturalW = img.naturalWidth || 0;
    const naturalH = img.naturalHeight || 0;
    const src = img.currentSrc || img.dataset.src || img.getAttribute('data-src') || img.src || img.getAttribute('src') || '';
    if (!src) return;
    if (/^data:image\/(gif|svg)/i.test(src)) return;
    const w = Math.max(r.width || 0, naturalW || 0);
    const h = Math.max(r.height || 0, naturalH || 0);
    if (w < 60 && h < 60) return;
    add({type:'image', url:absUrl(src), alt:clean(img.alt || img.title || img.getAttribute('aria-label')), width:Math.round(w), height:Math.round(h)});
  });
  Array.from(root.querySelectorAll('video')).filter(visible).slice(0, 4).forEach(video => {
    const r = video.getBoundingClientRect();
    const src = video.currentSrc || video.src || (video.querySelector('source') && video.querySelector('source').src) || video.poster || '';
    if (!src || r.width < 60 || r.height < 60) return;
    add({type:'video', url:absUrl(src), poster: video.poster ? absUrl(video.poster) : '', alt:clean(video.getAttribute('aria-label') || video.title), width:Math.round(r.width), height:Math.round(r.height)});
  });
  // 背景图兜底：图片型帖子常以 section/figure 的 background-image 承载图片
  Array.from(root.querySelectorAll('section[style*="background"], figure[style*="background"], [class*="rich_media"] [style*="background-image"]')).slice(0, 8).forEach(el => {
    const bg = (getComputedStyle(el).backgroundImage || '').match(/url\(["']?([^"')]+)["']?\)/);
    if (!bg) return;
    const url = absUrl(bg[1]);
    if (!url || /^data:image\/(gif|svg)/i.test(url)) return;
    if (mediaItems.some(v => v.url === url)) return;
    const r = el.getBoundingClientRect();
    if (r.width < 60 || r.height < 60) return;
    add({type:'image', url:url, alt:'', width:Math.round(r.width), height:Math.round(r.height)});
  });
  const title = firstText(['#activity-name', '.rich_media_title', 'h1']) || meta('og:title', 'twitter:title') || document.title;
  // 作者提取：图片型帖子作者在右下角，覆盖多种底部作者元素 + 文本兜底
  const author = firstText([
    '#js_name',
    '#js_author_name',
    '.rich_media_meta_list .rich_media_meta_text',
    '.account_nickname',
    '.original_primary_nickname',
    '.profile_nickname',
    '.rich_media_tool_area .rich_media_meta_text',
    'a.weui-wa-hotarea .profile_nickname',
    '.weui-card__author',
    '.profile_container .profile_nickname',
    '.rich_media_meta_text',
  ]) || meta('author', 'og:article:author') || (() => {
    // 兜底：从页面底部文本查找"作者：xxx" / "公众号：xxx" 模式
    const txt = clean(document.body.innerText || '');
    const m = txt.match(/(?:作者|公众号|By|来自)\s*[:：]?\s*([^\n\s，。、,()（）]{2,30})/);
    return m ? m[1] : '';
  })();
  const publishTime = firstText(['#publish_time', '#js_publish_time', 'time', '[datetime]']);
  const body = filterNoise(clean(root.innerText || root.textContent || ''));
  return {
    ok: Boolean(title || body || mediaItems.length),
    title: clean(title).replace(/\s*-\s*微信公众号.*$/i, '').slice(0, 180),
    url: location.href,
    community: '微信公众号',
    author: clean(author),
    author_domain: '公众号',
    created_at: clean(publishTime),
    source_text: body.slice(0, 5000),
    raw_text: body.slice(0, 5000),
    media_items: mediaItems.slice(0, 8),
  };
})()
"""

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"
    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        try:
            navigate_chrome_page(page, url)
            wait_for_discovery_page_ready(page, url, timeout=10 if headless else 14)
            wait_for_discovery_text_signal(page, "微信|公众号|阅读|发表于|原创", timeout=4 if headless else 6)
            if not headless:
                human_pause(risk_level, "step_pause")
            # 滚动整个页面触发图片 lazy-loading（微信文章常用 data-src）
            try:
                for _ in range(4):
                    send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                        "expression": "window.scrollBy(0, Math.round(window.innerHeight * 0.6)); true",
                        "returnByValue": True,
                        "awaitPromise": True,
                    }, timeout=3)
                    time.sleep(0.25)
                send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": "window.scrollTo(0, 0); true",
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=2)
                time.sleep(0.2)
            except Exception:
                pass
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": url}
            # 图片兜底：若未提取到媒体项，使用页面截图作为媒体项（图片型帖子兜底）
            if detail.get("ok") and not (detail.get("media_items") or []):
                try:
                    page_shot = send_chrome_command(page["webSocketDebuggerUrl"], "Page.captureScreenshot", {
                        "format": "jpeg",
                        "quality": 70,
                        "clip": {"x": 0, "y": 0, "width": 800, "height": 1200, "scale": 1},
                        "fromSurface": True,
                        "captureBeyondViewport": False,
                    }, timeout=8).get("result", {})
                    page_data = page_shot.get("data") if isinstance(page_shot, dict) else ""
                    if page_data:
                        page_data_url = "data:image/jpeg;base64," + page_data
                        if len(page_data_url) <= 900000:
                            detail["media_items"] = [{"type": "image", "url": "", "frame_data_url": page_data_url, "alt": "页面截图", "width": 800, "height": 1200}]
                except Exception as shot_exc:
                    app_log("warn", "discovery.weixin_page_screenshot_failed", url=url, error=str(shot_exc)[:180])
            if detail.get("ok"):
                title = _clean_discovery_text(detail.get("title"), 180)
                if title:
                    post["title"] = title
                for key in ("community", "author", "author_domain", "created_at"):
                    text = _clean_discovery_text(detail.get(key), 120)
                    if text:
                        post[key] = text
                source_text = _clean_discovery_source_text(detail.get("source_text"), 5000)
                if source_text:
                    post["source_text"] = source_text
                    post["snippet"] = _clean_discovery_text(source_text, 500)
                raw_text = _clean_discovery_text(detail.get("raw_text"), 5000)
                if raw_text and len(raw_text) > len(post.get("raw_text") or ""):
                    post["raw_text"] = raw_text
                media_items = _clean_discovery_media_items(detail.get("media_items"), limit=30)
                if media_items:
                    post["media_items"] = media_items
                post["detail_fetched"] = True
            items.append({"rank": post.get("rank"), "url": url, "detail": detail})
            app_log("info", "discovery.weixin_detail_done", rank=post.get("rank"), url=url, ok=bool(detail.get("ok")), text_len=len(post.get("source_text") or ""))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.weixin_detail_failed", rank=post.get("rank"), url=url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("weixin")
    try:
        if original_url:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
    except Exception:
        pass
    return {"ok": True, "count": len(items), "items": items}


def enrich_toutiao_post_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed", fetch_author_profile=True):
    candidates = []
    for idx, item in enumerate(posts or []):
        url = (item or {}).get("url") or ""
        if not url or "toutiao.com/" not in url:
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const badLabel = /(关注|粉丝|评论|点赞|赞|收藏|分享|举报|登录|注册|推荐|北京|视频|财经|科技|热点|国际|更多|搜索|消息|发布|首页|反馈|下载|顶部)/;
  const fieldWords = '(财经|科技|汽车|体育|娱乐|历史|军事|国际|教育|健康|美食|旅游|三农|社会|文化|科学|数码|情感|职场|房产|游戏|时尚|育儿|气象|法律|政务|传媒|新闻|生活|家居|心理|财经科技)';
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    if (!raw) return null;
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const firstNum = (...values) => {
    for (const value of values) {
      if (Number.isInteger(value)) return value;
    }
    return null;
  };
	  const metricFromText = (text, patterns) => {
	    const source = clean(text);
	    for (const pattern of patterns) {
	      const m = source.match(pattern);
	      if (m) {
	        const n = parseNum(m[1]);
	        if (n !== null) return n;
	      }
	    }
	    return null;
	  };
	  const countFromValue = (value) => {
	    if (Number.isInteger(value)) return value;
	    if (typeof value === 'number' && Number.isFinite(value)) return Math.round(value);
	    if (typeof value === 'string') return parseNum(value);
	    return null;
	  };
	  const looksLikeFollowerKey = (key) => {
	    const k = String(key || '').toLowerCase();
	    return /fans[_-]?(count|num|total)?/.test(k) ||
	      /follower(s)?[_-]?(count|num|total)?/.test(k) ||
	      /粉丝/.test(String(key || ''));
	  };
	  const findFollowerCount = (root) => {
	    const seen = new WeakSet();
	    const walk = (value, depth) => {
	      const direct = countFromValue(value);
	      if (direct !== null && depth === 0) return direct;
	      if (!value || typeof value !== 'object' || depth > 6 || seen.has(value)) return null;
	      seen.add(value);
	      const entries = Array.isArray(value) ? value.entries() : Object.entries(value);
	      let scanned = 0;
	      for (const [key, child] of entries) {
	        scanned += 1;
	        if (scanned > 220) break;
	        if (looksLikeFollowerKey(key)) {
	          const n = countFromValue(child);
	          if (n !== null) return n;
	        }
	        if (child && typeof child === 'object') {
	          const n = walk(child, depth + 1);
	          if (n !== null) return n;
	        }
	      }
	      return null;
	    };
	    try { return walk(root, 0); } catch (_) { return null; }
	  };
	  const followerCountFromScripts = () => {
	    const scriptText = Array.from(document.scripts || [])
	      .map(s => s && s.textContent || '')
	      .join('\n')
	      .slice(0, 1800000);
	    return metricFromText(scriptText, [
	      /["'](?:fans_count|fansCount|fans_num|fansNum|follower_count|followers_count|followerCount|followersCount)["']\s*:\s*["']?([\d.,]+[kKmMwW万亿]?)/i,
	      /(?:粉丝数|粉丝|fans_count|followers_count|followerCount|followersCount)[^0-9]{0,28}([\d.,]+[kKmMwW万亿]?)/i,
	    ]);
	  };
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const absUrl = (href) => {
    try { return href ? new URL(href, location.href).href : ''; } catch (_) { return href || ''; }
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const texts = (selector) => Array.from(document.querySelectorAll(selector))
    .filter(visible)
    .map(textOf)
    .filter(Boolean);
  const unique = (items, max) => {
    const seen = new Set();
    const out = [];
    for (const item of items) {
      const text = clean(item).replace(/^领域[:：]/, '').replace(/^#|#$/g, '');
      if (!text || seen.has(text)) continue;
      seen.add(text);
      out.push(text);
      if (out.length >= max) break;
    }
    return out;
  };
  const title = clean(document.querySelector('h1') && document.querySelector('h1').innerText);
  const bodyText = clean(document.body && (document.body.innerText || document.body.textContent));
  const blockText = (el) => {
    if (!el) return '';
    const direct = Array.from(el.querySelectorAll('p, [class*="paragraph"], [class*="article-content"], [class*="articleContent"], [class*="content-detail"], [class*="contentDetail"], [class*="weitoutiao-content"], [class*="micro-content"]'))
      .filter(visible)
      .map(node => clean(node.innerText || node.textContent))
      .filter(Boolean)
      .join('\n');
    return direct || clean(el.innerText || el.textContent || '');
  };
  const sourceStopPattern = /(查看全部\s*\d*\s*条评论|请先\s*登录\s*后发表评论|热门评论|全部评论|相关推荐|TA的热门作品|相关视频|更多精彩|最新评论|写下你的评论|发表评论|打开今日头条)/;
  const badSourceLine = /^(登录|注册|搜索|首页|推荐|关注|热榜|视频|图片|问答|发布|消息|反馈|下载|顶部|打开|查看全部.*评论|热门评论|全部评论|相关推荐|TA的热门作品|相关视频|更多精彩|最新评论|写评论|发表评论|回复|热评|置顶)$/;
  const cleanSourceText = (value) => {
    const seen = new Set();
    const out = [];
    const head = String(value || '').split(sourceStopPattern)[0] || '';
    head.split(/\n+/).forEach(line => {
      const text = clean(line);
      if (!text || text.length < 2) return;
      if (badSourceLine.test(text)) return;
      if (/^(赞|点赞|评论|收藏|分享|举报|阅读|浏览|播放|粉丝|关注者)\s*[\d.,万亿kKmMwW-]*$/.test(text)) return;
      if (/^[\d.,万亿kKmMwW]+\s*(赞|评论|收藏|分享|阅读|浏览|播放)$/.test(text)) return;
      if (/^(官方账号|官方帐号|已认证|认证|关注|已关注|粉丝\s*[\d.,万亿kKmMwW]+)$/.test(text)) return;
      if (text.length <= 28 && /(评论|收藏|分享|举报|点赞|关注|粉丝|认证|官方账号|官方帐号|相关推荐|热门评论)/.test(text)) return;
      const key = text.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      out.push(text);
    });
    return out.join('\n').trim();
  };
  const sourceTextFromDom = (() => {
    const selectors = [
      'article',
      '[class*="article-content"]',
      '[class*="articleContent"]',
      '[class*="content-detail"]',
      '[class*="contentDetail"]',
      '[class*="weitoutiao-content"]',
      '[class*="micro-content"]',
      '[class*="post-content"]',
      '[data-testid*="content"]'
    ];
    const candidates = [];
    for (const selector of selectors) {
      Array.from(document.querySelectorAll(selector)).filter(visible).forEach(el => {
        const text = cleanSourceText(blockText(el) || (el.innerText || el.textContent || ''));
        if (!text) return;
        const rect = el.getBoundingClientRect();
        if (rect.width < 220 || rect.height < 20) return;
        const hasTitle = title && text.includes(title);
        const noise = (text.match(/评论|收藏|分享|推荐|登录|关注|相关推荐|热门评论|粉丝|认证|官方账号|官方帐号/g) || []).length;
        const paragraphBonus = (text.match(/\n/g) || []).length * 35;
        const tooHugePenalty = text.length > 2600 ? 800 : 0;
        const score = text.length + paragraphBonus + (hasTitle ? 240 : 0) - noise * 90 - tooHugePenalty;
        if (text.length >= 12 && text.length <= 5000) candidates.push({ text, score });
      });
    }
    candidates.sort((a, b) => b.score - a.score);
    const best = candidates[0] && candidates[0].text;
    if (best) return best;
    const head = clean((bodyText.split(sourceStopPattern)[0] || bodyText).slice(0, 2200));
    if (title && head.includes(title)) {
      return cleanSourceText(head.slice(head.indexOf(title) + title.length));
    }
    return cleanSourceText(head);
  })();
  const nodes = Array.from(document.querySelectorAll('button, [role="button"], span, div, a, [aria-label], [title]'))
    .filter(visible)
    .map(el => ({ text: textOf(el), href: absUrl(el.href || (el.getAttribute && el.getAttribute('href')) || ''), cls: String(el.className || '') }))
    .filter(item => item.text);
  const actionText = clean(nodes
    .filter(item => /赞|点赞|评论|收藏|分享|阅读|浏览|播放|粉丝|关注者/.test(item.text))
    .map(item => item.text)
    .slice(0, 180)
    .join(' '));
  const metricText = actionText + ' ' + bodyText.slice(0, 3000);
  const titleIndex = title ? bodyText.indexOf(title) : -1;
  const beforeTitle = titleIndex > 0 ? bodyText.slice(0, titleIndex) : bodyText.slice(0, 700);
  const actionCluster = clean(beforeTitle.replace(/^.*?登录\s*/, '登录 '));
  const clusterMetrics = (() => {
    const two = actionCluster.match(/登录\s+([\d.,]+[kKmMwW万亿]?)\s+([\d.,]+[kKmMwW万亿]?)\s+(?:收藏|分享)/);
    if (two) return { score: parseNum(two[1]), comments: parseNum(two[2]) };
    const oneComment = actionCluster.match(/登录\s+([\d.,]+[kKmMwW万亿]?)\s*(?:评论|条评论)\s+(?:收藏|分享)/);
    if (oneComment) return { score: null, comments: parseNum(oneComment[1]) };
    return { score: null, comments: null };
  })();
  const score = firstNum(
    metricFromText(metricText, [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:赞|点赞|喜欢)/i,
      /(?:赞|点赞|喜欢)\s*([\d.,]+[kKmMwW万亿]?)/i,
    ]),
    clusterMetrics.score
  );
  const comments = firstNum(
    metricFromText(metricText, [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:评论|条评论|回复)/i,
      /(?:评论|条评论|回复)\s*([\d.,]+[kKmMwW万亿]?)/i,
    ]),
    clusterMetrics.comments
  );
  const reads = metricFromText(metricText, [
    /([\d.,]+[kKmMwW万亿]?)\s*(?:阅读|浏览|播放|展现)/i,
    /(?:阅读|浏览|播放|展现)\s*([\d.,]+[kKmMwW万亿]?)/i,
  ]);
  const contentHeadText = clean((bodyText.split(/查看全部\s*\d*\s*条评论|请先\s*登录\s*后发表评论～?|热门评论|全部评论|相关推荐|TA的热门作品|相关视频|更多精彩/)[0] || bodyText).slice(0, 2200));
  const titleNode = document.querySelector('h1');
  const titleRoot = (() => {
    let el = titleNode;
    for (let i = 0; el && i < 6; i += 1, el = el.parentElement) {
      const text = clean(el.innerText || el.textContent);
      if (!text || (title && !text.includes(title))) continue;
      if (text.length <= 2600 && /作者|来源|发布|关注|粉丝|阅读|浏览|点赞|评论|收藏|分享|·|\d{4}[-年]\d{1,2}/.test(text)) return el;
    }
    return titleNode ? titleNode.parentElement : null;
  })();
  const headerText = clean([
    titleRoot && (titleRoot.innerText || titleRoot.textContent),
    contentHeadText,
  ].filter(Boolean).join(' ')).slice(0, 2600);
  const metaAuthor = clean(Array.from(document.querySelectorAll('meta[name="author"], meta[property="article:author"], meta[name="bytedance:author"], meta[itemprop="author"]'))
    .map(el => el.getAttribute('content') || '')
    .find(Boolean) || '');
  const jsonLdAuthor = (() => {
    for (const script of Array.from(document.querySelectorAll('script[type="application/ld+json"]'))) {
      try {
        const data = JSON.parse(script.textContent || 'null');
        const stack = Array.isArray(data) ? data.slice() : [data];
        while (stack.length) {
          const item = stack.shift();
          if (!item || typeof item !== 'object') continue;
          if (item.author) {
            const authorObj = Array.isArray(item.author) ? item.author[0] : item.author;
            const name = typeof authorObj === 'string' ? authorObj : clean(authorObj && authorObj.name);
            if (name) return name;
          }
          Object.values(item).forEach(value => {
            if (value && typeof value === 'object') stack.push(value);
          });
        }
      } catch (_) {}
    }
    return '';
  })();
  const headerNodes = titleRoot ? Array.from(titleRoot.querySelectorAll('a[href], span, div, [aria-label], [title]'))
    .filter(visible)
    .map(el => ({ text: textOf(el), href: absUrl(el.href || (el.getAttribute && el.getAttribute('href')) || ''), cls: String(el.className || '') }))
    .filter(item => item.text) : [];
  // 判断元素是否在评论区/推荐区/侧边栏内（用于排除评论用户名误判为作者）
  const inCommentZone = (el) => {
    let node = el;
    for (let i = 0; node && i < 12; i += 1, node = node.parentElement) {
      const cls = String(node.className || '');
      if (/(comment|Comment|reply|Reply|recommend|Recommend|sidebar|Sidebar|related|Related|hot-?list|HotList|互动|评论|推荐|相关|热门)/i.test(cls)) return true;
      if (node.getAttribute && node.getAttribute('aria-label') && /评论|相关推荐|热门|互动/.test(node.getAttribute('aria-label'))) return true;
    }
    return false;
  };
  const likelyAuthorLink = (item) => item.href &&
    /toutiao\.com\/(?:c\/user|c\/|user|m)\//.test(item.href) &&
    item.text.length >= 2 &&
    item.text.length <= 42 &&
    !badLabel.test(item.text) &&
    (!title || item.text !== title) &&
    (headerText.includes(item.text) || contentHeadText.includes(item.text));
  const metaAuthorMatch = headerText.match(/\d{4}[-年]\d{1,2}[-月]\d{1,2}日?\s+\d{1,2}:\d{2}\s*·\s*([^\s·]{2,30})/);
  const sourceAuthorMatch = headerText.match(/(?:来源[:：]\s*)([^\s，。()（）]{2,40})/);
  const authorLinks = nodes
    .filter(likelyAuthorLink);
  const headerAuthorLinks = headerNodes.filter(likelyAuthorLink);
  // authorHints：优先从 titleRoot（标题区域）查找；全局查找时排除评论区内的元素
  const headerAuthorHints = titleRoot
    ? Array.from(titleRoot.querySelectorAll('[class*="author"], [class*="source"], a[href*="/c/user"], a[href*="/user"]'))
        .filter(visible)
        .map(textOf)
        .filter(t => t.length >= 2 && t.length <= 42 && !badLabel.test(t) && (headerText.includes(t) || contentHeadText.includes(t)))
    : [];
  const globalAuthorHints = Array.from(document.querySelectorAll('[class*="author"], [class*="source"], a[href*="/c/user"], a[href*="/user"]'))
    .filter(el => visible(el) && !inCommentZone(el))
    .map(textOf)
    .filter(t => t.length >= 2 && t.length <= 42 && !badLabel.test(t) && (headerText.includes(t) || contentHeadText.includes(t)));
  const authorHints = headerAuthorHints.length ? headerAuthorHints : globalAuthorHints;
  // authorLinks 全局回退时也排除评论区
  const authorLinksFiltered = authorLinks.filter(item => {
    const el = Array.from(document.querySelectorAll('a')).find(a => absUrl(a.href) === item.href && textOf(a) === item.text);
    return !el || !inCommentZone(el);
  });
  const author = clean(
    metaAuthor ||
    jsonLdAuthor ||
    (headerAuthorLinks[0] && headerAuthorLinks[0].text) ||
    (metaAuthorMatch && metaAuthorMatch[1]) ||
    (sourceAuthorMatch && sourceAuthorMatch[1].replace(/客户端$/, '')) ||
    (authorLinksFiltered[0] && authorLinksFiltered[0].text) ||
    authorHints[0] ||
    ''
  );
  const authorUrl = (headerAuthorLinks.find(item => item.text === author) || authorLinksFiltered.find(item => item.text === author) || headerAuthorLinks[0] || authorLinksFiltered[0] || {}).href || '';
  const authorIndexes = [];
  if (author) {
    let seek = -1;
    while ((seek = bodyText.indexOf(author, seek + 1)) >= 0 && authorIndexes.length < 8) authorIndexes.push(seek);
  }
  const authorCardIndex = authorIndexes.find(pos => /官方账号|官方帐号|认证|创作者|作者|博主|达人|领域|TA的热门作品/.test(bodyText.slice(pos, pos + 180)));
  const authorIndex = Number.isInteger(authorCardIndex) ? authorCardIndex : (authorIndexes[0] ?? -1);
  const authorWindow = authorIndex >= 0 ? bodyText.slice(Math.max(0, authorIndex - 140), authorIndex + 620) : bodyText.slice(0, 1800);
	  const authorFollowers = firstNum(
	    metricFromText(authorWindow, [
	      /([\d.,]+[kKmMwW万亿]?)\s*(?:粉丝|关注者)/i,
	      /(?:粉丝|关注者|粉丝数)\s*[:：]?\s*([\d.,]+[kKmMwW万亿]?)/i,
	    ]),
	    findFollowerCount(window.__SSR_HYDRATED_DATA),
	    findFollowerCount(window.__INITIAL_STATE__),
	    findFollowerCount(window.__NEXT_DATA__),
	    findFollowerCount(window._SSR_HYDRATED_DATA),
	    followerCountFromScripts()
	  );
  const fieldRegex = new RegExp('(?:优质)?' + fieldWords + '(?:领域)?(?:创作者|作者|博主|达人|专家|认证)', 'g');
  const authorDomainCandidates = (authorWindow.match(fieldRegex) || []);
  const authorBadgeCandidates = []
    .concat((authorWindow.match(/(?:官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号|签约作者|创作者|博主|达人)/g) || []));
  const authorCertification = unique(authorBadgeCandidates, 4).join(' / ');
  const authorBadgeKinds = [];
  if (/官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号/.test(authorWindow)) authorBadgeKinds.push('official');
  if (/创作者|签约作者|博主|达人|优质.*作者|优质.*创作者|领域创作者/.test(authorWindow)) authorBadgeKinds.push('creator');
  const isDomain = (text) => new RegExp(fieldWords).test(text || '');
  const metaTags = Array.from(document.querySelectorAll('meta[name="keywords"], meta[property*="tag"], meta[name*="tag"]'))
    .map(el => clean(el.getAttribute('content') || ''))
    .flatMap(text => text.split(/[,，、|]/))
    .map(clean);
  const postTags = texts('a[href*="keyword"], a[href*="search"], [class*="tag"], [class*="label"], [class*="topic"]')
    .concat(metaTags)
    .concat((bodyText.match(/#[^#\s]{2,24}#/g) || []))
    .map(t => t.replace(/^#|#$/g, ''))
    .filter(t => t.length >= 2 && t.length <= 32 && !badLabel.test(t) && t !== author && t !== title);
  const mediaItems = (() => {
    const items = [];
    const roots = [
      document.querySelector('article'),
      document.querySelector('[class*="article-content"]'),
      document.querySelector('[class*="articleContent"]'),
      document.querySelector('[class*="content-detail"]'),
      document.querySelector('[class*="contentDetail"]'),
      document.querySelector('[class*="weitoutiao-content"]'),
      document.querySelector('[class*="micro-content"]'),
      document.querySelector('[class*="post-content"]'),
      document.body,
    ].filter(Boolean);
    const imgExclude = /logo|avatar|icon|sprite|placeholder|loading|blank|ad-|banner|qrcode|footer|header|nav/i;
    const seen = new Set();
    roots.forEach(root => {
      Array.from(root.querySelectorAll('video')).filter(visible).forEach(video => {
        const poster = video.getAttribute('poster') || '';
        const src = video.getAttribute('src') || (video.currentSrc || video.src || '');
        const r = video.getBoundingClientRect();
        const key = poster || src;
        if (key && !seen.has(key)) {
          seen.add(key);
          items.push({
            type: 'video',
            url: absUrl(src) || '',
            poster: absUrl(poster),
            alt: '视频',
            width: Math.round(r.width) || null,
            height: Math.round(r.height) || null,
          });
        }
      });
    });
    roots.forEach(root => {
      Array.from(root.querySelectorAll('img')).filter(visible).forEach(img => {
        const src = img.getAttribute('src') || img.getAttribute('data-src') || img.currentSrc || '';
        if (!src || imgExclude.test(src) || src.startsWith('data:image/svg') || src.startsWith('data:image/gif') || seen.has(src)) return;
        const r = img.getBoundingClientRect();
        if (r.width < 100 || r.height < 80) return;
        seen.add(src);
        items.push({
          type: 'image',
          url: absUrl(src),
          poster: '',
          alt: clean(img.getAttribute('alt') || img.title || ''),
          width: Math.round(r.width) || null,
          height: Math.round(r.height) || null,
        });
      });
    });
    return items.slice(0, 8);
  })();
  return {
    ok: true,
    title,
    url: location.href,
    score,
    comments,
    reads,
    author,
    author_url: authorUrl,
    author_confidence: author ? 'header' : 'none',
    author_followers: authorFollowers,
    author_domain: unique(authorDomainCandidates.filter(isDomain), 3).join(' / '),
    author_badge: authorCertification,
    author_certification: authorCertification,
    author_badge_kinds: unique(authorBadgeKinds, 2),
    content_type: /\/video\//.test(location.pathname) || /视频[丨|｜]/.test(title) || /视频/.test(actionCluster.slice(0, 160)) ? 'video' : 'article',
    post_tags: unique(postTags, 8),
    source_text: sourceTextFromDom.slice(0, 5000),
    raw_text: bodyText.slice(0, 5000),
    media_items: mediaItems,
  };
})()
"""

    author_expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const badLabel = /(关注|粉丝|评论|点赞|赞|收藏|分享|举报|登录|注册|推荐|北京|视频|财经|科技|热点|国际|更多|搜索|消息|发布|首页|反馈|下载|顶部)/;
  const fieldWords = '(财经|科技|汽车|体育|娱乐|历史|军事|国际|教育|健康|美食|旅游|三农|社会|文化|科学|数码|情感|职场|房产|游戏|时尚|育儿|气象|法律|政务|传媒|新闻|生活|家居|心理|财经科技)';
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const metricFromText = (text, patterns) => {
    const source = clean(text);
    for (const pattern of patterns) {
      const m = source.match(pattern);
      if (m) {
        const n = parseNum(m[1]);
        if (n !== null) return n;
      }
    }
    return null;
  };
  const countFromValue = (value) => {
    if (Number.isInteger(value)) return value;
    if (typeof value === 'number' && Number.isFinite(value)) return Math.round(value);
    if (typeof value === 'string') return parseNum(value);
    return null;
  };
  const looksLikeFollowerKey = (key) => {
    const k = String(key || '').toLowerCase();
    return /fans[_-]?(count|num|total)?/.test(k) ||
      /follower(s)?[_-]?(count|num|total)?/.test(k) ||
      /粉丝/.test(String(key || ''));
  };
  const findFollowerCount = (root) => {
    const seen = new WeakSet();
    const walk = (value, depth) => {
      const direct = countFromValue(value);
      if (direct !== null && depth === 0) return direct;
      if (!value || typeof value !== 'object' || depth > 6 || seen.has(value)) return null;
      seen.add(value);
      const entries = Array.isArray(value) ? value.entries() : Object.entries(value);
      let scanned = 0;
      for (const [key, child] of entries) {
        scanned += 1;
        if (scanned > 220) break;
        if (looksLikeFollowerKey(key)) {
          const n = countFromValue(child);
          if (n !== null) return n;
        }
        if (child && typeof child === 'object') {
          const n = walk(child, depth + 1);
          if (n !== null) return n;
        }
      }
      return null;
    };
    try { return walk(root, 0); } catch (_) { return null; }
  };
  const followerCountFromScripts = () => {
    const scriptText = Array.from(document.scripts || [])
      .map(s => s && s.textContent || '')
      .join('\n')
      .slice(0, 1800000);
    return metricFromText(scriptText, [
      /["'](?:fans_count|fansCount|fans_num|fansNum|follower_count|followers_count|followerCount|followersCount)["']\s*:\s*["']?([\d.,]+[kKmMwW万亿]?)/i,
      /(?:粉丝数|粉丝|fans_count|followers_count|followerCount|followersCount)[^0-9]{0,28}([\d.,]+[kKmMwW万亿]?)/i,
    ]);
  };
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const texts = (selector) => Array.from(document.querySelectorAll(selector))
    .filter(visible)
    .map(textOf)
    .filter(Boolean);
  const unique = (items, max) => {
    const seen = new Set();
    const out = [];
    for (const item of items) {
      const text = clean(item).replace(/^领域[:：]/, '').replace(/^#|#$/g, '');
      if (!text || seen.has(text)) continue;
      seen.add(text);
      out.push(text);
      if (out.length >= max) break;
    }
    return out;
  };
  const bodyText = clean(document.body && (document.body.innerText || document.body.textContent));
  const titleName = clean(document.title || '').replace(/的主页.*$/, '').replace(/[-_｜|].*今日头条.*$/, '').replace(/今日头条.*$/, '');
  const nameHints = texts('h1, h2, [class*="name"], [class*="Name"], [class*="user"], [class*="author"]')
    .filter(t => t.length >= 2 && t.length <= 42 && !badLabel.test(t));
  const author = nameHints[0] || titleName;
  const followers = (
    metricFromText(bodyText, [
      /([\d.,]+[kKmMwW万亿]?)\s*(?:粉丝|关注者)/i,
      /(?:粉丝|关注者|粉丝数)\s*[:：]?\s*([\d.,]+[kKmMwW万亿]?)/i,
    ]) ??
    findFollowerCount(window.__SSR_HYDRATED_DATA) ??
    findFollowerCount(window.__INITIAL_STATE__) ??
    findFollowerCount(window.__NEXT_DATA__) ??
    findFollowerCount(window._SSR_HYDRATED_DATA) ??
    followerCountFromScripts()
  );
  const fieldRegex = new RegExp('(?:优质)?' + fieldWords + '(?:领域)?(?:创作者|作者|博主|达人|专家|认证)', 'g');
  const domainCandidates = (bodyText.match(fieldRegex) || []);
  const badgeCandidates = (bodyText.match(/(?:官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号|签约作者|创作者|博主|达人)/g) || []);
  const authorCertification = unique(badgeCandidates, 4).join(' / ');
  const badgeKinds = [];
  if (/官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号/.test(bodyText)) badgeKinds.push('official');
  if (/创作者|签约作者|博主|达人|优质.*作者|优质.*创作者|领域创作者/.test(bodyText)) badgeKinds.push('creator');
  const tags = texts('[class*="tag"], [class*="label"], [class*="topic"]')
    .filter(t => t.length >= 2 && t.length <= 32 && !badLabel.test(t) && t !== author);
  const hasProfileSignal = bodyText.length > 80 || Boolean(author) || Number.isInteger(followers);
  return {
    ok: hasProfileSignal,
    url: location.href,
    author,
    author_followers: followers,
    author_domain: unique(domainCandidates.concat(tags.filter(t => new RegExp(fieldWords).test(t))), 3).join(' / '),
    author_badge: authorCertification,
    author_certification: authorCertification,
    author_badge_kinds: unique(badgeKinds, 2),
    author_tags: unique(tags, 6),
    raw_text: bodyText.slice(0, 5000),
  };
})()
"""

    items = []
    author_cache = {}
    headless = str(browser_mode or "").strip().lower() == "headless"
    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        try:
            navigate_chrome_page(page, url)
            wait_for_discovery_page_ready(page, url, timeout=10 if headless else 14)
            wait_for_discovery_text_signal(page, "评论|收藏|分享|官方账号|官方帐号|TA的热门作品", timeout=5 if headless else 7)
            if headless:
                send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": "window.scrollBy(0, Math.round(window.innerHeight * 0.45)); true",
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=4)
            else:
                human_pause(risk_level, "step_pause")
            captured_frame = capture_tiktok_visible_frame(page, browser_mode=browser_mode)
            if not captured_frame and page and page.get("webSocketDebuggerUrl"):
                try:
                    page_shot = send_chrome_command(page["webSocketDebuggerUrl"], "Page.captureScreenshot", {
                        "format": "jpeg",
                        "quality": 70,
                        "clip": {
                            "x": 0,
                            "y": 0,
                            "width": 800,
                            "height": 600,
                            "scale": 1,
                        },
                        "fromSurface": True,
                        "captureBeyondViewport": False,
                    }, timeout=8).get("result", {})
                    page_data = page_shot.get("data") if isinstance(page_shot, dict) else ""
                    if page_data:
                        page_data_url = "data:image/jpeg;base64," + page_data
                        if len(page_data_url) <= 900000:
                            captured_frame = page_data_url
                except Exception as shot_exc:
                    app_log("warn", "discovery.toutiao_page_screenshot_failed", url=url, error=str(shot_exc)[:180])
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": url}
            if detail.get("ok"):
                if detail.get("title") and len(str(detail.get("title"))) >= 4:
                    post["title"] = _clean_discovery_text(detail.get("title"), 180) or post.get("title")
                for key in ("score", "comments", "reads", "author_followers"):
                    if isinstance(detail.get(key), int):
                        post[key] = detail.get(key)
                existing_author = _clean_discovery_text(post.get("author"), 120)
                detail_author = _clean_discovery_text(detail.get("author"), 120)
                detail_author_url = _clean_discovery_text(detail.get("author_url"), 500)
                if detail_author:
                    if not existing_author:
                        post["author"] = detail_author
                    elif detail_author != existing_author:
                        detail["author_skipped"] = {
                            "existing": existing_author,
                            "candidate": detail_author,
                            "reason": "candidate_differs_from_list_author",
                        }
                if detail_author_url and (not post.get("author_url") or not existing_author or detail_author == existing_author):
                    post["author_url"] = detail_author_url
                for key in ("author_domain", "author_badge", "author_certification"):
                    text = _clean_discovery_text(detail.get(key), 120)
                    if text:
                        post[key] = text
                detail_badge_kinds = _clean_discovery_filter_badges(detail.get("author_badge_kinds") or [])
                if detail_badge_kinds:
                    post["author_badge_kinds"] = _clean_discovery_filter_badges(
                        list(post.get("author_badge_kinds") or []) + detail_badge_kinds
                    )
                tags = _clean_discovery_string_list(detail.get("post_tags"))
                if tags:
                    post["post_tags"] = tags
                source_text = _clean_discovery_source_text(detail.get("source_text"), 5000)
                if source_text and len(source_text) >= len(post.get("source_text") or ""):
                    post["source_text"] = source_text
                    post["snippet"] = _clean_discovery_text(source_text, 500)
                raw_text = _clean_discovery_text(detail.get("raw_text"), 5000)
                if raw_text and len(raw_text) > len(post.get("raw_text") or ""):
                    post["raw_text"] = raw_text
                media_items = _clean_discovery_media_items(detail.get("media_items"), limit=30)
                if captured_frame:
                    attached = False
                    for media in media_items:
                        if media.get("type") == "video":
                            if not media.get("frame_data_url"):
                                media["frame_data_url"] = captured_frame
                            attached = True
                            break
                    if not attached:
                        content_type = detail.get("content_type") or ""
                        if content_type == "video":
                            media_items.insert(0, {
                                "type": "video",
                                "url": url,
                                "poster": "",
                                "frame_data_url": captured_frame,
                                "alt": "头条视频截图",
                                "width": None,
                                "height": None,
                            })
                        else:
                            media_items.insert(0, {
                                "type": "image",
                                "url": "",
                                "poster": "",
                                "frame_data_url": captured_frame,
                                "alt": "页面截图",
                                "width": None,
                                "height": None,
                            })
                if media_items:
                    post["media_items"] = media_items
                post["detail_fetched"] = True
                author_url = post.get("author_url") or ""
                needs_author_profile = (
                    fetch_author_profile
                    and
                    author_url
                    and "toutiao.com/" in author_url
                    and (post.get("author_followers") is None or not post.get("author_domain"))
                )
                if needs_author_profile:
                    if author_url not in author_cache:
                        try:
                            navigate_chrome_page(page, author_url)
                            wait_for_discovery_page_ready(page, author_url, timeout=8 if headless else 12)
                            wait_for_discovery_text_signal(page, "粉丝|关注|作品|认证|官方账号|官方帐号|创作者", timeout=5 if headless else 7)
                            if headless:
                                send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                                    "expression": "window.scrollBy(0, Math.round(window.innerHeight * 0.35)); true",
                                    "returnByValue": True,
                                    "awaitPromise": True,
                                }, timeout=4)
                            else:
                                human_pause(risk_level, "step_pause")
                            author_value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                                "expression": author_expression,
                                "returnByValue": True,
                                "awaitPromise": True,
                            }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
                            author_cache[author_url] = author_value if isinstance(author_value, dict) else {"ok": False}
                            app_log(
                                "info",
                                "discovery.toutiao_author_detail_done",
                                rank=post.get("rank"),
                                url=author_url,
                                ok=bool(author_cache[author_url].get("ok")),
                                followers=author_cache[author_url].get("author_followers"),
                            )
                        except Exception as author_exc:
                            author_cache[author_url] = {"ok": False, "error": str(author_exc)[:220]}
                            app_log("warn", "discovery.toutiao_author_detail_failed", rank=post.get("rank"), url=author_url, error=str(author_exc)[:220])
                        finally:
                            wait_for_post_rate_limit()
                    author_detail = author_cache.get(author_url) or {}
                    detail["author_detail"] = author_detail
                    if author_detail.get("ok"):
                        for key in ("author_followers",):
                            if isinstance(author_detail.get(key), int):
                                post[key] = author_detail.get(key)
                        for key in ("author", "author_domain", "author_badge", "author_certification"):
                            text = _clean_discovery_text(author_detail.get(key), 120)
                            if text and (key != "author" or not post.get("author")):
                                post[key] = text
                        author_badge_kinds = _clean_discovery_filter_badges(author_detail.get("author_badge_kinds") or [])
                        if author_badge_kinds:
                            post["author_badge_kinds"] = _clean_discovery_filter_badges(
                                list(post.get("author_badge_kinds") or []) + author_badge_kinds
                            )
                        author_tags = _clean_discovery_string_list(author_detail.get("author_tags"))
                        if author_tags and not post.get("post_tags"):
                            post["post_tags"] = author_tags
            items.append({"rank": post.get("rank"), "url": url, "detail": detail})
            app_log("info", "discovery.toutiao_detail_done", rank=post.get("rank"), url=url, ok=bool(detail.get("ok")), score=post.get("score"), comments=post.get("comments"))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.toutiao_detail_failed", rank=post.get("rank"), url=url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("toutiao")
    try:
        if original_url:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
    except Exception:
        pass

    return {"ok": True, "count": len(items), "items": items}


def enrich_tiktok_post_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed"):
    candidates = []
    for idx, item in enumerate(posts or []):
        url = (item or {}).get("url") or ""
        if not url or "tiktok.com/" not in url or "/video/" not in url:
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\u00a0/g, ' ').replace(/[ \t\r\f\v]+/g, ' ').replace(/\n\s+/g, '\n').trim();
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const absUrl = (href) => {
    try { return href ? new URL(href, location.href).href : ''; } catch (_) { return href || ''; }
  };
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    if (!raw) return null;
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMbBwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/b/i.test(u)) n *= 1000000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const metricFromText = (text, patterns) => {
    const source = clean(text);
    for (const pattern of patterns) {
      const m = source.match(pattern);
      if (m) {
        const n = parseNum(m[1]);
        if (n !== null) return n;
      }
    }
    return null;
  };
  const firstNum = (...values) => {
    for (const value of values) {
      if (Number.isInteger(value)) return value;
      if (typeof value === 'number' && Number.isFinite(value)) return Math.round(value);
      if (typeof value === 'string') {
        const parsed = parseNum(value);
        if (parsed !== null) return parsed;
      }
    }
    return null;
  };
  const metricFromScripts = (scriptText, keys) => {
    const source = String(scriptText || '');
    for (const key of keys || []) {
      const escaped = String(key).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      const patterns = [
        new RegExp("[\\\"']" + escaped + "[\\\"']\\\\s*:\\\\s*[\\\"']?([\\\\d.,]+[kKmMbBwW万亿]?)", "i"),
        new RegExp("\\\\b" + escaped + "\\\\b\\\\s*:\\\\s*[\\\"']?([\\\\d.,]+[kKmMbBwW万亿]?)", "i"),
      ];
      for (const pattern of patterns) {
        const m = source.match(pattern);
        if (m) {
          const parsed = parseNum(m[1]);
          if (parsed !== null) return parsed;
        }
      }
    }
    return null;
  };
  const metricByE2E = (names) => {
    for (const name of names || []) {
      const nodes = Array.from(document.querySelectorAll(`[data-e2e*="${name}"], [aria-label*="${name}" i], [title*="${name}" i]`));
      for (const el of nodes) {
        const parsed = parseNum(textOf(el));
        if (parsed !== null) return parsed;
      }
    }
    return null;
  };
  const meta = (...names) => {
    for (const name of names) {
      const el = document.querySelector(`meta[property="${name}"], meta[name="${name}"]`);
      const value = clean(el && el.getAttribute('content'));
      if (value) return value;
    }
    return '';
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const firstText = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const text = textOf(el);
      if (text) return text;
    }
    return '';
  };
  const firstHref = (selectors) => {
    for (const selector of selectors) {
      const el = document.querySelector(selector);
      const href = el && (el.href || el.getAttribute('href'));
      if (href) return absUrl(href);
    }
    return '';
  };
  const unique = (items, max) => {
    const seen = new Set();
    const out = [];
    for (const item of items || []) {
      const text = clean(item).replace(/^#|#$/g, '');
      if (!text || seen.has(text.toLowerCase())) continue;
      seen.add(text.toLowerCase());
      out.push(text);
      if (out.length >= max) break;
    }
    return out;
  };
  const cleanSourceText = (value) => {
    const badLine = /^(For You|Following|LIVE|Explore|Friends|Upload|Log in|Sign up|TikTok|Search|Home|Profile|Inbox|Share|Copy link|Report|Like|Comment|Follow|Following)$/i;
    const seen = new Set();
    const out = [];
    String(value || '').split(/\n+/).forEach(line => {
      let text = clean(line);
      if (!text || text.length < 2) return;
      if (badLine.test(text)) return;
      if (/^[\d.,kKmMbBwW万亿]+\s*(likes?|comments?|shares?|views?|plays?|赞|评论|分享|播放)$/i.test(text)) return;
      if (/^(likes?|comments?|shares?|views?|plays?|赞|评论|分享|播放)\s*[\d.,kKmMbBwW万亿]+$/i.test(text)) return;
      const key = text.toLowerCase();
      if (seen.has(key)) return;
      seen.add(key);
      out.push(text);
    });
    return out.join('\n').trim();
  };
  const mediaFromRoot = (root) => {
    const items = [];
    const add = (item) => {
      if (!item || !item.url) return;
      const key = item.type + '|' + item.url;
      if (items.some(v => (v.type + '|' + v.url) === key)) return;
      items.push(item);
    };
    Array.from(root.querySelectorAll('video')).slice(0, 4).forEach(video => {
      const r = video.getBoundingClientRect();
      const src = video.currentSrc || video.src || (video.querySelector('source') && video.querySelector('source').src) || '';
      const poster = video.poster || meta('og:image', 'twitter:image') || '';
      let frameDataUrl = '';
      try {
        if (r.width >= 40 && r.height >= 40 && video.readyState >= 2) {
          const canvas = document.createElement('canvas');
          canvas.width = Math.min(640, Math.max(1, Math.round(video.videoWidth || r.width)));
          canvas.height = Math.min(640, Math.max(1, Math.round(video.videoHeight || r.height)));
          const ctx = canvas.getContext('2d');
          ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
          frameDataUrl = canvas.toDataURL('image/jpeg', 0.72);
        }
      } catch (_) {
        frameDataUrl = '';
      }
      add({
        type: 'video',
        url: absUrl(src || poster || location.href),
        poster: poster ? absUrl(poster) : '',
        frame_data_url: frameDataUrl && frameDataUrl.length < 900000 ? frameDataUrl : '',
        width: Math.round(r.width),
        height: Math.round(r.height),
      });
    });
    Array.from(root.querySelectorAll('img')).slice(0, 10).forEach(img => {
      const r = img.getBoundingClientRect();
      const src = img.currentSrc || img.src || img.getAttribute('src') || '';
      if (!src || r.width < 60 || r.height < 60) return;
      add({
        type: 'image',
        url: absUrl(src),
        alt: clean(img.alt || img.getAttribute('aria-label') || img.title || ''),
        width: Math.round(r.width),
        height: Math.round(r.height),
      });
    });
    const ogImage = meta('og:image', 'twitter:image');
    if (ogImage) add({ type: 'image', url: absUrl(ogImage), alt: 'TikTok cover' });
    return items.slice(0, 8);
  };
  const bodyText = clean(document.body && (document.body.innerText || document.body.textContent) || '');
  const ogDescription = meta('og:description', 'description', 'twitter:description');
  const metaDescription = cleanSourceText(
    ogDescription
      .replace(/^[\d.,kKmMbBwW万亿]+\s+Likes?,\s*[\d.,kKmMbBwW万亿]+\s+Comments?\.\s*/i, '')
      .replace(/^TikTok video from [^:：]+[:：]\s*/i, '')
      .replace(/^["“]|["”]$/g, '')
  );
  const domDescription = cleanSourceText(firstText([
    '[data-e2e="browse-video-desc"]',
    '[data-e2e="video-desc"]',
    '[data-e2e*="video-desc"]',
    '[class*="DivVideoDesc"]',
    '[class*="video-desc"]',
    'h1',
    'p'
  ]));
  const sourceText = (domDescription && domDescription.length >= 2 ? domDescription : metaDescription).slice(0, 5000);
  const titleText = clean(sourceText || meta('og:title', 'twitter:title') || document.title || '').replace(/\s*\|\s*TikTok.*$/i, '');
  const authorFromPath = (() => {
    const m = location.pathname.match(/\/@([^/]+)/);
    return m ? '@' + decodeURIComponent(m[1]) : '';
  })();
  const authorText = clean(
    firstText([
      '[data-e2e="browse-username"]',
      '[data-e2e="video-author-uniqueid"]',
      '[data-e2e="user-title"]',
      'a[href^="/@"]',
      'a[href*="tiktok.com/@"]'
    ]) ||
    (ogDescription.match(/from\s+([^()：:]{2,50})\s+\(@/) || [])[1] ||
    authorFromPath
  );
  const authorUrl = firstHref(['a[href^="/@"]', 'a[href*="tiktok.com/@"]']) || (authorFromPath ? absUrl('/' + authorFromPath) : '');
	  const metricText = clean([
	    bodyText.slice(0, 5000),
	    ogDescription,
	    Array.from(document.querySelectorAll('[aria-label], [title]')).map(el => el.getAttribute('aria-label') || el.getAttribute('title') || '').join(' ')
	  ].join(' '));
	  const scriptText = Array.from(document.scripts || []).map(s => s && s.textContent || '').join('\n').slice(0, 1800000);
	  const byE2E = (selector) => parseNum(textOf(document.querySelector(selector)));
	  const score = firstNum(metricFromScripts(scriptText, ['diggCount', 'digg_count', 'likeCount', 'like_count', 'likes', 'like']), metricByE2E(['like-count', 'like', 'digg']), byE2E('[data-e2e="like-count"]'), metricFromText(metricText, [
	    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Likes?|likes?|赞|点赞)/i,
	    /(?:Likes?|likes?|赞|点赞)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
	  ]));
	  const comments = firstNum(metricFromScripts(scriptText, ['commentCount', 'comment_count', 'comments', 'comment']), metricByE2E(['comment-count', 'comment']), byE2E('[data-e2e="comment-count"]'), metricFromText(metricText, [
	    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Comments?|comments?|评论)/i,
	    /(?:Comments?|comments?|评论)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
	  ]));
	  const shares = firstNum(metricFromScripts(scriptText, ['shareCount', 'share_count', 'shares', 'share']), metricByE2E(['share-count', 'share']), byE2E('[data-e2e="share-count"]'), metricFromText(metricText, [
	    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Shares?|shares?|分享)/i,
	    /(?:Shares?|shares?|分享)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
	  ]));
	  const reads = firstNum(metricFromScripts(scriptText, ['playCount', 'play_count', 'viewCount', 'view_count', 'views', 'plays']), metricByE2E(['play-count', 'view-count', 'views', 'plays']), metricFromText(metricText, [
	    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Views?|views?|Plays?|plays?|播放|观看)/i,
	    /(?:Views?|views?|Plays?|plays?|播放|观看)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
	  ]));
	  const authorFollowers = firstNum(metricFromScripts(scriptText, ['followerCount', 'follower_count', 'followers_count', 'followersCount', 'fans_count', 'fansCount', 'fans']), metricFromText(bodyText + ' ' + scriptText, [
	    /["'](?:followerCount|follower_count|followers_count|followersCount|fans_count|fansCount)["']\s*:\s*["']?([\d.,]+[kKmMbBwW万亿]?)/i,
	    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Followers?|followers?|粉丝|关注者)/i,
	    /(?:Followers?|followers?|粉丝|关注者)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
	  ]));
  const verified = /Verified account|verified account|已认证|认证/i.test(metricText);
  const creator = /creator|创作者|达人|博主/i.test(metricText);
  const authorBadgeKinds = [];
  if (verified) authorBadgeKinds.push('official');
  if (creator) authorBadgeKinds.push('creator');
  const postTags = unique(
    (sourceText.match(/#[^\s#.,!?，。！？:：;；]{2,40}/g) || []).map(t => t.replace(/^#/, ''))
      .concat(Array.from(document.querySelectorAll('a[href*="/tag/"], a[href*="keyword"], [class*="tag"], [data-e2e*="tag"]')).map(textOf)),
    10
  );
  return {
    ok: Boolean(sourceText || titleText || authorText || score !== null || comments !== null || mediaFromRoot(document).length),
    title: titleText.slice(0, 180),
    url: location.href,
    score,
    comments,
    shares,
    reads,
    author: authorText,
    author_url: authorUrl,
    author_followers: authorFollowers,
    author_badge: verified ? 'Verified account' : '',
    author_certification: verified ? 'Verified account' : '',
    author_badge_kinds: unique(authorBadgeKinds, 2),
    content_type: 'video',
    post_tags: postTags,
    source_text: sourceText,
    raw_text: bodyText.slice(0, 5000),
    media_items: mediaFromRoot(document),
  };
})()
"""

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"
    for idx, post, url in candidates:
        detail = {"ok": False, "url": url}
        captured_frame = ""
        try:
            navigate_chrome_page(page, url)
            wait_for_discovery_page_ready(page, url, timeout=10 if headless else 16)
            wait_for_discovery_text_signal(page, "TikTok|Like|Comment|Share|@|赞|评论|分享", timeout=5 if headless else 8)
            if headless:
                send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": "window.scrollBy(0, Math.round(window.innerHeight * 0.28)); true",
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=4)
            else:
                human_pause(risk_level, "step_pause")
            captured_frame = capture_tiktok_visible_frame(page, browser_mode=browser_mode)
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": url}
            if detail.get("ok"):
                title = _clean_discovery_text(detail.get("title"), 180)
                if title and len(title) >= 2:
                    post["title"] = title
                for key in ("score", "comments", "shares", "reads", "author_followers"):
                    if isinstance(detail.get(key), int):
                        post[key] = detail.get(key)
                for key in ("author", "author_url", "author_badge", "author_certification", "content_type"):
                    text = _clean_discovery_text(detail.get(key), 500 if key == "author_url" else 120)
                    if text:
                        post[key] = text
                detail_badge_kinds = _clean_discovery_filter_badges(detail.get("author_badge_kinds") or [])
                if detail_badge_kinds:
                    post["author_badge_kinds"] = _clean_discovery_filter_badges(
                        list(post.get("author_badge_kinds") or []) + detail_badge_kinds
                    )
                tags = _clean_discovery_string_list(detail.get("post_tags"), limit=10, text_limit=60)
                if tags:
                    post["post_tags"] = tags
                source_text = _clean_tiktok_source_text(
                    detail.get("source_text"),
                    author=post.get("author") or detail.get("author"),
                    title=post.get("title") or detail.get("title"),
                    limit=5000,
                )
                if source_text:
                    post["source_text"] = source_text
                    post["snippet"] = _clean_discovery_text(source_text, 500)
                raw_text = _clean_discovery_text(detail.get("raw_text"), 5000)
                if raw_text and len(raw_text) > len(post.get("raw_text") or ""):
                    post["raw_text"] = raw_text
                media_items = _clean_discovery_media_items(detail.get("media_items"), limit=30, drop_text_heavy_images=True)
                if captured_frame:
                    attached = False
                    for media in media_items:
                        if media.get("type") == "video":
                            if not media.get("frame_data_url"):
                                media["frame_data_url"] = captured_frame
                            attached = True
                            break
                    if not attached:
                        media_items.insert(0, {
                            "type": "video",
                            "url": url,
                            "poster": "",
                            "frame_data_url": captured_frame,
                            "alt": "TikTok video frame",
                            "width": None,
                            "height": None,
                        })
                if media_items:
                    post["media_items"] = media_items
                post["detail_fetched"] = True
            items.append({"rank": post.get("rank"), "url": url, "detail": detail})
            app_log("info", "discovery.tiktok_detail_done", rank=post.get("rank"), url=url, ok=bool(detail.get("ok")), score=post.get("score"), comments=post.get("comments"))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.tiktok_detail_failed", rank=post.get("rank"), url=url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("tiktok")
    try:
        if original_url:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
    except Exception:
        pass

    return {"ok": True, "count": len(items), "items": items}


def enrich_tiktok_author_profiles(page, posts, limit=8, risk_level="balanced", browser_mode="headed"):
    candidates = []
    seen = set()
    for item in posts or []:
        if not isinstance(item, dict):
            continue
        author_url = _clean_discovery_text(item.get("author_url"), 500)
        if not author_url or "tiktok.com/" not in author_url or author_url in seen:
            continue
        if item.get("author_followers") is not None:
            continue
        seen.add(author_url)
        candidates.append((item, author_url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMbBwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/b/i.test(u)) n *= 1000000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const metricFromText = (text, patterns) => {
    const source = clean(text);
    for (const pattern of patterns) {
      const m = source.match(pattern);
      if (m) {
        const n = parseNum(m[1]);
        if (n !== null) return n;
      }
    }
    return null;
  };
  const scriptText = Array.from(document.scripts || []).map(s => s && s.textContent || '').join('\n').slice(0, 1400000);
  const bodyText = clean(document.body && (document.body.innerText || document.body.textContent) || '');
  const attrText = Array.from(document.querySelectorAll('[title], [aria-label], [data-e2e]')).slice(0, 180)
    .map(el => clean([el.innerText || el.textContent, el.getAttribute('title'), el.getAttribute('aria-label')].filter(Boolean).join(' ')))
    .join(' ');
  const followerPatterns = [
    /["'](?:followerCount|follower_count|followers_count|followersCount|fans_count|fansCount|fans)["']\s*:\s*["']?([\d.,]+[kKmMbBwW万亿]?)/i,
    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Followers?|followers?|粉丝|关注者)/i,
    /(?:Followers?|followers?|粉丝|关注者)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
  ];
  const followingPatterns = [
    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Following|following|正在关注)/i,
    /(?:Following|following|正在关注)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
  ];
  const likesPatterns = [
    /([\d.,]+[kKmMbBwW万亿]?)\s*(?:Likes?|likes?|获赞)/i,
    /(?:Likes?|likes?|获赞)\s*([\d.,]+[kKmMbBwW万亿]?)/i,
  ];
  const text = [bodyText, attrText, scriptText].join(' ');
  return {
    ok: true,
    url: location.href,
    author_followers: metricFromText(text, followerPatterns),
    author_following: metricFromText(text, followingPatterns),
    author_likes: metricFromText(text, likesPatterns),
  };
})()
"""
    items = []
    for post, author_url in candidates:
        detail = {"ok": False, "url": author_url}
        try:
            navigate_chrome_page(page, author_url)
            wait_for_discovery_page_ready(page, author_url, timeout=8 if str(browser_mode).lower() == "headless" else 12)
            wait_for_discovery_text_signal(page, "Followers|Following|Likes|粉丝|关注|获赞", timeout=4 if str(browser_mode).lower() == "headless" else 6)
            human_pause(risk_level, "step_pause")
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=10).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": author_url}
            if isinstance(detail.get("author_followers"), int):
                post["author_followers"] = detail.get("author_followers")
            items.append({"rank": post.get("rank"), "url": author_url, "detail": detail})
            app_log("info", "discovery.tiktok_author_profile_done", rank=post.get("rank"), url=author_url, ok=bool(detail.get("ok")), followers=post.get("author_followers"))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": author_url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.tiktok_author_profile_failed", rank=post.get("rank"), url=author_url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("tiktok")
    try:
        if original_url:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
    except Exception:
        pass
    return {"ok": True, "count": len(items), "items": items}


def enrich_toutiao_author_profiles(page, posts, limit=20, risk_level="balanced", browser_mode="headed"):
    candidates = []
    seen = set()
    for item in posts or []:
        if not isinstance(item, dict):
            continue
        author_url = _clean_discovery_text(item.get("author_url"), 500)
        if not author_url or "toutiao.com/" not in author_url or author_url in seen:
            continue
        if item.get("author_followers") is not None and item.get("author_domain") and item.get("author_badge"):
            continue
        seen.add(author_url)
        candidates.append((item, author_url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    original_state = {}
    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}

    author_expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const badLabel = /(关注|粉丝|评论|点赞|赞|收藏|分享|举报|登录|注册|推荐|北京|视频|财经|科技|热点|国际|更多|搜索|消息|发布|首页|反馈|下载|顶部)/;
  const fieldWords = '(财经|科技|汽车|体育|娱乐|历史|军事|国际|教育|健康|美食|旅游|三农|社会|文化|科学|数码|情感|职场|房产|游戏|时尚|育儿|气象|法律|政务|传媒|新闻|生活|家居|心理|财经科技)';
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const metricFromText = (text, patterns) => {
    const source = clean(text);
    for (const pattern of patterns) {
      const m = source.match(pattern);
      if (m) {
        const n = parseNum(m[1]);
        if (n !== null) return n;
      }
    }
    return null;
  };
  const countFromValue = (value) => {
    if (Number.isInteger(value)) return value;
    if (typeof value === 'number' && Number.isFinite(value)) return Math.round(value);
    if (typeof value === 'string') return parseNum(value);
    return null;
  };
  const looksLikeFollowerKey = (key) => {
    const k = String(key || '').toLowerCase();
    return /fans[_-]?(count|num|total)?/.test(k) ||
      /follower(s)?[_-]?(count|num|total)?/.test(k) ||
      /粉丝/.test(String(key || ''));
  };
  const findFollowerCount = (root) => {
    const seen = new WeakSet();
    const walk = (value, depth) => {
      const direct = countFromValue(value);
      if (direct !== null && depth === 0) return direct;
      if (!value || typeof value !== 'object' || depth > 6 || seen.has(value)) return null;
      seen.add(value);
      const entries = Array.isArray(value) ? value.entries() : Object.entries(value);
      let scanned = 0;
      for (const [key, child] of entries) {
        scanned += 1;
        if (scanned > 220) break;
        if (looksLikeFollowerKey(key)) {
          const n = countFromValue(child);
          if (n !== null) return n;
        }
        if (child && typeof child === 'object') {
          const n = walk(child, depth + 1);
          if (n !== null) return n;
        }
      }
      return null;
    };
    try { return walk(root, 0); } catch (_) { return null; }
  };
  const followerCountFromScripts = () => {
    const scriptText = Array.from(document.scripts || [])
      .map(s => s && s.textContent || '')
      .join('\n')
      .slice(0, 1800000);
    return metricFromText(scriptText, [
      /["'](?:fans_count|fansCount|fans_num|fansNum|follower_count|followers_count|followerCount|followersCount)["']\s*:\s*["']?([\d.,]+[kKmMwW万亿]?)/i,
      /(?:粉丝数|粉丝|fans_count|followers_count|followerCount|followersCount)[^0-9]{0,28}([\d.,]+[kKmMwW万亿]?)/i,
    ]);
  };
  const visible = (el) => {
    if (!el) return false;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 8 && r.height > 8 && s.display !== 'none' && s.visibility !== 'hidden';
  };
  const textOf = (el) => clean([
    el && (el.innerText || el.textContent),
    el && el.getAttribute && el.getAttribute('aria-label'),
    el && el.getAttribute && el.getAttribute('title'),
    el && el.title,
  ].filter(Boolean).join(' '));
  const texts = (selector) => Array.from(document.querySelectorAll(selector))
    .filter(visible)
    .map(textOf)
    .filter(Boolean);
  const unique = (items, max) => {
    const seen = new Set();
    const out = [];
    for (const item of items) {
      const text = clean(item).replace(/^领域[:：]/, '').replace(/^#|#$/g, '');
      if (!text || seen.has(text)) continue;
      seen.add(text);
      out.push(text);
      if (out.length >= max) break;
    }
    return out;
  };
  const bodyText = clean(document.body && (document.body.innerText || document.body.textContent));
  const titleName = clean(document.title || '').replace(/的主页.*$/, '').replace(/[-_｜|].*今日头条.*$/, '').replace(/今日头条.*$/, '');
  const nameHints = texts('h1, h2, [class*="name"], [class*="Name"], [class*="user"], [class*="author"]')
    .filter(t => t.length >= 2 && t.length <= 42 && !badLabel.test(t));
  const author = nameHints[0] || titleName;
	  const followers = (
	    metricFromText(bodyText, [
	      /([\d.,]+[kKmMwW万亿]?)\s*(?:粉丝|关注者)/i,
	      /(?:粉丝|关注者|粉丝数)\s*[:：]?\s*([\d.,]+[kKmMwW万亿]?)/i,
	    ]) ??
	    findFollowerCount(window.__SSR_HYDRATED_DATA) ??
	    findFollowerCount(window.__INITIAL_STATE__) ??
	    findFollowerCount(window.__NEXT_DATA__) ??
	    findFollowerCount(window._SSR_HYDRATED_DATA) ??
	    followerCountFromScripts()
	  );
  const fieldRegex = new RegExp('(?:优质)?' + fieldWords + '(?:领域)?(?:创作者|作者|博主|达人|专家|认证)', 'g');
  const domainCandidates = (bodyText.match(fieldRegex) || []);
  const badgeCandidates = (bodyText.match(/(?:官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号|签约作者|创作者|博主|达人)/g) || []);
  const authorCertification = unique(badgeCandidates, 4).join(' / ');
  const badgeKinds = [];
  if (/官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号/.test(bodyText)) badgeKinds.push('official');
  if (/创作者|签约作者|博主|达人|优质.*作者|优质.*创作者|领域创作者/.test(bodyText)) badgeKinds.push('creator');
  const tags = texts('[class*="tag"], [class*="label"], [class*="topic"]')
    .filter(t => t.length >= 2 && t.length <= 32 && !badLabel.test(t) && t !== author);
  const hasProfileSignal = bodyText.length > 80 || Boolean(author) || Number.isInteger(followers);
  return {
    ok: hasProfileSignal,
    url: location.href,
    author,
    author_followers: followers,
    author_domain: unique(domainCandidates.concat(tags.filter(t => new RegExp(fieldWords).test(t))), 3).join(' / '),
    author_badge: authorCertification,
    author_certification: authorCertification,
    author_badge_kinds: unique(badgeKinds, 2),
    author_tags: unique(tags, 6),
    raw_text: bodyText.slice(0, 5000),
  };
})()
"""

    items = []
    headless = str(browser_mode or "").strip().lower() == "headless"
    for post, author_url in candidates:
        detail = {"ok": False, "url": author_url}
        try:
            navigate_chrome_page(page, author_url)
            wait_for_discovery_page_ready(page, author_url, timeout=8 if headless else 12)
            wait_for_discovery_text_signal(page, "粉丝|关注|作品|认证|官方账号|官方帐号|创作者", timeout=5 if headless else 7)
            if headless:
                send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": "window.scrollBy(0, Math.round(window.innerHeight * 0.35)); true",
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=4)
            else:
                human_pause(risk_level, "step_pause")
            value = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": author_expression,
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=12).get("result", {}).get("result", {}).get("value") or {}
            detail = value if isinstance(value, dict) else {"ok": False, "url": author_url}
            if detail.get("ok"):
                if isinstance(detail.get("author_followers"), int):
                    post["author_followers"] = detail.get("author_followers")
                for key in ("author", "author_domain", "author_badge", "author_certification"):
                    text = _clean_discovery_text(detail.get(key), 120)
                    if text and (key != "author" or not post.get("author")):
                        post[key] = text
                detail_badge_kinds = _clean_discovery_filter_badges(detail.get("author_badge_kinds") or [])
                if detail_badge_kinds:
                    post["author_badge_kinds"] = _clean_discovery_filter_badges(
                        list(post.get("author_badge_kinds") or []) + detail_badge_kinds
                    )
                author_tags = _clean_discovery_string_list(detail.get("author_tags"))
                if author_tags and not post.get("post_tags"):
                    post["post_tags"] = author_tags
                post["author_profile_fetched"] = True
            items.append({"rank": post.get("rank"), "url": author_url, "detail": detail})
            app_log("info", "discovery.toutiao_author_profile_done", rank=post.get("rank"), url=author_url, ok=bool(detail.get("ok")), followers=post.get("author_followers"))
        except Exception as exc:
            error = str(exc)[:220]
            items.append({"rank": post.get("rank"), "url": author_url, "detail": {"ok": False, "error": error}})
            app_log("warn", "discovery.toutiao_author_profile_failed", rank=post.get("rank"), url=author_url, error=error)
        finally:
            wait_for_post_rate_limit()

    original_url = original_state.get("url") or PLATFORM_DISCOVERY_URLS.get("toutiao")
    try:
        if original_url:
            navigate_chrome_page(page, original_url)
            wait_for_discovery_page_ready(page, original_url, timeout=6)
    except Exception:
        pass

    return {"ok": True, "count": len(items), "items": items}


def _clean_discovery_filter_badges(value):
    if not isinstance(value, list):
        value = [value] if value else []
    allowed = {"official", "creator"}
    result = []
    for item in value:
        key = str(item or "").strip().lower()
        if key in allowed and key not in result:
            result.append(key)
    return result


def _discovery_author_badge_kinds(post):
    existing = (post or {}).get("author_badge_kinds")
    kinds = []
    if isinstance(existing, list):
        for item in existing:
            key = str(item or "").strip().lower()
            if key in ("official", "creator") and key not in kinds:
                kinds.append(key)
    text = " ".join([
        str((post or {}).get("author_badge") or ""),
        str((post or {}).get("author_domain") or ""),
        str((post or {}).get("author_certification") or ""),
    ])
    raw_hint = str((post or {}).get("raw_text") or "")[:1200]
    if (
        re.search(r"官方账号|官方帐号|官方认证|已认证|认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务|媒体号|机构号", text)
        or re.search(r"官方账号|官方帐号|官方认证|蓝V|蓝v|机构认证|媒体认证|企业认证|政务号|媒体号|机构号", raw_hint)
    ) and "official" not in kinds:
        kinds.append("official")
    if re.search(r"创作者|签约作者|博主|达人|优质.*作者|优质.*创作者|领域创作者", text) and "creator" not in kinds:
        kinds.append("creator")
    return kinds


def _discovery_post_content_type(post):
    raw_type = str((post or {}).get("content_type") or "").strip().lower()
    if raw_type in ("video", "article"):
        return raw_type
    url = str((post or {}).get("url") or "")
    title = str((post or {}).get("title") or "")
    raw_text = str((post or {}).get("raw_text") or "")
    media_items = (post or {}).get("media_items") or []
    if "/video/" in url or re.search(r"视频[丨|｜]", title) or any((item or {}).get("type") == "video" for item in media_items):
        return "video"
    if re.search(r"(^|\s)视频(\s|$)", raw_text[:120]):
        return "video"
    return "article"


def apply_discovery_post_filters(posts, exclude_badges=None, content_filter="all"):
    exclude_badges = _clean_discovery_filter_badges(exclude_badges)
    content_filter = str(content_filter or "all").strip().lower()
    if content_filter not in ("all", "video", "non_video"):
        content_filter = "all"
    source = list(posts or [])
    kept = []
    removed = []
    for post in source:
        if not isinstance(post, dict):
            continue
        content_type = _discovery_post_content_type(post)
        post["content_type"] = content_type
        badge_kinds = _discovery_author_badge_kinds(post)
        post["author_badge_kinds"] = badge_kinds
        reason = ""
        if content_filter == "video" and content_type != "video":
            reason = "non_video"
        elif content_filter == "non_video" and content_type == "video":
            reason = "video"
        elif exclude_badges and any(kind in exclude_badges for kind in badge_kinds):
            reason = "author_badge"
        elif _is_blocked_xiaohongshu_post(post):
            reason = "blocked_xiaohongshu_note"
        elif _is_blocked_weixin_video_post(post):
            reason = "weixin_video_login_page"
        if reason:
            removed.append({
                "rank": post.get("rank"),
                "title": _clean_discovery_text(post.get("title"), 120),
                "reason": reason,
                "content_type": content_type,
                "author_badge": _clean_discovery_text(post.get("author_badge") or post.get("author_domain"), 120),
            })
        else:
            kept.append(post)
    return {
        "ok": True,
        "before": len(source),
        "after": len(kept),
        "removed": len(removed),
        "removed_items": removed[:20],
        "exclude_badges": exclude_badges,
        "content_filter": content_filter,
        "posts": kept,
    }


def _discovery_post_identity(post):
    if not isinstance(post, dict):
        return ""
    platform = str(post.get("platform") or "").strip().lower()
    if platform == "tiktok":
        key = _tiktok_discovery_post_identity(post)
        if key:
            return key
    identity = _clean_discovery_text(post.get("identity_key"), 500)
    if identity:
        return "identity:" + identity.lower()
    url = _clean_discovery_text(post.get("url"), 500)
    if url:
        try:
            parsed = urllib.parse.urlparse(url)
            path = (parsed.path or "/").rstrip("/") or "/"
            return "url:" + urllib.parse.urlunparse((parsed.scheme, parsed.netloc, path, "", "", ""))
        except Exception:
            return "url:" + url.split("?", 1)[0].rstrip("/")
    title = _clean_discovery_text(post.get("title"), 180).lower()
    return ("title:" + title) if title else ""


def _normalize_discovery_identity_text(value, limit=180):
    text = _clean_discovery_text(value, limit).lower()
    if not text:
        return ""
    text = urllib.parse.unquote(text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e]", "", text)
    return text


def _tiktok_discovery_post_identity(post):
    identity = _clean_discovery_text(post.get("identity_key"), 500)
    url = _clean_discovery_text(post.get("url"), 1000)
    for value in (identity, url):
        match = re.search(r"/@([^/]+)/video/(\d{8,25})", value or "")
        if match:
            return "tiktok-video:%s:%s" % (match.group(1).lower(), match.group(2))
        match = re.search(r"tiktok-video:([^:|]+):(\d{8,25})", value or "", re.I)
        if match:
            return "tiktok-video:%s:%s" % (match.group(1).lower(), match.group(2))
    title = _normalize_discovery_identity_text(post.get("title") or post.get("source_text") or post.get("snippet"), 220)
    if title.startswith("pc_web_") or title in ("tiktok", "tiktok video"):
        title = ""
    author = _normalize_discovery_identity_text(post.get("author"), 120).lstrip("@")
    author_url = _clean_discovery_text(post.get("author_url"), 500)
    if not author and author_url:
        match = re.search(r"/@([^/?#]+)", author_url)
        if match:
            author = _normalize_discovery_identity_text(match.group(1), 120).lstrip("@")
    if title and author:
        return "tiktok-author-title:%s:%s" % (author, title)
    hash_source = ""
    for value in (identity, url):
        marker = "#tiktok-"
        if value and marker in value:
            hash_source = value.split(marker, 1)[1]
            break
    if hash_source:
        hash_text = urllib.parse.unquote(hash_source)
        parts = [
            _normalize_discovery_identity_text(part, 220)
            for part in hash_text.split("|")
            if part and not re.search(r"^(?:blob:|https?://|data:)", part, re.I)
        ]
        parts = [part for part in parts if part and not part.startswith("pc_web_")]
        if parts:
            hash_title = parts[0]
            hash_author = parts[1].lstrip("@") if len(parts) > 1 and len(parts[1]) <= 80 else ""
            if hash_author:
                return "tiktok-author-title:%s:%s" % (hash_author, hash_title)
            return "tiktok-title:%s" % hash_title
    if title:
        metric_bits = []
        for field in ("score", "comments", "shares", "reads"):
            value = post.get(field)
            metric_bits.append(str(value) if isinstance(value, int) else "-")
        return "tiktok-title-metrics:%s:%s" % (title, ":".join(metric_bits))
    return ""


def merge_discovery_candidate_posts(existing, incoming, limit=100):
    limit = max(1, int(limit or 100))
    merged = []
    index = {}
    for item in existing or []:
        if not isinstance(item, dict):
            continue
        key = _discovery_post_identity(item)
        if key and key in index:
            continue
        merged.append(item)
        if key:
            index[key] = item
        if len(merged) >= limit:
            break

    added = []
    for item in incoming or []:
        if not isinstance(item, dict) or len(merged) >= limit:
            continue
        key = _discovery_post_identity(item)
        if key and key in index:
            target = index[key]
            for field in (
                "identity_key", "title", "url", "community", "author", "author_url", "author_domain",
                "author_badge", "author_certification", "content_type", "created_at", "snippet", "source_text", "raw_text",
            ):
                if not target.get(field) and item.get(field):
                    target[field] = item.get(field)
            for field in ("score", "comments", "shares", "reads", "author_followers"):
                if target.get(field) is None and item.get(field) is not None:
                    target[field] = item.get(field)
            if not target.get("post_tags") and item.get("post_tags"):
                target["post_tags"] = item.get("post_tags")
            if item.get("author_badge_kinds"):
                merged_kinds = _clean_discovery_filter_badges(
                    list(target.get("author_badge_kinds") or []) + list(item.get("author_badge_kinds") or [])
                )
                if merged_kinds:
                    target["author_badge_kinds"] = merged_kinds
            if not target.get("media_items") and item.get("media_items"):
                target["media_items"] = item.get("media_items")
            if item.get("detail_fetched"):
                target["detail_fetched"] = True
            continue
        clone = dict(item)
        merged.append(clone)
        added.append(clone)
        if key:
            index[key] = clone

    for idx, item in enumerate(merged):
        item["rank"] = idx + 1
    return merged, added


def combine_discovery_detail_results(current, extra):
    current = current if isinstance(current, dict) else {}
    extra = extra if isinstance(extra, dict) else {}
    items = list(current.get("items") or [])
    items.extend(extra.get("items") or [])
    return {
        "ok": bool(current.get("ok", True) and extra.get("ok", True)),
        "count": len(items),
        "items": items,
        "skipped": False if items else bool(current.get("skipped") and extra.get("skipped")),
    }


def sort_discovery_posts_for_display(posts, platform=""):
    result = [item for item in (posts or []) if isinstance(item, dict)]
    if discovery_platform_strategy(platform).get("sort_by_metrics"):
        def metric_value(item, key):
            value = item.get(key)
            return value if isinstance(value, int) else -1
        result.sort(key=lambda item: (
            metric_value(item, "reads"),
            metric_value(item, "score"),
            metric_value(item, "comments"),
            metric_value(item, "shares"),
        ), reverse=True)
        for idx, item in enumerate(result):
            item["rank"] = idx + 1
    return result


def adaptive_discovery_sample_attempts(platform, target_count, risk_level="balanced"):
    try:
        target = max(1, min(50, int(target_count or 20)))
    except Exception:
        target = 20
    platform = str(platform or "").strip().lower()
    risk_level = str(risk_level or "").strip().lower()
    if platform == "tiktok":
        attempts = max(14, target + 10, int(target * 1.35))
        cap = 60
    elif platform == "reddit":
        attempts = max(8, target // 2 + 8, int(target * 0.8))
        cap = 42
    else:
        attempts = max(6, target // 2 + 6)
        cap = 30
    if risk_level == "safe":
        attempts = int(attempts * 1.15) + 1
    elif risk_level == "aggressive":
        attempts = max(6, int(attempts * 0.9))
    return min(cap, max(1, attempts))


def adaptive_discovery_browse_rounds(platform, target_count, risk_level="balanced"):
    try:
        target = max(1, min(50, int(target_count or 20)))
    except Exception:
        target = 20
    if discovery_platform_strategy(platform).get("sample_during_extract"):
        return 1
    rounds = max(2, min(12, int((target + 7) / 8)))
    if str(risk_level or "").lower() == "safe":
        rounds = min(12, rounds + 1)
    return rounds


def _analysis_iso(ts):
    if not ts:
        return None
    try:
        return datetime.datetime.fromtimestamp(float(ts)).astimezone().isoformat(timespec="seconds")
    except Exception:
        return None


def _analysis_num(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _analysis_metric_text(value):
    if not isinstance(value, int) or isinstance(value, bool):
        return ""
    abs_value = abs(value)
    if abs_value >= 100000000:
        text = ("%.1f" if abs_value >= 1000000000 else "%.2f") % (value / 100000000.0)
        return re.sub(r"\.0+$", "", text).rstrip(".") + "亿"
    if abs_value >= 10000:
        text = ("%.1f" if abs_value >= 100000 else "%.2f") % (value / 10000.0)
        return re.sub(r"\.0+$", "", text).rstrip(".") + "万"
    return str(value)


def _analysis_text(value, limit=4000):
    return _clean_discovery_text(value, limit)


def _analysis_media_items(post):
    items = []
    for media in post.get("media_items") or []:
        if not isinstance(media, dict):
            continue
        items.append({
            "type": _analysis_text(media.get("type"), 40) or "image",
            "url": _analysis_text(media.get("url"), 1200),
            "poster": _analysis_text(media.get("poster") or media.get("thumbnail_url") or media.get("thumb_url"), 1200),
            "alt": _analysis_text(media.get("alt"), 500),
            "caption": _analysis_text(media.get("caption"), 1000),
            "has_frame": bool(media.get("frame_data_url")),
        })
    return items


def _analysis_tiktok_video_id(post):
    for value in (post.get("identity_key"), post.get("url")):
        text = str(value or "")
        match = re.search(r"/video/(\d{8,25})", text)
        if match:
            return match.group(1)
        match = re.search(r"tiktok-video:[^:|]+:(\d{8,25})", text, re.I)
        if match:
            return match.group(1)
    return ""


def _analysis_reddit_subreddit(post):
    community = _analysis_text(post.get("community"), 120)
    if community.lower().startswith("r/"):
        return community[2:]
    url = _analysis_text(post.get("url"), 1000)
    match = re.search(r"/r/([^/]+)/", url)
    return match.group(1) if match else ""


def _format_discovery_post_for_analysis(post, platform, captured_at=None):
    post = post if isinstance(post, dict) else {}
    platform = str(post.get("platform") or platform or "").strip().lower()
    score = _analysis_num(post.get("score"))
    comments = _analysis_num(post.get("comments"))
    shares = _analysis_num(post.get("shares"))
    reads = _analysis_num(post.get("reads"))
    author_followers = _analysis_num(post.get("author_followers"))
    captions = [
        _analysis_text(item, 1200)
        for item in (post.get("image_captions") or [])
        if _analysis_text(item, 1200)
    ]
    tags = [
        _analysis_text(item, 120)
        for item in (post.get("post_tags") or [])
        if _analysis_text(item, 120)
    ]
    item = {
        "rank": _analysis_num(post.get("rank")),
        "id": _analysis_text(post.get("identity_key") or _discovery_post_identity(post), 500),
        "dedupe_key": _discovery_post_identity(post),
        "platform": platform,
        "url": _analysis_text(post.get("url"), 1200),
        "title": _analysis_text(post.get("title"), 800),
        "author": _analysis_text(post.get("author"), 300),
        "author_id": _analysis_text(post.get("author_id") or post.get("author_unique_id"), 200),
        "author_url": _analysis_text(post.get("author_url"), 1200),
        "community": _analysis_text(post.get("community"), 300),
        "created_at": _analysis_text(post.get("created_at"), 120),
        "captured_at": captured_at,
        "content_type": _analysis_text(post.get("content_type"), 60),
        "source_text": _analysis_text(post.get("source_text") or post.get("snippet") or post.get("raw_text"), 6000),
        "snippet": _analysis_text(post.get("snippet"), 1200),
        "raw_text": _analysis_text(post.get("raw_text"), 6000),
        "image_captions": captions,
        "post_tags": tags,
        "metrics": {
            "likes": score,
            "comments": comments,
            "shares": shares,
            "plays": reads,
            "reads": reads,
            "author_followers": author_followers,
        },
        "metrics_text": {
            "likes": _analysis_metric_text(score),
            "comments": _analysis_metric_text(comments),
            "shares": _analysis_metric_text(shares),
            "plays": _analysis_metric_text(reads),
            "reads": _analysis_metric_text(reads),
            "author_followers": _analysis_metric_text(author_followers),
        },
        "media_items": _analysis_media_items(post),
        "detail_fetched": bool(post.get("detail_fetched")),
        "translation": _analysis_text(post.get("translation"), 4000),
        "language": _analysis_text(post.get("language") or post.get("detected_language"), 80),
    }
    if platform == "reddit":
        item.update({
            "subreddit": _analysis_reddit_subreddit(post),
            "post_kind": _analysis_text(post.get("post_kind") or post.get("content_type"), 80),
            "permalink": _analysis_text(post.get("permalink") or post.get("url"), 1200),
            "upvotes": score,
            "comment_count": comments,
            "is_promoted": bool(post.get("is_promoted") or post.get("promoted")),
            "detail_text_fetched": bool(post.get("detail_fetched") and item.get("source_text")),
        })
    if platform == "tiktok":
        item.update({
            "video_id": _analysis_tiktok_video_id(post),
            "author_unique_id": _analysis_text(post.get("author_unique_id") or post.get("author_id") or post.get("author"), 200).lstrip("@"),
            "hashtags": [tag.lstrip("#") for tag in tags if tag],
            "likes": score,
            "comments": comments,
            "shares": shares,
            "plays": reads,
            "author_followers": author_followers,
            "frame_captured": any(media.get("has_frame") for media in item["media_items"]),
        })
    return item


def build_discovery_analysis_payload(result, started_at=None, finished_at=None, job_id=None):
    result = result if isinstance(result, dict) else {}
    platform = str(result.get("platform") or "").strip().lower()
    posts = result.get("posts") if isinstance(result.get("posts"), list) else []
    captured_at = _analysis_iso(finished_at or time.time())
    target = _analysis_num(result.get("target_count")) or len(posts)
    actual = _analysis_num(result.get("actual_count")) or len(posts)
    payload = {
        "ok": bool(result.get("ok", True)),
        "job_id": job_id or "",
        "platform": platform,
        "platform_name": result.get("platform_name") or PLATFORM_NAMES.get(platform, platform),
        "browser_mode": result.get("browser_mode"),
        "target_count": target,
        "actual_count": actual,
        "shortfall": max(0, int(target or 0) - int(actual or 0)),
        "started_at": _analysis_iso(started_at),
        "finished_at": captured_at,
        "duration_ms": int(max(0, (float(finished_at or time.time()) - float(started_at or time.time())) * 1000)) if started_at else None,
        "warnings": list(result.get("warnings") or []),
        "filter_result": result.get("filter_result") or {},
        "items": [
            _format_discovery_post_for_analysis(post, platform, captured_at=captured_at)
            for post in posts
            if isinstance(post, dict)
        ],
    }
    if platform not in ("reddit", "tiktok"):
        payload["note"] = "当前 JSON 汇总主要用于 Reddit/TikTok，其他平台字段可能不完整"
    return payload


def navigate_from_login_to_discovery(page, discover_url, risk_level="balanced"):
    try:
        nav = navigate_chrome_page(page, discover_url)
    except Exception as exc:
        app_log("warn", "discovery.navigate_failed_open_new", url=discover_url, error=str(exc))
        open_result = open_in_chrome(discover_url)
        page = find_chrome_page_by_url(discover_url, timeout=12)
        return page, {
            "ok": True,
            "mode": "open_new",
            "url": discover_url,
            "open_result": open_result,
        }
    human_pause(risk_level, "step_pause")
    try:
        page = find_chrome_page_by_url(discover_url, timeout=8)
    except Exception:
        pass
    return page, {
        "ok": True,
        "mode": "same_tab",
        "url": discover_url,
        "navigate_result": nav,
    }


def prepare_discovery_platform(platform, page, progress, login_warmup, browser_mode="headed"):
    if platform != "tiktok":
        return {"ok": True, "skipped": True}
    hidden = str(browser_mode or "").strip().lower() == "hidden"
    progress.append({"key": "feed_ready", "label": "等待 TikTok 首页加载", "status": "running", "percent": 28})
    home_reset = reset_tiktok_to_home(page, timeout=18 if browser_mode == "headless" else 24)
    login_warmup["home_reset"] = home_reset
    if not home_reset.get("ok"):
        app_log("warn", "discovery.tiktok_home_reset_incomplete", browser_mode=browser_mode, state=home_reset)
    feed_ready = wait_for_tiktok_feed_ready(page, timeout=18 if hidden else (36 if browser_mode == "headless" else 48))
    login_warmup["feed_ready"] = feed_ready
    if not feed_ready.get("ok"):
        app_log("warn", "discovery.tiktok_feed_not_ready", browser_mode=browser_mode, state=feed_ready)
    progress[-1]["label"] = "等待 TikTok 左侧栏目渲染"
    sidebar_ready = wait_for_tiktok_sidebar_ready(page, timeout=8 if hidden else (32 if browser_mode == "headless" else 45))
    login_warmup["sidebar_ready"] = sidebar_ready
    if not sidebar_ready.get("ok"):
        app_log("warn", "discovery.tiktok_sidebar_not_ready", browser_mode=browser_mode, state=sidebar_ready)
    progress[-1]["label"] = "等待 TikTok 视频信息渲染"
    video_info_ready = wait_for_tiktok_video_info_ready(page, timeout=8 if hidden else (24 if browser_mode == "headless" else 36))
    login_warmup["video_info_ready"] = video_info_ready
    if not video_info_ready.get("ok"):
        app_log("warn", "discovery.tiktok_video_info_not_ready", browser_mode=browser_mode, state=video_info_ready)
    progress[-1]["status"] = "done" if (sidebar_ready.get("ok") and video_info_ready.get("ok")) else "warn"
    return {
        "ok": bool(feed_ready.get("ok") and sidebar_ready.get("ok") and video_info_ready.get("ok")),
        "feed_ready": feed_ready,
        "sidebar_ready": sidebar_ready,
        "video_info_ready": video_info_ready,
    }


def advance_tiktok_feed(page, risk_level="balanced", browser_mode="headed", round_index=1):
    headless = str(browser_mode or "").strip().lower() == "headless"
    try:
        state = discovery_page_state(page)
    except Exception as exc:
        state = {"w": 1280, "h": 800, "error": str(exc)[:180]}
    width = max(640, int(state.get("w") or 1280))
    height = max(520, int(state.get("h") or 800))
    x = random.randint(int(width * 0.46), int(width * 0.62))
    y = random.randint(int(height * 0.46), int(height * 0.68))
    waited = wait_for_post_rate_limit()
    action = {
        "round": round_index,
        "mode": "headless_tiktok_scroll" if headless else "headed_tiktok_scroll",
        "waited_seconds": waited,
        "state_before": state,
    }
    if not headless:
        try:
            send_chrome_command(page["webSocketDebuggerUrl"], "Page.bringToFront", {}, timeout=3)
        except Exception as exc:
            action["bring_error"] = str(exc)[:180]
        try:
            action["hover"] = human_chrome_hover(page, x, y, risk_level)
        except Exception as exc:
            action["hover_error"] = str(exc)[:180]
    try:
        for key_name, code_name, vk_code in (("ArrowDown", "ArrowDown", 40), ("PageDown", "PageDown", 34)):
            for event_type in ("keyDown", "keyUp"):
                send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchKeyEvent", {
                    "type": event_type,
                    "key": key_name,
                    "code": code_name,
                    "windowsVirtualKeyCode": vk_code,
                    "nativeVirtualKeyCode": vk_code,
                }, timeout=3)
            time.sleep(0.15)
        action["key_advance"] = True
    except Exception as exc:
        action["key_advance_error"] = str(exc)[:180]
    try:
        send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
            "expression": """
(() => {
  try { document.body && document.body.focus && document.body.focus(); } catch (_) {}
  const target = document.querySelector('video') || document.querySelector('[data-e2e*="feed"], main, body');
  try {
    target && target.dispatchEvent(new WheelEvent('wheel', {bubbles: true, cancelable: true, deltaY: Math.round(window.innerHeight * 0.96)}));
  } catch (_) {}
  return {
    url: location.href,
    scrollY: Math.round(window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0),
    active: document.activeElement ? document.activeElement.tagName : ''
  };
})()
""",
            "returnByValue": True,
            "awaitPromise": True,
        }, timeout=4).get("result", {}).get("result", {}).get("value")
    except Exception as exc:
        action["wheel_event_error"] = str(exc)[:180]
    if headless:
        try:
            scroll_result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                "expression": """
(() => {
  const before = Math.round(window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0);
  const delta = Math.round((window.innerHeight || 900) * 0.96);
  const scrollers = Array.from(document.querySelectorAll('body, body *')).filter(el => {
    try {
      const style = getComputedStyle(el);
      const overflow = style.overflowY || style.overflow;
      return /(auto|scroll)/.test(overflow) && el.scrollHeight > el.clientHeight + 120;
    } catch (_) {
      return false;
    }
  }).sort((a, b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight));
  const scroller = scrollers[0] || null;
  const containerBefore = scroller ? Math.round(scroller.scrollTop || 0) : null;
  window.scrollBy(0, delta);
  document.documentElement.scrollTop = Math.max(document.documentElement.scrollTop || 0, before + delta);
  document.body.scrollTop = Math.max(document.body.scrollTop || 0, before + delta);
  if (scroller) scroller.scrollTop = Math.max(scroller.scrollTop || 0, containerBefore + delta);
  window.dispatchEvent(new Event('scroll'));
  if (scroller) scroller.dispatchEvent(new Event('scroll', {bubbles: true}));
  return {
    mode: 'js_scroll',
    before,
    after: Math.round(window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0),
    delta,
    containerBefore,
    containerAfter: scroller ? Math.round(scroller.scrollTop || 0) : null,
    containerTag: scroller ? scroller.tagName : ''
  };
})()
""",
                "returnByValue": True,
                "awaitPromise": True,
            }, timeout=4).get("result", {}).get("result", {}).get("value")
            action["scroll_result"] = scroll_result
        except Exception as exc:
            action["scroll_error"] = str(exc)[:180]
    else:
        try:
            send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
                "type": "mouseWheel",
                "x": x,
                "y": y,
                "deltaX": 0,
                "deltaY": int(height * random.uniform(0.84, 1.08)),
            }, timeout=5)
        except Exception as exc:
            action["wheel_error"] = str(exc)[:180]
    action["pause_seconds"] = round(human_pause(risk_level, "step_pause"), 3)
    try:
        action["state_after"] = discovery_page_state(page)
    except Exception as exc:
        action["state_after"] = {"error": str(exc)[:180]}
    return action


def sample_tiktok_discovery_posts(page, extract_limit, candidate_limit, target_count=None, browse_result=None, progress=None, rounds=None, risk_level="balanced", browser_mode="headed", job_id=None):
    progress = progress if isinstance(progress, list) else []
    browse_result = browse_result if isinstance(browse_result, dict) else {}
    candidate_posts = []
    added_total = []
    sample_counts = []
    target = max(1, min(50, int(target_count or extract_limit or candidate_limit or 5)))
    candidate_limit_value = max(target, int(candidate_limit or target))
    collect_limit = min(candidate_limit_value, max(target, target + max(6, target // 2)))
    max_attempts = adaptive_discovery_sample_attempts("tiktok", target, risk_level=risk_level)
    stop_after_no_new = 4 if target >= 12 else 3
    min_attempts_before_no_new_stop = min(max_attempts, max(4, min(target // 2, 12)))
    no_new_rounds = 0
    last_extract = {"ok": True, "count": 0, "posts": []}
    sample_progress_index = None
    if progress is not None:
        progress.append({
            "key": "tiktok_sample",
            "label": "逐条采样 TikTok",
            "status": "running",
            "percent": 82,
        })
        sample_progress_index = len(progress) - 1
        _discovery_job_live_update(
            job_id,
            progress=progress,
            posts=candidate_posts[:target],
            platform="tiktok",
            target_count=target,
            msg="开始逐条采样 TikTok 0/%s" % target,
        )
    start_reset = reset_tiktok_to_home(page, timeout=10 if str(browser_mode).lower() == "headless" else 14)
    browse_result["tiktok_sample_home_reset"] = start_reset
    if not start_reset.get("ok"):
        app_log("warn", "discovery.tiktok_sample_home_reset_incomplete", state=start_reset)
    ready = (browse_result.get("tiktok_sample_ready") or {})
    if not ready:
        ready = wait_for_tiktok_feed_ready(page, timeout=6 if str(browser_mode).lower() == "headless" else 8)
    browse_result["tiktok_sample_ready"] = ready
    for attempt in range(max_attempts):
        if attempt > 0:
            action = advance_tiktok_feed(page, risk_level=risk_level, browser_mode=browser_mode, round_index=attempt)
            browse_result.setdefault("tiktok_sample_actions", []).append(action)
            ready_timeout = 3 if str(risk_level or "").lower() == "fast" else (4 if str(browser_mode).lower() == "headless" else 5)
            ready = wait_for_tiktok_video_info_ready(page, timeout=ready_timeout)
        extract = extract_discovery_posts(page, "tiktok", limit=max(extract_limit, target))
        last_extract = extract if isinstance(extract, dict) else last_extract
        before_count = len(candidate_posts)
        candidate_posts, added_posts = merge_discovery_candidate_posts(
            candidate_posts,
            (extract or {}).get("posts") or [],
            limit=collect_limit,
        )
        added_total.extend(added_posts)
        state = (extract or {}).get("state") or {}
        sample_counts.append({
            "attempt": attempt + 1,
            "extracted": (extract or {}).get("count", 0),
            "added": len(added_posts),
            "candidate_count": len(candidate_posts),
            "url": state.get("url"),
            "scrollY": state.get("scrollY"),
            "ready": bool((ready or {}).get("ok")),
        })
        if sample_progress_index is not None:
            progress[sample_progress_index]["label"] = "逐条采样 TikTok %s/%s（第 %s 轮）" % (
                min(len(candidate_posts), target),
                target,
                attempt + 1,
            )
            progress[sample_progress_index]["percent"] = min(86, 82 + int((min(len(candidate_posts), target) / max(1, target)) * 4))
        _discovery_job_live_update(
            job_id,
            progress=progress,
            posts=candidate_posts[:target],
            platform="tiktok",
            target_count=target,
            sample_rounds=attempt + 1,
            msg="TikTok 已抓 %s/%s 条，第 %s 轮新增 %s 条" % (
                min(len(candidate_posts), target),
                target,
                attempt + 1,
                len(added_posts),
            ),
        )
        if len(candidate_posts) >= target:
            break
        if len(candidate_posts) == before_count:
            no_new_rounds += 1
        else:
            no_new_rounds = 0
        if (
            candidate_posts
            and attempt + 1 >= min_attempts_before_no_new_stop
            and no_new_rounds >= stop_after_no_new
        ):
            break
    if sample_progress_index is not None:
        progress[sample_progress_index]["status"] = "done" if candidate_posts else "warn"
        progress[sample_progress_index]["label"] = "逐条采样 TikTok %s/%s" % (min(len(candidate_posts), target), target)
        _discovery_job_live_update(
            job_id,
            progress=progress,
            posts=candidate_posts[:target],
            platform="tiktok",
            target_count=target,
            msg="TikTok 采样完成 %s/%s 条" % (min(len(candidate_posts), target), target),
        )
    result = dict(last_extract or {})
    result.update({
        "ok": bool(candidate_posts) or bool((last_extract or {}).get("ok", True)),
        "platform": "tiktok",
        "count": len(candidate_posts),
        "posts": candidate_posts,
        "sample_rounds": len(sample_counts),
        "sample_counts": sample_counts,
        "sample_target": target,
        "sample_collect_limit": collect_limit,
        "sample_max_attempts": max_attempts,
        "sample_stop_after_no_new": stop_after_no_new,
        "sample_min_attempts_before_no_new_stop": min_attempts_before_no_new_stop,
    })
    if len(candidate_posts) < target:
        result["warning"] = "TikTok 当前会话只采样到 %d/%d 条；可能页面未完全加载、账号态受限或平台只暴露少量视频节点" % (len(candidate_posts), target)
    return result, candidate_posts, added_total


def sample_discovery_posts(page, platform, extract_limit, candidate_limit, target_count=None, browse_result=None, progress=None, rounds=None, risk_level="balanced", browser_mode="headed", job_id=None):
    progress = progress if isinstance(progress, list) else []
    browse_result = browse_result if isinstance(browse_result, dict) else {}
    candidate_posts = []
    added_total = []
    sample_counts = []
    target = max(1, min(50, int(target_count or extract_limit or candidate_limit or 5)))
    candidate_limit_value = max(target, int(candidate_limit or target))
    collect_limit = min(candidate_limit_value, max(target, target + max(8, target // 2)))
    max_attempts = adaptive_discovery_sample_attempts(platform, target, risk_level=risk_level)
    stop_after_no_new = 3
    no_new_rounds = 0
    last_extract = {"ok": True, "count": 0, "posts": []}
    sample_key = "%s_sample" % platform
    platform_name = PLATFORM_NAMES.get(platform, platform)
    progress.append({
        "key": sample_key,
        "label": "逐轮采样 %s" % platform_name,
        "status": "running",
        "percent": 78,
    })
    sample_progress_index = len(progress) - 1
    _discovery_job_live_update(
        job_id,
        progress=progress,
        posts=[],
        platform=platform,
        target_count=target,
        msg="开始采样 %s 0/%s" % (platform_name, target),
    )
    for attempt in range(max_attempts):
        extract = extract_discovery_posts(page, platform, limit=max(extract_limit, target))
        last_extract = extract if isinstance(extract, dict) else last_extract
        before_count = len(candidate_posts)
        candidate_posts, added_posts = merge_discovery_candidate_posts(
            candidate_posts,
            (extract or {}).get("posts") or [],
            limit=collect_limit,
        )
        added_total.extend(added_posts)
        state = (extract or {}).get("state") or {}
        sample_counts.append({
            "attempt": attempt + 1,
            "extracted": (extract or {}).get("count", 0),
            "added": len(added_posts),
            "candidate_count": len(candidate_posts),
            "url": state.get("url"),
            "scrollY": state.get("scrollY"),
        })
        progress[sample_progress_index]["label"] = "逐轮采样 %s %s/%s（第 %s 轮）" % (
            platform_name,
            min(len(candidate_posts), target),
            target,
            attempt + 1,
        )
        progress[sample_progress_index]["percent"] = min(88, 78 + int((min(len(candidate_posts), target) / max(1, target)) * 10))
        _discovery_job_live_update(
            job_id,
            progress=progress,
            posts=candidate_posts[:target],
            platform=platform,
            target_count=target,
            sample_rounds=attempt + 1,
            msg="%s 已抓 %s/%s 条，第 %s 轮新增 %s 条" % (
                platform_name,
                min(len(candidate_posts), target),
                target,
                attempt + 1,
                len(added_posts),
            ),
        )
        if len(candidate_posts) >= target:
            break
        if len(candidate_posts) == before_count:
            no_new_rounds += 1
        else:
            no_new_rounds = 0
        if no_new_rounds >= stop_after_no_new and candidate_posts:
            break
        action = simulate_discovery_browse(page, rounds=1, risk_level=risk_level, browser_mode=browser_mode)
        browse_result.setdefault("%s_sample_actions" % platform, []).append(action)
    progress[sample_progress_index]["status"] = "done" if candidate_posts else "warn"
    progress[sample_progress_index]["label"] = "逐轮采样 %s %s/%s" % (platform_name, min(len(candidate_posts), target), target)
    _discovery_job_live_update(
        job_id,
        progress=progress,
        posts=candidate_posts[:target],
        platform=platform,
        target_count=target,
        msg="%s 采样完成 %s/%s 条" % (platform_name, min(len(candidate_posts), target), target),
    )
    result = dict(last_extract or {})
    result.update({
        "ok": bool(candidate_posts) or bool((last_extract or {}).get("ok", True)),
        "platform": platform,
        "count": len(candidate_posts),
        "posts": candidate_posts,
        "sample_rounds": len(sample_counts),
        "sample_counts": sample_counts,
        "sample_target": target,
        "sample_collect_limit": collect_limit,
        "sample_max_attempts": max_attempts,
        "sample_stop_after_no_new": stop_after_no_new,
    })
    if len(candidate_posts) < target:
        result["warning"] = "%s 当前会话只采样到 %d/%d 条；可能页面加载较慢或没有更多可见帖子" % (
            platform_name,
            len(candidate_posts),
            target,
        )
    return result, candidate_posts, added_total


def refill_tiktok_candidate_posts(page, candidate_posts, target_count, browse_result=None, extract_result=None, progress=None, risk_level="balanced", browser_mode="headed", max_attempts=8, job_id=None):
    browse_result = browse_result if isinstance(browse_result, dict) else {}
    extract_result = extract_result if isinstance(extract_result, dict) else {}
    progress = progress if isinstance(progress, list) else []
    target_count = max(1, int(target_count or 1))
    max_attempts = max(1, min(16, int(max_attempts or 8)))
    candidate_posts = list(candidate_posts or [])
    attempts = []
    no_new = 0
    for attempt in range(max_attempts):
        if len(candidate_posts) >= target_count:
            break
        progress.append({
            "key": "tiktok_refill_%s" % (attempt + 1),
            "label": "补抓 TikTok %s/%s" % (len(candidate_posts), target_count),
            "status": "running",
            "percent": min(94, 86 + attempt),
        })
        _discovery_job_live_update(
            job_id,
            progress=progress,
            posts=candidate_posts[:target_count],
            platform="tiktok",
            target_count=target_count,
            msg="TikTok 补抓中 %s/%s" % (len(candidate_posts), target_count),
        )
        try:
            action = advance_tiktok_feed(page, risk_level=risk_level, browser_mode=browser_mode, round_index=100 + attempt + 1)
            browse_result.setdefault("tiktok_refill_actions", []).append(action)
            ready = wait_for_tiktok_video_info_ready(page, timeout=4 if str(browser_mode).lower() == "headless" else 6)
            more_extract = extract_discovery_posts(page, "tiktok", limit=target_count)
            before_count = len(candidate_posts)
            candidate_posts, added_posts = merge_discovery_candidate_posts(
                candidate_posts,
                more_extract.get("posts") or [],
                limit=target_count,
            )
            attempt_info = {
                "attempt": attempt + 1,
                "ready": bool((ready or {}).get("ok")),
                "extracted": more_extract.get("count"),
                "added": len(added_posts),
                "candidate_count": len(candidate_posts),
                "url": ((more_extract.get("state") or {}).get("url")),
                "scrollY": ((more_extract.get("state") or {}).get("scrollY")),
            }
            attempts.append(attempt_info)
            extract_result.setdefault("tiktok_refill_extracts", []).append(attempt_info)
            progress[-1]["status"] = "done" if added_posts else "warn"
            progress[-1]["label"] = "补抓 TikTok %s/%s" % (len(candidate_posts), target_count)
            _discovery_job_live_update(
                job_id,
                progress=progress,
                posts=candidate_posts[:target_count],
                platform="tiktok",
                target_count=target_count,
                msg="TikTok 补抓 %s/%s，第 %s 轮新增 %s 条" % (
                    len(candidate_posts),
                    target_count,
                    attempt + 1,
                    len(added_posts),
                ),
            )
            if len(candidate_posts) == before_count:
                no_new += 1
            else:
                no_new = 0
            if no_new >= 3:
                break
        except Exception as exc:
            error = str(exc)[:220]
            attempts.append({"attempt": attempt + 1, "error": error, "candidate_count": len(candidate_posts)})
            extract_result.setdefault("tiktok_refill_extracts", []).append({"attempt": attempt + 1, "error": error})
            progress[-1]["status"] = "warn"
            _discovery_job_live_update(
                job_id,
                progress=progress,
                posts=candidate_posts[:target_count],
                platform="tiktok",
                target_count=target_count,
                msg="TikTok 补抓第 %s 轮异常，已抓 %s/%s" % (attempt + 1, len(candidate_posts), target_count),
            )
            app_log("warn", "discovery.tiktok_refill_failed", attempt=attempt + 1, error=error)
            no_new += 1
            if no_new >= 3:
                break
    return candidate_posts, {
        "ok": len(candidate_posts) >= target_count,
        "attempts": attempts,
        "count": len(candidate_posts),
        "target": target_count,
        "shortfall": max(0, target_count - len(candidate_posts)),
    }


def extract_discovery_platform(platform, page, extract_limit, candidate_limit, target_count=None, extract_requested=True, browse_result=None, progress=None, rounds=4, risk_level="balanced", browser_mode="headed", job_id=None):
    if not extract_requested:
        return {"ok": True, "count": 0, "posts": []}, [], []

    progress = progress if isinstance(progress, list) else []
    browse_result = browse_result if isinstance(browse_result, dict) else {}
    if discovery_platform_strategy(platform).get("sample_during_extract"):
        if platform != "tiktok":
            return sample_discovery_posts(
                page,
                platform,
                extract_limit,
                candidate_limit,
                target_count=target_count,
                browse_result=browse_result,
                progress=progress,
                rounds=rounds,
                risk_level=risk_level,
                browser_mode=browser_mode,
                job_id=job_id,
            )
        return sample_tiktok_discovery_posts(
            page,
            extract_limit,
            candidate_limit,
            target_count=target_count,
            browse_result=browse_result,
            progress=progress,
            rounds=rounds,
            risk_level=risk_level,
            browser_mode=browser_mode,
            job_id=job_id,
        )
    extract_result = extract_discovery_posts(page, platform, limit=extract_limit)
    candidate_posts, added_posts = merge_discovery_candidate_posts(
        [],
        extract_result.get("posts") or [],
        limit=candidate_limit,
    )

    if platform == "tiktok" and not candidate_posts:
        progress.append({"key": "tiktok_retry_wait", "label": "等待 TikTok 数据出现", "status": "running", "percent": 82})
        retry_ready = wait_for_tiktok_feed_ready(page, timeout=24 if browser_mode == "headless" else 36)
        extract_result["retry_ready"] = retry_ready
        if retry_ready.get("ok"):
            retry_browse = simulate_discovery_browse(page, rounds=max(1, min(2, rounds)), risk_level=risk_level, browser_mode=browser_mode)
            browse_result.setdefault("retry_actions", []).append(retry_browse)
            retry_extract = extract_discovery_posts(page, platform, limit=extract_limit)
            candidate_posts, added_posts = merge_discovery_candidate_posts(
                candidate_posts,
                retry_extract.get("posts") or [],
                limit=candidate_limit,
            )
            extract_result["retry_extract"] = {
                "count": retry_extract.get("count"),
                "added": len(added_posts),
                "state": retry_extract.get("state"),
            }
            progress[-1]["status"] = "done" if added_posts else "warn"
        else:
            app_log("warn", "discovery.tiktok_retry_not_ready", browser_mode=browser_mode, state=retry_ready)
            progress[-1]["status"] = "warn"

    return extract_result, candidate_posts, added_posts


_ZHIHU_THUMB_SUFFIX = re.compile(
    r"_(?:r|b|h|720w|540h|400x224|qhd|hd|xl|\d+w|\d+h|\d+x\d+)(?=\.(?:jpe?g|png|webp|gif)$)",
    re.I)


def zhihu_original_image_url(url):
    """知乎图片 URL 去掉尺寸参数拿原图。

    知乎会给三种缩略形态，都要还原：
      https://pic1.zhimg.com/80/v2-xxx_720w.jpg   → https://pic1.zhimg.com/v2-xxx.jpg
      https://picx.zhimg.com/v2-xxx_400x224.png  → https://picx.zhimg.com/v2-xxx.png
    列表页封面就是 `_400x224` 那种 180×100 的小图，直接显示会糊。
    """
    u = str(url or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    u = re.sub(r"(zhimg\.com)/\d+/", r"\1/", u)          # CDN 缩放段 /80/ /50/
    u = _ZHIHU_THUMB_SUFFIX.sub("", u)                   # _720w / _400x224 / _r
    return u


def enrich_zhihu_post_details(page, posts, limit=10, risk_level="balanced", browser_mode="headed"):
    """知乎详情补抓：正文全文 + **正文里所有图片（原图）** + 评论区内容。

    为什么必须补：知乎热榜列表页只给一个封面缩略图（还常是 400x224 的压缩图）和
    一小段摘要，正文图片、点赞、评论全在详情页。以前知乎没有 detail 策略，
    列表页给什么就显示什么 —— 于是「只有一张破图、评论只有数字」。
    """
    candidates = []
    for idx, item in enumerate(posts or []):
        url = (item or {}).get("url") or ""
        if not url or "zhihu.com/" not in url:
            continue
        candidates.append((idx, item, url))
        if len(candidates) >= max(0, int(limit or 0)):
            break
    if not candidates:
        return {"ok": True, "count": 0, "items": [], "skipped": True}

    try:
        original_state = discovery_page_state(page)
    except Exception:
        original_state = {}
    ws_url = page["webSocketDebuggerUrl"]

    expression = r"""
(() => {
  // 知乎按钮文案常带零宽空格（"\u200b 9 条评论"），不清掉任何精确匹配都会失败
  const clean = (v) => String(v || '').replace(/[\u200b\u200c\u200d\ufeff]/g, '').replace(/\s+/g, ' ').trim();
  const parseNum = (value) => {
    const raw = clean(value).replace(/,/g, '');
    if (!raw) return null;
    const m = raw.match(/(-?\d+(?:\.\d+)?)\s*([kKmMwW万亿]?)/);
    if (!m) return null;
    let n = parseFloat(m[1]);
    const u = m[2] || '';
    if (/k/i.test(u)) n *= 1000;
    if (/m/i.test(u)) n *= 1000000;
    if (/w/i.test(u) || u === '万') n *= 10000;
    if (u === '亿') n *= 100000000;
    return Number.isFinite(n) ? Math.round(n) : null;
  };
  const richNodes = Array.from(document.querySelectorAll('.RichText, [class*="RichText"]'));
  let rich = null;
  let bestLen = 0;
  richNodes.forEach(n => {
    const L = (n.innerText || '').length;
    if (L > bestLen) { bestLen = L; rich = n; }
  });
  const bodyText = rich ? clean(rich.innerText || '') : '';
  // 正文图片：data-original（知乎懒加载原图）优先，其次 currentSrc/src
  const images = [];
  const pushImg = (url, w, h, alt) => {
    const u = String(url || '').trim();
    if (!u || !/^https?:\/\//i.test(u) && !u.startsWith('//')) return;
    if (images.some(x => x.url === u)) return;
    images.push({ url: u, width: w || null, height: h || null, alt: clean(alt).slice(0, 60) });
  };
  if (rich) {
    Array.from(rich.querySelectorAll('img')).forEach(img => {
      const orig = img.getAttribute('data-original') || img.getAttribute('data-actualsrc')
        || img.getAttribute('data-src') || img.getAttribute('data-lazy-src') || '';
      const src = img.currentSrc || img.src || '';
      pushImg(orig || src, img.naturalWidth, img.naturalHeight, img.alt);
    });
    // 图片可能在 <noscript> 里（知乎对懒加载的兜底）
    Array.from(rich.querySelectorAll('noscript')).forEach(ns => {
      const html = ns.textContent || '';
      const m = html.match(/<img[^>]+src=["']([^"']+)["']/i);
      if (m) pushImg(m[1], null, null, '');
    });
  }
  const videos = [];
  if (rich) {
    Array.from(rich.querySelectorAll('video')).forEach(v => {
      const s = v.currentSrc || v.src || v.getAttribute('data-src') || '';
      if (s && !videos.some(x => x.url === s)) videos.push({ url: s });
    });
  }
  // 评论区：知乎详情页默认不渲染评论，需要点「N 条评论」展开（Python 侧已先点过）
  // 新版评论区 class 是 CommentItem，老版是 CommentContent，两种都要接
  const commentItems = [];
  const seen = new Set();
  const commentPairs = [];
  const cNodes = document.querySelectorAll('.CommentContent, [class*="CommentContent"]');
  if (cNodes.length) {
    Array.from(cNodes).forEach(n => commentPairs.push({ body: n, box: n.closest('[class*="CommentItem"], li') || n.parentElement || n }));
  } else {
    Array.from(document.querySelectorAll('.CommentItem, [class*="CommentItem"]')).forEach(item => {
      const body = item.querySelector('.RichContent, [class*="RichContent"], p') || item;
      commentPairs.push({ body: body, box: item });
    });
  }
  commentPairs.slice(0, 30).forEach(pair => {
    const text = clean(pair.body.innerText);
    if (!text || text.length < 2 || seen.has(text)) return;
    seen.add(text);
    const box = pair.box;
    const author = clean((box.querySelector('[class*="AuthorContent"], [class*="author"], a[href*="/people/"]') || {}).innerText).slice(0, 40);
    const likes = parseNum((box.querySelector('[class*="LikeButton"], button[class*="Vote"]') || {}).innerText);
    commentItems.push({ author: author, text: text.slice(0, 400), likes: likes });
  });
  const voteText = clean((document.querySelector('.VoteButton--up, button[class*="VoteButton"]') || {}).innerText);
  const answerCountText = clean((document.querySelector('[class*="QuestionHeader"] [class*="NumberBoard"], h4[class*="List-headerText"]') || {}).innerText);
  const commentCountText = clean((document.querySelector('[class*="CommentCount"], .Comments-container h2, [class*="Comments-container"] h2') || {}).innerText);
  // 诊断用：页面上跟「评论」有关的按钮文案 / class 名，抓不到评论时靠它定位改版
  const commentBtnTexts = Array.from(document.querySelectorAll('button, a, span'))
    .map(b => clean(b.innerText)).filter(t => /评论/.test(t) && t.length <= 24)
    .filter((t, i, arr) => arr.indexOf(t) === i).slice(0, 10);
  const commentClasses = [];
  document.querySelectorAll('[class*="omment" i]').forEach(n => {
    String(n.className || '').split(/\s+/).forEach(c => {
      if (/omment/i.test(c) && commentClasses.indexOf(c) < 0) commentClasses.push(c);
    });
  });
  return JSON.stringify({
    ok: !!rich,
    title: clean((document.querySelector('h1') || {}).innerText).slice(0, 200),
    author: clean((document.querySelector('[class*="AuthorInfo-name"], .AuthorInfo-name') || {}).innerText).slice(0, 60),
    body: bodyText.slice(0, 8000),
    images: images,
    videos: videos,
    comments: commentItems,
    voteText: voteText,
    answerCountText: answerCountText,
    commentCountText: commentCountText,
    commentBtnTexts: commentBtnTexts,
    commentClasses: commentClasses.slice(0, 15),
    loginWall: /登录\/注册|扫码登录/.test((document.body.innerText || '').slice(0, 600)),
    url: location.href,
  });
})()
"""

    items = []
    for idx, post, url in candidates:
        try:
            send_chrome_command(ws_url, "Page.navigate", {"url": url}, timeout=20)
            # 等首屏把回答正文渲染出来：知乎是 SPA，navigate 返回 ≠ 内容就绪。
            for _ in range(8):
                time.sleep(1.5)
                try:
                    probe = send_chrome_command(ws_url, "Runtime.evaluate", {
                        "expression": ("(() => { const ns = Array.from(document.querySelectorAll('.RichText'));"
                                       " const max = ns.reduce((a, n) => Math.max(a, (n.innerText || '').length), 0);"
                                       " return JSON.stringify({ max: max }); })()"),
                        "returnByValue": True,
                    }, timeout=10).get("result", {}).get("result", {}).get("value") or "{}"
                    if json.loads(probe).get("max", 0) > 120:
                        break
                except Exception:
                    pass
            # 点开「N 条评论」，再滚到底让评论列表渲染
            try:
                send_chrome_command(ws_url, "Runtime.evaluate", {
                    "expression": ("(() => {"
                                   " const strip = (v) => String(v || '').replace(/[\\u200b\\u200c\\u200d\\ufeff]/g, '').replace(/\\s+/g, ' ').trim();"
                                   " const btn = Array.from(document.querySelectorAll('button, a'))"
                                   "   .find(b => /^\\d+\\s*条评论$/.test(strip(b.innerText)));"
                                   " if (btn) { btn.scrollIntoView({ block: 'center' }); btn.click(); return 'clicked'; }"
                                   " window.scrollTo(0, document.body.scrollHeight * 0.8); return 'scrolled'; })()"),
                    "returnByValue": True,
                }, timeout=10)
            except Exception:
                pass
            time.sleep(3.0)
            send_chrome_command(ws_url, "Runtime.evaluate", {
                "expression": "window.scrollTo(0, document.body.scrollHeight); 1",
                "returnByValue": True,
            }, timeout=10)
            time.sleep(1.2)
            raw = send_chrome_command(ws_url, "Runtime.evaluate", {
                "expression": expression, "returnByValue": True, "awaitPromise": True,
            }, timeout=30).get("result", {}).get("result", {}).get("value")
            detail = json.loads(raw or "{}")
        except Exception as exc:                       # noqa: BLE001
            app_log("warn", "discovery.zhihu_detail_failed", rank=post.get("rank"), error=str(exc)[:180])
            continue
        if not detail.get("ok"):
            app_log("warn", "discovery.zhihu_detail_empty", rank=post.get("rank"),
                    url=url[:80], login_wall=detail.get("loginWall"))
            continue

        # 图片：全部（原图），不截断成一张。
        # 知乎同一张图会同时挂多个 CDN 镜像（picx/pica/pic1）+ 多个尺寸变体，
        # 去重必须按图片 id（v2-xxxx）而不是完整 URL，否则一图变三张。
        media_items = []
        seen_image_ids = set()
        for img in detail.get("images") or []:
            orig = zhihu_original_image_url(img.get("url"))
            if not orig:
                continue
            key_m = re.search(r"(v2-[0-9A-Za-z]+)", orig)
            key = key_m.group(1) if key_m else orig
            if key in seen_image_ids:
                continue
            seen_image_ids.add(key)
            media_items.append({"type": "image", "url": orig,
                                "alt": img.get("alt") or "",
                                "width": img.get("width"), "height": img.get("height")})
        for vid in detail.get("videos") or []:
            media_items.append({"type": "video", "url": vid.get("url") or ""})
        if not media_items:
            # 正文真没图：沿用列表封面，但把 `_400x224` 那种缩略图还原成原图（否则放大会糊）
            fixed = []
            for m in post.get("media_items") or []:
                url = zhihu_original_image_url((m or {}).get("url"))
                fixed.append(dict(m, url=url) if url else m)
            if fixed:
                media_items = fixed

        body = detail.get("body") or ""
        if body and len(body) > len(post.get("source_text") or ""):
            post["source_text"] = body
            post["raw_text"] = body
            post["snippet"] = body[:420]
        if detail.get("title") and len(detail["title"]) > len(post.get("title") or ""):
            post["title"] = detail["title"]
        if detail.get("author") and not post.get("author"):
            post["author"] = detail["author"]
        if media_items:
            post["media_items"] = media_items
        vote = None
        if detail.get("voteText"):
            m = re.search(r"(\d[\d,]*[kKmMwW万亿]?)", detail["voteText"])
            if m:
                vote = m.group(1)
        if vote:
            post["likes"] = _discovery_parse_count(vote)
        comments = detail.get("comments") or []
        if comments:
            post["top_comments"] = comments[:20]
        cc = detail.get("commentCountText") or ""
        cm = re.search(r"(\d[\d,]*[kKmMwW万亿]?)", cc)
        if cm:
            post["comments"] = _discovery_parse_count(cm.group(1))
        elif comments:
            post["comments"] = len(comments)
        post["detail_fetched"] = True
        post["content_type"] = "video" if any(m.get("type") == "video" for m in media_items) else "image_text"
        items.append(post)
        app_log("info", "discovery.zhihu_detail_done", rank=post.get("rank"), url=url[:80],
                text_len=len(body), images=len(media_items), comments=len(comments),
                vote=post.get("likes"), comment_count=post.get("comments"),
                comment_btns=detail.get("commentBtnTexts"),
                comment_classes=detail.get("commentClasses"))

    # 抓完回原页面
    try:
        if original_state.get("url"):
            send_chrome_command(ws_url, "Page.navigate", {"url": original_state["url"]}, timeout=20)
            time.sleep(1.5)
    except Exception:
        pass
    return {"ok": bool(items), "count": len(items), "items": items}


def _discovery_parse_count(text):
    """'1.2万' / '1,234' / '99+' → int。"""
    raw = str(text or "").strip().replace(",", "").replace("+", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*([kKmMwW万亿]?)", raw)
    if not m:
        return None
    n = float(m.group(1))
    u = m.group(2) or ""
    if u.lower() == "k":
        n *= 1000
    elif u.lower() == "m":
        n *= 1000000
    elif u.lower() == "w" or u == "万":
        n *= 10000
    elif u == "亿":
        n *= 100000000
    return int(round(n))


def enrich_discovery_platform_details(platform, page, posts, risk_level="balanced", browser_mode="headed"):
    strategy = discovery_platform_strategy(platform)
    detail_kind = strategy.get("detail") or ""
    if detail_kind == "toutiao":
        return enrich_toutiao_post_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
            fetch_author_profile=False,
        )
    if detail_kind == "tiktok":
        return enrich_tiktok_post_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
        )
    if detail_kind == "reddit":
        return enrich_reddit_post_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
        )
    if detail_kind == "xiaohongshu":
        return enrich_xiaohongshu_post_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
        )
    if detail_kind == "weixin":
        return enrich_weixin_article_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
        )
    if detail_kind == "zhihu":
        return enrich_zhihu_post_details(
            page,
            posts,
            limit=len(posts or []),
            risk_level=risk_level,
            browser_mode=browser_mode,
        )
    return {"ok": True, "count": 0, "items": [], "skipped": True}


DISCOVERY_PLATFORM_STRATEGIES = {
    "toutiao": {
        "extractor": "toutiao",
        "detail": "toutiao",
        "sort_by_metrics": True,
        "author_profile": True,
    },
    "tiktok": {
        "extractor": "tiktok",
        "prepare": "tiktok_feed",
        "retry_empty_extract": True,
        "detail": "tiktok",
        "sort_by_metrics": True,
        "author_profile": False,
        "sample_during_extract": True,
    },
    "reddit": {
        "extractor": "reddit",
        "detail": "reddit",
        "sort_by_metrics": False,
        "author_profile": False,
        "sample_during_extract": True,
    },
    "xiaohongshu": {
        "extractor": "xiaohongshu",
        "detail": "xiaohongshu",
        "sort_by_metrics": True,
        "author_profile": False,
        "sample_during_extract": True,
    },
    "weixin": {
        "extractor": "weixin",
        "detail": "weixin",
        "sort_by_metrics": False,
        "author_profile": False,
        "sample_during_extract": True,
    },
    "weixin_video": {
        "extractor": "weixin_video",
        "detail": "",
        "sort_by_metrics": True,
        "author_profile": False,
        "sample_during_extract": True,
    },
    # 知乎列表页只有一张封面缩略图 + 摘要，正文图片/点赞/评论全在详情页
    "zhihu": {
        "extractor": "generic",
        "detail": "zhihu",
        "sort_by_metrics": False,
        "author_profile": False,
    },
}


def discovery_platform_strategy(platform):
    return DISCOVERY_PLATFORM_STRATEGIES.get(platform, {
        "extractor": "generic",
        "detail": "",
        "sort_by_metrics": False,
        "author_profile": False,
    })


def simulate_discovery_browse(page, rounds=4, risk_level="balanced", browser_mode="headed"):
    rounds = max(1, min(12, int(rounds or 4)))
    headless = str(browser_mode or "").strip().lower() == "headless"
    actions = []
    if not headless:
        try:
            send_chrome_command(page["webSocketDebuggerUrl"], "Page.bringToFront", {}, timeout=3)
        except Exception as exc:
            actions.append({"round": 0, "warn": "bring_to_front_failed", "error": str(exc)[:180]})
    human_pause(risk_level, "step_pause")

    for idx in range(rounds):
        try:
            viewport = discovery_page_state(page)
        except Exception as exc:
            viewport = {"w": 1280, "h": 800, "error": str(exc)[:180]}
        width = max(640, int(viewport.get("w") or 1280))
        height = max(520, int(viewport.get("h") or 800))
        x = random.randint(int(width * 0.36), int(width * 0.72))
        y = random.randint(int(height * 0.34), int(height * 0.68))
        hover = None
        hover_error = None
        if headless:
            hover = {"skipped": True, "reason": "headless_js_scroll"}
        else:
            try:
                hover = human_chrome_hover(page, x, y, risk_level)
            except Exception as exc:
                hover_error = str(exc)[:220]
                app_log("warn", "discovery.hover_failed", round=idx + 1, error=hover_error)
        wheel_delta = random.randint(int(height * 0.42), int(height * 0.82))
        waited = wait_for_post_rate_limit()
        wheel_error = None
        scroll_result = None
        if headless:
            try:
                scroll_result = send_chrome_command(page["webSocketDebuggerUrl"], "Runtime.evaluate", {
                    "expression": """
(() => {
	  const before = Math.round(window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0);
	  const delta = %d;
	  const scrollers = Array.from(document.querySelectorAll('body, body *')).filter(el => {
	    try {
	      const style = getComputedStyle(el);
	      const overflow = style.overflowY || style.overflow;
	      return /(auto|scroll)/.test(overflow) && el.scrollHeight > el.clientHeight + 80;
	    } catch (_) {
	      return false;
	    }
	  }).sort((a, b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight));
	  const scroller = scrollers[0] || null;
	  const containerBefore = scroller ? Math.round(scroller.scrollTop || 0) : null;
	  window.scrollBy(0, delta);
	  document.documentElement.scrollTop = Math.max(document.documentElement.scrollTop || 0, before + delta);
	  document.body.scrollTop = Math.max(document.body.scrollTop || 0, before + delta);
	  if (scroller) scroller.scrollTop = Math.max(scroller.scrollTop || 0, containerBefore + delta);
	  const after = Math.round(window.scrollY || document.documentElement.scrollTop || document.body.scrollTop || 0);
	  const containerAfter = scroller ? Math.round(scroller.scrollTop || 0) : null;
	  window.dispatchEvent(new Event('scroll'));
	  if (scroller) scroller.dispatchEvent(new Event('scroll', {bubbles: true}));
	  return {mode: 'js_scroll', before, after, delta, containerBefore, containerAfter, containerTag: scroller ? scroller.tagName : ''};
})()
""" % wheel_delta,
                    "returnByValue": True,
                    "awaitPromise": True,
                }, timeout=4).get("result", {}).get("result", {}).get("value")
            except Exception as exc:
                wheel_error = str(exc)[:220]
                app_log("warn", "discovery.scroll_failed", round=idx + 1, error=wheel_error)
        else:
            try:
                send_chrome_command(page["webSocketDebuggerUrl"], "Input.dispatchMouseEvent", {
                    "type": "mouseWheel",
                    "x": x,
                    "y": y,
                    "deltaX": 0,
                    "deltaY": wheel_delta,
                }, timeout=5)
            except Exception as exc:
                wheel_error = str(exc)[:220]
                app_log("warn", "discovery.wheel_failed", round=idx + 1, error=wheel_error)
        pause = human_pause(risk_level, "step_pause")
        actions.append({
            "round": idx + 1,
            "mode": "headless_js_scroll" if headless else "headed_mouse_wheel",
            "hover": hover,
            "hover_error": hover_error,
            "wheel_delta": wheel_delta,
            "wheel_error": wheel_error,
            "scroll_result": scroll_result,
            "waited_seconds": waited,
            "pause_seconds": round(pause, 3),
        })

    try:
        state = discovery_page_state(page)
    except Exception as exc:
        state = {"error": str(exc)[:220]}
    return {
        "ok": True,
        "rounds": rounds,
        "actions": actions,
        "state": state,
    }


@app.route("/api/discovery/platforms", methods=["GET"])
def list_discovery_platforms():
    return jsonify({
        "groups": [
            {"value": "domestic", "label": PLATFORM_GROUP_LABELS["domestic"]},
            {"value": "overseas", "label": PLATFORM_GROUP_LABELS["overseas"]},
        ],
        "items": discovery_platform_items(),
    })


@app.route("/api/discovery/login", methods=["POST"])
def open_discovery_login_page():
    data = request.get_json() or {}
    platform = str(data.get("platform") or "").strip()
    if platform not in PLATFORM_DISCOVERY_URLS:
        return jsonify({"detail": "不支持的发现平台: " + platform}), 400
    login_url = PLATFORM_LOGIN_URLS.get(platform) or PLATFORM_DISCOVERY_URLS[platform]
    try:
        open_result = open_in_chrome(login_url)
        wait_for_chrome_debug_port(timeout=12)
        page = find_chrome_page_by_url(login_url, timeout=12)
        state = discovery_page_state(page)
    except RuntimeError as exc:
        app_log("error", "discovery.login_open_failed", platform=platform, error=str(exc))
        return jsonify({"detail": str(exc)}), 500
    app_log("info", "discovery.login_opened", platform=platform, login_url=login_url, url=state.get("url"))
    return jsonify({
        "ok": True,
        "platform": platform,
        "platform_name": PLATFORM_NAMES.get(platform, platform),
        "login_url": login_url,
        "open_result": open_result,
        "state": state,
        "msg": "已打开%s登录页，请手动确认登录后再开始浏览抓取" % PLATFORM_NAMES.get(platform, platform),
    })


@app.route("/api/discovery/browse", methods=["POST"])
def browse_discovery_platform():
    data = request.get_json() or {}
    result, status = _run_discovery_browse(data)
    return jsonify(result), status


@app.route("/api/discovery/jobs", methods=["POST"])
def create_discovery_job():
    data = request.get_json() or {}
    platform = str(data.get("platform") or "").strip()
    if platform not in PLATFORM_DISCOVERY_URLS:
        return jsonify({"detail": "不支持的发现平台: " + platform}), 400
    try:
        target_count = max(1, min(50, int(data.get("post_limit") or 20)))
    except Exception:
        target_count = 20
    _trim_discovery_jobs()
    job_id = _new_discovery_job_id()
    now = time.time()
    with DISCOVERY_JOBS_LOCK:
        DISCOVERY_JOBS[job_id] = {
            "ok": True,
            "job_id": job_id,
            "status": "queued",
            "platform": platform,
            "platform_name": PLATFORM_NAMES.get(platform, platform),
            "browser_mode": str(data.get("browser_mode") or "headed").strip().lower(),
            "target_count": target_count,
            "actual_count": 0,
            "posts": [],
            "progress": [],
            "msg": "等待启动抓取任务",
            "created_at": now,
            "updated_at": now,
        }
    thread = threading.Thread(target=_run_discovery_job, args=(job_id, copy.deepcopy(data)), daemon=True)
    thread.start()
    return jsonify({
        "ok": True,
        "job_id": job_id,
        "status": "queued",
        "target_count": target_count,
        "msg": "抓取任务已创建",
    })


@app.route("/api/discovery/jobs/<job_id>", methods=["GET"])
def get_discovery_job(job_id):
    _trim_discovery_jobs()
    job = _discovery_job_snapshot(job_id)
    if not job:
        return jsonify({"detail": "抓取任务不存在或已过期"}), 404
    job["ok"] = True
    return jsonify(job)


@app.route("/api/discovery/history", methods=["GET"])
def list_discovery_history():
    """抓取历史列表（不含 posts 全量，只在查看单条时返回）。"""
    platform = str(request.args.get("platform") or "").strip()
    try:
        limit = max(1, min(200, int(request.args.get("limit") or 50)))
    except Exception:
        limit = 50
    try:
        offset = max(0, int(request.args.get("offset") or 0))
    except Exception:
        offset = 0
    sql = ("SELECT id, job_id, platform, platform_name, browser_mode, risk_level, target_count, "
           "actual_count, post_count, media_count, comment_count, duration_ms, "
           "form_json, summary_json, created_at FROM discovery_snapshots")
    params = []
    if platform and platform != "all":
        sql += " WHERE platform = ?"
        params.append(platform)
    sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    items = []
    total = 0
    try:
        with get_db() as conn:
            for row in conn.execute(sql, params).fetchall():
                items.append(_discovery_snapshot_row_to_item(row))
            count_sql = "SELECT COUNT(*) AS n FROM discovery_snapshots"
            count_params = []
            if platform and platform != "all":
                count_sql += " WHERE platform = ?"
                count_params.append(platform)
            total = int((conn.execute(count_sql, count_params).fetchone() or {"n": 0})["n"] or 0)
    except Exception as exc:
        return jsonify({"detail": "读取抓取历史失败: " + str(exc)[:200]}), 500
    return jsonify({"ok": True, "items": items, "count": len(items), "total": total,
                    "platform": platform or "all"})


@app.route("/api/discovery/history/<int:snapshot_id>", methods=["GET"])
def get_discovery_history(snapshot_id):
    """单条历史快照的完整内容（含 posts，可直接载入结果区回看）。"""
    try:
        import zlib
        with get_db() as conn:
            row = conn.execute(
                "SELECT id, job_id, platform, platform_name, browser_mode, risk_level, target_count, "
                "actual_count, post_count, media_count, comment_count, duration_ms, "
                "form_json, summary_json, created_at, posts_z FROM discovery_snapshots WHERE id = ?",
                (snapshot_id,),
            ).fetchone()
    except Exception as exc:
        return jsonify({"detail": "读取历史快照失败: " + str(exc)[:200]}), 500
    if not row:
        return jsonify({"detail": "历史快照不存在"}), 404
    item = _discovery_snapshot_row_to_item(row)
    posts = []
    try:
        blob = row["posts_z"] or b""
        if blob:
            posts = json.loads(zlib.decompress(blob).decode("utf-8"))
    except Exception as exc:
        return jsonify({"detail": "历史快照内容损坏: " + str(exc)[:200]}), 500
    item["posts"] = posts if isinstance(posts, list) else []
    item["snapshot"] = True
    return jsonify({"ok": True, "item": item})


@app.route("/api/discovery/history/<int:snapshot_id>", methods=["DELETE"])
def delete_discovery_history(snapshot_id):
    try:
        with get_db() as conn:
            cur = conn.execute("DELETE FROM discovery_snapshots WHERE id = ?", (snapshot_id,))
            conn.commit()
            deleted = cur.rowcount or 0
    except Exception as exc:
        return jsonify({"detail": "删除历史快照失败: " + str(exc)[:200]}), 500
    if not deleted:
        return jsonify({"detail": "历史快照不存在"}), 404
    app_log("info", "discovery.snapshot_deleted", snapshot_id=snapshot_id)
    return jsonify({"ok": True, "deleted": deleted})


@app.route("/api/discovery/history", methods=["DELETE"])
def clear_discovery_history():
    """清空历史：带 platform 只清那个平台，不带就全清。"""
    platform = str(request.args.get("platform") or "").strip()
    try:
        with get_db() as conn:
            if platform and platform != "all":
                cur = conn.execute("DELETE FROM discovery_snapshots WHERE platform = ?", (platform,))
            else:
                cur = conn.execute("DELETE FROM discovery_snapshots")
            conn.commit()
            deleted = cur.rowcount or 0
    except Exception as exc:
        return jsonify({"detail": "清空抓取历史失败: " + str(exc)[:200]}), 500
    app_log("info", "discovery.snapshot_cleared", platform=platform or "all", deleted=deleted)
    return jsonify({"ok": True, "deleted": deleted})


def _run_discovery_browse(data, job_id=None):
    platform = str(data.get("platform") or "").strip()
    if platform not in PLATFORM_DISCOVERY_URLS:
        return {"detail": "不支持的发现平台: " + platform}, 400
    risk_level = data.get("risk_level") or DEFAULT_RISK_LEVEL
    if risk_level not in RISK_PROFILES:
        risk_level = DEFAULT_RISK_LEVEL
    login_first = _to_bool(data.get("login_first"), default=True)
    extract_requested = _to_bool(data.get("extract"), default=True)
    browser_mode = str(data.get("browser_mode") or "headed").strip().lower()
    if browser_mode not in ("headed", "headless", "hidden"):
        browser_mode = "headed"
    translate_foreign = _to_bool(data.get("translate_foreign"), default=False)
    exclude_author_badges = _clean_discovery_filter_badges(data.get("exclude_author_badges") or [])
    content_filter = str(data.get("content_filter") or "all").strip().lower()
    if content_filter not in ("all", "video", "non_video"):
        content_filter = "all"
    try:
        post_limit = max(1, min(50, int(data.get("post_limit") or 20)))
    except Exception:
        post_limit = 20
    rounds = adaptive_discovery_browse_rounds(platform, post_limit, risk_level=risk_level)
    filters_active = bool(exclude_author_badges) or content_filter != "all"
    candidate_limit = post_limit
    if platform == "tiktok":
        candidate_limit = min(80, max(post_limit * 4, post_limit + 12))
    if filters_active:
        candidate_limit = min(200, max(post_limit * 8, post_limit + 60))
    extract_limit = min(50, candidate_limit)

    url = PLATFORM_DISCOVERY_URLS[platform]
    login_url = PLATFORM_LOGIN_URLS.get(platform) or url
    headless_proc = None
    headless_close = None
    page = None
    page_close = None
    detail_result = {"ok": True, "count": 0, "items": [], "skipped": True}
    author_profile_result = {"ok": True, "count": 0, "items": [], "skipped": True}
    progress = []
    try:
        _discovery_job_live_update(
            job_id,
            progress=progress,
            posts=[],
            platform=platform,
            target_count=post_limit,
            msg="准备打开%s发现页" % PLATFORM_NAMES.get(platform, platform),
        )
        if browser_mode == "headless":
            progress.append({"key": "open", "label": "打开页面", "status": "running", "percent": 10})
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="正在打开页面")
            open_result, headless_proc, headless_port = open_discovery_headless_chrome(url)
            wait_for_chrome_debug_port_for(headless_port, timeout=12)
            page = find_chrome_page_by_url_on_port(url, timeout=12, port=headless_port)
            login_warmup = {
                "ok": True,
                "headless": True,
                "hidden": False,
                "state": wait_for_discovery_page_ready(page, url, timeout=12),
            }
            navigate_result = {"ok": True, "mode": "headless_direct", "url": url}
            progress[-1]["status"] = "done"
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="页面已打开")
        elif browser_mode == "hidden":
            progress.append({"key": "open", "label": "打开隐藏页面", "status": "running", "percent": 10})
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="正在打开隐藏页面")
            try:
                existing_page_ids = {p.get("id") for p in get_chrome_pages_for_port(CHROME_REMOTE_DEBUGGING_PORT) if p.get("id")}
            except RuntimeError:
                existing_page_ids = set()
            open_result = open_in_chrome(login_url if login_first else url)
            open_result["hidden"] = True
            wait_for_chrome_debug_port(timeout=12)
            page = find_chrome_page_by_url(login_url if login_first else url, timeout=12, exclude_ids=existing_page_ids)
            hide_result = hide_chrome_page_window(page)
            if login_first:
                login_warmup = warmup_login_page(page, risk_level=risk_level)
                login_warmup["hidden"] = True
                if login_url != url:
                    page, navigate_result = navigate_from_login_to_discovery(page, url, risk_level=risk_level)
                    navigate_result["hide_result"] = hide_chrome_page_window(page)
                else:
                    navigate_result = {"ok": True, "mode": "hidden_login_is_discovery", "url": url, "hide_result": hide_result}
            else:
                login_warmup = {
                    "ok": True,
                    "manual_login_reused": True,
                    "hidden": True,
                    "hide_result": hide_result,
                    "state": wait_for_discovery_page_ready(page, url, timeout=12),
                }
                navigate_result = {"ok": True, "mode": "hidden_manual_login_reuse", "url": url, "hide_result": hide_result}
            progress[-1]["status"] = "done"
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="隐藏页面已打开")
        else:
            progress.append({"key": "open", "label": "打开页面", "status": "running", "percent": 10})
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="正在打开页面")
            try:
                existing_page_ids = {p.get("id") for p in get_chrome_pages_for_port(CHROME_REMOTE_DEBUGGING_PORT) if p.get("id")}
            except RuntimeError:
                existing_page_ids = set()
            if login_first:
                open_result = open_in_chrome(login_url)
                wait_for_chrome_debug_port(timeout=12)
                page = find_chrome_page_by_url(login_url, timeout=12, exclude_ids=existing_page_ids)
                login_warmup = warmup_login_page(page, risk_level=risk_level)
                if login_url != url:
                    page, navigate_result = navigate_from_login_to_discovery(page, url, risk_level=risk_level)
                else:
                    navigate_result = {"ok": True, "mode": "login_is_discovery", "url": url}
            else:
                open_result = open_in_chrome(url)
                wait_for_chrome_debug_port(timeout=12)
                page = find_chrome_page_by_url(url, timeout=12, exclude_ids=existing_page_ids)
                login_warmup = {"ok": True, "manual_login_reused": True, "state": wait_for_discovery_page_ready(page, url, timeout=12)}
                navigate_result = {"ok": True, "mode": "manual_login_reuse", "url": url}
            progress[-1]["status"] = "done"
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="页面已打开")

        # 账号管理里粘的 Cookie（实测有效才用）注入当前页 —— headless 模式本来必然未登录
        cookie_inject = _discovery_apply_saved_cookie(page, platform, job_id)
        if cookie_inject.get("ok"):
            _discovery_job_live_update(
                job_id, cookie_inject=cookie_inject, platform=platform, target_count=post_limit,
                msg="已注入账号管理里的 Cookie（%d 项，域 %s）"
                    % (cookie_inject.get("count", 0), cookie_inject.get("domain", "")))
        else:
            _discovery_job_live_update(job_id, cookie_inject=cookie_inject, platform=platform,
                                       target_count=post_limit)

        prepare_result = prepare_discovery_platform(platform, page, progress, login_warmup, browser_mode=browser_mode)
        _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="平台页面已准备")

        # 微信公众号：跳过搜狗首页浏览/提取，直接从 NewsNow 的 weixin-hot 源拉取 24h 热文列表
        # NewsNow 返回的每条都带真实 mp.weixin.qq.com/s 文章 URL，后续由 enrich_weixin_article_details 逐个抓详情
        if platform == "weixin":
            progress.append({"key": "browse", "label": "拉取热文列表", "status": "running", "percent": 45})
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="从热点挖掘拉取微信 24h 热文")
            newsnow_result = fetch_weixin_hot_posts_from_newsnow(limit=max(post_limit, extract_limit))
            candidate_posts = newsnow_result.get("posts") or []
            progress[-1]["status"] = "done" if candidate_posts else "warn"
            _discovery_job_live_update(job_id, progress=progress, posts=candidate_posts[:post_limit], platform=platform, target_count=post_limit, msg="已拉取 %s 条微信热文" % len(candidate_posts))
            browse_result = {"ok": True, "rounds": 0, "actions": [], "sample_during_extract": False, "source": "newsnow_weixin_hot"}
            extract_result = {"ok": bool(candidate_posts), "count": len(candidate_posts), "posts": candidate_posts, "candidate_count": len(candidate_posts), "candidate_limit": candidate_limit, "target_count": post_limit, "source": "newsnow_weixin_hot", "filters_active": filters_active}
            if not candidate_posts:
                extract_result["error"] = newsnow_result.get("error") or "未拉取到微信热文"
            for step in reversed(progress):
                if step.get("key") == "browse":
                    step["status"] = "done" if candidate_posts else "warn"
                    break
            extract_errors = []
            filter_result = apply_discovery_post_filters(candidate_posts, exclude_badges=exclude_author_badges, content_filter=content_filter)
        else:
            progress.append({"key": "browse", "label": "真人浏览", "status": "running", "percent": 45})
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="开始浏览发现流")
            platform_strategy = discovery_platform_strategy(platform)
            if platform_strategy.get("sample_during_extract"):
                browse_result = {
                    "ok": True,
                    "rounds": 0,
                    "actions": [],
                    "sample_during_extract": True,
                    "tiktok_sample_ready": prepare_result if platform == "tiktok" else {},
                    "sample_platform": platform,
                    "state": discovery_page_state(page),
                }
            else:
                browse_result = simulate_discovery_browse(page, rounds=rounds, risk_level=risk_level, browser_mode=browser_mode)
            progress[-1]["status"] = "done"
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="浏览阶段完成")
            progress.append({"key": "extract", "label": "提取帖子与媒体", "status": "running", "percent": 78})
            _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="开始提取帖子")
            candidate_posts = []
            extract_errors = []
            filter_result = apply_discovery_post_filters([], exclude_badges=exclude_author_badges, content_filter=content_filter)
            try:
                extract_result, candidate_posts, added_posts = extract_discovery_platform(
                    platform,
                    page,
                    extract_limit,
                    candidate_limit,
                    target_count=post_limit,
                    extract_requested=extract_requested,
                    browse_result=browse_result,
                    progress=progress,
                    rounds=rounds,
                    risk_level=risk_level,
                    browser_mode=browser_mode,
                    job_id=job_id,
                )
                extract_result["candidate_count"] = len(candidate_posts)
                extract_result["candidate_limit"] = candidate_limit
                extract_result["target_count"] = post_limit
                extract_result["filters_active"] = filters_active
                for step in reversed(progress):
                    if step.get("key") == "extract":
                        step["status"] = "done"
                        break
                _discovery_job_live_update(job_id, progress=progress, posts=candidate_posts[:post_limit], platform=platform, target_count=post_limit, msg="已提取候选 %s 条" % len(candidate_posts))
            except Exception as exc:
                extract_result = {"ok": False, "count": 0, "posts": [], "error": str(exc)}
                extract_errors.append(str(exc)[:220])
                progress[-1]["status"] = "warn"
                _discovery_job_live_update(job_id, progress=progress, platform=platform, target_count=post_limit, msg="提取阶段异常")
                app_log("warn", "discovery.extract_failed", platform=platform, error=str(exc))

        filtered_posts = []
        detail_cursor = 0
        refill_attempts = 0
        no_new_refills = 0
        max_refill_attempts = 8 if filters_active and extract_requested else 0
        detail_batch_size = min(8, max(5, post_limit))
        refill_rounds = max(1, min(3, adaptive_discovery_browse_rounds(platform, post_limit, risk_level=risk_level)))
        preliminary_target = post_limit
        if filters_active and exclude_author_badges:
            preliminary_target = min(candidate_limit, max(post_limit * 3, post_limit + 24))
        elif filters_active:
            preliminary_target = min(candidate_limit, max(post_limit * 2, post_limit + 16))
        def refill_candidate_posts(reason):
            nonlocal candidate_posts, refill_attempts, no_new_refills, filter_result
            if not (filters_active and extract_requested):
                return False
            if len(candidate_posts) >= candidate_limit or refill_attempts >= max_refill_attempts:
                return False
            refill_attempts += 1
            progress.append({
                "key": "refill_%s" % refill_attempts,
                "label": "补充候选 %s" % refill_attempts,
                "status": "running",
                "percent": min(94, 88 + refill_attempts),
            })
            _discovery_job_live_update(job_id, progress=progress, posts=candidate_posts[:post_limit], platform=platform, target_count=post_limit, msg="补充候选中，当前 %s/%s" % (len(candidate_posts), post_limit))
            refill_browse = simulate_discovery_browse(page, rounds=refill_rounds, risk_level=risk_level, browser_mode=browser_mode)
            browse_result.setdefault("refill_actions", []).append(refill_browse)
            try:
                more_extract = extract_discovery_posts(page, platform, limit=extract_limit)
                before_count = len(candidate_posts)
                candidate_posts, added_posts = merge_discovery_candidate_posts(
                    candidate_posts,
                    more_extract.get("posts") or [],
                    limit=candidate_limit,
                )
                extract_result["candidate_count"] = len(candidate_posts)
                extract_result.setdefault("refill_extracts", []).append({
                    "attempt": refill_attempts,
                    "reason": reason,
                    "count": more_extract.get("count"),
                    "added": len(added_posts),
                })
                filter_result = apply_discovery_post_filters(
                    candidate_posts,
                    exclude_badges=exclude_author_badges,
                    content_filter=content_filter,
                )
                progress[-1]["status"] = "done"
                _discovery_job_live_update(job_id, progress=progress, posts=candidate_posts[:post_limit], platform=platform, target_count=post_limit, msg="候选补充后共 %s 条" % len(candidate_posts))
                if len(candidate_posts) == before_count:
                    no_new_refills += 1
                else:
                    no_new_refills = 0
                return len(added_posts) > 0
            except Exception as exc:
                error = str(exc)[:220]
                extract_errors.append(error)
                progress[-1]["status"] = "warn"
                _discovery_job_live_update(job_id, progress=progress, posts=candidate_posts[:post_limit], platform=platform, target_count=post_limit, msg="补充候选异常，当前 %s/%s" % (len(candidate_posts), post_limit))
                app_log("warn", "discovery.refill_extract_failed", platform=platform, attempt=refill_attempts, reason=reason, error=error)
                no_new_refills += 1
                return False
        if extract_requested and candidate_posts:
            filter_result = apply_discovery_post_filters(
                candidate_posts,
                exclude_badges=exclude_author_badges,
                content_filter=content_filter,
            )
            filtered_posts = filter_result.get("posts") or []
            while (
                filters_active
                and len(filtered_posts) < preliminary_target
                and len(candidate_posts) < candidate_limit
                and refill_attempts < max_refill_attempts
            ):
                refill_candidate_posts("pre_filter")
                filtered_posts = filter_result.get("posts") or []
                if no_new_refills >= 3:
                    break

            strategy = discovery_platform_strategy(platform)
            detail_enrichable = bool(strategy.get("detail"))
            if detail_enrichable and filtered_posts:
                progress.append({"key": "detail", "label": "补抓详情指标", "status": "running", "percent": 88})
                _discovery_job_live_update(job_id, progress=progress, posts=filtered_posts[:post_limit], platform=platform, target_count=post_limit, msg="开始补抓详情指标")
                detail_progress_index = len(progress) - 1
                detail_selected = []
                detail_seen = set()
                detail_source = filtered_posts if filters_active else candidate_posts
                detail_scan_limit = min(len(detail_source), preliminary_target if filters_active else post_limit)
                detail_selection_target = min(post_limit, detail_scan_limit)
                while len(detail_selected) < detail_selection_target:
                    if detail_cursor >= detail_scan_limit:
                        if (
                            filters_active
                            and len(detail_selected) < detail_selection_target
                            and len(candidate_posts) < candidate_limit
                            and refill_attempts < max_refill_attempts
                            and no_new_refills < 3
                        ):
                            refill_candidate_posts("post_detail_filter")
                            next_source = filter_result.get("posts") or []
                            detail_source = next_source
                            detail_scan_limit = min(len(detail_source), preliminary_target if filters_active else post_limit)
                            if detail_cursor >= detail_scan_limit:
                                break
                            continue
                        break
                    batch_end = min(detail_scan_limit, detail_cursor + detail_batch_size)
                    detail_batch = detail_source[detail_cursor:batch_end]
                    batch_result = enrich_discovery_platform_details(
                        platform,
                        page,
                        detail_batch,
                        risk_level=risk_level,
                        browser_mode=browser_mode,
                    )
                    detail_result = combine_discovery_detail_results(detail_result, batch_result)
                    detail_cursor = batch_end
                    detail_filter_result = apply_discovery_post_filters(
                        detail_batch,
                        exclude_badges=exclude_author_badges,
                        content_filter=content_filter,
                    )
                    for item in detail_filter_result.get("posts") or []:
                        key = _discovery_post_identity(item) or "rank:%s" % item.get("rank")
                        if key in detail_seen:
                            continue
                        detail_seen.add(key)
                        detail_selected.append(item)
                        if len(detail_selected) >= detail_selection_target:
                            break
                    _discovery_job_live_update(
                        job_id,
                        progress=progress,
                        posts=(detail_selected or detail_source)[:post_limit],
                        platform=platform,
                        target_count=post_limit,
                        msg="详情补抓 %s/%s" % (len(detail_selected), detail_selection_target),
                    )
                detail_source_result = apply_discovery_post_filters(
                    detail_source[:min(detail_cursor, len(detail_source))],
                    exclude_badges=exclude_author_badges,
                    content_filter=content_filter,
                )
                topup_unverified = 0
                if len(detail_selected) < post_limit:
                    topup_result = apply_discovery_post_filters(
                        filtered_posts,
                        exclude_badges=exclude_author_badges,
                        content_filter=content_filter,
                    )
                    for item in topup_result.get("posts") or []:
                        key = _discovery_post_identity(item) or "rank:%s" % item.get("rank")
                        if key in detail_seen:
                            continue
                        detail_seen.add(key)
                        detail_selected.append(item)
                        if not item.get("detail_fetched"):
                            topup_unverified += 1
                        if len(detail_selected) >= post_limit:
                            break
                if detail_selected:
                    final_detail_filter_result = apply_discovery_post_filters(
                        detail_selected,
                        exclude_badges=exclude_author_badges,
                        content_filter=content_filter,
                    )
                    filtered_posts = final_detail_filter_result.get("posts") or []
                    filter_result = final_detail_filter_result
                    filter_result["detail_source_before"] = detail_source_result.get("before")
                    filter_result["detail_source_removed"] = detail_source_result.get("removed")
                    filter_result["detail_topup_unverified"] = topup_unverified
                progress[detail_progress_index]["status"] = "done" if detail_result.get("ok") else "warn"
                _discovery_job_live_update(job_id, progress=progress, posts=(detail_selected or filtered_posts)[:post_limit], platform=platform, target_count=post_limit, msg="详情补抓完成")

        if not filter_result.get("before") and candidate_posts:
            source_posts = candidate_posts[:detail_cursor] if filters_active and discovery_platform_strategy(platform).get("detail") else candidate_posts
            filter_result = apply_discovery_post_filters(
                source_posts,
                exclude_badges=exclude_author_badges,
                content_filter=content_filter,
            )
            filtered_posts = filter_result.get("posts") or []
        posts = (filtered_posts or [])[:post_limit]
        tiktok_refill_result = None
        if platform == "tiktok" and extract_requested and len(posts) < post_limit:
            candidate_posts, tiktok_refill_result = refill_tiktok_candidate_posts(
                page,
                candidate_posts,
                min(candidate_limit, max(post_limit, len(candidate_posts) + (post_limit - len(posts)) + 3)),
                browse_result=browse_result,
                extract_result=extract_result,
                progress=progress,
                risk_level=risk_level,
                browser_mode=browser_mode,
                max_attempts=min(6, max(3, post_limit - len(posts) + 2)),
                job_id=job_id,
            )
            if discovery_platform_strategy(platform).get("detail") and candidate_posts:
                refill_detail_source = [
                    item for item in candidate_posts
                    if isinstance(item, dict) and not item.get("detail_fetched")
                ][:max(0, min(candidate_limit, post_limit * 3) - detail_cursor)]
                if refill_detail_source:
                    progress.append({"key": "tiktok_refill_detail", "label": "补抓 TikTok 详情", "status": "running", "percent": 94})
                    _discovery_job_live_update(job_id, progress=progress, posts=candidate_posts[:post_limit], platform=platform, target_count=post_limit, msg="补抓 TikTok 详情")
                    refill_detail = enrich_discovery_platform_details(
                        platform,
                        page,
                        refill_detail_source,
                        risk_level=risk_level,
                        browser_mode=browser_mode,
                    )
                    detail_result = combine_discovery_detail_results(detail_result, refill_detail)
                    detail_cursor += len(refill_detail_source)
                    progress[-1]["status"] = "done" if refill_detail.get("ok") else "warn"
                    _discovery_job_live_update(job_id, progress=progress, posts=candidate_posts[:post_limit], platform=platform, target_count=post_limit, msg="TikTok 详情补抓完成")
            filter_result = apply_discovery_post_filters(
                candidate_posts,
                exclude_badges=exclude_author_badges,
                content_filter=content_filter,
            )
            filtered_posts = filter_result.get("posts") or []
            posts = filtered_posts[:post_limit]
            if isinstance(tiktok_refill_result, dict):
                tiktok_refill_result["user_target_check"] = {
                    "ok": len(posts) >= post_limit,
                    "target": post_limit,
                    "actual": len(posts),
                    "shortfall": max(0, post_limit - len(posts)),
                }
                if len(posts) >= post_limit and not tiktok_refill_result.get("ok"):
                    tiktok_refill_result["candidate_target_check"] = {
                        "ok": False,
                        "target": tiktok_refill_result.get("target"),
                        "actual": tiktok_refill_result.get("count"),
                        "shortfall": tiktok_refill_result.get("shortfall"),
                    }
                    tiktok_refill_result["ok"] = True
                    tiktok_refill_result["shortfall"] = 0
            filter_result["tiktok_refill_result"] = tiktok_refill_result
            extract_result["tiktok_refill_result"] = tiktok_refill_result
        filter_result["target"] = post_limit
        filter_result["candidate_limit"] = candidate_limit
        filter_result["candidate_count"] = len(candidate_posts)
        filter_result["detail_checked"] = detail_cursor if discovery_platform_strategy(platform).get("detail") else 0
        filter_result["matched"] = len(filtered_posts or [])
        filter_result["after"] = len(posts)
        filter_result["truncated"] = max(0, len(filtered_posts or []) - len(posts))
        filter_result["refill_attempts"] = refill_attempts
        filter_result["shortfall"] = max(0, post_limit - len(posts))
        if platform == "tiktok":
            filter_result["target_check"] = {
                "ok": len(posts) >= post_limit,
                "target": post_limit,
                "actual": len(posts),
                "shortfall": max(0, post_limit - len(posts)),
            }
        if extract_errors:
            filter_result["extract_errors"] = extract_errors
        extract_result["posts"] = posts
        extract_result["count"] = len(posts)
        extract_result["candidate_count"] = len(candidate_posts)
        extract_result["candidate_limit"] = candidate_limit
        extract_result["target_count"] = post_limit
        extract_result["filters_active"] = filters_active
    except RuntimeError as exc:
        if headless_proc:
            headless_close = close_discovery_headless_chrome(headless_proc, open_result if "open_result" in locals() else None)
        app_log("error", "discovery.browse_failed", platform=platform, error=str(exc))
        return {"detail": str(exc), "headless_close": headless_close}, 500

    posts = extract_result.get("posts") or []
    warnings = []
    state_url = (browse_result.get("state") or {}).get("url") or (extract_result.get("state") or {}).get("url") or ""
    if browser_mode == "headless" and ("js_challenge" in state_url or "challenge" in state_url.lower()):
        warning = "无头浏览器触发平台验证，建议切换有头浏览器并保持登录态后抓取"
        warnings.append(warning)
        extract_result["warning"] = warning
        for step in progress:
            if step.get("key") == "extract":
                step["status"] = "warn"
                break
    if platform == "tiktok" and len(posts) < post_limit:
        warning = "TikTok 目标抓取 %d 条，实际抓到 %d 条，仍差 %d 条；已自动补抓，可能是页面未渲染完整、滚动未切到新视频或平台只暴露少量节点" % (
            post_limit,
            len(posts),
            max(0, post_limit - len(posts)),
        )
        warnings.append(warning)
        extract_result["warning"] = warning
        for step in progress:
            if step.get("key") in ("extract", "tiktok_sample"):
                step["status"] = "warn"
    translate_result = {"ok": True, "translated_count": 0, "skipped": True}
    if translate_foreign and posts:
        progress.append({"key": "translate", "label": "外文翻译", "status": "running", "percent": 92})
        _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="正在翻译外文内容")
        translate_result = translate_discovery_posts(posts, platform=platform)
        progress[-1]["status"] = "done" if translate_result.get("ok") else "warn"
        _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="翻译完成")
    if discovery_platform_strategy(platform).get("author_profile") and posts:
        missing_author_profiles = [
            item for item in posts
            if isinstance(item, dict)
            and item.get("author_url")
            and (item.get("author_followers") is None or not item.get("author_domain"))
        ]
        if missing_author_profiles and browser_mode == "headless":
            warning = "头条作者粉丝数需要有头浏览器/登录态抓取；无头模式已跳过作者主页补抓"
            warnings.append(warning)
            filter_result["author_profiles_checked"] = 0
            filter_result["author_profile_skipped"] = "headless_requires_headed"
        elif missing_author_profiles:
            progress.append({"key": "author_profile", "label": "补抓作者粉丝", "status": "running", "percent": 94})
            _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="补抓作者主页数据")
            author_profile_result = enrich_toutiao_author_profiles(
                page,
                posts,
                limit=post_limit,
                risk_level=risk_level,
                browser_mode=browser_mode,
            )
            progress[-1]["status"] = "done" if author_profile_result.get("ok") else "warn"
            _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="作者主页补抓完成")
            for item in posts:
                if isinstance(item, dict):
                    item["author_badge_kinds"] = _discovery_author_badge_kinds(item)
            filter_result["author_profiles_checked"] = author_profile_result.get("count") or 0
    if platform == "tiktok" and posts:
        missing_tiktok_author_profiles = [
            item for item in posts
            if isinstance(item, dict)
            and item.get("author_url")
            and item.get("author_followers") is None
        ]
        if missing_tiktok_author_profiles:
            progress.append({"key": "tiktok_author_profile", "label": "补抓 TikTok 粉丝", "status": "running", "percent": 94})
            _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="补抓 TikTok 作者粉丝")
            tiktok_author_profile_result = enrich_tiktok_author_profiles(
                page,
                posts,
                limit=min(6, len(missing_tiktok_author_profiles)),
                risk_level=risk_level,
                browser_mode=browser_mode,
            )
            progress[-1]["status"] = "done" if tiktok_author_profile_result.get("ok") else "warn"
            _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="TikTok 作者粉丝补抓完成")
            filter_result["tiktok_author_profiles_checked"] = tiktok_author_profile_result.get("count") or 0
    posts = sort_discovery_posts_for_display(posts, platform=platform)
    extract_result["posts"] = posts
    extract_result["count"] = len(posts)
    _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="结果整理完成 %s/%s" % (len(posts), post_limit))
    shortfall = max(0, post_limit - len(posts))
    if browser_mode in ("headed", "hidden") and page:
        progress.append({"key": "close", "label": "关闭页面", "status": "running", "percent": 96})
        _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="正在关闭页面")
        page_close = close_chrome_page(page, reason="discovery_browse_complete", delay=0.8)
        progress[-1]["status"] = "done" if page_close.get("ok") else "warn"
        _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="页面已关闭")
    if headless_proc:
        progress.append({
            "key": "close_hidden" if browser_mode == "hidden" else "close_headless",
            "label": "关闭隐藏浏览器" if browser_mode == "hidden" else "关闭无头浏览器",
            "status": "running",
            "percent": 97,
        })
        _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="正在关闭浏览器")
        headless_close = close_discovery_headless_chrome(headless_proc, open_result if "open_result" in locals() else None)
        progress[-1]["status"] = "done" if headless_close.get("ok") else "warn"
        _discovery_job_live_update(job_id, progress=progress, posts=posts, platform=platform, target_count=post_limit, msg="浏览器已关闭")
    progress.append({"key": "done", "label": "完成", "status": "done", "percent": 100})
    browser_mode_label = (
        "无头浏览器" if browser_mode == "headless"
        else ("隐藏有头浏览器" if browser_mode == "hidden"
              else ("有头浏览器，先进入登录页预热，再" if login_first else "有头浏览器复用手动登录态，"))
    )
    sampling_rounds = (extract_result or {}).get("sample_rounds") or (browse_result or {}).get("rounds") or rounds
    done_msg = "已用%s%s发现流，采样 %s 次，抓取热帖 %s 条" % (
        browser_mode_label,
        "抓取",
        sampling_rounds,
        len(posts),
    )
    if shortfall:
        done_msg = "已用%s%s发现流，采样 %s 次，目标 %s 条，实际抓取 %s 条，仍缺 %s 条" % (
            browser_mode_label,
            "抓取",
            sampling_rounds,
            post_limit,
            len(posts),
            shortfall,
        )
    app_log("info", "discovery.browse_done", platform=platform, browser_mode=browser_mode, rounds=rounds, login_url=login_url, url=browse_result.get("state", {}).get("url"), posts=len(posts), page_closed=bool(page_close and page_close.get("ok")))
    result = {
        "ok": True,
        "platform": platform,
        "platform_name": PLATFORM_NAMES.get(platform, platform),
        "group": PLATFORM_GROUPS.get(platform),
        "group_label": PLATFORM_GROUP_LABELS.get(PLATFORM_GROUPS.get(platform), ""),
        "browser_mode": browser_mode,
        "login_url": login_url,
        "discover_url": url,
        "open_result": open_result,
        "headless_close": headless_close,
        "page_close": page_close,
        "login_warmup": login_warmup,
        "navigate_result": navigate_result,
        "browse_result": browse_result,
        "extract_result": extract_result,
        "detail_result": detail_result,
        "author_profile_result": author_profile_result,
        "filter_result": {k: v for k, v in filter_result.items() if k != "posts"},
        "translate_result": translate_result,
        "warnings": warnings,
        "progress": progress,
        "posts": posts,
        "target_count": post_limit,
        "actual_count": len(posts),
        "shortfall": shortfall,
        "msg": done_msg,
    }
    _discovery_job_live_update(
        job_id,
        progress=progress,
        posts=posts,
        platform=platform,
        target_count=post_limit,
        result=result,
        msg=done_msg,
        shortfall=shortfall,
    )
    return result, 200


@app.route("/api/discovery/analyze", methods=["POST"])
def analyze_discovery_posts():
    data = request.get_json() or {}
    platform = str(data.get("platform") or "").strip() or "reddit"
    posts = data.get("posts") or []
    if not isinstance(posts, list):
        posts = []
    safe_posts = []
    blocked_posts = []
    for item in posts[:30]:
        if not isinstance(item, dict):
            continue
        sample = {
            "title": item.get("title") or "",
            "summary": item.get("source_text") or item.get("snippet") or "",
            "content": item.get("source_text") or item.get("snippet") or item.get("raw_text") or "",
        }
        hits = detect_political_terms(sample)
        if hits:
            blocked_posts.append({"title": sample["title"], "hits": hits[:5]})
            continue
        safe_posts.append({
            "rank": item.get("rank"),
            "title": _clean_discovery_text(item.get("title"), 180),
            "community": _clean_discovery_text(item.get("community"), 80),
            "author": _clean_discovery_text(item.get("author"), 80),
            "author_followers": item.get("author_followers") if isinstance(item.get("author_followers"), int) else None,
            "author_domain": _clean_discovery_text(item.get("author_domain"), 80),
            "author_badge": _clean_discovery_text(item.get("author_badge"), 80),
            "post_tags": _clean_discovery_string_list(item.get("post_tags"), limit=6, text_limit=40),
            "reads": item.get("reads"),
            "score": item.get("score"),
            "comments": item.get("comments"),
            "snippet": _clean_discovery_text(item.get("source_text") or item.get("snippet") or item.get("raw_text"), 300),
            "url": _clean_discovery_text(item.get("url"), 300),
        })
    if not safe_posts:
        return jsonify({"detail": "没有可分析的热帖数据，或全部命中中国领导人相关过滤"}), 400
    platform_name = PLATFORM_NAMES.get(platform, platform)
    compact_posts = "\n".join(
        "%s. [%s] %s | 作者:%s 粉丝:%s 领域:%s 标签:%s | 点赞:%s 评论:%s 阅读:%s | %s | %s" % (
            idx + 1,
            p.get("community") or platform_name,
            p.get("title") or "",
            p.get("author") or "-",
            p.get("author_followers") if p.get("author_followers") is not None else "-",
            p.get("author_domain") or p.get("author_badge") or "-",
            "、".join(p.get("post_tags") or []) or "-",
            p.get("score") if p.get("score") is not None else "-",
            p.get("comments") if p.get("comments") is not None else "-",
            p.get("reads") if p.get("reads") is not None else "-",
            p.get("snippet") or "",
            p.get("url") or "",
        )
        for idx, p in enumerate(safe_posts[:18])
    )
    try:
        raw = call_glm_chat([
            {
                "role": "system",
                "content": (
                    "你是社媒热点发现分析师。只基于用户给出的可见热帖数据做中文分析，"
                    "不要编造未提供的数据，不要建议点赞、评论、关注等互动操作。"
                    "禁止生成中国领导人相关内容；如数据中已过滤敏感内容，不要复述过滤词。"
                ),
            },
            {
                "role": "user",
                "content": (
                    "平台：" + platform_name + "\n"
                    "热帖数据：\n" + compact_posts + "\n\n"
                    "请严格输出 JSON，且仅输出 JSON，结构为："
                    "{\"summary\":\"整体趋势，80字以内\","
                    "\"opportunities\":[{\"topic\":\"可跟进选题\",\"reason\":\"为什么值得做\",\"source_rank\":1,\"heat\":\"高/中/低\"}],"
                    "\"risk_notes\":[\"需要规避的内容或表达风险\"],"
                    "\"next_actions\":[\"下一步建议\"]}。"
                    "opportunities 给 3~6 条，优先选择点赞和评论都较高、讨论空间大的内容。"
                ),
            },
        ], temperature=0.35, max_tokens=1800, response_format={"type": "json_object"})
        analysis = parse_glm_article_json(raw, context="发现热帖分析")
        assert_not_political_content(json.dumps(analysis, ensure_ascii=False), "发现热帖分析结果")
    except RuntimeError as exc:
        status = 400 if "禁止生成或发布" in str(exc) else 500
        app_log("error" if status >= 500 else "warn", "discovery.analysis_failed", platform=platform, error=str(exc))
        return jsonify({"detail": str(exc), "blocked": "禁止生成或发布" in str(exc)}), status
    return jsonify({
        "ok": True,
        "platform": platform,
        "platform_name": platform_name,
        "used_count": len(safe_posts),
        "blocked_count": len(blocked_posts),
        "blocked_posts": blocked_posts[:8],
        "analysis": analysis,
        "msg": "已完成%s热帖 AI 分析" % platform_name,
    })
